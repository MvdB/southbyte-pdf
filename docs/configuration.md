# Configuration

Everything is configured through environment variables. The web layer reads them once,
when the process starts. `.env.example` is the template for a local `.env`.

## Extraction and web interface

| Variable | Default | Meaning |
|---|---|---|
| `OUTPUT_DIR` | `/data/out` | Where the per-job folders are written (`<job>/in`, `<job>/out`). |
| `INPUT_DIR` | `/data/in` | Folder that `POST /jobs/ingest-folder` processes; PDFs directly inside it, read in place. |
| `PROFILE` | `rag` | Profile for a job whose form names none. |
| `SANITIZE` | `true` | Prompt-injection filtering. |
| `ENABLE_OCR` | `false` | Container only: with `true` and no `HYBRID_URL`, the entrypoint starts the OCR backend. |
| `HYBRID_URL` | *(unset)* | An OCR backend that runs elsewhere; nothing is started locally. |
| `HYBRID_FULL` | `false` | Picture descriptions and formula extraction (`hybrid_mode=full`). The descriptions come from SmolVLM-256M running locally in the OCR backend, not from an external LLM. |
| `OCR_LANG` | `en` | OCR languages, comma-separated. |
| `HYBRID_PORT` | `5002` | Port of the OCR backend the entrypoint starts. |
| `PORT` / `HOST` | `8080` / `0.0.0.0` | Where uvicorn listens in the container. |
| `GIT_COMMIT` | *(unset)* | Build stamp, set by the image build. Shown as `v<version>+<commit>` in `/health`, in the page footer and by `--version`. |

Outside a container the web layer starts no OCR backend by itself. Start
`opendataloader-pdf-hybrid` yourself and set `HYBRID_URL`, or use the CLI, which starts and
stops one around each run with `--ocr`.

## Authentication

Off unless `KEYCLOAK_JWKS_URL` is set. With it, every route except `/health` requires
`Authorization: Bearer <token>`, an RS256 token verified against the JWKS. The names say
Keycloak; any OIDC provider works. Needs the `auth` extra.

| Variable | Meaning |
|---|---|
| `KEYCLOAK_JWKS_URL` | JWKS endpoint. Setting it switches authentication on. |
| `KEYCLOAK_AUDIENCE` | Expected `aud`. Unset: not checked. |
| `KEYCLOAK_ISSUER` | Expected `iss`. Unset: not checked. |
| `KEYCLOAK_REQUIRED_SCOPE` | A scope the token must carry; otherwise `403`. |

## Job registry

| Variable | Default | Meaning |
|---|---|---|
| `JOB_REGISTRY` | `memory` | `memory` or `redis`. Redis keeps the job records across a restart, not the running work. |
| `REDIS_URL` | `redis://localhost:6379` | Used with `redis`. Needs the `redis` extra. |

## Enrichment

Read by `southbyte-pdf-enrich` and by web jobs that ask for enrichment. Any
OpenAI-compatible endpoint works. `LLM_BASE_URL` has no default: a run that needs an LLM
stops with an error when it is unset. A run without any LLM option only chunks and needs
no endpoint.

| Variable | Meaning |
|---|---|
| `LLM_BASE_URL` | Endpoint for chat, and for embeddings and captions unless overridden. Required. |
| `LLM_API_KEY` | Default `EMPTY`, which local servers accept. |
| `LLM_MODEL` | Model for summaries and taxonomy tags. |
| `EMBEDDING_MODEL` / `EMBEDDING_BASE_URL` | Model for `--embed`, and its endpoint when it differs. |
| `VLM_MODEL` / `VLM_BASE_URL` | Model for `--recaption`, and its endpoint when it differs. |
| `LLM_TIMEOUT` | Seconds per request, default `120`. |

## Extras

| Extra | Brings | For |
|---|---|---|
| `ocr` | `opendataloader-pdf[hybrid]` (docling, easyocr, torch) | `--ocr` and the OCR backend |
| `enrich` | `openai`, `pyyaml` | `southbyte-pdf-enrich` and enrichment in web jobs |
| `auth` | `pyjwt[crypto]` | Bearer-token verification |
| `redis` | `redis` | The Redis job registry |
| `dev` | pytest, fakeredis, httpx, … | The test suite; install together with `enrich` |

The image installs `ocr`, `enrich`, `auth` and `redis`.

## Containers

**Single container.** The entrypoint starts the OCR backend next to the web process when
`ENABLE_OCR=true`:

```bash
docker build -f docker/Dockerfile --build-arg GIT_COMMIT=$(git rev-parse --short HEAD) -t southbyte-pdf:latest .
docker run --rm -p 8080:8080 \
  -v "$PWD/data/in:/data/in" -v "$PWD/data/out:/data/out" \
  -e ENABLE_OCR=true \
  southbyte-pdf:latest
```

**Sidecar layout.** `docker-compose.yml` runs the OCR backend and the API as two services;
the API reaches the backend through `HYBRID_URL=http://hybrid:5002`.

```bash
GIT_COMMIT=$(git rev-parse --short HEAD) docker compose up --build
```

**Overlays** are layered onto the base file with `-f`. Each adds one service and sets the
matching variables on the API service:

| File | Adds | Sets on the API |
|---|---|---|
| `docker-compose.redis.yml` | Redis with an append-only file | `JOB_REGISTRY=redis`, `REDIS_URL` |
| `docker-compose.vllm.yml` | vLLM for chat and captions; needs the NVIDIA Container Toolkit and `VLLM_MODEL` | `LLM_BASE_URL`, `LLM_MODEL` |
| `docker-compose.ollama.yml` | Ollama for embeddings (`nomic-embed-text`, CPU is enough) | `EMBEDDING_BASE_URL`, `EMBEDDING_MODEL` |

```bash
docker compose -f docker-compose.yml -f docker-compose.redis.yml up --build
docker compose -f docker-compose.yml -f docker-compose.vllm.yml -f docker-compose.ollama.yml up --build
```
