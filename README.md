# nitta-ken-db

Specimen collection database for the Nitta lab: Django + PostgreSQL, with a
browser interface for entering and browsing specimens, determinations, photos,
DNA extractions and iNaturalist observations.

## Quick start (local)

Needs Docker and [uv](https://docs.astral.sh/uv/).

```sh
docker compose up -d                      # Postgres on localhost:5432, site on localhost:8000
uv sync                                   # Python environment for running commands on the host
uv run python manage.py migrate
uv run python manage.py createsuperuser
```

Open <http://localhost:8000> to browse, and <http://localhost:8000/admin/> to enter data.

You can also run Django on the host instead of in the container
(`uv run python manage.py runserver`); both use the same database.

## Loading the OpenRefine data

```sh
uv run python scripts/snapshot_openrefine.py            # OpenRefine projects -> data/raw/*.csv
uv run python manage.py import_openrefine --owner <username> --wipe
```

The import writes `data/import_report.csv`. Rows with `needs_review = yes` need a
person to check them. The same notes appear on each specimen ("needs review"
filter in the admin and the browse page).

`--wipe` deletes all collection data first, so the import can be repeated until
the OpenRefine projects are retired.

## Photos

The original images are in the Apple Photos library on the NAS
(`/Volumes/joel/Nitta_Specimens.photoslibrary`), which is never modified.

```sh
# 1. Match photo records to library photos (dry run: writes reports, copies nothing)
uv run python scripts/export_specimen_photos.py
#    Review data/photo_export/manifest.csv, photo_report.csv, candidate_photos.csv
# 2. Export the matched originals (try one genus first with --genus)
uv run python scripts/export_specimen_photos.py --export
# 3. Attach them to the photo records
uv run python manage.py import_photos --manifest data/photo_export/manifest.csv \
    --dir data/photo_export/files --dry-run
```

## iNaturalist

In the admin, open *iNaturalist observations → Sync from iNaturalist*, or:

```sh
uv run python manage.py import_inat --user <inat_login> --as <username>
```

Observations are linked to specimens automatically when their collector-number
observation field (set `INAT_COLLECTOR_NUMBER_FIELDS`; default
"Collector's number", "Collection number", "Voucher Number") matches exactly one
specimen the user may edit. Otherwise select observations and use the action
*Create specimens from selected observations*.

## Users and permissions

- **Admin** group: may edit everything and manage user accounts.
- **Lab member** group: may view everything and add records, and may edit or delete
  - records they entered,
  - records where they are listed under *editors* (Access section of a specimen,
    or the bulk action *Grant edit access to a user…* on the specimen list),
  - everything, if their user account has the permission
    *Can edit and delete all records* (on their user page in the admin).

To add a student: Admin → Users → Add user, then tick **Staff status** (needed to
use the data-entry pages) and add them to the **Lab member** group.

Every change is recorded (History button on any record) and can be reverted.

## Tests

```sh
docker compose up -d db
uv run pytest
```
