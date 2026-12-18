"""Fetch iNaturalist observations and store them (public API, read-only).

    uv run python manage.py import_inat --user <inat_login> --as joelnitta
    uv run python manage.py import_inat --project <project-slug> --as joelnitta

Observations whose collector-number field matches exactly one specimen that
the --as user may edit are linked automatically. Use the admin to link others
or create specimens from them.
"""

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from collection import inat


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument("--user", dest="inat_user", help="iNaturalist login")
        parser.add_argument("--project", help="iNaturalist project slug or id")
        parser.add_argument("--as", dest="as_user", required=True, help="Database username doing the import")
        parser.add_argument("--full", action="store_true", help="Fetch everything, not only changes since last sync")

    def handle(self, *args, **opts):
        if not opts["inat_user"] and not opts["project"]:
            raise CommandError("Give --user or --project")
        try:
            user = get_user_model().objects.get(username=opts["as_user"])
        except get_user_model().DoesNotExist:
            raise CommandError(f"No user {opts['as_user']}")
        result = inat.sync(opts["inat_user"], opts["project"], user=user, full=opts["full"])
        self.stdout.write(self.style.SUCCESS(
            f"{result['created']} new and {result['updated']} updated observations."))
        for m in result["messages"]:
            self.stdout.write(f"  {m}")
