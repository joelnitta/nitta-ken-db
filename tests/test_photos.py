"""Photo matching (export script) and attaching files (import_photos), with dummy images."""

import csv
import importlib.util
from pathlib import Path

import pytest
from django.core.management import call_command
from PIL import Image

from collection.models import Photo

spec = importlib.util.spec_from_file_location(
    "export_specimen_photos", Path(__file__).parents[1] / "scripts" / "export_specimen_photos.py")
exporter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(exporter)

SPEC = {"specimen": "Nitta 3394", "coll_no_as_text": "3394", "year": "2012", "month": "7", "day": "21"}


def asset(uuid, date, title=""):
    return {"uuid": uuid, "date": date, "title": title, "original_filename": "IMGP4758.JPG"}


class TestMatching:
    def test_nearest_date_wins_over_same_name_other_year(self):
        cands = [asset("a", "2008-01-02"), asset("b", "2012-07-22")]
        p, method, conf, gap, _ = exporter.match_photo({}, SPEC, cands, 7)
        assert p["uuid"] == "b" and method == "date" and gap == 1 and conf == "high"

    def test_title_wins(self):
        cands = [asset("a", "2012-07-21"), asset("b", "2012-07-25", title="Nitta_3394 Antrophyum")]
        p, method, *_ = exporter.match_photo({}, SPEC, cands, 7)
        assert p["uuid"] == "b" and method == "title"

    def test_title_must_start_with_label(self):
        assert exporter.title_mentions("Nitta 3394", SPEC)
        assert exporter.title_mentions("Nitta_3394 Antrophyum - 01", SPEC)
        assert not exporter.title_mentions("Nitta 33945", SPEC)
        assert not exporter.title_mentions("Nitta 3394B", SPEC)
        assert not exporter.title_mentions("Nitta 189 Microsorum - 3394", SPEC)

    def test_title_label(self):
        assert exporter.title_label("Nitta 189 Microsorum commutatum - 01") == "nitta 189"
        assert exporter.title_label("Nitta_3290_Prosaptia_contigua") == "nitta 3290"
        assert exporter.title_label("Game 94/059") == "game 94/059"
        assert exporter.title_label("Herbarium Specimens UC") == ""

    def test_too_far(self):
        p, *_, note = exporter.match_photo({}, SPEC, [asset("a", "2013-01-01")], 7)
        assert p is None and "within 7 days" in note

    def test_not_in_library(self):
        assert exporter.match_photo({}, SPEC, [], 7)[0] is None

    def test_two_close_copies_low_confidence(self):
        cands = [asset("a", "2012-07-21"), asset("b", "2012-07-22")]
        p, _, conf, *_ = exporter.match_photo({}, SPEC, cands, 7)
        assert p["uuid"] == "a" and conf == "low"


@pytest.fixture
def media(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path / "media"
    return settings.MEDIA_ROOT


def test_import_photos_attaches_files(media, tmp_path, student, make_specimen):
    spec_obj = make_specimen(student)
    p1 = Photo.objects.create(specimen=spec_obj, original_filename="IMGP0001", openrefine_id=1)
    p2 = Photo.objects.create(specimen=spec_obj, original_filename="IMGP0002", openrefine_id=2)
    files = tmp_path / "files"
    (files / "uuid-1").mkdir(parents=True)
    Image.new("RGB", (40, 30), "green").save(files / "uuid-1" / "IMGP0001.JPG")
    Image.new("RGB", (40, 30), "red").save(files / "uuid-1" / "IMGP0001_edited.jpeg")
    manifest = tmp_path / "manifest.csv"
    with open(manifest, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["photoID", "uuid", "confidence"])
        w.writeheader()
        w.writerows([{"photoID": 1, "uuid": "uuid-1", "confidence": "high"},
                     {"photoID": 2, "uuid": "uuid-2", "confidence": "low"}])

    call_command("import_photos", manifest=manifest, dir=files, dry_run=True)
    p1.refresh_from_db()
    assert not p1.image

    call_command("import_photos", manifest=manifest, dir=files)
    p1.refresh_from_db()
    p2.refresh_from_db()
    assert p1.image.name.endswith("IMGP0001.JPG")  # original preferred over _edited
    assert (media / p1.image.name).exists()
    assert p1.library_uuid == "uuid-1"
    assert not p2.image  # low confidence skipped
    assert p1.history.first().history_change_reason == "Image imported from Photos library"
