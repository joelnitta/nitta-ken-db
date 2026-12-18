#!/bin/sh
# Nightly database dump on the server, to NKDB_BACKUPS (default NKDB_DATA/backups);
# keeps 30 days. Run from cron, e.g.
#   15 2 * * * /home/jnitta/nitta-ken-db/deploy/backup.sh >> /home/jnitta/nkdb-data/backup.log 2>&1
set -eu
cd "$(dirname "$0")/.."
NKDB_DATA=$(sed -n 's/^NKDB_DATA=//p' .env)
dest=$(sed -n 's/^NKDB_BACKUPS=//p' .env)
dest=${dest:-$NKDB_DATA/backups}
mkdir -p "$dest"
file="$dest/nkdb-$(date +%Y%m%d-%H%M).dump"
docker compose -f compose.prod.yaml exec -T db pg_dump -U nkdb -Fc nkdb > "$file.part"
mv "$file.part" "$file"
find "$dest" -name 'nkdb-*.dump' -mtime +30 -delete
echo "$(date '+%F %T') backed up to $file ($(du -h "$file" | cut -f1))"
