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

## Taxonomy (PPG)

The taxonomic standard is the Pteridophyte Phylogeny Group checklist
([pteridogroup/ppg](https://github.com/pteridogroup/ppg)). Load it before importing
specimens, and again whenever a new PPG release comes out:

```sh
uv run python manage.py import_ppg                  # latest release -> data/ppg/
uv run python manage.py import_ppg --release v2.1.1 # or a given release
```

PPG names are read-only in the admin. Names that are missing from a newer release
are kept, but marked "not in current PPG". Each determination keeps the name as it
was written ("identified as") and links to a PPG name. Pages always show the
*currently accepted* PPG name, so a determination recorded under a synonym shows
under its accepted name. A name that matches no PPG name becomes a "local" taxon
flagged for review. If a later PPG release adds that name, re-running `import_ppg`
merges the local taxon into it.

**Names entered by hand** (determinations on the specimen form, and new names under
Taxa) are checked against PPG, mainly to catch misspellings:

- a PPG name is used as is; synonyms, "unchecked" names and names with homonyms are
  saved with a warning;
- a name that is not in PPG but is close to a PPG name stops the form once with
  "did you mean…" suggestions; tick "Keep this name even though it is not in PPG" to keep it;
- other names not in PPG (unpublished, comb. ined.) are saved as local names,
  flagged for review, with a warning;
- for a non-pteridophyte (seed plant, bryophyte…) tick **Not a pteridophyte**: PPG has
  no data for these, so the name is saved without any checks. Ticking it on the current
  determination also sets the specimen's "not a pteridophyte" flag, and when that flag is
  set, names on the specimen are not checked either.

Imports (OpenRefine, iNaturalist) cannot ask, so they assume that a name whose genus
is not in PPG at all is a non-pteridophyte, and flag it for review.

On a determination you can pick the name in *Taxon*, or leave Taxon empty and type
it in *Name as written* (e.g. "Asplenium cf. nidus", "Hymenophyllum sp. 2").

## Loading the OpenRefine data

```sh
uv run python manage.py import_ppg                      # needed first (see above)
uv run python scripts/snapshot_openrefine.py            # OpenRefine projects -> data/raw/*.csv
uv run python manage.py import_openrefine --owner <username> --wipe
```

Earlier determinations are recovered from the OpenRefine `edits` notes
(e.g. "changed from Thelypteris rudis to Amauropelta rudis 3/4/19"). They are
stored as non-current determinations, so the specimen page shows the history.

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
