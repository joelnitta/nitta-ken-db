# nitta-ken-db

Django 6 + PostgreSQL 16 specimen database for the Nitta lab. See README.md for usage.

## Layout
- `config/` settings (all machine-specific values from env vars; see `.env.example`), urls
- `collection/` the single app
  - `models.py` Darwin Core-style field names; `TrackedModel` gives `entered_by` and timestamps
  - `permissions.py` THE record-level edit rule (`can_edit`); use it everywhere, never re-implement
  - `admin.py` data entry; `views.py`/`filters.py`/`tables.py` + `templates/collection/` browse pages
  - `cleaning.py` pure functions for legacy OpenRefine values (unit-tested in `tests/test_cleaning.py`)
  - `resources.py` bulk CSV/Excel import and export (django-import-export) with the same checks as
    hand entry; `spreadsheet.py` makes the blank templates
  - `inat.py` iNaturalist API client and linking logic
  - `labels.py` herbarium labels as PDF (ReportLab); `label_parts` holds the label text
  - `preferences.py` user preferences and the language switch; `middleware.py` applies the
    user's saved language
  - `ppg.py` PPG checklist import and name matching (`Matcher`, `find_or_create_taxon`); every
    new name from any source must go through `find_or_create_taxon`
  - `wfo.py` WFO Plant List import (non-pteridophytes, into the `WfoName` reference table) and
    DB-based lookup; a WFO name gets a `Taxon` only when used (`taxon_from_wfo`)
  - `management/commands/` `import_ppg` then `import_wfo` (run first), `import_openrefine`,
    `import_photos`, `import_inat`
- `compose.prod.yaml` + `deploy/` (Caddyfile, env.example, backup.sh): the server set-up; see README
  "Running on a server"
- `docs/nitta-lab.md` the lab's own installation (nittalab, NAS paths, OpenRefine history, photo
  library); keep lab-specific details there, not in the README or `deploy/`
- `scripts/` run on the Mac: `snapshot_openrefine.py`, `export_specimen_photos.py`
- `locale/` translations (English source, Japanese `.po`/`.mo`; see README "Languages")
- `data/`, `media/` are gitignored: they hold real collection data and images

## Commands
- `docker compose up -d` (db on 127.0.0.1:5432, web on 127.0.0.1:8000)
- `uv run pytest` (needs the db container)
- `uv run python manage.py makemigrations collection && uv run python manage.py migrate`

## Rules
- The Apple Photos library on the NAS is read-only: never write to it. Don't batch-copy photos
  without Joel's go-ahead.
- The live site runs on nittalab (https://10.19.102.39, `~/nitta-ken-db`, `compose.prod.yaml`); its
  database is the master copy. The local database is for development only. Ask before changing
  anything on the server, other than deploying pushed commits (`git pull` + `up -d --build`).
- Re-syncing iNaturalist must never overwrite specimen fields.
- PPG and WFO taxa (`ppg_id` / `wfo_id` set) are read-only; PPG is the standard for pteridophytes,
  WFO (pteridophytes excluded) for other plants; display the accepted name (`Determination.current_taxon`),
  and keep the name as written in `verbatim_name`.
- Tests use synthetic fixtures (`tests/fixtures/`), never real collection data, and no live API calls.
- Commit as work progresses.
- All user-facing text is translatable (`gettext_lazy`, `{% translate %}`), written as whole
  sentences with named placeholders; after changing any, update and compile `locale/ja`.
  Stored values (review notes, history reasons) stay in English.
