# Security

## Reporting a vulnerability

Please report security issues via a **private GitHub security advisory** on this repository rather than opening a public issue. Reports will be acknowledged within a few working days.

Include, if possible: a minimal reproduction, the affected version (`southbyte-pdf` and the bundled `opendataloader-pdf`), and your assessment of exploitability.

## Built-in mitigations

- **Prompt-injection filtering** is on by default (`sanitize=True`) in every profile and in every CLI / web invocation. Disable only with `--no-sanitize` / `SANITIZE=false`, and only for trusted sources.
- **Local processing.** `opendataloader-pdf` parses documents on-device. Extraction makes no outbound calls on a document's behalf. The enrichment layer is a separate, opt-in pass; see below.
- **Hybrid backend isolation.** The OCR / picture-description backend can run as a sidecar container (`docker-compose.yml`), isolating its process from the public-facing API.
- **Path-traversal protection** on the `GET /jobs/{id}/files/{path}` download route.

## Enrichment-layer egress

The optional enrichment layer (`southbyte-pdf-enrich`, installed via the `[enrich]` extra) sends chunk text and, for figure re-captioning, image bytes to whatever endpoint you configure via `LLM_BASE_URL`. There is no fallback to a public cloud: if the variable is unset, a run that needs an LLM stops with an error.

Before enabling enrichment on sensitive documents, confirm the data-handling policy of the configured endpoint and verify its URL. For personal use, pointing `LLM_BASE_URL` at a local vLLM or Ollama instance keeps content on-device.

## Known risks and non-mitigations

- **No authentication by default.** The web UI binds to `0.0.0.0` and accepts uploads from anyone who can reach the port. Deploy behind an authenticating reverse proxy (Keycloak / OIDC / your SSO) before exposing to untrusted networks. Alternatively, install the `[auth]` extra and set `KEYCLOAK_JWKS_URL` (plus optional `KEYCLOAK_AUDIENCE`, `KEYCLOAK_ISSUER`, `KEYCLOAK_REQUIRED_SCOPE`) to turn on in-process JWT verification against any OIDC provider's JWKS endpoint — the `auth.py` dependency seam does the verification so route bodies stay unchanged.
- **Jobs run in-process.** Uploaded PDFs and extracted output stay on disk under `OUTPUT_DIR` and are never cleaned up. Treat the directory as sensitive.
- **No input validation beyond content-type.** A malicious or malformed PDF can consume significant CPU and memory on the host running the Java backend.
- **Hybrid backend** pulls `docling` and `easyocr`, which download model weights to the runtime environment on first use. Audit the supply chain of those dependencies before enabling OCR in high-trust environments.

## Supported versions

v0.x sample project. Only the latest state of `main` is supported.
