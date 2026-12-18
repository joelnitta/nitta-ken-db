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
        assert exporter.title_label("Sato 94/059") == "sato 94/059"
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


def write_manifest(path, rows):
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["photoID", "uuid", "confidence", "photo_date"])
        w.writeheader()
        w.writerows(rows)


@pytest.fixture
def library_files(tmp_path):
    files = tmp_path / "files"
    for n in (1, 2, 3):
        (files / f"uuid-{n}").mkdir(parents=True)
        Image.new("RGB", (40, 30), "green").save(files / f"uuid-{n}" / f"IMGP000{n}.JPG")
    return files


def test_import_records_match_status(media, tmp_path, library_files, student, make_specimen):
    spec_obj = make_specimen(student, year=2012, month=7, day=21)
    photos = [Photo.objects.create(specimen=spec_obj, original_filename=f"IMGP000{n}", openrefine_id=n)
              for n in (1, 2, 3)]
    photos[2].match_status = "rejected"
    photos[2].save()
    manifest = tmp_path / "manifest.csv"
    write_manifest(manifest, [
        {"photoID": 1, "uuid": "uuid-1", "confidence": "high", "photo_date": "2012-07-22"},
        {"photoID": 2, "uuid": "uuid-2", "confidence": "medium", "photo_date": "2012-07-26"},
        {"photoID": 3, "uuid": "uuid-3", "confidence": "high", "photo_date": "2012-07-21"},
    ])
    call_command("import_photos", manifest=manifest, dir=library_files)
    for p in photos:
        p.refresh_from_db()
    assert p_values(photos[0]) == ("high", "2012-07-22", 1)
    assert p_values(photos[1]) == ("unchecked", "2012-07-26", 5)
    assert not photos[2].image and photos[2].match_status == "rejected"  # never attached again


def p_values(p):
    return p.match_status, str(p.photo_date), p.days_after_collection


def test_import_fills_status_of_earlier_imports(media, tmp_path, library_files, student, make_specimen):
    spec_obj = make_specimen(student)
    p = Photo.objects.create(specimen=spec_obj, original_filename="IMGP0001", openrefine_id=1,
                             image="photos/x/IMGP0001.JPG", library_uuid="uuid-1")
    manifest = tmp_path / "manifest.csv"
    write_manifest(manifest, [{"photoID": 1, "uuid": "uuid-1", "confidence": "medium", "photo_date": "2012-07-25"}])
    call_command("import_photos", manifest=manifest, dir=library_files)
    p.refresh_from_db()
    assert p.match_status == "unchecked" and str(p.photo_date) == "2012-07-25"
    assert p.image.name == "photos/x/IMGP0001.JPG"  # file not replaced


@pytest.fixture
def unchecked_photo(student, make_specimen):
    spec_obj = make_specimen(student)
    return Photo.objects.create(specimen=spec_obj, original_filename="IMGP0001", image="photos/1/IMGP0001.JPG",
                                match_status="unchecked", entered_by=student)


def run_action(client, user, action, photo):
    client.force_login(user)
    return client.post("/admin/collection/photo/", {"action": action, "_selected_action": [photo.pk]}, follow=True)


def test_confirm_match_action(client, student, unchecked_photo):
    run_action(client, student, "confirm_match", unchecked_photo)
    unchecked_photo.refresh_from_db()
    assert unchecked_photo.match_status == "confirmed"
    h = unchecked_photo.history.first()
    assert h.history_user == student and h.history_change_reason == "Photo match confirmed"


def test_reject_match_action_removes_image(client, student, unchecked_photo):
    run_action(client, student, "reject_match", unchecked_photo)
    unchecked_photo.refresh_from_db()
    assert unchecked_photo.match_status == "rejected" and not unchecked_photo.image
    old = unchecked_photo.history.all()[1]
    assert old.image == "photos/1/IMGP0001.JPG"  # History keeps the old image


def test_actions_respect_edit_rights(client, other_student, unchecked_photo):
    other_student.is_staff = True
    other_student.save()
    run_action(client, other_student, "reject_match", unchecked_photo)
    unchecked_photo.refresh_from_db()
    assert unchecked_photo.match_status == "unchecked" and unchecked_photo.image


def test_photo_match_filter_and_columns(client, student, unchecked_photo):
    client.force_login(student)
    html = client.get("/admin/collection/photo/?match_status__exact=unchecked").content.decode()
    assert "Match not checked" in html and "Days after collection" in html and "IMGP0001" in html


def test_specimen_page_marks_unchecked_match(client, student, unchecked_photo):
    client.force_login(student)
    html = client.get(unchecked_photo.specimen.get_absolute_url()).content.decode()
    assert "match not checked" in html


def test_specimen_photo_match_filter(client, student, make_specimen):
    def spec(number, *statuses):
        s = make_specimen(student, number=number)
        for i, st in enumerate(statuses):
            Photo.objects.create(specimen=s, original_filename=f"P{number}-{i}", match_status=st,
                                 image="" if st in ("", "rejected") else f"photos/{number}/{i}.jpg")
        return s

    spec("1", "high", "unchecked")
    spec("2", "high", "confirmed")
    spec("3", "rejected")
    spec("4", "")  # photo record without an image
    client.force_login(student)

    def numbers(value):
        r = client.get(f"/admin/collection/specimen/?photo_match={value}")
        return sorted(s.record_number for s in r.context["cl"].result_list)

    assert numbers("unchecked") == ["1"]
    assert numbers("checked") == ["2"]
    assert numbers("rejected") == ["3"]
    assert numbers("no_image") == ["3", "4"]


def test_browse_photo_match_filter(client, student, make_specimen):
    a = make_specimen(student, number="1")
    Photo.objects.create(specimen=a, original_filename="A", match_status="unchecked", image="photos/1/a.jpg")
    b = make_specimen(student, number="2")
    Photo.objects.create(specimen=b, original_filename="B", match_status="high", image="photos/2/b.jpg")
    Photo.objects.create(specimen=b, original_filename="C", match_status="high", image="photos/2/c.jpg")
    client.force_login(student)
    r = client.get("/", {"photo_match": "unchecked"})
    assert [row.record.record_number for row in r.context["table"].page.object_list] == ["1"]
    r = client.get("/", {"photo_match": "checked"})
    rows = r.context["table"].page.object_list
    assert [row.record.record_number for row in rows] == ["2"] and rows[0].record.photo_count == 2
    assert "Photo match" in r.content.decode()
