# southbyte-pdf

Turns PDFs into Markdown and structured JSON that a RAG pipeline can use: every block
typed (heading, paragraph, table, list, image) and placed with its bounding box. A Python
library, a CLI and a small web interface with a job queue, built on
[opendataloader-pdf](https://github.com/opendataloader-project/opendataloader-pdf).

## What it does

- **In:** born-digital or scanned PDFs, as files, an upload or a mounted folder.
- **Out:** one of four profiles — `rag` (Markdown + JSON, images as files), `structured`
  (JSON with the PDF's native tag tree), `review` (annotated PDF + JSON) or `all`.
- **OCR** for scans through a local docling + easyocr backend. It runs without network
  access once the model caches are warm ([docs/offline-ocr.md](docs/offline-ocr.md)).
- **Prompt-injection filtering** is on in every profile and has to be switched off
  explicitly.
- **Optional enrichment:** the JSON becomes chunks with embeddings, summaries and keywords,
  figure captions from a VLM, and tags from your own taxonomy — against any
  OpenAI-compatible endpoint you name.

It does **not** call an LLM during extraction, does not fall back to a public cloud when
no endpoint is configured, and reads no format other than PDF.

Measured, one run each — orientation, not a benchmark:

| | |
|---|---|
| Born-digital, 216 pages, 31 MB | **≈ 5 s** on a 16-thread laptop → 508 KB Markdown, 1.3 MB JSON with 1 841 typed blocks, 36 images |
| Mixed scan, 90 pages (19 with a text layer, 71 image-only) | **≈ 29 min** on a 4-core CPU with OCR, no network, 0 backend failures |

OCR time grows roughly linearly with the number of image-only pages.

## Getting it running

You need **Python ≥ 3.10** and **Java ≥ 11** on `PATH` — opendataloader-pdf shells out to a
Java CLI ([Temurin](https://adoptium.net/) works).

```bash
python -m venv .venv
.venv/Scripts/activate            # Linux/macOS: source .venv/bin/activate
pip install -e .

southbyte-pdf path/to/file.pdf -o out --profile rag
```

For scans, install the OCR extra (it pulls docling and torch, several GB) and add `--ocr`:

```bash
pip install -e ".[ocr]"
southbyte-pdf scanned.pdf -o out --ocr --ocr-lang de,en
```

The web interface with upload, job list and downloads ([what it looks like](docs/web-ui.md)):

```bash
OUTPUT_DIR=./data/out uvicorn southbyte_pdf.web.app:app --port 8080     # then open http://127.0.0.1:8080
```

Enrichment is a separate pass over the JSON and needs an endpoint:

```bash
pip install -e ".[enrich]"
export LLM_BASE_URL=http://127.0.0.1:8000/v1 LLM_MODEL=<model>
southbyte-pdf-enrich out/file.json --summarize --markdown
```

In a container, with OCR, the API and the web interface on port 8080:

```bash
docker build -f docker/Dockerfile --build-arg GIT_COMMIT=$(git rev-parse --short HEAD) -t southbyte-pdf:latest .
docker run --rm -p 8080:8080 -v "$PWD/data/out:/data/out" -e ENABLE_OCR=true southbyte-pdf:latest
```

To use it from a chat interface such as Open WebUI or LibreChat, set `MCP_ENABLED=true`:
the service then also speaks the Model Context Protocol at `/mcp`, with the same tokens,
permissions and per-user jobs as the API
([docs/configuration.md](docs/configuration.md#mcp-endpoint)).

There is no published image; you build it yourself. Every variable, the sidecar layout and
the compose overlays for Redis, vLLM and Ollama: [docs/configuration.md](docs/configuration.md).

## What to watch out for

**There is no authentication unless you switch it on.** The web interface binds to
`0.0.0.0` in the container and takes uploads from anyone who can reach the port. Set
`KEYCLOAK_JWKS_URL` to require an OIDC bearer token: then each caller needs one of the
permissions `pdf:read`, `pdf:write` or `pdf:admin`, sees only their own jobs, and every
upload, download and refusal lands in an audit log
([docs/configuration.md](docs/configuration.md#authentication-and-permissions)). An
authenticating proxy in front keeps strangers out but gives every user every job
([SECURITY.md](SECURITY.md)).

**A restart loses running jobs.** With the default registry it loses the job list as well.
`JOB_REGISTRY=redis` keeps the records, but the work is a task inside the web process: a
job that was `running` when the process stopped stays `running` and has to be submitted
again.

**Enrichment sends your content to the endpoint you configure.** Chunk text, and image
bytes for figure captions, go to `LLM_BASE_URL`. Without that variable the run stops with
an error.

**OCR needs its models before it goes offline.** The backend fetches easyocr and docling
weights on first use. Under `--network none` without the warm-up, the first image-only
page fails: [docs/offline-ocr.md](docs/offline-ocr.md).

**OCR invents text on blank pages.** easyocr has no gate for nearly empty pages and reads
the show-through of the reverse side as words. Filter such pages before OCR or at the
chunk level.

**Uploads and output stay on disk.** Nothing under `OUTPUT_DIR` is cleaned up; treat the
directory as sensitive as the documents.

## Licence and where this is going

Code in this repository is **Apache-2.0** ([LICENSE](LICENSE)), as is opendataloader-pdf.
The OCR extra brings docling and easyocr with their own licences and model weights.

This is version 0.x of a working sample, not a product. Missing, and named rather than
planned: a job queue that survives a restart, clean-up of old job directories, per-user
quotas, a published image, and taxonomy tagging in the web interface (the CLI has it). Issues and pull
requests are welcome ([CONTRIBUTING.md](CONTRIBUTING.md)); nobody is on call for them.

## Going deeper

| | |
|---|---|
| [docs/configuration.md](docs/configuration.md) | Every environment variable, authentication with permissions and the audit log, the optional extras, single container against sidecar layout, the compose overlays |
| [docs/web-ui.md](docs/web-ui.md) | The web interface with a screenshot: what each control does, the job list, the same steps through the API |
| [docs/architecture.md](docs/architecture.md) | Modules, the web job flow, the design rules a change has to respect, the enrichment layer |
| [docs/offline-ocr.md](docs/offline-ocr.md) | Warming the model caches and running OCR with `--network none`, with the three things that went wrong on the way |
| [SECURITY.md](SECURITY.md) | Reporting a vulnerability, built-in mitigations and what is not mitigated |

## Part of the southbyte family

- [southbyte-core](https://github.com/MvdB/southbyte-core) — shared index
- [southbyte-sync](https://github.com/MvdB/southbyte-sync) — HuggingFace mirror → local model store
- [southbyte-vllm](https://github.com/MvdB/southbyte-vllm) — vLLM runner + LLM testplan
- [southbyte-tts](https://github.com/MvdB/southbyte-tts) — TTS/STT serving + German evaluation
- [southbyte-image](https://github.com/MvdB/southbyte-image) — text-to-image serving + evaluation
- [southbyte-music](https://github.com/MvdB/southbyte-music) — text-to-music
- [southbyte-results](https://github.com/MvdB/southbyte-results) — cross-modality results site
- [southbyte-spark-profiles](https://github.com/MvdB/southbyte-spark-profiles) — GB10 profiles, kernels, benchmarks
- **southbyte-pdf** — PDF extraction *(this repository)*

---

Built by [southbyte](https://southbyte.de).
