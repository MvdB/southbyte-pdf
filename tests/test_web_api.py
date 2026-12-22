# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

from fastapi.testclient import TestClient


def test_health(web_client: TestClient) -> None:
    r = web_client.get("/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


def test_index_renders_enrichment_controls(web_client: TestClient) -> None:
    r = web_client.get("/")
    assert r.status_code == 200
    body = r.text
    for needle in [
        "enrich-toggle",
        "enrich_summarize",
        "enrich_recaption",
        "enrich_embed",
        "enrich_markdown",
        "Process INPUT_DIR",
    ]:
        assert needle in body, f"missing in rendered index: {needle}"


def test_ingest_folder_404_when_empty(web_client: TestClient) -> None:
    r = web_client.post("/jobs/ingest-folder", data={"profile": "rag"})
    assert r.status_code == 404
    assert "no PDFs" in r.json()["detail"]


def test_ingest_folder_schedules_job_for_every_pdf(web_client: TestClient) -> None:
    (web_client.input_dir / "a.pdf").write_bytes(b"%PDF-1.4 a")  # type: ignore[attr-defined]
    (web_client.input_dir / "b.pdf").write_bytes(b"%PDF-1.4 b")  # type: ignore[attr-defined]
    (web_client.input_dir / "ignored.txt").write_bytes(b"kein PDF")  # type: ignore[attr-defined]

    r = web_client.post(
        "/jobs/ingest-folder",
        data={"profile": "structured", "enrich": "true", "enrich_summarize": "true"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["files"] == ["a.pdf", "b.pdf"]
    job_id = body["job_id"]

    # Ob die Hintergrundaufgabe schon lief, ist offen; geprüft wird nur, dass der Job-Eintrag existiert.
    job = web_client.get(f"/jobs/{job_id}").json()
    assert job["id"] == job_id
    assert job["profile"] == "structured"
    assert job["enrich"] is True
    assert job["enrich_summarize"] is True
    # input_paths zeigen auf die Quelldateien unter INPUT_DIR.
    assert len(job["input_paths"]) == 2


def test_upload_endpoint_still_works(web_client: TestClient) -> None:
    r = web_client.post(
        "/jobs",
        data={"profile": "rag"},
        files=[("files", ("sample.pdf", b"%PDF-1.4 sample", "application/pdf"))],
    )
    assert r.status_code == 200, r.text
    assert "job_id" in r.json()
