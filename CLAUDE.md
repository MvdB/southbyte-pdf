# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Purpose

Sample project wrapping [`opendataloader-pdf`](https://github.com/opendataloader-project/opendataloader-pdf) (Apache-2.0) for layout-aware PDF → structured-data extraction. Targets both personal use and integration into Michael's enterprise AI platform.

## Stack

- **Python ≥ 3.10.** Dev venv at `.venv/` (gitignored — create it if missing). Docker image uses `python:3.13-slim-bookworm` (stable wheel availability); CI runs 3.10–3.13. The package is a pure-Python wheel.
- **Java 11+** required at runtime. `opendataloader-pdf` shells out to a Java CLI. Docker installs `default-jre-headless`. The test suite never invokes Java.
- **FastAPI + Uvicorn** for the web UI and async job API.
- Package layout: `src/pdf_toolkit/`, installable via `pyproject.toml` (hatchling).

Optional extras — each one gates a lazily imported dependency, so the base install must keep importing without it:

| Extra | Pulls | Enables |
|---|---|---|
| `ocr` | `opendataloader-pdf[hybrid]` (docling + easyocr) | `--ocr`, the `opendataloader-pdf-hybrid` server |
| `enrich` | `openai`, `pyyaml` | `pdf_toolkit.enrich`, `pdf-toolkit-enrich` |
| `auth` | `pyjwt[crypto]` | OIDC bearer verification in `web/auth.py` |
| `redis` | `redis` | `RedisJobRegistry` |
| `dev` | pytest, pytest-asyncio, httpx, pyjwt, fakeredis, redis | tests (does **not** include `enrich` — install both) |

## Architecture

```
src/pdf_toolkit/
  convert.py     core wrapper. Four profiles (rag / structured / review / all) → opendataloader kwargs.
  hybrid.py     context manager that spawns and tears down opendataloader-pdf-hybrid locally.
  cli.py         argparse entry point, installed as `pdf-toolkit`.
  web/
    app.py       FastAPI: GET / , GET /health (unauthenticated), POST /jobs (upload),
                 POST /jobs/ingest-folder (every *.pdf directly under INPUT_DIR),
                 GET /jobs, GET /jobs/{id}, GET /jobs/{id}/files[/path].
    jobs.py      Job dataclass + JobRegistry Protocol; InMemoryJobRegistry (default) and
                 RedisJobRegistry, chosen by create_registry() from JOB_REGISTRY=memory|redis.
    auth.py      require_auth Depends(): no-op unless KEYCLOAK_JWKS_URL is set, then RS256
                 bearer-token verification against JWKS (+ optional audience/issuer/scope).
    templates/index.html   single self-contained page (vanilla JS, no framework, no build step).
  enrich/        optional post-processing layer (chunker + LLM enrichers) — see "Enrichment layer".
docker/Dockerfile           multi-stage; runtime has JRE + tini + the venv.
docker/entrypoint.sh        spawns hybrid iff ENABLE_OCR=true and HYBRID_URL unset, then exec uvicorn.
docker-compose.yml          enterprise / sidecar layout: separate `hybrid` and `api` services; api points at HYBRID_URL=http://hybrid:5002.
docker-compose.{redis,vllm,ollama}.yml   overlays layered with `-f` onto the base file; each adds a
                            service and injects the matching env vars into `api`.
main.py                     tiny launcher — `python main.py --help` dispatches into pdf_toolkit.cli.
```

### Web job flow

`POST /jobs` writes uploads to `OUTPUT_DIR/<job_id>/in`, registers the job, and fires `asyncio.create_task(_run_job(...))`. `_run_job` runs `convert()` in a worker thread, then — only if the job asked for enrichment — lazily imports `enrich.pipeline` and runs it over each non-`_enriched` `*.json` in `OUTPUT_DIR/<job_id>/out`. An enrichment failure marks the job `failed` with an `enrich:` prefix but leaves the extraction output downloadable. `ingest-folder` jobs read PDFs in place from `INPUT_DIR` instead of copying them.

All web configuration (`OUTPUT_DIR`, `INPUT_DIR`, `PROFILE`, `SANITIZE`, `HYBRID_URL`, `HYBRID_FULL`, `KEYCLOAK_*`, `JOB_REGISTRY`) is read into **module-level constants at import time**. `.env.example` is the full reference list.

The web layer never spawns the hybrid backend itself — that is the CLI's (`hybrid.py`) or the Docker entrypoint's job. Under a bare local `uvicorn`, OCR jobs need a hybrid server you started yourself plus `HYBRID_URL`.

## Key design invariants

- **One core, many clients.** `convert.convert()` is the single source of truth. The CLI and the FastAPI layer are thin clients over it — do NOT duplicate extraction logic into the web layer.
- **Hybrid lifecycle is "A-then-optional-B".** Default (A): our CLI or the Docker entrypoint spawns `opendataloader-pdf-hybrid` when OCR is requested. Override (B): set `HYBRID_URL` / `--hybrid-url` to point at an externally managed backend (sidecar container, separate host). There is only one hybrid client.
- **`sanitize=True` by default everywhere.** Prompt-injection filtering is a governance default, not an ergonomic one. Only disable via explicit `--no-sanitize` / `SANITIZE=false`.
- **LLM enrichment lives in `src/pdf_toolkit/enrich/`, strictly as a separate pass.** Extraction (`convert.py`) does not touch an LLM. Enrichment reads the JSON opendataloader produced and writes a `*_enriched.json` sidecar with chunks + optional embeddings / summaries / VLM re-captions / taxonomy tags. See the "Enrichment layer" section below.
- **Job state is pluggable, job execution is not.** `JobRegistry` is a Protocol; a new `Job` field must be added to `Job.from_dict` with a default so records already stored in Redis still load. Even with `JOB_REGISTRY=redis`, the work itself is an in-process `asyncio` task: a restart preserves the record but a job that was `running` stays `running` forever. `RedisJobRegistry` uses a per-process lock, so it is single-writer only. A real queue (ARQ or similar) is still the missing piece for production.
- **Auth is off by default and opt-in via env.** Every route except `/health` depends on `require_auth`; new routes must too.
- **Optional dependencies are imported inside functions** (`jwt`, `redis.asyncio`, `yaml`, and the whole `enrich` package from `web/app.py`). Do not hoist them to module level — extraction-only installs and the base Docker path rely on it.

## Commands

Install (editable). `[enrich,dev]` is what CI installs and is enough for the full test suite; add `ocr` only when you need the hybrid backend (it pulls docling + torch):

```bash
python -m venv .venv
.venv/Scripts/python.exe -m pip install -e ".[enrich,dev]"
.venv/Scripts/python.exe -m pip install -e ".[ocr,enrich,dev]"   # full local setup
```

CLI:

```bash
.venv/Scripts/pdf-toolkit.exe path/to/file.pdf -o out --profile rag
.venv/Scripts/pdf-toolkit.exe scanned.pdf -o out --profile rag --ocr          # spawns hybrid locally
.venv/Scripts/pdf-toolkit.exe scanned.pdf -o out --ocr --hybrid-url http://hybrid:5002   # use external backend
```

Web UI (local dev):

```bash
.venv/Scripts/uvicorn.exe pdf_toolkit.web.app:app --reload --port 8080
```

Enrichment (needs the `LLM_*` env vars, see `.env.example`):

```bash
.venv/Scripts/pdf-toolkit-enrich.exe out/file.json --all --taxonomy taxonomy.yml --markdown
.venv/Scripts/pdf-toolkit-enrich.exe out/file.json --summarize --limit 5      # cheap smoke test
```

Tests (no linter or formatter is configured; CI is `pytest -v` only):

```bash
.venv/Scripts/pytest.exe
.venv/Scripts/pytest.exe tests/test_convert.py::test_rag_profile_defaults
```

Testing notes:

- The suite needs no Java, no LLM, and no Redis: `convert` and `enrich` are monkeypatched, Redis is `fakeredis`, JWKS is a fake client. `asyncio_mode = "auto"`, so async tests need no marker.
- Because web config is import-time state, `tests/test_web_api.py` sets env and then `importlib.reload`s `pdf_toolkit.web.app`, while `tests/test_auth.py` patches the `auth` module constants with `monkeypatch.setattr` (never reload `auth` — that leaked state across test modules and broke CI once). Reuse the `web_client` fixture for new route tests.
- `enrich` is imported lazily inside `_run_job`, so patch `pdf_toolkit.enrich.pipeline.enrich`, not a name on `app`.

Docker — single container (hybrid managed internally):

```bash
docker build -f docker/Dockerfile -t pdf-toolkit:latest .
docker run --rm -p 8080:8080 \
  -v "$PWD/data/in:/data/in" -v "$PWD/data/out:/data/out" \
  -e ENABLE_OCR=true \
  pdf-toolkit:latest
```

Docker — sidecar layout (enterprise):

```bash
docker compose up --build
# overlays stack: durable job records, local vLLM for chat/VLM, Ollama for embeddings
docker compose -f docker-compose.yml -f docker-compose.redis.yml up --build
docker compose -f docker-compose.yml -f docker-compose.vllm.yml -f docker-compose.ollama.yml up --build
```

## Offline OCR runbook

Running OCR on a sensitive scan with `--network none` requires pre-warming two model caches in persistent volumes. The `opendataloader-pdf-hybrid` server inside the image loads both `easyocr` and `docling` weights on first use via Hugging Face Hub, and exposes no `--artifacts-path` flag — so skipping the warmup and just flipping `--network none` blows up mid-scan with `LocalEntryNotFoundError` on the first image-only page.

### One-time warmup (network on)

Three throwaway containers populate two persistent volumes. The model files are public / anonymous on the Hub; no HF token required.

```bash
# 1. easyocr models per target language. 'en' alone is ~94 MB; 'de'+'en' ≈ 110 MB.
#    Add every language you expect to see in scans — missing ones can't be pulled
#    later when the container runs offline.
MSYS_NO_PATHCONV=1 docker run --rm \
  --entrypoint /opt/venv/bin/python \
  -v pdf-toolkit-easyocr-cache:/root/.EasyOCR \
  pdf-toolkit:latest \
  -c "import easyocr; easyocr.Reader(['de','en'], gpu=False, download_enabled=True)"

# 2. Docling weight files (layout, tableformer, tableformerv2, smolvlm).
#    This writes to /root/.cache/docling/models — but only refs/metadata land
#    in the HF cache volume, NOT the blobs the hybrid server actually reads.
MSYS_NO_PATHCONV=1 docker run --rm \
  --entrypoint /opt/venv/bin/docling-tools \
  -v pdf-toolkit-hf-cache:/root/.cache/huggingface \
  pdf-toolkit:latest \
  models download layout tableformer tableformerv2 smolvlm

# 3. Force docling to populate the HF cache with blobs + snapshots by running
#    a real convert on a synthetic image-only PDF. This is the step that
#    actually makes the offline run work — without it, step 2 alone leaves
#    the HF cache at ~1.8 MB (refs only). After this: ~500 MB.
MSYS_NO_PATHCONV=1 docker run --rm \
  --entrypoint /opt/venv/bin/python \
  -v pdf-toolkit-hf-cache:/root/.cache/huggingface \
  -v pdf-toolkit-easyocr-cache:/root/.EasyOCR \
  pdf-toolkit:latest -c "
from PIL import Image, ImageDraw
img = Image.new('RGB', (1200, 1600), 'white')
ImageDraw.Draw(img).text((60, 60), 'probetext', fill='black')
img.save('/tmp/synth.pdf', 'PDF', resolution=150.0)
from docling.document_converter import DocumentConverter, PdfFormatOption
from docling.datamodel.pipeline_options import PdfPipelineOptions
from docling.datamodel.base_models import InputFormat
opts = PdfPipelineOptions(); opts.do_ocr = True; opts.do_table_structure = True
opts.ocr_options.lang = ['de', 'en']
DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=opts)}).convert('/tmp/synth.pdf')
"
```

### Steady-state isolated run

```bash
docker run -d --name pdf-toolkit-scan \
  --network none \
  -v "$PWD/data/in:/data/in" -v "$PWD/data/out:/data/out" \
  -v pdf-toolkit-hf-cache:/root/.cache/huggingface \
  -v pdf-toolkit-easyocr-cache:/root/.EasyOCR \
  -e ENABLE_OCR=true -e OCR_LANG=de,en \
  -e HF_HUB_OFFLINE=1 -e TRANSFORMERS_OFFLINE=1 \
  pdf-toolkit:latest
```

`--network none` + both `*_OFFLINE=1` env vars together guarantee no outbound call is even attempted. Drop any one and the first OCR'd page blows up.

Trigger a job via `docker exec` (the container has no port exposed when `--network none`):

```bash
MSYS_NO_PATHCONV=1 docker exec pdf-toolkit-scan sh -c \
  '/opt/venv/bin/pdf-toolkit "/data/in/<your-file>.pdf" -o /data/out/scan \
     --profile rag --ocr --hybrid-url http://127.0.0.1:5002 --ocr-lang de,en'
```

Benchmark: ~29 min for a 90-page mixed PDF (19 text-layer pages + 71 image-only pages) on a 4-core CPU via docling + easyocr. Scales roughly linearly with the number of image-only pages.

### Known gotchas

- **Windows git-bash path mangling.** Without `MSYS_NO_PATHCONV=1`, any absolute container path (`/opt/venv/...`) becomes a Windows path (`C:/Program Files/Git/opt/...`) before `docker` sees it. Every `docker exec` and `--entrypoint` invocation above needs the prefix.
- **OpenCV runtime libs.** `easyocr` imports `cv2`, which dynamically loads `libxcb`, `libgl1`, `libglib2.0-0`, `libsm6`, `libxext6`, `libxrender1`. The Dockerfile installs them — don't strip them out "for image size."
- **Blank scan pages with bleedthrough.** `easyocr` has no "page is nearly blank" gate and will happily hallucinate gibberish from faint show-through on reverse-side scans. Either filter at the chunker level or pre-skip low ink-density pages before OCR.

## Enrichment layer

`src/pdf_toolkit/enrich/` post-processes opendataloader JSON into RAG-ready chunks with four opt-in capabilities — embeddings, summaries + keywords, figure re-captioning via VLM, and taxonomy tagging. Output is a `<basename>_enriched.json` sidecar next to the source JSON.

- `chunker.py` walks the opendataloader block tree, strips page chrome (header/footer) by default, flushes at heading boundaries, and accumulates text up to `target_chars`. Tables are linearized (cell-by-cell); lists respect `list items`; images become `FigureRef`s attached to the surrounding chunk. A chunk carries `heading_path`, `page_start/end`, `block_ids`, `block_types`, and mutable enrichment fields (`embedding`, `summary`, `keywords`, `tags`).
- `client.py` is a thin wrapper over the `openai` SDK pointed at any OpenAI-compatible endpoint via env vars — `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`, `EMBEDDING_MODEL`, `VLM_MODEL`, `LLM_TIMEOUT`. `EMBEDDING_BASE_URL` / `VLM_BASE_URL` optionally route those calls to a different endpoint (typical split: vLLM for chat, Ollama `nomic-embed-text` for embeddings — Gemma is not an embedder). Enterprise: point at your gateway. Personal: `docker-compose.vllm.yml` brings up a vLLM sidecar (requires NVIDIA Container Toolkit; set `VLLM_MODEL` to a Gemma 4 E2B/E4B HF repo id or any other OpenAI-compat-servable model).
- `enrichers.py` has one function per capability; each is a no-op when its option flag is off. Enrichers only populate fields on `Chunk`; missing fields must remain legal for any downstream consumer.
- `pipeline.py` orchestrates: chunk → (`offset`/`limit` slice) → re-caption → embed → summarize → tag → write sidecar. No `LLMClient` is constructed unless an LLM-backed option is on, so chunk-only runs work without any endpoint.
- `markdown.py` renders the sidecar payload as a human-reviewable `<basename>_enriched.md` (`--markdown` / `write_markdown`). It consumes the serialized dict, not `Chunk` objects.
- `cli.py` is a separate entry point (`pdf-toolkit-enrich`). `--all` means embed + summarize + recaption; taxonomy tagging always needs an explicit `--taxonomy` file (YAML or JSON mapping of facet → list of strings).
- The web UI exposes summarize / recaption / embed / markdown per job, but not taxonomy.

### Enrichment invariants

- Never bake a provider default. The client reads the URL from env; never fall back to a public cloud endpoint silently. `LLMConfig.from_env` raises `ValueError` when neither `LLM_BASE_URL` nor an explicit `base_url` is given, and the CLI only resolves the config when an LLM-backed option is on.
- An empty chunk with figures but no text is legal output (typical at cover pages / figure-only regions). Consumers decide whether to index them.
- Install lives in the `[enrich]` extra so the base install stays lean for users who only want extraction.

## Conventions

- `from __future__ import annotations` in every module. Type hints everywhere.
- `dataclass` for option/config objects; no free-floating config dicts in public APIs.
- Comments are scarce — names should read themselves. Only annotate non-obvious *why*.
- `README.md` is the user-facing quickstart and env-var table and defers to this file for architecture; keep its Configuration table and `.env.example` in sync when adding an env var.
- Never commit sample PDFs — `samples/*.pdf` is gitignored to avoid publishing copyrighted material.
- Commit messages explain *why* rather than restating the diff.
