# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import base64
import importlib
import json
import logging
import time
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

pytest.importorskip("mcp")

PDF = base64.b64encode(b"%PDF-1.4\n% Testdatei\n").decode()
ACCEPT = {"Accept": "application/json, text/event-stream"}


@pytest.fixture
def mcp_client(web_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """`web_client` mit eingehängtem MCP-Server; der Lifespan läuft, sonst fehlt der Sitzungsverwalter."""
    import southbyte_pdf.web.app as app_module

    monkeypatch.setenv("MCP_ENABLED", "true")
    convert = app_module.convert
    importlib.reload(app_module)
    monkeypatch.setattr(app_module, "convert", convert)
    with TestClient(app_module.app, base_url="http://localhost:8080") as client:
        yield client
    monkeypatch.delenv("MCP_ENABLED")
    importlib.reload(app_module)


def rpc(client: TestClient, method: str, params: dict[str, Any] | None = None, headers: dict[str, str] | None = None):
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
    return client.post("/mcp/", json=body, headers={**ACCEPT, **(headers or {})})


def call(client: TestClient, tool: str, arguments: dict[str, Any] | None = None, headers: dict[str, str] | None = None):
    """Ruft ein Werkzeug und gibt (ist_fehler, Inhalt) zurück."""
    response = rpc(client, "tools/call", {"name": tool, "arguments": arguments or {}}, headers)
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    text = result["content"][0]["text"] if result.get("content") else ""
    if result.get("isError"):
        return True, text
    structured = result.get("structuredContent")
    if structured is not None:
        return False, structured.get("result", structured) if set(structured) == {"result"} else structured
    return False, json.loads(text)


def wait_done(client: TestClient, job_id: str, headers: dict[str, str] | None = None) -> dict[str, Any]:
    for _ in range(100):
        _, job = call(client, "get_job", {"job_id": job_id}, headers)
        if job["status"] in ("succeeded", "failed"):
            return job
        time.sleep(0.02)
    raise AssertionError("job did not finish")


def submit(client: TestClient, headers: dict[str, str] | None = None, **arguments: Any) -> str:
    failed, result = call(client, "submit_pdf", {"filename": "bericht.pdf", "content_base64": PDF, **arguments}, headers)
    assert not failed, result
    return result["job_id"]


def test_mcp_is_off_by_default(web_client: TestClient) -> None:
    assert rpc(web_client, "tools/list").status_code == 404


def test_building_the_server_leaves_root_logging_alone(web_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    import southbyte_pdf.web.app as app_module

    before = list(logging.getLogger().handlers)
    monkeypatch.setenv("MCP_ENABLED", "true")
    importlib.reload(app_module)
    try:
        assert logging.getLogger().handlers == before
    finally:
        monkeypatch.delenv("MCP_ENABLED")
        importlib.reload(app_module)


def test_read_file_refuses_oversized_files(mcp_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    import southbyte_pdf.web.mcp_server as mcp_module

    job_id = submit(mcp_client)
    wait_done(mcp_client, job_id)
    monkeypatch.setattr(mcp_module, "MAX_READ_BYTES", 5)
    failed, message = call(mcp_client, "read_file", {"job_id": job_id, "name": "fake.json"})
    assert failed and "too large" in message


def test_tools_are_listed(mcp_client: TestClient) -> None:
    response = rpc(mcp_client, "tools/list")
    assert response.status_code == 200, response.text
    names = {tool["name"] for tool in response.json()["result"]["tools"]}
    assert names == {"submit_pdf", "list_jobs", "get_job", "list_files", "read_file"}


def test_the_path_works_without_a_trailing_slash(mcp_client: TestClient) -> None:
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    response = mcp_client.post("/mcp", json=body, headers=ACCEPT, follow_redirects=False)
    assert response.status_code == 200, response.text


def test_initialize_reports_name_and_version(mcp_client: TestClient) -> None:
    from southbyte_pdf import __version__

    params = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "0"}}
    info = rpc(mcp_client, "initialize", params).json()["result"]["serverInfo"]
    assert (info["name"], info["version"]) == ("southbyte-pdf", __version__)


def test_submit_convert_and_read(mcp_client: TestClient) -> None:
    job_id = submit(mcp_client)
    job = wait_done(mcp_client, job_id)
    assert job["status"] == "succeeded"
    assert set(job) == {"id", "status", "profile", "ocr", "error", "created_at", "finished_at"}
    assert call(mcp_client, "list_files", {"job_id": job_id}) == (False, ["fake.json"])
    failed, result = call(mcp_client, "read_file", {"job_id": job_id, "name": "fake.json"})
    assert not failed
    assert result == {"name": "fake.json", "text": '{"kids": []}', "total_chars": 12, "next_offset": None}
    assert [job["id"] for job in call(mcp_client, "list_jobs")[1]] == [job_id]
    # Derselbe Job ist über die REST-Routen sichtbar: ein Kern, zwei Zugänge.
    assert mcp_client.get(f"/jobs/{job_id}").json()["status"] == "succeeded"


def test_read_file_pages_through_long_text(mcp_client: TestClient) -> None:
    job_id = submit(mcp_client)
    wait_done(mcp_client, job_id)
    out = mcp_client.get(f"/jobs/{job_id}").json()["output_dir"]
    from pathlib import Path

    Path(out, "lang.md").write_text("a" * 100_000 + "ende", encoding="utf-8")
    Path(out, "bild.png").write_bytes(b"\x89PNG\xff\xfe")
    _, first = call(mcp_client, "read_file", {"job_id": job_id, "name": "lang.md"})
    assert (len(first["text"]), first["total_chars"], first["next_offset"]) == (100_000, 100_004, 100_000)
    _, rest = call(mcp_client, "read_file", {"job_id": job_id, "name": "lang.md", "offset": 100_000})
    assert (rest["text"], rest["next_offset"]) == ("ende", None)
    failed, message = call(mcp_client, "read_file", {"job_id": job_id, "name": "bild.png"})
    assert failed and "not a text file" in message


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        ({"content_base64": "kein base64 !!"}, "not valid base64"),
        ({"content_base64": base64.b64encode(b"MZ\x90\x00").decode()}, "not a PDF"),
        ({"profile": "gibtsnicht"}, "profile must be one of"),
        ({"filename": ".."}, "invalid file name"),
        ({"filename": "D:bericht.pdf"}, "invalid file name"),
    ],
)
def test_submit_rejects_bad_input(mcp_client: TestClient, arguments: dict[str, Any], expected: str) -> None:
    failed, message = call(mcp_client, "submit_pdf", {"filename": "a.pdf", "content_base64": PDF, **arguments})
    assert failed and expected in message
    assert call(mcp_client, "list_jobs") == (False, [])


def test_path_traversal_is_refused(mcp_client: TestClient) -> None:
    job_id = submit(mcp_client)
    wait_done(mcp_client, job_id)
    for name in ["../in/bericht.pdf", "../../../etc/passwd", "/etc/passwd"]:
        failed, message = call(mcp_client, "read_file", {"job_id": job_id, "name": name})
        assert failed and message.endswith(("invalid path", "file not found")), message


def test_foreign_host_header_is_refused(mcp_client: TestClient) -> None:
    response = rpc(mcp_client, "tools/list", headers={"Host": "boese.example"})
    assert response.status_code in (403, 421)


def test_allowed_hosts_come_from_the_environment(web_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    import southbyte_pdf.web.app as app_module

    monkeypatch.setenv("MCP_ENABLED", "true")
    monkeypatch.setenv("MCP_ALLOWED_HOSTS", "pdf.example")
    importlib.reload(app_module)
    try:
        with TestClient(app_module.app, base_url="http://pdf.example") as client:
            assert rpc(client, "tools/list").status_code == 200
            assert rpc(client, "tools/list", headers={"Host": "localhost:8080"}).status_code in (403, 421)
    finally:
        monkeypatch.delenv("MCP_ENABLED")
        importlib.reload(app_module)


# --- mit eingeschalteter Auth ---


def test_no_token_never_reaches_the_server(mcp_client: TestClient, bearer: Callable[..., dict[str, str]]) -> None:
    response = rpc(mcp_client, "tools/list")
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert rpc(mcp_client, "tools/list", headers={"Authorization": "Bearer unsinn"}).status_code == 401
    assert mcp_client.get("/mcp/").status_code == 401


def test_token_without_permission_is_refused(mcp_client: TestClient, bearer: Callable[..., dict[str, str]]) -> None:
    assert rpc(mcp_client, "tools/list", headers=bearer("niemand", "openid")).status_code == 403


def test_read_only_token_cannot_submit(
    mcp_client: TestClient, bearer: Callable[..., dict[str, str]], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="southbyte_pdf.audit")
    reader = bearer("bernd", "pdf:read")
    failed, message = call(mcp_client, "submit_pdf", {"filename": "a.pdf", "content_base64": PDF}, reader)
    assert failed and "missing permission: pdf:write" in message
    assert call(mcp_client, "list_jobs", headers=reader) == (False, [])
    denied = [json.loads(r.getMessage()) for r in caplog.records if r.name == "southbyte_pdf.audit"]
    assert [(e["event"], e["subject"], e["required"], e["path"]) for e in denied] == [
        ("access.denied", "bernd", "pdf:write", "/mcp#submit_pdf")
    ]


def test_jobs_belong_to_their_owner(
    mcp_client: TestClient, bearer: Callable[..., dict[str, str]], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="southbyte_pdf.audit")
    anna = bearer("anna", "pdf:read", "pdf:write")
    bernd = bearer("bernd", "pdf:read", "pdf:write")
    chef = bearer("chef", "pdf:admin")
    job_id = submit(mcp_client, anna)
    wait_done(mcp_client, job_id, anna)
    assert mcp_client.get(f"/jobs/{job_id}", headers=anna).json()["owner"] == "anna"

    assert call(mcp_client, "list_jobs", headers=bernd) == (False, [])
    for tool, arguments in [
        ("get_job", {"job_id": job_id}),
        ("list_files", {"job_id": job_id}),
        ("read_file", {"job_id": job_id, "name": "fake.json"}),
    ]:
        # Ein fremder Job antwortet genau wie ein fehlender.
        missing = call(mcp_client, tool, {**arguments, "job_id": "gibtsnicht"}, bernd)
        assert call(mcp_client, tool, arguments, bernd) == missing
        assert missing[0] and missing[1].endswith("job not found")

    assert [job["id"] for job in call(mcp_client, "list_jobs", headers=chef)[1]] == [job_id]
    assert call(mcp_client, "read_file", {"job_id": job_id, "name": "fake.json"}, chef)[0] is False

    entries = [json.loads(r.getMessage()) for r in caplog.records if r.name == "southbyte_pdf.audit"]
    assert [(e["event"], e["subject"], e.get("via")) for e in entries if e["outcome"] == "ok"] == [
        ("job.create", "anna", "mcp"),
        ("file.download", "chef", "mcp"),
    ]
    assert sum(e.get("reason") == "not owner" and e["subject"] == "bernd" for e in entries) == 3
    log = "\n".join(r.getMessage() for r in caplog.records)
    for header in (anna, bernd, chef):
        assert header["Authorization"].split()[1] not in log


def test_start_fails_without_the_extra(web_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    import sys

    import southbyte_pdf.web.app as app_module

    monkeypatch.setenv("MCP_ENABLED", "true")
    import southbyte_pdf.web as web_package

    monkeypatch.delitem(sys.modules, "southbyte_pdf.web.mcp_server", raising=False)
    monkeypatch.delattr(web_package, "mcp_server", raising=False)
    monkeypatch.setitem(sys.modules, "mcp.server.mcpserver", None)
    with pytest.raises(RuntimeError, match="'mcp' extra is not installed"):
        importlib.reload(app_module)
    monkeypatch.delenv("MCP_ENABLED")
    monkeypatch.undo()
    importlib.reload(app_module)
