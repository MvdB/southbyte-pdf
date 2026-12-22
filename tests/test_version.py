# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import southbyte_pdf
from southbyte_pdf import cli
from southbyte_pdf.enrich import cli as enrich_cli

ROOT = Path(__file__).resolve().parent.parent


def test_blank_version_without_build_stamp(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GIT_COMMIT", raising=False)
    assert southbyte_pdf.version_display() == f"v{southbyte_pdf.__version__}"


def test_empty_stamp_counts_as_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_COMMIT", "  ")
    assert southbyte_pdf.version_display() == f"v{southbyte_pdf.__version__}"


def test_build_stamp_is_appended_and_cut_to_seven(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_COMMIT", "9d4f8281c0ffee")
    assert southbyte_pdf.version_display() == f"v{southbyte_pdf.__version__}+9d4f828"


def test_version_is_kept_in_exactly_one_place() -> None:
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'dynamic = ["version"]' in pyproject
    assert 'path = "src/southbyte_pdf/__init__.py"' in pyproject
    # Keine zweite, literal gepflegte Versionszeile im Projektkopf.
    assert not re.search(r'^version\s*=', pyproject, flags=re.MULTILINE)


def test_dockerfile_carries_the_stamp_into_the_runtime_stage() -> None:
    dockerfile = (ROOT / "docker" / "Dockerfile").read_text(encoding="utf-8")
    runtime = dockerfile.split(" AS runtime", 1)[1]
    assert "ARG GIT_COMMIT" in runtime
    assert "GIT_COMMIT=${GIT_COMMIT}" in runtime


def test_health_and_page_show_the_stamp(web_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_COMMIT", "abc1234")
    expected = f"v{southbyte_pdf.__version__}+abc1234"
    assert web_client.get("/health").json() == {"status": "ok", "version": expected}
    assert expected in web_client.get("/").text


@pytest.mark.parametrize("module, prog", [(cli, "southbyte-pdf"), (enrich_cli, "southbyte-pdf-enrich")])
def test_cli_prints_version(module, prog: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("GIT_COMMIT", "abc1234")
    with pytest.raises(SystemExit) as exit_info:
        module.main(["--version"])
    assert exit_info.value.code == 0
    assert capsys.readouterr().out.strip() == f"{prog} v{southbyte_pdf.__version__}+abc1234"
