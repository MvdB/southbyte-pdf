# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import os

from .convert import ConvertOptions, convert

# Die einzige Stelle, an der die Versionsnummer steht; pyproject.toml liest sie von hier.
__version__ = "0.2.0"

__all__ = ["ConvertOptions", "__version__", "convert", "version_display"]


def version_display() -> str:
    """Version für die Anzeige: `v0.2.0+9d4f828` mit Bau-Stempel, sonst die blanke `v0.2.0`."""
    commit = os.environ.get("GIT_COMMIT", "").strip()
    return f"v{__version__}+{commit[:7]}" if commit else f"v{__version__}"
