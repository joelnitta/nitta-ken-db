"""Static files in development: add the file's modification time to its URL
(site.css?v=1734512345), so a browser never keeps an old copy after a change.
Production uses WhiteNoise's hashed file names instead (config/settings.py)."""

from pathlib import Path

from django.contrib.staticfiles import finders
from django.contrib.staticfiles.storage import StaticFilesStorage


class VersionedStaticFilesStorage(StaticFilesStorage):
    def url(self, name):
        url = super().url(name)
        path = finders.find(name)
        if isinstance(path, str):
            url += f"?v={int(Path(path).stat().st_mtime)}"
        return url
