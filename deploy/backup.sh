#!/bin/sh
# Nightly database dump on the server; keeps 30 days. Run from cron, e.g.
#   15 2 * * * /home/jnitta/nitta-ken-db/deploy/backup.sh >> /home/jnitta/nkdb-data/backups/backup.log 2>&1
set -eu
cd "$(dirname "$0")/.."
NKDB_DATA=$(sed -n 's/^NKDB_DATA=//p' .env)
dest="$NKDB_DATA/backups"
mkdir -p "$dest"
file="$dest/nkdb-$(date +%Y%m%d-%H%M).dump"
docker compose -f compose.prod.yaml exec -T db pg_dump -U nkdb -Fc nkdb > "$file.part"
mv "$file.part" "$file"
find "$dest" -name 'nkdb-*.dump' -mtime +30 -delete
echo "$(date '+%F %T') backed up to $file ($(du -h "$file" | cut -f1))"
