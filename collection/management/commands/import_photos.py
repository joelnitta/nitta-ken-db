"""Attach exported image files to Photo records.

    uv run python manage.py import_photos --manifest data/photo_export/manifest.csv \
        --dir data/photo_export/files [--dry-run] [--use-edited] [--min-confidence medium]

Reads the manifest written by scripts/export_specimen_photos.py. For each row it
finds the exported file in <dir>/<uuid>/ and copies it into the media folder as
the image of the Photo record whose OpenRefine photoID matches. Photos that
already have an image are left alone unless --replace is given.

High-confidence matches get the match status "high"; all others get "unchecked",
for review in Data entry -> Photos (filter "photo match"). Records whose match
was marked wrong ("rejected") are never given an image again.
"""

import csv
import datetime

from pathlib import Path

from django.core.files import File
from django.core.management.base import BaseCommand, CommandError

from collection.models import Photo

CONFIDENCE = {"low": 0, "medium": 1, "high": 2}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".heic", ".gif", ".webp", ".dng", ".pef", ".cr2", ".nef"}


def parse_date(text):
    try:
        return datetime.date.fromisoformat((text or "")[:10])
    except ValueError:
        return None


def pick_file(folder, use_edited):
    files = sorted(p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_EXT)
    edited = [p for p in files if "_edited" in p.stem]
    originals = [p for p in files if "_edited" not in p.stem]
    if use_edited and edited:
        return edited[0]
    return originals[0] if originals else (edited[0] if edited else None)


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument("--manifest", type=Path, required=True)
        parser.add_argument("--dir", type=Path, required=True, help="Folder with one sub-folder per uuid")
        parser.add_argument("--dry-run", action="store_true")
        parser.add_argument("--replace", action="store_true", help="Replace images already attached")
        parser.add_argument("--use-edited", action="store_true", help="Prefer the edited version if exported")
        parser.add_argument("--min-confidence", choices=list(CONFIDENCE), default="medium")

    def handle(self, *args, **opts):
        if not opts["manifest"].exists():
            raise CommandError(f"No manifest at {opts['manifest']}")
        rows = list(csv.DictReader(open(opts["manifest"], newline="", encoding="utf-8")))
        min_conf = CONFIDENCE[opts["min_confidence"]]
        stats = {"attached": 0, "already": 0, "low_confidence": 0, "no_record": 0, "no_file": 0, "rejected": 0}

        for row in rows:
            if CONFIDENCE.get(row.get("confidence", ""), 0) < min_conf:
                stats["low_confidence"] += 1
                continue
            photo = Photo.objects.filter(openrefine_id=row["photoID"]).first()
            if photo is None:
                stats["no_record"] += 1
                self.stderr.write(f"photoID {row['photoID']}: no Photo record")
                continue
            if photo.match_status == "rejected":
                stats["rejected"] += 1
                continue
            status = "high" if row.get("confidence") == "high" else "unchecked"
            photo_date = parse_date(row.get("photo_date"))
            if photo.image and not opts["replace"]:
                stats["already"] += 1
                if (not opts["dry_run"] and not photo.match_status and photo.library_uuid == row["uuid"]):
                    # Attached by an earlier version of this command: record how it was matched.
                    photo.match_status, photo.photo_date = status, photo_date
                    photo._change_reason = "Match status recorded from Photos library manifest"
                    photo.save()
                continue
            folder = opts["dir"] / row["uuid"]
            src = pick_file(folder, opts["use_edited"]) if folder.is_dir() else None
            if src is None:
                stats["no_file"] += 1
                self.stderr.write(f"photoID {row['photoID']}: no exported file in {folder}")
                continue
            if not opts["dry_run"]:
                with open(src, "rb") as f:
                    photo.image.save(src.name, File(f), save=False)
                photo.library_uuid = row["uuid"]
                photo.match_status, photo.photo_date = status, photo_date
                photo._change_reason = "Image imported from Photos library"
                photo.save()
            stats["attached"] += 1

        prefix = "[dry run] would attach" if opts["dry_run"] else "Attached"
        self.stdout.write(self.style.SUCCESS(
            f"{prefix} {stats['attached']} images; {stats['already']} already had one; "
            f"skipped {stats['low_confidence']} below '{opts['min_confidence']}' confidence, "
            f"{stats['no_record']} without a record, {stats['no_file']} without a file, "
            f"{stats['rejected']} marked as a wrong match."
        ))
