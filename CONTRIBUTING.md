# Contributing

Thanks for considering a contribution.

## Dev setup

```bash
python -m venv .venv
.venv/Scripts/activate         # Linux/macOS: source .venv/bin/activate
pip install -e ".[enrich,dev]"
```

Java ≥ 11 must be on `PATH` to actually run `convert`. The tests need neither Java nor an LLM nor Redis. Add the `ocr` extra only if you work on the OCR path; it pulls docling and torch.

## Tests

```bash
pytest
```

The tests cover the profile mapping, the chunker, the enrichers, the job registries, authentication, the web routes and the version display. If you touch the FastAPI layer, reuse the `web_client` fixture in `tests/conftest.py`; it replaces `convert` and `enrich` so that no test starts Java or calls an endpoint.

Integration tests against a real PDF are welcome, but do not commit the PDF itself: `samples/*` is `.gitignore`d to avoid inadvertently publishing copyrighted material. Link to the asset from the PR description or host it alongside the PR checks.

## Code conventions

- `from __future__ import annotations` in every module; type hints everywhere.
- Dataclasses (not free-floating dicts) for public option/config objects.
- **One core `convert()` — CLI and web are thin clients over it.** Do not duplicate extraction logic into the web or Docker layers.
- `sanitize=True` is a governance default, not an ergonomic one. Do not silently flip it.
- Comments are scarce. Only annotate non-obvious *why* (hidden constraints, subtle invariants, workarounds).
- Comments, docstrings and commit messages are German; `README.md` and `docs/` are English. Identifiers, CLI help and API messages stay English.
- Every source file starts with `SPDX-License-Identifier: Apache-2.0`.
- The version lives only in `src/southbyte_pdf/__init__.py`. A fix raises the third digit, a new feature the second.

See [docs/architecture.md](docs/architecture.md) for the architecture and the design rules that guide review.

## PR flow

1. Fork and branch from `main`.
2. Focused commits with messages that explain *why* rather than repeating the diff.
3. Open a PR; keep the description short but include reasoning for non-obvious choices.
4. Ensure `pytest` is green.
