"""Fetch iNaturalist observations and store them (read-only on iNaturalist).

    uv run python manage.py import_inat --user <inat_login> --as joelnitta
    uv run python manage.py import_inat --project <project-slug> --as joelnitta
    INAT_API_TOKEN=<token> uv run python manage.py import_inat --as joelnitta

With an API token (from https://www.inaturalist.org/users/api_token, valid 24 hours;
--token or the INAT_API_TOKEN environment variable) the true location of the token
owner's obscured observations is fetched too, and --user defaults to the token owner.

Observations whose collector-number field matches exactly one specimen that
the --as user may edit are linked automatically. Use the admin to link others
or create specimens from them.
"""

import os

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
        parser.add_argument("--token", default=os.environ.get("INAT_API_TOKEN", ""),
                            help="iNaturalist API token (default: $INAT_API_TOKEN)")

    def handle(self, *args, **opts):
        if not opts["inat_user"] and not opts["project"] and not opts["token"]:
            raise CommandError("Give --user, --project or a token")
        try:
            user = get_user_model().objects.get(username=opts["as_user"])
        except get_user_model().DoesNotExist:
            raise CommandError(f"No user {opts['as_user']}")
        try:
            result = inat.sync(opts["inat_user"], opts["project"], user=user, full=opts["full"],
                               token=opts["token"] or None)
        except inat.INatAuthError as e:
            raise CommandError(str(e))
        self.stdout.write(self.style.SUCCESS(
            f"{result['created']} new and {result['updated']} updated observations; "
            f"true coordinates found for {result['located']}."))
        for m in result["messages"]:
            self.stdout.write(f"  {m}")
