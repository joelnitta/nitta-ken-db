"""Import (or update to) a release of the PPG taxonomy.

    uv run python manage.py import_ppg                 # latest release on GitHub
    uv run python manage.py import_ppg --release v2.1.1
    uv run python manage.py import_ppg --csv path/to/ppg.csv --release v2.1.1

The CSV is downloaded to data/ppg/. Re-running with a newer release updates
names in place (matched on PPG taxonID); determinations keep pointing at the
same names, and specimen pages show the new accepted names.
"""

from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from collection import ppg


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument("--release", dest="ppg_version", help="Release tag, e.g. v2.1.1 (default: latest)")
        parser.add_argument("--csv", type=Path, help="Use this CSV instead of downloading")
        parser.add_argument("--dir", type=Path, default=Path("data/ppg"))

    def handle(self, *args, **opts):
        version = opts["ppg_version"]
        if opts["csv"]:
            if not version:
                raise CommandError("Give --release with --csv")
            path, url = opts["csv"], ""
        else:
            version = version or ppg.latest_version()
            self.stdout.write(f"PPG release {version}")
            path, url = ppg.download(version, opts["dir"])
        summary = ppg.import_release(path, version, url)
        self.stdout.write(self.style.SUCCESS(
            f"PPG {version}: {summary['names']} names ({summary['created']} new, {summary['updated']} updated, "
            f"{summary['no_longer_in_ppg']} no longer in PPG); "
            f"{summary['local_merged']} local names merged into PPG names."))
