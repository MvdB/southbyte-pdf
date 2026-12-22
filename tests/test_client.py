# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import json
from pathlib import Path

import pytest

from southbyte_pdf.enrich import cli as enrich_cli
from southbyte_pdf.enrich.client import LLMConfig


def test_from_env_raises_when_base_url_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    with pytest.raises(ValueError, match="LLM_BASE_URL"):
        LLMConfig.from_env()


def test_from_env_raises_when_base_url_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_BASE_URL", "")
    with pytest.raises(ValueError, match="LLM_BASE_URL"):
        LLMConfig.from_env()


def test_from_env_reads_base_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_BASE_URL", "http://gateway.invalid/v1")
    assert LLMConfig.from_env().base_url == "http://gateway.invalid/v1"


def test_explicit_base_url_wins_and_needs_no_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    assert LLMConfig.from_env(base_url="http://local.invalid/v1").base_url == "http://local.invalid/v1"
    monkeypatch.setenv("LLM_BASE_URL", "http://gateway.invalid/v1")
    assert LLMConfig.from_env(base_url="http://local.invalid/v1").base_url == "http://local.invalid/v1"


def test_cli_chunk_only_run_needs_no_endpoint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    src = tmp_path / "doc.json"
    src.write_text(json.dumps({"kids": []}), encoding="utf-8")
    assert enrich_cli.main([str(src)]) == 0
    assert (tmp_path / "doc_enriched.json").is_file()


def test_cli_llm_run_without_endpoint_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    src = tmp_path / "doc.json"
    src.write_text(json.dumps({"kids": []}), encoding="utf-8")
    with pytest.raises(ValueError, match="LLM_BASE_URL"):
        enrich_cli.main([str(src), "--summarize"])
