# Web interface

One page, served at `/`. It submits jobs, lists them and links their output.

![The page after two jobs on the same sample PDF: one with the rag profile, one with structured](images/web-ui.png)

The screenshot is version 0.2.0 with two finished jobs on the same three-heading sample
PDF. The page follows the browser's light or dark setting.

## Submitting

- **Profile** picks the output: `rag` (Markdown + JSON), `structured` (JSON), `review`
  (annotated PDF + JSON) or `all`. The preselected one comes from `PROFILE`.
- **OCR** sends the job through the OCR backend. That needs a backend the process can
  reach; see [configuration.md](configuration.md).
- **Enrich after extraction** opens four more options: summaries and keywords, figure
  captions from a VLM, embeddings, and a Markdown rendering of the enriched chunks. The
  first three need `LLM_BASE_URL`; a job that asks for them without an endpoint ends as
  `failed` with an `enrich:` message, and its extraction output stays available. Taxonomy
  tags are not offered here, only in `southbyte-pdf-enrich`.
- **Convert** uploads the chosen PDFs as one job.
- **Process INPUT_DIR** starts one job over every PDF directly inside `INPUT_DIR`, without
  an upload. Meant for a folder mounted into the container.

## The job list

The list reloads every 3 seconds, newest job first. A job goes from `queued` through
`running` to `succeeded` or `failed`; a failed one shows its error next to the status.
Once a job has succeeded, the last column links every file it produced. In the screenshot
the `rag` job produced `quarterly-report.json` and `quarterly-report.md`, the `structured`
job the JSON alone.

The line under the table is the running version, `v<version>+<commit>` when the build
carries a stamp. `/health` returns the same value.

## What the page does not do

- It has no login of its own. With `KEYCLOAK_JWKS_URL` set, every route including this
  page requires a bearer token, which a browser does not send: the page answers `401`.
  To use the page behind authentication, put an authenticating proxy in front of it and
  leave the variable unset. Then the service knows no users: everyone who passes the proxy
  sees every job. Per-user jobs need the API with a token
  ([configuration.md](configuration.md#authentication-and-permissions)).
- It does not delete jobs or their files.
- It shows no progress within a job, only the status.

## The same through the API

```bash
curl -X POST http://127.0.0.1:8080/jobs -F profile=rag -F "files=@report.pdf;type=application/pdf"
# {"job_id":"95c910b299ff488c958c615710105e85"}

curl http://127.0.0.1:8080/jobs/95c910b299ff488c958c615710105e85          # status
curl http://127.0.0.1:8080/jobs/95c910b299ff488c958c615710105e85/files    # ["report.json","report.md"]
curl -O http://127.0.0.1:8080/jobs/95c910b299ff488c958c615710105e85/files/report.md
```

With authentication on, add `-H "Authorization: Bearer $TOKEN"` to each call. The token
needs `pdf:write` for the first and `pdf:read` for the others.
