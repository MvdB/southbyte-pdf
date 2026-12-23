# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import asyncio
import os
import shutil
from contextlib import asynccontextmanager
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import AsyncIterator

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.openapi.docs import get_swagger_ui_html
from starlette.datastructures import FormData
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.templating import Jinja2Templates

from .. import __version__, version_display
from ..convert import PROFILES, ConvertOptions, convert
from . import audit
from .auth import SCOPE_ADMIN, SCOPE_READ, SCOPE_WRITE, Principal, require_scope
from .jobs import Job, JobStatus, create_registry, now_utc

WEB_DIR = Path(__file__).parent
OUTPUT_DIR = Path(os.environ.get("OUTPUT_DIR", "/data/out"))
INPUT_DIR = Path(os.environ.get("INPUT_DIR", "/data/in"))
DEFAULT_PROFILE = os.environ.get("PROFILE", "rag")
DEFAULT_SANITIZE = os.environ.get("SANITIZE", "true").lower() == "true"
HYBRID_URL = os.environ.get("HYBRID_URL") or None
HYBRID_FULL = os.environ.get("HYBRID_FULL", "false").lower() == "true"

registry = create_registry()


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    yield


# Die eingebauten Beschreibungsrouten hingen an keiner Abhängigkeit. Sie sind abgeschaltet
# und weiter unten mit Rechteprüfung neu angelegt.
app = FastAPI(
    title="southbyte-pdf", version=__version__, lifespan=lifespan,
    docs_url=None, redoc_url=None, openapi_url=None,
)
templates = Jinja2Templates(directory=WEB_DIR / "templates")


MAX_UPLOAD_FILES = 100
# Größte Anfrage an POST /jobs in Bytes; 0 schaltet die Grenze ab.
MAX_UPLOAD_BYTES = int(os.environ.get("MAX_UPLOAD_MB", "512")) * 1024 * 1024
MAX_FORM_FIELDS = 32
_FLAGS = ("ocr", "enrich", "enrich_summarize", "enrich_recaption", "enrich_embed", "enrich_markdown")
_TRUE = frozenset({"true", "1", "on", "yes"})
_FALSE = frozenset({"false", "0", "off", "no", ""})


def _job_options(form: FormData) -> dict[str, object]:
    """Liest Profil und Schalter eines Job-Formulars; ein unlesbarer Wert endet mit 422."""
    profile = form.get("profile", DEFAULT_PROFILE)
    if not isinstance(profile, str) or profile not in PROFILES:
        raise HTTPException(422, f"profile must be one of {sorted(PROFILES)}")
    options: dict[str, object] = {"profile": profile}
    for flag in _FLAGS:
        raw = form.get(flag, "false")
        value = raw.strip().lower() if isinstance(raw, str) else None
        if value in _TRUE:
            options[flag] = True
        elif value in _FALSE:
            options[flag] = False
        else:
            raise HTTPException(422, f"{flag} must be true or false")
    return options


def _form_schema(*, with_files: bool) -> dict[str, object]:
    """Beschreibt das von Hand gelesene Formular für /openapi.json."""
    properties: dict[str, object] = {
        "profile": {"type": "string", "default": DEFAULT_PROFILE, "enum": sorted(PROFILES)},
    }
    properties.update({flag: {"type": "boolean", "default": False} for flag in _FLAGS})
    schema: dict[str, object] = {"type": "object", "properties": properties}
    media_type = "application/x-www-form-urlencoded"
    if with_files:
        properties["files"] = {"type": "array", "items": {"type": "string", "format": "binary"}}
        schema["required"] = ["files"]
        media_type = "multipart/form-data"
    return {"requestBody": {"required": with_files, "content": {media_type: {"schema": schema}}}}



@app.get("/", response_class=HTMLResponse)
async def index(request: Request, _: Principal = Depends(require_scope(SCOPE_READ))) -> HTMLResponse:
    # Starlette 1.0 verlangt request als erstes Positionsargument von TemplateResponse.
    return templates.TemplateResponse(
        request,
        "index.html",
        {"profile": DEFAULT_PROFILE, "version": version_display()},
    )


@app.get("/openapi.json", include_in_schema=False)
async def openapi_schema(_: Principal = Depends(require_scope(SCOPE_READ))) -> dict:
    return app.openapi()


@app.get("/docs", include_in_schema=False)
async def api_docs(_: Principal = Depends(require_scope(SCOPE_READ))) -> HTMLResponse:
    return get_swagger_ui_html(openapi_url="/openapi.json", title="southbyte-pdf")


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "version": version_display()}


@app.post("/jobs", openapi_extra=_form_schema(with_files=True))
async def create_job(
    request: Request, principal: Principal = Depends(require_scope(SCOPE_WRITE))
) -> dict[str, str]:
    # Das Formular wird hier von Hand gelesen und nicht über `Form(...)`/`File(...)`:
    # FastAPI läse den Rumpf sonst vor den Abhängigkeiten ein — und nähme damit Uploads
    # von Aufrufern an, die gleich danach mit 401 oder 403 abgewiesen werden.
    _check_upload_size(request)
    async with request.form(max_files=MAX_UPLOAD_FILES, max_fields=MAX_FORM_FIELDS) as form:
        options = _job_options(form)
        files = [item for item in form.getlist("files") if not isinstance(item, str)]
        if not files:
            raise HTTPException(400, "no files uploaded")
        names = [_upload_name(upload.filename) for upload in files]
        job = await _new_job(owner=principal.subject, **options)
        job_in = OUTPUT_DIR / job.id / "in"
        job_out = OUTPUT_DIR / job.id / "out"
        job_in.mkdir(parents=True, exist_ok=True)
        job_out.mkdir(parents=True, exist_ok=True)
        for upload, name in zip(files, names):
            with (job_in / name).open("wb") as fh:
                shutil.copyfileobj(upload.file, fh)
    await registry.update(
        job.id,
        input_paths=[str(p) for p in sorted(job_in.iterdir())],
        output_dir=str(job_out),
    )
    _audit("job.create", request, principal, job_id=job.id, profile=job.profile, files=names)
    asyncio.create_task(_run_job(job.id))
    return {"job_id": job.id}


@app.post("/jobs/ingest-folder", openapi_extra=_form_schema(with_files=False))
async def ingest_folder(
    request: Request, principal: Principal = Depends(require_scope(SCOPE_ADMIN))
) -> dict:
    """Verarbeitet jedes PDF, das bereits unter INPUT_DIR liegt — ohne Upload.

    Gedacht für die Stapelverarbeitung, wenn ein Host-Ordner in den Container gemountet ist.
    Die Dateien werden an Ort und Stelle gelesen; das output_dir des Jobs liegt trotzdem
    unter OUTPUT_DIR/<job>.

    Nur für Admins: INPUT_DIR kennt keine Eigentümer. Wer den Lauf auslöst, bekommt die
    Ausgabe aller dort liegenden Dokumente.
    """
    async with request.form(max_files=0, max_fields=MAX_FORM_FIELDS) as form:
        options = _job_options(form)
    if not INPUT_DIR.exists():
        raise HTTPException(404, f"INPUT_DIR {INPUT_DIR} does not exist")
    pdfs = sorted(p for p in INPUT_DIR.glob("*.pdf") if p.is_file())
    if not pdfs:
        raise HTTPException(404, f"no PDFs found directly under {INPUT_DIR}")
    job = await _new_job(owner=principal.subject, **options)
    job_out = OUTPUT_DIR / job.id / "out"
    job_out.mkdir(parents=True, exist_ok=True)
    await registry.update(
        job.id,
        input_paths=[str(p) for p in pdfs],
        output_dir=str(job_out),
    )
    _audit("job.ingest_folder", request, principal, job_id=job.id, profile=job.profile, files=[p.name for p in pdfs])
    asyncio.create_task(_run_job(job.id))
    return {"job_id": job.id, "files": [p.name for p in pdfs]}


async def _new_job(**fields: object) -> Job:  # pragma: no cover — trivialer Wrapper
    return await registry.create(**fields)


def _upload_name(filename: str | None) -> str:
    """Der blanke Dateiname eines Uploads, ohne jeden Pfadanteil.

    Der Name kommt vom Client. Auch `\\` gilt als Trenner, damit ein Windows-Pfad unter
    Linux nicht als ein einziger Name mit Rückstrichen durchgeht.
    """
    name = (filename or "upload.pdf").replace("\\", "/").rsplit("/", 1)[-1].strip()
    if name in {"", ".", ".."} or any(ord(ch) < 32 or ord(ch) == 127 for ch in name):
        raise HTTPException(400, "invalid file name")
    # `D:bericht.pdf` hat keinen Trenner und ist unter Windows trotzdem ein Pfad: relativ
    # zum Arbeitsverzeichnis des Laufwerks D. Geprüft wird für beide Systeme, gleich wo
    # der Dienst läuft.
    if PureWindowsPath(name).name != name or PurePosixPath(name).name != name:
        raise HTTPException(400, "invalid file name")
    return name


def _check_upload_size(request: Request) -> None:
    """Weist einen zu großen Upload ab, bevor ein Byte davon gelesen ist.

    Die Grenze steht auf der angekündigten Länge. Ein Upload ohne `Content-Length`
    (chunked) wird deshalb abgewiesen: Seine Größe wäre erst bekannt, wenn er schon auf
    der Platte liegt.
    """
    if MAX_UPLOAD_BYTES <= 0:
        return
    declared = request.headers.get("content-length")
    if declared is None or not declared.isdigit():
        raise HTTPException(411, "Content-Length required")
    if int(declared) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, f"upload larger than {MAX_UPLOAD_BYTES // (1024 * 1024)} MB")


def _audit(event: str, request: Request, principal: Principal, **fields: object) -> None:
    audit.record(
        event,
        subject=principal.subject,
        client=request.client.host if request.client else None,
        **fields,
    )


async def _job_for(job_id: str, request: Request, principal: Principal) -> Job:
    """Der Job, wenn der Aufrufer ihn sehen darf.

    Ein fremder Job antwortet wie ein fehlender mit 404: Ein 403 verriete, dass es die
    Kennung gibt.
    """
    job = await registry.get(job_id)
    if job is None:
        raise HTTPException(404, "job not found")
    if not principal.may_access(job.owner):
        _audit_denied(request, principal, job_id)
        raise HTTPException(404, "job not found")
    return job


def _audit_denied(request: Request, principal: Principal, job_id: str) -> None:
    audit.record(
        "access.denied",
        subject=principal.subject,
        client=request.client.host if request.client else None,
        outcome="denied",
        reason="not owner",
        job_id=job_id,
        method=request.method,
        path=audit.safe_path(request.url.path),
    )


async def _run_job(job_id: str) -> None:
    job = await registry.get(job_id)
    if job is None:
        return
    await registry.update(job_id, status=JobStatus.running)
    convert_opts = ConvertOptions(
        profile=job.profile,  # type: ignore[arg-type] — die Bibliothek prüft zur Laufzeit
        ocr=job.ocr,
        sanitize=DEFAULT_SANITIZE,
        hybrid_url=HYBRID_URL,
        hybrid_full=HYBRID_FULL,
    )
    try:
        await asyncio.to_thread(
            convert,
            [Path(p) for p in job.input_paths],
            Path(job.output_dir),
            convert_opts,
        )
    except Exception as exc:  # jeden Extraktionsfehler im Job-Eintrag sichtbar machen
        await registry.update(job_id, status=JobStatus.failed, error=f"extract: {exc!r}", finished_at=now_utc())
        return

    if job.enrich:
        # Später Import, damit eine reine Extraktions-Installation ohne openai auskommt.
        from ..enrich.pipeline import EnrichmentOptions
        from ..enrich.pipeline import enrich as enrich_document

        enrich_opts = EnrichmentOptions(
            summarize=job.enrich_summarize,
            recaption=job.enrich_recaption,
            embed=job.enrich_embed,
            write_markdown=job.enrich_markdown,
        )
        try:
            for json_file in sorted(Path(job.output_dir).glob("*.json")):
                # Eigene Sidecars aus einem früheren Lauf überspringen
                if json_file.name.endswith("_enriched.json"):
                    continue
                await asyncio.to_thread(enrich_document, json_file, enrich_opts)
        except Exception as exc:
            # Die Extraktion ist gelungen: den Enrichment-Fehler melden, die Rohausgabe bleibt.
            await registry.update(
                job_id,
                status=JobStatus.failed,
                error=f"enrich: {exc!r} (extraction output is still available)",
                finished_at=now_utc(),
            )
            return

    await registry.update(job_id, status=JobStatus.succeeded, finished_at=now_utc())


@app.get("/jobs")
async def list_jobs(principal: Principal = Depends(require_scope(SCOPE_READ))) -> list[dict]:
    return [j.to_dict() for j in await registry.all() if principal.may_access(j.owner)]


@app.get("/jobs/{job_id}")
async def get_job(
    job_id: str, request: Request, principal: Principal = Depends(require_scope(SCOPE_READ))
) -> dict:
    return (await _job_for(job_id, request, principal)).to_dict()


@app.get("/jobs/{job_id}/files")
async def list_files(
    job_id: str, request: Request, principal: Principal = Depends(require_scope(SCOPE_READ))
) -> list[str]:
    job = await _job_for(job_id, request, principal)
    out = Path(job.output_dir)
    # Ohne eingetragenen Ausgabeordner wäre `Path("")` das Arbeitsverzeichnis des Prozesses.
    if not job.output_dir or not out.exists():
        return []
    return sorted(
        str(p.relative_to(out)).replace("\\", "/")
        for p in out.rglob("*")
        if p.is_file()
    )


@app.get("/jobs/{job_id}/files/{name:path}")
async def download_file(
    job_id: str, name: str, request: Request, principal: Principal = Depends(require_scope(SCOPE_READ))
) -> FileResponse:
    job = await _job_for(job_id, request, principal)
    if not job.output_dir:
        # Ein Job, dessen Ausgabeordner noch nicht eingetragen ist, hätte sonst das
        # Arbeitsverzeichnis des Prozesses als Wurzel.
        raise HTTPException(404, "file not found")
    root = Path(job.output_dir).resolve()
    candidate = (root / name).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        raise HTTPException(400, "invalid path")
    if not candidate.is_file():
        raise HTTPException(404, "file not found")
    _audit("file.download", request, principal, job_id=job.id, file=str(candidate.relative_to(root)).replace("\\", "/"))
    # Die Ausgabe stammt aus fremden Dokumenten: Der Browser soll den Typ nicht selbst raten.
    return FileResponse(candidate, headers={"X-Content-Type-Options": "nosniff"})
