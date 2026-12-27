# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Zweck

`southbyte-pdf` verpackt [`opendataloader-pdf`](https://github.com/opendataloader-project/opendataloader-pdf)
(Apache-2.0) für die layoutbewusste Extraktion von PDFs in Markdown und strukturiertes
JSON: Bibliothek, CLI, Weboberfläche mit Job-API, dazu ein optionaler Enrichment-Lauf
gegen einen OpenAI-kompatiblen Endpunkt. Das Repository ist öffentlich.

Die Tiefe steht in `docs/` und wird hier nicht wiederholt:

- `docs/architecture.md` — Module, Job-Ablauf der Weboberfläche, Entwurfsregeln, Enrichment.
- `docs/configuration.md` — alle Umgebungsvariablen, Extras, Container-Varianten, Overlays.
- `docs/offline-ocr.md` — OCR ohne Netz: Caches vorwärmen, isolierter Lauf, Stolperstellen.

## Hausregeln

Es gelten die southbyte-Hausregeln (Skills `southbyte:southbyte-hausregeln`,
`southbyte:readme-aufbau`, `southbyte:pre-push-hygiene`). Für dieses Repository heißt das:

- **Sprache.** Kommentare, Docstrings, Commit-Nachrichten, freie Testdaten und diese Datei
  sind deutsch. `README.md`, `docs/`, `SECURITY.md` und `CONTRIBUTING.md` sind englisch,
  weil das Repository öffentlich ist. Bezeichner, CLI-Hilfetexte, API-Meldungen und die
  LLM-Prompts bleiben englisch.
- **Git.** Committen und pushen nur auf Aufforderung. Nur benannte Dateien stagen, nie
  `git add -A` oder ein Verzeichnis. Nicht triviale Arbeit bekommt einen Branch und einen
  PR. Vor jedem Push der Hygiene-Scan.
- **Version.** Die Zahl steht nur in `src/southbyte_pdf/__init__.py`; `pyproject.toml`
  liest sie von dort. Jede sachliche Änderung erhöht sie: Bugfix die dritte, neue Funktion
  die zweite Stelle. Angezeigt wird `v<version>+<commit>` in `/health`, im Seitenfuß und
  bei `--version`; der Commit kommt als Bauargument `GIT_COMMIT` ins Image.
- **Belegen.** Eine Änderung ist fertig, wenn `pytest` sie bestätigt. Ergebnisse mit der
  Ausgabe berichten, nicht mit einer Zusicherung.
- **README.** Die vier Leserfragen als Gliederung, Tiefe nach `docs/`, Kennzahlen statt
  Adjektive. Die Zeile `Built by [southbyte](https://southbyte.de).` steht nur im README-Fuß.
- **Zugangsdaten.** `.env` wird nie gelesen (`.claude/settings.json` sperrt es).
- **Keine Interna.** Keine Hostnamen, privaten Adressen, Zugangsdaten oder Namen privater
  Projekte in Code, Doku, Testdaten oder Commits.
- **Lizenz.** Apache-2.0; jede Quelldatei beginnt mit `SPDX-License-Identifier: Apache-2.0`.

## Entwurfsregeln

- **Ein Kern, viele Clients.** `convert.convert()` ist die einzige Stelle, die extrahiert.
  CLI und FastAPI-Schicht sind dünne Clients darüber — keine Extraktionslogik in die
  Webschicht kopieren.
- **Hybrid-Backend: erst A, wahlweise B.** Standard (A): CLI (`hybrid.py`) oder
  Docker-Entrypoint starten `opendataloader-pdf-hybrid`, wenn OCR verlangt ist. Abweichung
  (B): `HYBRID_URL` / `--hybrid-url` zeigt auf ein fremd verwaltetes Backend. Die
  Webschicht startet selbst nie eines.
- **`sanitize=True` überall als Voreinstellung.** Der Filter gegen Prompt-Injection ist
  eine Governance-Vorgabe. Abschalten nur ausdrücklich über `--no-sanitize` / `SANITIZE=false`.
- **Enrichment ist ein getrennter Lauf.** `convert.py` berührt kein LLM. `enrich/` liest
  das JSON und schreibt `<name>_enriched.json` daneben.
- **Kein Anbieter als Voreinstellung.** `LLMConfig.from_env` wirft `ValueError`, wenn weder
  `LLM_BASE_URL` noch ein ausdrückliches `base_url` da ist. Die Enrich-CLI löst die
  Konfiguration nur auf, wenn eine LLM-Option an ist — reines Chunking braucht keinen
  Endpunkt.
- **Der Job-Zustand ist austauschbar, die Ausführung nicht.** `JobRegistry` ist ein
  Protocol. Ein neues Feld in `Job` braucht in `Job.from_dict` eine Vorgabe, damit schon
  in Redis liegende Einträge weiter laden. Auch mit `JOB_REGISTRY=redis` läuft die Arbeit
  als `asyncio`-Task im Webprozess: Ein Neustart bewahrt den Eintrag, aber ein Job im
  Zustand `running` bleibt für immer `running`. `RedisJobRegistry` sperrt nur je Prozess.
- **Auth ist aus und wird über die Umgebung eingeschaltet.** Jede Route außer `/health`
  hängt an `require_scope(<Recht>)` und bekommt einen `Principal` zurück; neue Routen
  auch. Die Rechte sind `pdf:read`, `pdf:write`, `pdf:admin`. Ohne Auth ist der Aufrufer
  `ANONYMOUS` und darf alles. Mit `KEYCLOAK_JWKS_URL` sind Audience und Issuer Pflicht;
  fehlt eines, startet der Dienst nicht. Auch `/docs` und `/openapi.json` hängen an
  einem Recht — die eingebauten Routen von FastAPI sind abgeschaltet.
- **Ein Job gehört dem `sub`, das ihn angelegt hat.** Jede Route, die einen Job anfasst,
  holt ihn über `_job_for`: Ein fremder Job antwortet mit 404 wie ein fehlender. Jobs ohne
  Eigentümer sehen nur Admins.
- **Erst das Recht, dann der Rumpf.** Die POST-Routen lesen ihr Formular von Hand im
  Handler. `Form(...)`/`File(...)` als Parameter läse FastAPI vor den Abhängigkeiten ein,
  also auch für Aufrufer, die gleich abgewiesen werden. Das Formular steht über
  `openapi_extra` in `/openapi.json`.
- **Die Prüfspur enthält nie ein Token.** `audit.record` schreibt JSON-Zeilen auf den
  Logger `southbyte_pdf.audit`; jede neue Route, die etwas anlegt oder herausgibt, und
  jede Abweisung gehören hinein.
- **MCP ist eine zweite Tür, kein zweiter Dienst.** `web/mcp_server.py` (nur mit
  `MCP_ENABLED=true` geladen, Extra `[mcp]`) enthält keine Job-Logik: Die Werkzeuge rufen
  `submit_job`, `_job_for`, `output_files` und `output_file` aus `app.py`. Der Wächter
  `_Guard` prüft das Recht, bevor das SDK die Anfrage sieht; jedes Werkzeug holt den
  Aufrufer über `_caller(ctx, <Recht>, <Name>)`. Ein neues Werkzeug braucht das auch,
  dazu seinen Fall in `tests/test_mcp.py`. `MCPServer` entsteht nur über
  `_server_without_root_logging`, sonst richtet das SDK den Wurzel-Logger ein und die
  Prüfspur steht doppelt im Protokoll. Python 3.10 bekommt höchstens SDK 2.3, das
  `log_level=None` nicht kennt; die Funktion setzt den Wurzel-Logger dort zurück.
- **Optionale Abhängigkeiten werden in Funktionen importiert** (`jwt`, `redis.asyncio`,
  `yaml`, das ganze Paket `enrich` aus `web/app.py`). Nicht auf Modulebene heben — die
  reine Extraktions-Installation hängt daran.
- **Ein leerer Chunk mit Abbildungen, aber ohne Text ist gültige Ausgabe.** Enricher
  füllen nur Felder an `Chunk`; fehlende Felder müssen für jeden Abnehmer zulässig bleiben.

## Befehle

Eine `.venv/` ist gitignoriert und muss gegebenenfalls erst angelegt werden. `[enrich,dev]`
installiert auch die CI und genügt für alle Tests; `ocr` zieht docling und torch (mehrere
GB) und ist nur für das Hybrid-Backend nötig.

```bash
python -m venv .venv
.venv/Scripts/python.exe -m pip install -e ".[enrich,dev]"
.venv/Scripts/python.exe -m pip install -e ".[ocr,enrich,dev]"   # vollständig

.venv/Scripts/pytest.exe
.venv/Scripts/pytest.exe tests/test_convert.py::test_rag_profile_defaults

.venv/Scripts/southbyte-pdf.exe datei.pdf -o out --profile rag
.venv/Scripts/southbyte-pdf.exe scan.pdf -o out --ocr                      # startet hybrid lokal
.venv/Scripts/southbyte-pdf.exe scan.pdf -o out --ocr --hybrid-url http://hybrid:5002
.venv/Scripts/southbyte-pdf-enrich.exe out/datei.json --summarize --limit 5   # billiger Rauchtest
.venv/Scripts/uvicorn.exe southbyte_pdf.web.app:app --reload --port 8080
```

Linter und Formatter sind nicht eingerichtet; die CI führt nur `pytest -v` aus (Python
3.10 bis 3.13). Container-Befehle stehen in `docs/configuration.md`. Ein Image-Bau mit dem
Extra `ocr` ist mehrere GB groß — die Dauer vorher abstimmen.

## Tests

- Die Tests brauchen weder Java noch LLM noch Redis: `convert` und `enrich` sind ersetzt,
  Redis ist `fakeredis`, JWKS eine Attrappe. `asyncio_mode = "auto"`, asynchrone Tests
  brauchen keinen Marker.
- Die Webkonfiguration wird beim Import in Modulkonstanten gelesen. Die Fixture
  `web_client` in `tests/conftest.py` setzt deshalb die Umgebung und lädt
  `southbyte_pdf.web.app` per `importlib.reload` neu; für neue Routentests wiederverwenden.
- Die Fixture `bearer` schaltet die Auth für `web_client` ein und stellt Kopfzeilen aus:
  `bearer("anna", "pdf:read")`. `tests/test_ownership.py` prüft damit Rechte, Eigentum
  und Prüfspur; eine neue Route braucht dort ihren Fall für 401, 403 und den fremden Job.
- `tests/test_auth.py` patcht die Konstanten des Moduls `auth` mit `monkeypatch.setattr`.
  `auth` nie neu laden — das hat schon einmal Zustand zwischen Testmodulen verschleppt und
  die CI gebrochen.
- `tests/test_mcp.py` nutzt die Fixture `mcp_client`: `web_client` mit `MCP_ENABLED` und
  laufendem Lifespan (ohne ihn fehlt der Sitzungsverwalter). Die Basisadresse braucht
  einen Port (`localhost:8080`), sonst weist die Host-Prüfung des SDK die Anfrage ab.
- `enrich` wird erst in `_run_job` importiert: `southbyte_pdf.enrich.pipeline.enrich`
  patchen, keinen Namen an `app`.
- `tests/test_version.py` prüft die Kette der Versionsanzeige bis `/health` und `--version`
  und dass das Dockerfile den Stempel in die Laufzeitstufe trägt. Den Bau selbst prüft es
  nicht.

## Konventionen

- `from __future__ import annotations` in jedem Modul; Typannotationen überall.
- `dataclass` für Options- und Konfigurationsobjekte, keine losen dicts in öffentlichen APIs.
- Kommentare sind selten — Namen sollen sich selbst erklären. Kommentiert wird nur ein
  nicht offensichtliches *Warum*.
- Eine neue Umgebungsvariable gehört in `docs/configuration.md` und in `env.example`.
- Nie Beispiel-PDFs committen — `samples/*` ist gitignoriert, weil die Dateien
  urheberrechtlich geschützt sein können.
