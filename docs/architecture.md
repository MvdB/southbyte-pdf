# Architecture

How the pieces fit together, and the rules a change has to respect. Configuration
variables are listed in [configuration.md](configuration.md); running OCR without network
access is covered in [offline-ocr.md](offline-ocr.md).

## Stack

- **Python ≥ 3.10.** Dev venv at `.venv/` (gitignored — create it if missing). Docker image uses `python:3.13-slim-bookworm` (stable wheel availability); CI runs 3.10–3.13. The package is a pure-Python wheel.
- **Java 11+** required at runtime. `opendataloader-pdf` shells out to a Java CLI. Docker installs `default-jre-headless`. The test suite never invokes Java.
- **FastAPI + Uvicorn** for the web UI and async job API.
- Package layout: `src/southbyte_pdf/`, installable via `pyproject.toml` (hatchling).

Optional extras — each one gates a lazily imported dependency, so the base install must keep importing without it:

| Extra | Pulls | Enables |
|---|---|---|
| `ocr` | `opendataloader-pdf[hybrid]` (docling + easyocr) | `--ocr`, the `opendataloader-pdf-hybrid` server |
| `enrich` | `openai`, `pyyaml` | `southbyte_pdf.enrich`, `southbyte-pdf-enrich` |
| `auth` | `pyjwt[crypto]` | OIDC bearer verification in `web/auth.py` |
| `redis` | `redis` | `RedisJobRegistry` |
| `dev` | pytest, pytest-asyncio, httpx, pyjwt, fakeredis, redis | tests (does **not** include `enrich` — install both) |

## Layout

```
src/southbyte_pdf/
  convert.py     core wrapper. Four profiles (rag / structured / review / all) → opendataloader kwargs.
  hybrid.py     context manager that spawns and tears down opendataloader-pdf-hybrid locally.
  cli.py         argparse entry point, installed as `southbyte-pdf`.
  web/
    app.py       FastAPI: GET / , GET /health (unauthenticated), POST /jobs (upload),
                 POST /jobs/ingest-folder (every *.pdf directly under INPUT_DIR),
                 GET /jobs, GET /jobs/{id}, GET /jobs/{id}/files[/path].
    jobs.py      Job dataclass + JobRegistry Protocol; InMemoryJobRegistry (default) and
                 RedisJobRegistry, chosen by create_registry() from JOB_REGISTRY=memory|redis.
    auth.py      require_scope(...) Depends(): returns the caller as a Principal (subject +
                 permissions). No-op with full rights unless KEYCLOAK_JWKS_URL is set, then
                 RS256 bearer-token verification against JWKS and a permission check.
    audit.py     one JSON line per job creation, download and refusal on the logger
                 `southbyte_pdf.audit`.
    mcp_server.py  optional MCP server (MCP_ENABLED=true), mounted at /mcp behind the same
                 permission check; five tools over the job functions of app.py.
    templates/index.html   single self-contained page (vanilla JS, no framework, no build step).
  enrich/        optional post-processing layer (chunker + LLM enrichers) — see "Enrichment layer".
docker/Dockerfile           multi-stage; runtime has JRE + tini + the venv.
docker/entrypoint.sh        spawns hybrid iff ENABLE_OCR=true and HYBRID_URL unset, then exec uvicorn.
docker-compose.yml          enterprise / sidecar layout: separate `hybrid` and `api` services; api points at HYBRID_URL=http://hybrid:5002.
docker-compose.{redis,vllm,ollama}.yml   overlays layered with `-f` onto the base file; each adds a
                            service and injects the matching env vars into `api`.
main.py                     tiny launcher — `python main.py --help` dispatches into southbyte_pdf.cli.
```

### Web job flow

`POST /jobs` writes uploads to `OUTPUT_DIR/<job_id>/in`, registers the job, and fires `asyncio.create_task(_run_job(...))`. `_run_job` runs `convert()` in a worker thread, then — only if the job asked for enrichment — lazily imports `enrich.pipeline` and runs it over each non-`_enriched` `*.json` in `OUTPUT_DIR/<job_id>/out`. An enrichment failure marks the job `failed` with an `enrich:` prefix but leaves the extraction output downloadable. `ingest-folder` jobs read PDFs in place from `INPUT_DIR` instead of copying them.

All web configuration (`OUTPUT_DIR`, `INPUT_DIR`, `PROFILE`, `SANITIZE`, `HYBRID_URL`, `HYBRID_FULL`, `KEYCLOAK_*`, `JOB_REGISTRY`) is read into **module-level constants at import time**. [configuration.md](configuration.md) lists them all.

The web layer never spawns the hybrid backend itself — that is the CLI's (`hybrid.py`) or the Docker entrypoint's job. Under a bare local `uvicorn`, OCR jobs need a hybrid server you started yourself plus `HYBRID_URL`.

## Key design invariants

- **One core, many clients.** `convert.convert()` is the single source of truth. The CLI and the FastAPI layer are thin clients over it — do NOT duplicate extraction logic into the web layer.
- **Hybrid lifecycle is "A-then-optional-B".** Default (A): our CLI or the Docker entrypoint spawns `opendataloader-pdf-hybrid` when OCR is requested. Override (B): set `HYBRID_URL` / `--hybrid-url` to point at an externally managed backend (sidecar container, separate host). There is only one hybrid client.
- **`sanitize=True` by default everywhere.** Prompt-injection filtering is a governance default, not an ergonomic one. Only disable via explicit `--no-sanitize` / `SANITIZE=false`.
- **LLM enrichment lives in `src/southbyte_pdf/enrich/`, strictly as a separate pass.** Extraction (`convert.py`) does not touch an LLM. Enrichment reads the JSON opendataloader produced and writes a `*_enriched.json` sidecar with chunks + optional embeddings / summaries / VLM re-captions / taxonomy tags. See the "Enrichment layer" section below.
- **Job state is pluggable, job execution is not.** `JobRegistry` is a Protocol; a new `Job` field must be added to `Job.from_dict` with a default so records already stored in Redis still load. Even with `JOB_REGISTRY=redis`, the work itself is an in-process `asyncio` task: a restart preserves the record but a job that was `running` stays `running` forever. `RedisJobRegistry` uses a per-process lock, so it is single-writer only. A real queue (ARQ or similar) is still the missing piece for production.
- **Auth is off by default and opt-in via env.** Every route except `/health` depends on `require_scope(<permission>)` and gets a `Principal` back; new routes must too. A route that touches a job goes through `_job_for`, which answers `404` for a job the caller does not own.
- **Permission before body.** The two `POST` routes read their form by hand inside the handler instead of declaring `Form(...)`/`File(...)` parameters. FastAPI parses declared body parameters before it runs dependencies, so a declared upload would be buffered for callers who are then refused. The form is described to `/openapi.json` through `openapi_extra`.
- **MCP is a second door, not a second service.** `web/mcp_server.py` holds no job logic: its tools call `submit_job`, `_job_for`, `output_files` and `output_file` in `app.py`, so ownership, name checks and audit lines are the same for both. A guard in front of the mounted app runs `require_scope` before the MCP SDK sees the request and hands the `Principal` to the tools; each tool then checks its own permission. The server is stateless, and the host app's lifespan runs its session manager, because a mounted app's own lifespan never runs. The module imports the SDK at the top and is itself only imported when `MCP_ENABLED` is set.
- **Optional dependencies are imported inside functions** (`jwt`, `redis.asyncio`, `yaml`, and the whole `enrich` package from `web/app.py`). Do not hoist them to module level — extraction-only installs and the base Docker path rely on it.

## Enrichment layer

`src/southbyte_pdf/enrich/` post-processes opendataloader JSON into RAG-ready chunks with four opt-in capabilities — embeddings, summaries + keywords, figure re-captioning via VLM, and taxonomy tagging. Output is a `<basename>_enriched.json` sidecar next to the source JSON.

- `chunker.py` walks the opendataloader block tree, strips page chrome (header/footer) by default, flushes at heading boundaries, and accumulates text up to `target_chars`. Tables are linearized (cell-by-cell); lists respect `list items`; images become `FigureRef`s attached to the surrounding chunk. A chunk carries `heading_path`, `page_start/end`, `block_ids`, `block_types`, and mutable enrichment fields (`embedding`, `summary`, `keywords`, `tags`).
- `client.py` is a thin wrapper over the `openai` SDK pointed at any OpenAI-compatible endpoint via env vars — `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`, `EMBEDDING_MODEL`, `VLM_MODEL`, `LLM_TIMEOUT`. `EMBEDDING_BASE_URL` / `VLM_BASE_URL` optionally route those calls to a different endpoint (typical split: vLLM for chat, Ollama `nomic-embed-text` for embeddings — Gemma is not an embedder). Enterprise: point at your gateway. Personal: `docker-compose.vllm.yml` brings up a vLLM sidecar (requires NVIDIA Container Toolkit; set `VLLM_MODEL` to a Gemma 4 E2B/E4B HF repo id or any other OpenAI-compat-servable model).
- `enrichers.py` has one function per capability; each is a no-op when its option flag is off. Enrichers only populate fields on `Chunk`; missing fields must remain legal for any downstream consumer.
- `pipeline.py` orchestrates: chunk → (`offset`/`limit` slice) → re-caption → embed → summarize → tag → write sidecar. No `LLMClient` is constructed unless an LLM-backed option is on, so chunk-only runs work without any endpoint.
- `markdown.py` renders the sidecar payload as a human-reviewable `<basename>_enriched.md` (`--markdown` / `write_markdown`). It consumes the serialized dict, not `Chunk` objects.
- `cli.py` is a separate entry point (`southbyte-pdf-enrich`). `--all` means embed + summarize + recaption; taxonomy tagging always needs an explicit `--taxonomy` file (YAML or JSON mapping of facet → list of strings).
- The web UI exposes summarize / recaption / embed / markdown per job, but not taxonomy.

### Enrichment invariants

- Never bake a provider default. The client reads the URL from env; never fall back to a public cloud endpoint silently. `LLMConfig.from_env` raises `ValueError` when neither `LLM_BASE_URL` nor an explicit `base_url` is given, and the CLI only resolves the config when an LLM-backed option is on.
- An empty chunk with figures but no text is legal output (typical at cover pages / figure-only regions). Consumers decide whether to index them.
- Install lives in the `[enrich]` extra so the base install stays lean for users who only want extraction.

## Version

The version number lives in one place, `src/southbyte_pdf/__init__.py`; `pyproject.toml`
reads it from there. The image build passes the commit as `GIT_COMMIT`, and
`version_display()` appends it: `v0.3.0+9d4f828` in `/health`, in the page footer and from
`--version`. Without a stamp the bare version is shown, never an invented one.
