# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import json
import logging
from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

Bearer = Callable[..., dict[str, str]]

PDF = [("files", ("bericht.pdf", b"%PDF-1.4 bericht", "application/pdf"))]


def _submit(client: TestClient, headers: dict[str, str]) -> str:
    r = client.post("/jobs", data={"profile": "rag"}, files=PDF, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()["job_id"]


def _audit_entries(caplog: pytest.LogCaptureFixture) -> list[dict]:
    return [json.loads(r.getMessage()) for r in caplog.records if r.name == "southbyte_pdf.audit"]


# --- Rechte je Route --------------------------------------------------------------------


def test_without_token_every_route_but_health_is_401(web_client: TestClient, bearer: Bearer) -> None:
    assert web_client.get("/health").status_code == 200
    for method, path in [
        ("GET", "/"),
        ("GET", "/jobs"),
        ("GET", "/jobs/abc"),
        ("GET", "/jobs/abc/files"),
        ("GET", "/jobs/abc/files/x.md"),
        ("POST", "/jobs"),
        ("POST", "/jobs/ingest-folder"),
    ]:
        r = web_client.request(method, path)
        assert r.status_code == 401, (method, path, r.status_code)
        assert r.headers["www-authenticate"] == "Bearer"


def test_token_without_any_permission_is_403(web_client: TestClient, bearer: Bearer) -> None:
    headers = bearer("anna")
    assert web_client.get("/jobs", headers=headers).status_code == 403
    assert web_client.get("/", headers=headers).status_code == 403
    assert web_client.post("/jobs", files=PDF, headers=headers).status_code == 403


def test_read_does_not_allow_upload(web_client: TestClient, bearer: Bearer) -> None:
    r = web_client.post("/jobs", files=PDF, headers=bearer("anna", "pdf:read"))
    assert r.status_code == 403
    assert r.json()["detail"] == "missing permission: pdf:write"
    assert list(web_client.output_dir.iterdir()) == []  # type: ignore[attr-defined]


def test_write_does_not_allow_reading(web_client: TestClient, bearer: Bearer) -> None:
    job_id = _submit(web_client, bearer("anna", "pdf:write"))
    assert web_client.get(f"/jobs/{job_id}", headers=bearer("anna", "pdf:write")).status_code == 403


def test_ingest_folder_needs_admin(web_client: TestClient, bearer: Bearer) -> None:
    (web_client.input_dir / "a.pdf").write_bytes(b"%PDF-1.4 a")  # type: ignore[attr-defined]
    r = web_client.post("/jobs/ingest-folder", headers=bearer("anna", "pdf:read", "pdf:write"))
    assert r.status_code == 403
    assert web_client.call_log["convert"] == []  # type: ignore[attr-defined]
    r = web_client.post("/jobs/ingest-folder", headers=bearer("chef", "pdf:admin"))
    assert r.status_code == 200, r.text


def test_admin_implies_read_and_write(web_client: TestClient, bearer: Bearer) -> None:
    admin = bearer("chef", "pdf:admin")
    job_id = _submit(web_client, admin)
    assert web_client.get(f"/jobs/{job_id}", headers=admin).status_code == 200


# --- Eigentum ---------------------------------------------------------------------------


def test_job_records_its_owner(web_client: TestClient, bearer: Bearer) -> None:
    anna = bearer("anna", "pdf:read", "pdf:write")
    job_id = _submit(web_client, anna)
    assert web_client.get(f"/jobs/{job_id}", headers=anna).json()["owner"] == "anna"


def test_foreign_job_looks_like_a_missing_one(web_client: TestClient, bearer: Bearer) -> None:
    anna = bearer("anna", "pdf:read", "pdf:write")
    bernd = bearer("bernd", "pdf:read", "pdf:write")
    job_id = _submit(web_client, anna)
    name = web_client.get(f"/jobs/{job_id}/files", headers=anna).json()[0]

    missing = web_client.get("/jobs/gibt-es-nicht", headers=bernd)
    for path in [f"/jobs/{job_id}", f"/jobs/{job_id}/files", f"/jobs/{job_id}/files/{name}"]:
        r = web_client.get(path, headers=bernd)
        assert r.status_code == 404, path
        assert r.json() == missing.json(), path
    assert web_client.get(f"/jobs/{job_id}/files/{name}", headers=anna).status_code == 200


def test_list_shows_only_own_jobs(web_client: TestClient, bearer: Bearer) -> None:
    anna = bearer("anna", "pdf:read", "pdf:write")
    bernd = bearer("bernd", "pdf:read", "pdf:write")
    a = _submit(web_client, anna)
    b = _submit(web_client, bernd)
    assert [j["id"] for j in web_client.get("/jobs", headers=anna).json()] == [a]
    assert [j["id"] for j in web_client.get("/jobs", headers=bernd).json()] == [b]


def test_admin_sees_every_job(web_client: TestClient, bearer: Bearer) -> None:
    a = _submit(web_client, bearer("anna", "pdf:read", "pdf:write"))
    b = _submit(web_client, bearer("bernd", "pdf:read", "pdf:write"))
    admin = bearer("chef", "pdf:admin")
    assert {j["id"] for j in web_client.get("/jobs", headers=admin).json()} == {a, b}
    assert web_client.get(f"/jobs/{a}/files", headers=admin).status_code == 200


def test_job_from_before_auth_belongs_to_admins_only(web_client: TestClient, bearer: Bearer) -> None:
    from southbyte_pdf.web import auth as auth_module

    # Der Job entsteht bei ausgeschalteter Auth und hat deshalb keinen Eigentümer.
    with pytest.MonkeyPatch.context() as off:
        off.setattr(auth_module, "KEYCLOAK_JWKS_URL", None)
        job_id = _submit(web_client, {})
        assert web_client.get(f"/jobs/{job_id}").json()["owner"] is None

    assert web_client.get(f"/jobs/{job_id}", headers=bearer("anna", "pdf:read")).status_code == 404
    assert web_client.get("/jobs", headers=bearer("anna", "pdf:read")).json() == []
    assert web_client.get(f"/jobs/{job_id}", headers=bearer("chef", "pdf:admin")).status_code == 200


def test_without_auth_everything_stays_open(web_client: TestClient) -> None:
    job_id = _submit(web_client, {})
    assert [j["id"] for j in web_client.get("/jobs").json()] == [job_id]
    assert web_client.get(f"/jobs/{job_id}/files").status_code == 200


# --- Dateizugriff -----------------------------------------------------------------------


def test_download_cannot_leave_the_job_folder(web_client: TestClient, bearer: Bearer) -> None:
    anna = bearer("anna", "pdf:read", "pdf:write")
    job_id = _submit(web_client, anna)
    secret = web_client.output_dir / "geheim.txt"  # type: ignore[attr-defined]
    secret.write_text("nicht für anna", encoding="utf-8")
    for name in ["../../geheim.txt", "..%2F..%2Fgeheim.txt", "../in/bericht.pdf"]:
        r = web_client.get(f"/jobs/{job_id}/files/{name}", headers=anna)
        assert r.status_code in (400, 404), (name, r.status_code)
        assert "nicht für anna" not in r.text


async def test_job_without_output_folder_serves_nothing(
    web_client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import southbyte_pdf.web.app as app_module

    # Zwischen dem Anlegen des Jobs und dem Eintragen des Ausgabeordners ist `output_dir`
    # leer. `Path("")` wäre das Arbeitsverzeichnis des Prozesses.
    (tmp_path / "prozess.txt").write_text("aus dem Arbeitsverzeichnis", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    job = await app_module.registry.create(profile="rag")
    assert web_client.get(f"/jobs/{job.id}/files").json() == []
    assert web_client.get(f"/jobs/{job.id}/files/prozess.txt").status_code == 404


@pytest.mark.parametrize("filename", ["..", ".", "a/..", "ordner\\.."])
def test_upload_rejects_names_that_are_no_file_name(web_client: TestClient, filename: str) -> None:
    r = web_client.post("/jobs", files=[("files", (filename, b"%PDF-1.4", "application/pdf"))])
    assert r.status_code == 400
    assert list(web_client.output_dir.iterdir()) == []  # type: ignore[attr-defined]


def test_upload_keeps_only_the_file_name(web_client: TestClient) -> None:
    r = web_client.post(
        "/jobs", files=[("files", ("..\\..\\ordner/../bericht.pdf", b"%PDF-1.4", "application/pdf"))]
    )
    job_id = r.json()["job_id"]
    written = [p.name for p in (web_client.output_dir / job_id / "in").iterdir()]  # type: ignore[attr-defined]
    assert written == ["bericht.pdf"]


# --- Prüfspur ---------------------------------------------------------------------------


def test_audit_names_who_did_what(
    web_client: TestClient, bearer: Bearer, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="southbyte_pdf.audit")
    anna = bearer("anna", "pdf:read", "pdf:write")
    job_id = _submit(web_client, anna)
    name = web_client.get(f"/jobs/{job_id}/files", headers=anna).json()[0]
    web_client.get(f"/jobs/{job_id}/files/{name}", headers=anna)
    web_client.get(f"/jobs/{job_id}", headers=bearer("bernd", "pdf:read"))
    web_client.post("/jobs", files=PDF, headers=bearer("bernd", "pdf:read"))
    web_client.get("/jobs")

    entries = _audit_entries(caplog)
    seen = [(e["event"], e["subject"], e["outcome"]) for e in entries]
    assert seen == [
        ("job.create", "anna", "ok"),
        ("file.download", "anna", "ok"),
        ("access.denied", "bernd", "denied"),
        ("access.denied", "bernd", "denied"),
        ("auth.rejected", None, "denied"),
    ]
    assert entries[0]["job_id"] == job_id and entries[0]["files"] == ["bericht.pdf"]
    assert entries[2]["reason"] == "not owner" and entries[2]["job_id"] == job_id
    assert entries[3]["required"] == "pdf:write"


def test_audit_never_contains_the_token(
    web_client: TestClient, bearer: Bearer, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="southbyte_pdf.audit")
    good = bearer("anna", "pdf:read", "pdf:write")
    bad = bearer("anna", "pdf:read", aud="fremder-dienst")
    _submit(web_client, good)
    assert web_client.get("/jobs", headers=bad).status_code == 401
    text = caplog.text
    assert "auth.rejected" in text
    for headers in (good, bad):
        token = headers["Authorization"].split()[1]
        assert token not in text
        assert token.split(".")[2] not in text


def test_audit_line_cannot_be_forged_through_a_value(caplog: pytest.LogCaptureFixture) -> None:
    from southbyte_pdf.web import audit

    caplog.set_level(logging.INFO, logger="southbyte_pdf.audit")
    forged = 'anna\n{"event": "job.create", "subject": "chef"}'
    audit.record("job.create", subject=forged, files=["x.pdf\r\n" + forged, "zeile zwei"])
    records = [r for r in caplog.records if r.name == "southbyte_pdf.audit"]
    assert len(records) == 1
    line = records[0].getMessage()
    assert line.isascii() and line.isprintable()
    assert json.loads(line)["subject"] == forged


def test_upload_rejects_control_characters_in_the_name(web_client: TestClient) -> None:
    import southbyte_pdf.web.app as app_module

    for name in ["a\nb.pdf", "a\x00b.pdf", "a\x7fb.pdf", "ordner/a\tb.pdf"]:
        with pytest.raises(app_module.HTTPException) as caught:
            app_module._upload_name(name)
        assert caught.value.status_code == 400


# --- Reihenfolge: erst das Recht, dann der Rumpf -----------------------------------------


def test_body_is_not_read_before_the_permission_check(
    web_client: TestClient, bearer: Bearer, monkeypatch: pytest.MonkeyPatch
) -> None:
    from starlette.requests import Request

    reads: list[str] = []
    original = Request.form

    def counting(self: Request, **kwargs: object) -> object:
        reads.append(self.url.path)
        return original(self, **kwargs)

    monkeypatch.setattr(Request, "form", counting)
    assert web_client.post("/jobs", files=PDF).status_code == 401
    assert web_client.post("/jobs", files=PDF, headers=bearer("anna", "pdf:read")).status_code == 403
    assert web_client.post("/jobs/ingest-folder", data={"profile": "rag"}).status_code == 401
    assert web_client.post("/jobs/ingest-folder", headers=bearer("anna", "pdf:write")).status_code == 403
    assert reads == []
    assert web_client.post("/jobs", files=PDF, headers=bearer("anna", "pdf:write")).status_code == 200
    assert reads == ["/jobs"]


def test_form_values_are_validated(web_client: TestClient) -> None:
    assert web_client.post("/jobs", data={"profile": "gibt-es-nicht"}, files=PDF).status_code == 422
    assert web_client.post("/jobs", data={"ocr": "vielleicht"}, files=PDF).status_code == 422
    assert web_client.post("/jobs", data={"profile": "rag"}).status_code == 400
    assert web_client.post("/jobs", data={"files": "kein Upload"}).status_code == 400
    assert list(web_client.output_dir.iterdir()) == []  # type: ignore[attr-defined]

    r = web_client.post("/jobs", data={"profile": "structured", "ocr": "on", "enrich": "TRUE"}, files=PDF)
    job = web_client.get(f"/jobs/{r.json()['job_id']}").json()
    assert (job["profile"], job["ocr"], job["enrich"], job["enrich_embed"]) == ("structured", True, True, False)


def test_ingest_folder_takes_no_uploads(web_client: TestClient) -> None:
    (web_client.input_dir / "a.pdf").write_bytes(b"%PDF-1.4 a")  # type: ignore[attr-defined]
    r = web_client.post("/jobs/ingest-folder", files=PDF)
    assert r.status_code == 400


def test_upload_count_is_limited(web_client: TestClient) -> None:
    import southbyte_pdf.web.app as app_module

    many = [("files", (f"{n}.pdf", b"%PDF-1.4", "application/pdf")) for n in range(app_module.MAX_UPLOAD_FILES + 1)]
    assert web_client.post("/jobs", files=many).status_code == 400
    assert list(web_client.output_dir.iterdir()) == []  # type: ignore[attr-defined]


def test_openapi_still_describes_the_job_form(web_client: TestClient) -> None:
    paths = web_client.get("/openapi.json").json()["paths"]
    upload = paths["/jobs"]["post"]["requestBody"]["content"]["multipart/form-data"]["schema"]
    assert upload["required"] == ["files"]
    assert set(upload["properties"]) == {
        "profile", "ocr", "enrich", "enrich_summarize", "enrich_recaption", "enrich_embed",
        "enrich_markdown", "files",
    }
    assert upload["properties"]["profile"]["enum"] == ["all", "rag", "review", "structured"]
    folder = paths["/jobs/ingest-folder"]["post"]["requestBody"]["content"]
    assert "files" not in folder["application/x-www-form-urlencoded"]["schema"]["properties"]


def test_download_tells_the_browser_not_to_guess_the_type(web_client: TestClient) -> None:
    job_id = _submit(web_client, {})
    name = web_client.get(f"/jobs/{job_id}/files").json()[0]
    r = web_client.get(f"/jobs/{job_id}/files/{name}")
    assert r.status_code == 200
    assert r.headers["x-content-type-options"] == "nosniff"


# --- Nachgezogen aus der Sicherheitsprüfung ----------------------------------------------


@pytest.mark.parametrize("name", ["D:bericht.pdf", "c:x.pdf", "C:", "ordner/D:bericht.pdf"])
def test_upload_rejects_a_windows_drive_prefix(web_client: TestClient, name: str) -> None:
    r = web_client.post("/jobs", files=[("files", (name, b"%PDF-1.4", "application/pdf"))])
    assert r.status_code == 400, r.text
    assert list(web_client.output_dir.iterdir()) == []  # type: ignore[attr-defined]


def test_upload_keeps_a_harmless_colon(web_client: TestClient) -> None:
    import southbyte_pdf.web.app as app_module

    assert app_module._upload_name("Bericht: Q3.pdf") == "Bericht: Q3.pdf"


def test_upload_size_is_limited_before_the_body_is_read(
    web_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import southbyte_pdf.web.app as app_module
    from starlette.requests import Request

    reads: list[str] = []
    original = Request.form

    def counting(self: Request, **kwargs: object) -> object:
        reads.append(self.url.path)
        return original(self, **kwargs)

    monkeypatch.setattr(Request, "form", counting)
    monkeypatch.setattr(app_module, "MAX_UPLOAD_BYTES", 1024)
    big = [("files", ("gross.pdf", b"%PDF-1.4" + b"x" * 4096, "application/pdf"))]
    assert web_client.post("/jobs", files=big).status_code == 413
    assert reads == []
    assert list(web_client.output_dir.iterdir()) == []  # type: ignore[attr-defined]

    def chunked():
        yield b"--x--"

    r = web_client.post("/jobs", content=chunked(), headers={"Content-Type": "multipart/form-data; boundary=x"})
    assert r.status_code == 411
    assert reads == []

    assert web_client.post("/jobs", files=PDF).status_code == 200


def test_api_description_needs_a_token_too(web_client: TestClient, bearer: Bearer) -> None:
    for path in ["/openapi.json", "/docs", "/redoc", "/docs/oauth2-redirect"]:
        assert web_client.get(path).status_code in (401, 404), path
    assert web_client.get("/redoc").status_code == 404
    assert web_client.get("/openapi.json", headers=bearer("anna")).status_code == 403
    assert web_client.get("/openapi.json", headers=bearer("anna", "pdf:read")).status_code == 200


def test_every_route_but_health_depends_on_a_permission(web_client: TestClient) -> None:
    import southbyte_pdf.web.app as app_module

    unprotected = []
    for route in app_module.app.routes:
        dependant = getattr(route, "dependant", None)
        if dependant is None:
            unprotected.append(route.path)  # type: ignore[attr-defined]
            continue
        names = [getattr(d.call, "__qualname__", "") for d in dependant.dependencies]
        if not any(name.startswith("require_scope.") for name in names):
            unprotected.append(route.path)  # type: ignore[attr-defined]
    assert unprotected == ["/health"]


def test_token_in_the_address_does_not_reach_the_audit_log(
    web_client: TestClient, bearer: Bearer, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="southbyte_pdf.audit")
    token = bearer("anna", "pdf:read")["Authorization"].split()[1]
    assert web_client.get(f"/jobs/{token}").status_code == 401
    assert web_client.get(f"/jobs/{token}/files/{token}").status_code == 401
    entries = _audit_entries(caplog)
    assert [e["path"] for e in entries] == ["/jobs/<redacted>", "/jobs/<redacted>/files/<redacted>"]
    assert token not in caplog.text and token.split(".")[2] not in caplog.text
