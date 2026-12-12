"""Import (or update to) a release of the WFO Plant List, for plants other than pteridophytes.

    uv run python manage.py import_wfo                   # latest release on Zenodo
    uv run python manage.py import_wfo --release 2025-12
    uv run python manage.py import_wfo --file data/wfo/2026-06/_DwC_backbone_R.zip --release 2026-06

Import PPG first (manage.py import_ppg): pteridophytes, and any name with a PPG
ID, are left out. The zip (~120 MB) is downloaded to data/wfo/<release>/. The
reference table is replaced; WFO taxa already used on specimens are updated in
place (matched on WFO ID), and local names that are now in WFO are linked to it.
"""

from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from collection import wfo
from collection.models import Taxon


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument("--release", dest="wfo_version", help="Release, e.g. 2026-06 (default: latest)")
        parser.add_argument("--file", type=Path, help="Use this zip or classification.csv instead of downloading")
        parser.add_argument("--dir", type=Path, default=Path("data/wfo"))

    def handle(self, *args, **opts):
        if not Taxon.objects.filter(ppg_id__isnull=False).exists():
            raise CommandError("Import PPG first (manage.py import_ppg): WFO's pteridophytes are left out by PPG ID.")
        version = opts["wfo_version"]
        if opts["file"]:
            if not version:
                raise CommandError("Give --release with --file")
            path, url = opts["file"], ""
        else:
            release = wfo.find_release(version) if version else wfo.latest_release()
            version, url = release["version"], release["record"] or release["url"]
            self.stdout.write(f"WFO Plant List {version} ({release['doi']})")
            path = wfo.download(release, opts["dir"])
        self.stdout.write(f"Loading {path} …")
        c = wfo.import_release(path, version, url, log=self.stdout.write)
        self.stdout.write(self.style.SUCCESS(
            f"WFO {version}: {c['loaded']:,} non-pteridophyte names loaded of {c['rows']:,} "
            f"(left out {c['pteridophyte_group']:,} pteridophytes and {c['ppg_id']:,} other PPG IDs); "
            f"{c['taxa_refreshed']} WFO taxa in use refreshed, {c['taxa_missing']} no longer in WFO; "
            f"{c['local_merged']} local names linked to WFO."))
