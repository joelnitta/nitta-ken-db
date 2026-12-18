# The Nitta Lab's installation

This page describes how the Nitta Lab runs nitta-ken-db: its server, storage, data history
and photo library. Other installations can skip it; the general instructions are in the
[README](../README.md).

Lab members: for how to use the site, see the lab wiki page "How to use the specimen
database" (標本データベースの使い方).

## The live site

- **Server:** `nittalab`, on the Chiba University network. The site opens only when connected
  to the university VPN.
- **Address:** <https://10.19.102.39>. It has no DNS name, so Caddy uses its internal
  certificate authority (see "Trusting the certificate" in the README; get the certificate
  with `ssh nittalab`).
- **Repository on the server:** `/home/jnitta/nitta-ken-db` (`~/nitta-ken-db` for jnitta).
- **The server's database is the master copy.** Databases on other computers are for
  development only.

### Storage

| What | Where | Setting in `.env` |
|---|---|---|
| Database files | `/home/jnitta/nkdb-data/pgdata` (local disk) | `NKDB_DATA=/home/jnitta/nkdb-data` |
| Photos | `/mnt/jnitta/nkdb/media` (lab NAS) | `NKDB_MEDIA=/mnt/jnitta/nkdb/media` |
| Nightly backups | `/mnt/jnitta/nkdb/backups` (lab NAS) | `NKDB_BACKUPS=/mnt/jnitta/nkdb/backups` |

The lab NAS (Synology, `192.168.100.2:/volume1/synology`) is mounted on the server at `/mnt`
over NFS. It maps every user to the same owner, so every server account can read it.
Postgres must not run on the NAS, so the database stays on the local disk.

The rest of the lab's `.env` (secrets left out):

```sh
DJANGO_ALLOWED_HOSTS=10.19.102.39
DJANGO_CSRF_TRUSTED_ORIGINS=https://10.19.102.39
SITE_ADDRESS=10.19.102.39
DJANGO_HTTPS=true
```

### Backups

`deploy/backup.sh` runs nightly from jnitta's crontab:

```
15 2 * * * /home/jnitta/nitta-ken-db/deploy/backup.sh >> /home/jnitta/nkdb-data/backup.log 2>&1
```

Take a backup by hand (`deploy/backup.sh`) before any bulk change to the data.

### Moving the database from the Mac (done on 2026-12-18)

```sh
# on the Mac
docker compose exec -T db pg_dump -U nkdb -Fc nkdb > nkdb.dump
scp nkdb.dump nittalab:/mnt/jnitta/nkdb/backups/
rsync -rt media/ nittalab:/mnt/jnitta/nkdb/media/
# on the server, with only db running (the database must be empty)
docker compose -f compose.prod.yaml exec -T db pg_restore -U nkdb -d nkdb --no-owner --exit-on-error < /mnt/jnitta/nkdb/backups/nkdb.dump
docker compose -f compose.prod.yaml up -d --build
```

## Loading the OpenRefine data

Before this database, the collection was kept in four OpenRefine projects (specimens, photos,
DNA accessions and taxonomy) in `~/Dropbox/OpenRefine`. They were loaded like this:

```sh
uv run python manage.py import_ppg && uv run python manage.py import_wfo   # needed first
uv run python scripts/snapshot_openrefine.py            # OpenRefine projects -> data/raw/*.csv
uv run python manage.py import_openrefine --owner <username> --wipe
```

Earlier determinations are recovered from the OpenRefine `edits` notes
(e.g. "changed from Thelypteris rudis to Amauropelta rudis 3/4/19"). They are
stored as non-current determinations, so the specimen page shows the history.

The import writes `data/import_report.csv`. Rows with `needs_review = yes` need a
person to check them. The same notes appear on each specimen ("needs review"
filter in data entry and on the browse page).

`--wipe` deletes all collection data first. Never run it against the live database.

## Photos from the Apple Photos library

The original specimen photos are in the Apple Photos library on Joel's NAS
(`/Volumes/joel/Nitta_Specimens.photoslibrary`), which is never modified. The export runs on
the Mac with that NAS mounted.

```sh
# 1. Match photo records to library photos (dry run: writes reports, copies nothing)
uv run python scripts/export_specimen_photos.py --max-gap 14
#    Review data/photo_export/manifest.csv, photo_report.csv, candidate_photos.csv
# 2. Export the matched originals (try one genus first with --genus)
uv run python scripts/export_specimen_photos.py --max-gap 14 --export
# 3. Copy the manifest and files to the NAS on the server
rsync -a --exclude '.osxphotos_export.db*' data/photo_export/manifest.csv data/photo_export/files \
    nittalab:/mnt/jnitta/nkdb/photo_export/
# 4. On the server, in ~/nitta-ken-db: back up, then attach them (try --dry-run first)
deploy/backup.sh
docker compose -f compose.prod.yaml run --rm -v /mnt/jnitta/nkdb/photo_export:/import:ro web \
    python manage.py import_photos --manifest /import/manifest.csv --dir /import/files --use-edited
```

A photo record is matched to the library photo with the same file name whose title names the
specimen, or else whose date is nearest the collection date, within `--max-gap` days. Photos
taken in the lab can be a week or more after collection, so the lab uses 14 days. Each image
gets a *photo match* status, to be reviewed as described under "Photos" in the README.

On 2026-12-18, 5,413 of the 5,504 photo records were matched (4,590 with high confidence,
823 not checked) and imported. The other 91 are listed in `data/photo_export/photo_report.csv`
on the Mac. `candidate_photos.csv` lists 2,395 library photos titled with a specimen number
that no photo record points to; they have not been imported.
