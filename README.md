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
The browse pages are Specimens (`/`), Map (`/map/`), DNA extractions (`/dna/`) and Taxa (`/taxa/`);
lists can be filtered, sorted (missing values always last), shown 25 to 1000 rows or all at a time, and
downloaded as CSV. Every record has an "Edit in data entry" button for those allowed to edit it.

You can also run Django on the host instead of in the container
(`uv run python manage.py runserver`); both use the same database.

## Taxonomy (PPG and WFO)

Two versioned checklists are the taxonomic standard:

- **Pteridophytes:** the Pteridophyte Phylogeny Group checklist
  ([pteridogroup/ppg](https://github.com/pteridogroup/ppg)).
- **All other plants** (seed plants, bryophytes): the
  [WFO Plant List](https://wfoplantlist.org/) (World Flora Online; CC0, new release every
  June and December on [Zenodo](https://zenodo.org/records/7460932/latest)). Its
  pteridophytes are left out: PPG is used for those. PPG and WFO share the same IDs.

Load PPG first, then WFO, before importing specimens, and again whenever a new release
comes out:

```sh
uv run python manage.py import_ppg                    # latest PPG release -> data/ppg/
uv run python manage.py import_wfo                    # latest WFO release -> data/wfo/ (~120 MB zip)
uv run python manage.py import_ppg --release v2.1.1   # or a given release
uv run python manage.py import_wfo --release 2026-06
```

The WFO names (about 1.6 million) go into a reference table (about 640 MB in
PostgreSQL); a WFO name becomes a taxon only once it is used. The import takes well
under a minute.

PPG and WFO names are read-only in the admin. Names missing from a newer release are
kept, but marked "not in the current release". Each determination keeps the name as it
was written ("identified as") and links to a taxon. Pages always show the *currently
accepted* name, so a determination recorded under a synonym shows under its accepted
name. A name in neither list becomes a "local" taxon flagged for review. If a later
release adds that name, re-running `import_ppg` or `import_wfo` merges the local taxon
into it.

**Names entered by hand** (determinations on the specimen form, and new names under
Taxa) are looked up in PPG, then WFO, mainly to catch misspellings:

- a name in either list is used as is; synonyms, "unchecked" names and names with
  homonyms are saved with a warning;
- a name in neither list but close to a PPG or WFO name stops the form once with
  "did you mean…" suggestions. A "Keep this name even though it is not in PPG or WFO"
  box then appears; tick it to keep the name as typed;
- other names in neither list (unpublished, comb. ined.) are saved as local names,
  flagged for review, with a warning.

On a determination you can pick the name in *Taxon* (names already in use), or leave
Taxon empty and type it in *Name as written* (e.g. "Asplenium cf. nidus",
"Hymenophyllum sp. 2", "Clethra mexicana").

Whether a name is a pteridophyte is not asked: WFO names are non-pteridophytes, and
for a local name it is guessed from its genus (in PPG, or in WFO).

## Previous / next in browse mode

A specimen's page has **Previous** and **Next** buttons and **Back to list**. They follow
the specimen list (or map) you opened it from, with its filters and sort, as `?list=...` in
the page address. Opened any other way, they step through the whole collection.

## Data entry, one specimen at a time

**Previous** and **Next** on a specimen's data-entry page step through the specimen list
you opened it from, with its filters, search and sort ("3 of 272"). If the form has
unsaved changes, the browser asks before leaving it.

**Save and add next (copy shared fields)** saves the specimen and opens a blank one with
the collector, other collectors, date, country to locality, coordinates, elevation, life
stage and herbaria copied, and the next collection number (4145 → 4146, 94/059 → 94/060).
Notes, habit, field notes and determinations are never copied. The copied fields are
highlighted, and the new specimen saves only after ticking *I have checked the copied
values and the collection number*. The list of fields is `CARRY_OVER_FIELDS` in
`collection/admin.py`.

## Bulk data entry (CSV or Excel)

Data entry → Specimens (or DNA extractions) → **Import**, also linked from the browse lists as
"Import from spreadsheet". Download the blank Excel template there (it has a Help sheet and a list
of People), fill in one row per record, and upload it. Nothing is saved until you have seen a
preview and pressed *Confirm import*; a file with any invalid row is held back with every problem
listed by row and column.

Specimen rows get the same checks as hand entry: the `name` column is looked up in PPG and WFO
(a likely misspelling stops the row unless `keep_name` is `yes`), the collector must already be
under People, collector + number must not already exist, dates must be real and not in the future,
and coordinates must be in range. Synonyms, names in neither list and coordinates outside the
country are imported but marked *needs review*. DNA rows name their specimen by label
(`Nitta 4466`). To correct existing records in bulk, export them, edit the file, and import it
again with the `id` column kept. The checks live in `collection/resources.py`.

## Herbarium labels

**Print labels** on the specimen list makes a PDF of labels for every specimen the
current filters match (all pages, up to 5,000). **Print label** on a specimen's page
makes one; the page also shows a preview of that label, made from the same text. In data entry, tick specimens on the specimen list and choose the action
*Print herbarium labels (PDF)*.

Labels are in English, in field-book order (collector, then number), eight to an A4
page in a fixed 2 × 4 grid (about 97 × 70 mm each). The cut lines run right across the
page and are in the same place on every page, so a stack can be cut together. The rare
label too long for its cell is printed slightly smaller. They show the accepted name and its
determination, locality, coordinates and elevation, habit and field notes, notes,
collector and date, and DNA numbers and herbaria. *Internal notes* never appear, and
photo numbers in notes ("Images: 2464, 2466", "pic 2288", "no field pic") are left out.
For a line at the foot of every label, set `LABEL_INSTITUTION` in `.env`, e.g.
`LABEL_INSTITUTION=Herbarium of the Nitta Lab`. Japanese and Chinese text uses the
PDF viewer's built-in fonts, so it shows in Preview and Acrobat without extra font files.

## Loading the OpenRefine data

```sh
uv run python manage.py import_ppg && uv run python manage.py import_wfo   # needed first (see above)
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

A photo record is matched to the library photo with the same file name whose title names the
specimen, or else whose date is nearest the collection date, within `--max-gap` days (default 7;
photos taken in the lab can be a week or more after collection). Each imported image gets a
*photo match* status:
- **Matched with high confidence:** the title names the specimen, or the photo was taken
  within 2 days of collection and no other photo with that name is close.
- **Match not checked:** every other match. These show "match not checked" on the specimen page.

To review them, open *Data entry → Photos*, filter by *photo match: Match not checked*, and
compare each thumbnail with the specimen and the days after collection. Select rows and use the
*Action:* menu:
- **Confirm the photo match** if the image shows that specimen.
- **Wrong match: remove the image** if it does not. The image file stays in the media folder,
  History keeps it, and later imports never attach it to that record again.

To work specimen by specimen instead, open *Data entry → Specimens* and use the *photo match*
filter: *Some photos not checked*, *All photos high confidence or confirmed*, *Some photos
marked as a wrong match* (these need a photo attached by hand) or *Photo records without an
image*. The specimen form shows each photo's thumbnail.

On the server, copy the manifest and exported files to the NAS, take a backup, then run the
import in a one-off container that can read them:

```sh
# on the Mac
rsync -a --exclude '.osxphotos_export.db*' data/photo_export/manifest.csv data/photo_export/files \
    nittalab:/mnt/jnitta/nkdb/photo_export/
# on the server, in ~/nitta-ken-db
deploy/backup.sh
docker compose -f compose.prod.yaml run --rm -v /mnt/jnitta/nkdb/photo_export:/import:ro web \
    python manage.py import_photos --manifest /import/manifest.csv --dir /import/files --use-edited
```

## iNaturalist

Open *Data entry → iNaturalist observations → Sync from iNaturalist*, or:

```sh
uv run python manage.py import_inat --user <inat_login> --as <username>
```

Observations are linked to specimens automatically when their collector-number
observation field (set `INAT_COLLECTOR_NUMBER_FIELDS`; default
"Collector's number", "Collection number", "Voucher Number") matches exactly one
specimen the user may edit.

To make specimens from observations by hand, use either of these:
- **One observation:** on its page, click **Create specimen from this observation**.
- **Several observations:** select them in the list, then choose the action
  *Create specimens from selected observations*.

On the page of an observation that is linked to a specimen, **Update specimen from this
observation…** opens a comparison of the specimen's values with iNaturalist's:
- **Fields:** date, coordinates, country/region, locality and field notes. Rows that differ
  are highlighted, and only the rows you tick are overwritten. A field is never blanked when
  iNaturalist has nothing for it.
- **Determination:** iNaturalist's name can be added as the current determination; earlier
  determinations are kept.
- **Photos:** photos not yet attached can be downloaded.

The page warns before overwriting, and the specimen's History keeps the old values.

Without a login, iNaturalist returns only public data, so observations with obscured
coordinates come in with the obscured location. To get the true location of your own
observations:
1. Log in to iNaturalist and open <https://www.inaturalist.org/users/api_token>.
2. Paste what that page shows into *API token* on the sync page, or run
   `INAT_API_TOKEN=<token> uv run python manage.py import_inat --as <username>`.

The token is valid for 24 hours and is not stored. A sync with a token fetches all of your
observations. Each observation page has a *Coordinates* line, and the list has a filter
for it:
- *exact, public on iNaturalist*;
- *exact, fetched with an API token*;
- *obscured*.

Later syncs without a token keep an exact location once it has been fetched. The page also
shows iNaturalist's geoprivacy as recorded there: the observer's setting, and the taxon
geoprivacy that iNaturalist sets for threatened taxa.

Specimens are never changed by a sync. If a linked specimen has no coordinates, the
observation lists it under "Differences from specimen". Use **Update specimen from this
observation…** to copy the true location in. A specimen created from such an observation gets the true coordinates, with a
review note to take care when sharing them.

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

## Light and dark mode

The sun / moon button in the top bar switches between light and dark. Until it is first
clicked, the site follows the computer's setting. The choice is kept in the browser and
covers both the browse pages and data entry (`collection/static/collection/theme.js`).

## Reporting problems

Every page has a small link at the bottom, *Report a problem or suggest a change*, that
opens a new GitHub issue with the page's address filled in. Set `ISSUES_URL` in `.env` to
send it elsewhere, or to an empty value to hide it.

## Languages

The site is in English and Japanese. The button in the top bar switches language, and
logged-in users can set a preferred language under their name → Preferences. Order of
precedence: the user's preference, then the button (a cookie), then the browser's language.
Data (localities, notes, names) is never translated. CSV exports always use English
column names.

Translations are in `locale/<code>/LC_MESSAGES/django.po`; the compiled `.mo` files
are committed. After changing any text in the code or templates:

```sh
uv run python manage.py makemessages -l ja
# translate the new or changed entries in locale/ja/LC_MESSAGES/django.po
uv run python manage.py compilemessages -l ja --ignore=.venv
```

To add a language, e.g. Spanish: add `("es", "Español")` to `LANGUAGES` in
`config/settings.py`, run `makemessages -l es`, translate the new `.po` file and
compile it. `tests/test_i18n.py` fails while any entry is untranslated or uncompiled.

## Running on the server (nittalab)

On the server the site runs with `compose.prod.yaml`, which has three containers:
- **db:** Postgres 16.
- **web:** Django with gunicorn. It applies migrations at start.
- **caddy:** the web server on ports 80/443. It serves photos only to logged-in users.

Settings and secrets are in `.env` in the repository folder on the server (template:
`deploy/env.example`; never committed). The database files are in `NKDB_DATA`
(`/home/jnitta/nkdb-data`, a local disk, since Postgres must not run on a network share).
Photos (`NKDB_MEDIA`) and nightly backups (`NKDB_BACKUPS`) are on the lab NAS under
`/mnt/jnitta/nkdb/`. Every server account can read the NAS share.

The repository is at `/home/jnitta/nitta-ken-db`.

First set-up:

```sh
git clone git@github.com:joelnitta/nitta-ken-db.git && cd nitta-ken-db
cp deploy/env.example .env      # fill in the secrets
docker compose -f compose.prod.yaml up -d db
```

Moving the database from a Mac (the copy you restore becomes the master copy, so stop editing
the old one first):

```sh
# on the Mac
docker compose exec -T db pg_dump -U nkdb -Fc nkdb > nkdb.dump
scp nkdb.dump nittalab:/mnt/jnitta/nkdb/backups/
rsync -rt media/ nittalab:/mnt/jnitta/nkdb/media/
# on the server, with only db running (the database must be empty)
docker compose -f compose.prod.yaml exec -T db pg_restore -U nkdb -d nkdb --no-owner --exit-on-error < /mnt/jnitta/nkdb/backups/nkdb.dump
docker compose -f compose.prod.yaml up -d --build
```

Updating after new commits:

```sh
git pull && docker compose -f compose.prod.yaml up -d --build
```

- **Logs:** `docker compose -f compose.prod.yaml logs -f web`.
- **New users:** add them in the admin (Users), or run
  `docker compose -f compose.prod.yaml exec web python manage.py createsuperuser`.
- **Backups:** `deploy/backup.sh` dumps the database to `NKDB_BACKUPS` and keeps 30 days. It runs
  nightly from cron.
- **Restoring a backup:** use the `pg_restore` line above, after recreating the empty database:
  `docker compose -f compose.prod.yaml exec -T db psql -U nkdb -d postgres -c "drop database nkdb" -c "create database nkdb owner nkdb"`.
  Stop `web` first.

The site is at <https://10.19.102.39>. Caddy serves HTTPS with a certificate from its own
internal authority, because the server has no DNS name. Browsers warn about it until that
authority is trusted (see "Trusting the certificate" below).

For plain HTTP, set `SITE_ADDRESS=:80` and `DJANGO_HTTPS=false`, and use `http://` in
`DJANGO_CSRF_TRUSTED_ORIGINS`.

### Trusting the certificate

Caddy's root certificate is valid for 10 years. Each computer that trusts it opens the site without a warning.
The certificate is kept in the `caddy_data` Docker volume. Removing that volume (`down -v`) makes a new
root certificate, which then has to be trusted again.
Get the file from the server:

```sh
ssh nittalab 'cd nitta-ken-db && docker compose -f compose.prod.yaml exec -T caddy cat /data/caddy/pki/authorities/local/root.crt' > nittalab-root.crt
```

Then install it:
- **macOS:** double-click the file, open it in Keychain Access, and set "When using this
  certificate" to "Always Trust".
- **Windows:** double-click the file, choose "Install Certificate", and put it in "Trusted Root
  Certification Authorities".

Firefox keeps its own list: Settings, then Certificates, then Import.

## Tests

```sh
docker compose up -d db
uv run pytest
```
