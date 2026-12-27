# Configuration

Everything is configured through environment variables. The web layer reads them once,
when the process starts. `env.example` is the template for a local `.env`.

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
| `MAX_UPLOAD_MB` | `512` | Largest request `POST /jobs` accepts, judged by `Content-Length` before the body is read: larger answers `413`, an upload without a declared length `411`. `0` switches the limit off. |
| `PORT` / `HOST` | `8080` / `0.0.0.0` | Where uvicorn listens in the container. |
| `GIT_COMMIT` | *(unset)* | Build stamp, set by the image build. Shown as `v<version>+<commit>` in `/health`, in the page footer and by `--version`. |

Outside a container the web layer starts no OCR backend by itself. Start
`opendataloader-pdf-hybrid` yourself and set `HYBRID_URL`, or use the CLI, which starts and
stops one around each run with `--ocr`.

## Authentication and permissions

Off unless `KEYCLOAK_JWKS_URL` is set. Off means: no identity, every caller may do
everything. With it, every route except `/health` requires `Authorization: Bearer <token>`,
an RS256 token verified against the JWKS — including the API description at `/docs` and
`/openapi.json`. The token must carry `exp` and `sub`. The names say Keycloak; any OIDC
provider works. Needs the `auth` extra.

| Variable | Meaning |
|---|---|
| `KEYCLOAK_JWKS_URL` | JWKS endpoint. Setting it switches authentication on. |
| `KEYCLOAK_AUDIENCE` | Expected `aud`. Required with `KEYCLOAK_JWKS_URL`: without it a token the same provider issued for another client would be accepted. |
| `KEYCLOAK_ISSUER` | Expected `iss`. Required with `KEYCLOAK_JWKS_URL`: some providers share signing keys across tenants. |
| `KEYCLOAK_REQUIRED_SCOPE` | An additional scope every token must carry in `scope`; otherwise `403`. |

A valid token alone opens nothing. Each route needs one of three permissions:

| Permission | Allows |
|---|---|
| `pdf:read` | The page, the job list, status, file list and downloads — for the caller's own jobs. |
| `pdf:write` | `POST /jobs`: upload PDFs as a job. It does not include reading. |
| `pdf:admin` | Everything, for every job, and `POST /jobs/ingest-folder`. |

The service reads these three names from the claims `scope` and `scp` (OAuth scopes),
`roles` and `realm_access.roles` (roles), and `resource_access.<KEYCLOAK_AUDIENCE>.roles`
(Keycloak client roles of this client only). Grant them in the provider as scopes or as
roles, whichever it models better. Other values in those claims are ignored.

**Ownership.** A job belongs to the `sub` of the token that created it. A caller without
`pdf:admin` gets `404` for someone else's job, the same answer as for a job that does not
exist. Jobs created while authentication was off have no owner and are visible to
`pdf:admin` only once it is on. `ingest-folder` is admin-only because `INPUT_DIR` has no
owners: whoever starts the run receives the output of every document in it.

The process does not start with `KEYCLOAK_JWKS_URL` set and audience or issuer missing.

**Changed in 0.3.0:** before, any valid token could do everything, and audience and issuer
were optional. A deployment with `KEYCLOAK_JWKS_URL` set now needs both variables and
answers `403` until its tokens carry one of the permissions.

## Audit log

The logger `southbyte_pdf.audit` writes one JSON object per line: to stderr, or to your own
handlers if the root logger has any. It records `job.create`, `job.ingest_folder` and
`file.download`, and the refusals `auth.rejected` (`401`, with the reason) and
`access.denied` (`403`, or a job the caller does not own).

```json
{"ts": "2026-12-22T19:04:11.512345+00:00", "event": "file.download", "outcome": "ok", "subject": "4f0c…", "client": "198.51.100.7", "job_id": "95c9…", "file": "report.md"}
```

`subject` is the token's `sub`, `null` while authentication is off. `client` is the peer
address, which behind a proxy is the proxy. Tokens and document content are never logged;
uploaded file names are. Status polling and the job list are not recorded.

## MCP endpoint

`MCP_ENABLED=true` mounts a [Model Context Protocol](https://modelcontextprotocol.io)
server at `/mcp` (Streamable HTTP, stateless, JSON responses). It needs the `mcp` extra;
with the variable set and the extra missing, the service does not start.

| Variable | Default | Effect |
|---|---|---|
| `MCP_ENABLED` | `false` | Mounts the MCP server at `/mcp`. |
| `MCP_ALLOWED_HOSTS` | *(empty)* | Accepted `Host` headers, comma-separated, for example `pdf.example.org` or `api:8080`; `name:*` allows any port. Empty accepts only `127.0.0.1`, `localhost` and `[::1]`; any other host answers `421`. |
| `MCP_ALLOWED_ORIGINS` | *(empty)* | Accepted `Origin` headers for browser clients, comma-separated. Requests without an `Origin`, as server-side clients send them, are not affected. |
| `MCP_MAX_REQUEST_MB` | `32` | Largest MCP request. A PDF travels base64-encoded inside the request, so the largest PDF is about three quarters of this. |

| Tool | Permission | Does |
|---|---|---|
| `submit_pdf(filename, content_base64, profile, ocr)` | `pdf:write` | Starts a job for one PDF and returns its id. |
| `list_jobs()` | `pdf:read` | The caller's jobs. |
| `get_job(job_id)` | `pdf:read` | Status of one job. |
| `list_files(job_id)` | `pdf:read` | Names of the output files. |
| `read_file(job_id, name, offset)` | `pdf:read` | Up to 100,000 characters of a text output file; `next_offset` continues. Binary files and files over 64 MB stay on `GET /jobs/{id}/files/{name}`. |

The endpoint uses the same check as the REST routes: the same bearer token, the same
three permissions, the same ownership rule and the same audit log (entries carry
`"via": "mcp"`). A request without a valid token is answered `401` before it reaches the
MCP server. Enrichment and `ingest-folder` are not offered over MCP.

Clients connect to `https://<host>/mcp` and send the user's token as
`Authorization: Bearer …`. In Open WebUI that is an MCP (Streamable HTTP) tool server
with auth type *OAuth*; in LibreChat an `mcpServers` entry of `type: streamable-http`
with `Authorization: 'Bearer {{LIBRECHAT_OPENID_ACCESS_TOKEN}}'`. Both descriptions come
from the clients' documentation and have not been tested here against a running
instance. The token must carry this service's audience, so the identity provider has to
issue the chat client's tokens for it as well.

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
| `mcp` | `mcp` (the MCP Python SDK, 2.x) | The MCP endpoint at `/mcp` |
| `dev` | pytest, fakeredis, httpx, … | The test suite; install together with `enrich` |

The image installs `ocr`, `enrich`, `auth`, `redis` and `mcp`.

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
