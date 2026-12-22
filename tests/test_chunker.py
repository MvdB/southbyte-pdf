# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import json
from pathlib import Path

from southbyte_pdf.enrich.chunker import chunk_document


def _write_doc(tmp_path: Path, kids: list[dict]) -> Path:
    doc = {"file name": "t.pdf", "number of pages": 3, "kids": kids}
    p = tmp_path / "t.json"
    p.write_text(json.dumps(doc), encoding="utf-8")
    return p


def test_heading_boundary_creates_new_chunk(tmp_path: Path) -> None:
    p = _write_doc(tmp_path, [
        {"type": "heading", "id": 1, "heading level": 1, "page number": 1, "content": "Kapitel 1"},
        {"type": "paragraph", "id": 2, "page number": 1, "content": "Erster Absatz von Kapitel 1."},
        {"type": "heading", "id": 3, "heading level": 1, "page number": 2, "content": "Kapitel 2"},
        {"type": "paragraph", "id": 4, "page number": 2, "content": "Erster Absatz von Kapitel 2."},
    ])
    chunks = chunk_document(p)
    assert len(chunks) == 2
    assert chunks[0].heading_path == ["Kapitel 1"]
    assert "Erster Absatz von Kapitel 1" in chunks[0].text
    assert chunks[1].heading_path == ["Kapitel 2"]
    assert chunks[0].page_start == 1


def test_heading_stack_pops_same_or_lower_level(tmp_path: Path) -> None:
    p = _write_doc(tmp_path, [
        {"type": "heading", "id": 1, "heading level": 1, "page number": 1, "content": "Kap 1"},
        {"type": "heading", "id": 2, "heading level": 2, "page number": 1, "content": "Abschn 1.1"},
        {"type": "paragraph", "id": 3, "page number": 1, "content": "Text A"},
        {"type": "heading", "id": 4, "heading level": 2, "page number": 2, "content": "Abschn 1.2"},
        {"type": "paragraph", "id": 5, "page number": 2, "content": "Text B"},
    ])
    chunks = chunk_document(p)
    assert [c.heading_path for c in chunks] == [["Kap 1", "Abschn 1.1"], ["Kap 1", "Abschn 1.2"]]


def test_footer_and_header_stripped_by_default(tmp_path: Path) -> None:
    p = _write_doc(tmp_path, [
        {"type": "footer", "id": 1, "page number": 1, "kids": [
            {"type": "heading", "id": 2, "page number": 1, "heading level": 14, "content": "Wasserzeichen-Rauschen"}
        ]},
        {"type": "paragraph", "id": 3, "page number": 1, "content": "Echter Inhalt"},
    ])
    chunks = chunk_document(p)
    assert len(chunks) == 1
    assert "Wasserzeichen" not in chunks[0].text
    assert "Echter Inhalt" in chunks[0].text


def test_image_becomes_figure_ref(tmp_path: Path) -> None:
    p = _write_doc(tmp_path, [
        {"type": "heading", "id": 1, "heading level": 1, "page number": 1, "content": "Abbildungen"},
        {"type": "paragraph", "id": 2, "page number": 1, "content": "Vor der Abbildung."},
        {"type": "image", "id": 3, "page number": 1, "source": "test_images/img1.png"},
        {"type": "caption", "id": 4, "page number": 1, "content": "Abbildung 1. Ein Beispiel."},
    ])
    chunks = chunk_document(p)
    assert len(chunks) == 1
    assert len(chunks[0].figures) == 1
    assert chunks[0].figures[0].source == "test_images/img1.png"
    # Die Bildunterschrift bleibt im Chunk-Text, damit die Suche sie mit der Abbildung findet
    assert "Abbildung 1" in chunks[0].text


def test_target_size_triggers_split(tmp_path: Path) -> None:
    kids = [
        {"type": "paragraph", "id": i, "page number": 1, "content": f"Absatz {i}: " + "lorem " * 20}
        for i in range(10)
    ]
    p = _write_doc(tmp_path, kids)
    chunks = chunk_document(p, target_chars=200)
    assert len(chunks) > 1


def test_table_cells_are_linearized(tmp_path: Path) -> None:
    p = _write_doc(tmp_path, [
        {"type": "paragraph", "id": 1, "page number": 1, "content": "Vor der Tabelle."},
        {"type": "table", "id": 2, "page number": 1, "rows": [
            {"type": "table row", "row number": 1, "cells": [
                {"type": "table cell", "kids": [{"type": "paragraph", "id": 3, "content": "Zelle A"}]},
                {"type": "table cell", "kids": [{"type": "paragraph", "id": 4, "content": "Zelle B"}]},
            ]},
        ]},
    ])
    chunks = chunk_document(p)
    assert len(chunks) == 1
    assert "Zelle A" in chunks[0].text and "Zelle B" in chunks[0].text


def test_list_items_with_content_or_kids(tmp_path: Path) -> None:
    p = _write_doc(tmp_path, [
        {"type": "list", "id": 1, "page number": 1, "list items": [
            {"type": "list item", "id": 2, "page number": 1, "content": "Punkt eins"},
            {"type": "list item", "id": 3, "page number": 1, "kids": [
                {"type": "paragraph", "id": 4, "page number": 1, "content": "Text zu Punkt zwei"},
            ]},
        ]},
    ])
    chunks = chunk_document(p)
    assert len(chunks) == 1
    assert "Punkt eins" in chunks[0].text
    assert "Text zu Punkt zwei" in chunks[0].text
