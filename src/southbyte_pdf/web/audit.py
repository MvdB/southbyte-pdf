# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone
from typing import Any

LOGGER_NAME = "southbyte_pdf.audit"

_logger = logging.getLogger(LOGGER_NAME)
_logger.setLevel(logging.INFO)

# uvicorn richtet nur seine eigenen Logger ein; ohne Handler gingen INFO-Zeilen verloren.
# Hat der Betreiber das Logging selbst eingerichtet (Handler am Wurzel-Logger), läuft die
# Zeile dorthin und hier wird nichts doppelt geschrieben.
if not _logger.handlers and not logging.getLogger().handlers:
    _handler = logging.StreamHandler(sys.stderr)
    _handler.setFormatter(logging.Formatter("%(message)s"))
    _logger.addHandler(_handler)


MAX_SEGMENT = 64


def safe_path(path: str) -> str:
    """Der Anfragepfad für die Prüfspur, ohne überlange Abschnitte.

    Wer ein Token versehentlich in die Adresse statt in die Kopfzeile schreibt, soll es
    nicht in der Prüfspur wiederfinden. Job-Kennungen haben 32 Zeichen, ein JWT hunderte.
    """
    parts = [part if len(part) <= MAX_SEGMENT else "<redacted>" for part in path.split("/")[:12]]
    return "/".join(parts)


def record(
    event: str,
    *,
    subject: str | None,
    client: str | None = None,
    outcome: str = "ok",
    **fields: Any,
) -> None:
    """Schreibt eine Prüfspur-Zeile als JSON.

    JSON mit `ensure_ascii` maskiert Zeilenumbrüche und Steuerzeichen: Ein Dateiname oder
    ein `sub` aus dem Token kann keine zweite, gefälschte Zeile einschleusen. Tokens und
    Dateiinhalte gehören nie in `fields`.
    """
    entry: dict[str, Any] = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "event": event,
        "outcome": outcome,
        "subject": subject,
        "client": client,
    }
    entry.update(fields)
    _logger.info(json.dumps(entry, ensure_ascii=True, default=str))
