# Security

## Reporting a vulnerability

Please report security issues via a **private GitHub security advisory** on this repository rather than opening a public issue. Reports will be acknowledged within a few working days.

Include, if possible: a minimal reproduction, the affected version (`southbyte-pdf` and the bundled `opendataloader-pdf`), and your assessment of exploitability.

## Built-in mitigations

- **Prompt-injection filtering** is on by default (`sanitize=True`) in every profile and in every CLI / web invocation. Disable only with `--no-sanitize` / `SANITIZE=false`, and only for trusted sources.
- **Local processing.** `opendataloader-pdf` parses documents on-device. Extraction makes no outbound calls on a document's behalf. The enrichment layer is a separate, opt-in pass; see below.
- **Hybrid backend isolation.** The OCR / picture-description backend can run as a sidecar container (`docker-compose.yml`), isolating its process from the public-facing API.
- **Path-traversal protection** on the `GET /jobs/{id}/files/{path}` download route. Uploads are stored under their bare file name; a name that is only a path component or contains control characters is refused.
- **Permissions and ownership**, once authentication is on: a token needs `pdf:read`, `pdf:write` or `pdf:admin`, a job belongs to the `sub` that created it, and someone else's job answers `404`. Tokens without `exp` or `sub` are refused; only RS256 is accepted; audience and issuer are always checked, and the process does not start without both configured.
- **Permission before body.** With authentication on, a request body is not read until the token and its permission have been checked.
- **Upload size limit.** `POST /jobs` refuses a request larger than `MAX_UPLOAD_MB` (default 512) by its declared length, before reading it.
- **MCP endpoint** (off unless `MCP_ENABLED=true`): the same token, permissions, ownership and audit log as the REST routes; a request without a valid token never reaches the MCP server. The `Host` header is checked against `MCP_ALLOWED_HOSTS` (default: localhost only), requests are limited to `MCP_MAX_REQUEST_MB`, and uploads must start with the PDF signature.
- **Audit log.** Job creation, downloads and every refusal are written as JSON lines on the logger `southbyte_pdf.audit`, without tokens or document content. See [docs/configuration.md](docs/configuration.md#audit-log).

## Enrichment-layer egress

The optional enrichment layer (`southbyte-pdf-enrich`, installed via the `[enrich]` extra) sends chunk text and, for figure re-captioning, image bytes to whatever endpoint you configure via `LLM_BASE_URL`. There is no fallback to a public cloud: if the variable is unset, a run that needs an LLM stops with an error.

Before enabling enrichment on sensitive documents, confirm the data-handling policy of the configured endpoint and verify its URL. For personal use, pointing `LLM_BASE_URL` at a local vLLM or Ollama instance keeps content on-device.

## Known risks and non-mitigations

- **No authentication by default.** The web UI binds to `0.0.0.0` and accepts uploads from anyone who can reach the port. Before exposing it to untrusted networks, install the `[auth]` extra and set `KEYCLOAK_JWKS_URL`, `KEYCLOAK_AUDIENCE` and `KEYCLOAK_ISSUER` to turn on in-process JWT verification against any OIDC provider's JWKS endpoint, with permissions and per-user jobs.
- **A proxy in front is not the same thing.** An authenticating reverse proxy with authentication left off in the service keeps strangers out, but the service then knows no users: everyone behind the proxy sees and downloads every job. If the proxy authenticates with cookies, it also has to stop cross-site form posts to `POST /jobs`; the service has no CSRF token.
- **Extracted text reaches a model through MCP.** `read_file` hands document text to the calling chat model. The prompt-injection filter reduces, but does not remove, the chance that a document steers that model; the tool descriptions mark the text as untrusted, and what the model may do with its other tools is the chat client's decision.
- **No quota and no bounded queue.** Each request is limited in size, but a caller with `pdf:write` — or anyone, with authentication off — can submit many jobs, fill `OUTPUT_DIR` and occupy the extraction backend.
- **A job shows its owner server paths.** The job record includes `input_paths`, `output_dir` and, after a failure, the text of the exception.
- **Jobs run in-process.** Uploaded PDFs and extracted output stay on disk under `OUTPUT_DIR` and are never cleaned up. Treat the directory as sensitive.
- **No input validation beyond content-type.** A malicious or malformed PDF can consume significant CPU and memory on the host running the Java backend.
- **Hybrid backend** pulls `docling` and `easyocr`, which download model weights to the runtime environment on first use. Audit the supply chain of those dependencies before enabling OCR in high-trust environments.

## Supported versions

v0.x sample project. Only the latest state of `main` is supported.
