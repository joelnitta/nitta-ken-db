"""iNaturalist import against recorded (synthetic) API responses: no live calls."""

import io
from decimal import Decimal

import pytest
from django.urls import reverse
from PIL import Image

from collection import inat
from collection.models import INatObservation, Specimen


def obs_json(id, ofvs=(), taxon=("Hymenophyllum polyanthos", "species"), obscured=False,
             location="22.147603,-159.617106", description="On a mossy trunk.", place_ids=()):
    return {
        "place_ids": list(place_ids),
        "id": id, "uri": f"https://www.inaturalist.org/observations/{id}",
        "observed_on": "2024-05-20", "place_guess": "Kokee State Park, Kauai, HI, USA",
        "location": location, "positional_accuracy": 10, "geoprivacy": None,
        "taxon_geoprivacy": "open", "obscured": obscured, "quality_grade": "research",
        "description": description, "updated_at": "2024-06-01T00:03:52-10:00",
        "user": {"login": "tester"},
        "taxon": {"id": 60441, "name": taxon[0], "rank": taxon[1]},
        "photos": [{"id": 23783, "url": "https://example.org/photos/23783/square.jpg",
                    "license_code": "cc-by", "attribution": "(c) Tester"}],
        "ofvs": [{"name": n, "value": v} for n, v in ofvs],
    }


class FakeResponse:
    def __init__(self, json=None, content=b""):
        self._json, self.content = json, content

    def json(self):
        return self._json

    def raise_for_status(self):
        pass


class FakeSession:
    """Serves pages of observations, then images for any other URL."""

    def __init__(self, observations, per_page=inat.PER_PAGE):
        self.observations, self.per_page = observations, per_page
        self.headers, self.calls = {}, []

    def get(self, url, params=None, timeout=None):
        self.calls.append((url, params))
        if url == inat.API:
            rest = [o for o in self.observations if o["id"] > params["id_above"]]
            return FakeResponse({"results": rest[: self.per_page]})
        if url.startswith(inat.PLACES_API):
            return FakeResponse({"results": [
                {"id": 6737, "admin_level": 0, "name": "Japan"},
                {"id": 13082, "admin_level": 10, "name": "Okinawa"},
                {"id": 34568, "admin_level": 20, "name": "Kunigami"},
            ]})
        buf = io.BytesIO()
        Image.new("RGB", (20, 20), "green").save(buf, "JPEG")
        return FakeResponse(content=buf.getvalue())


def test_parse_observation():
    v = inat.parse_observation(obs_json(5, ofvs=[("Collector's number", "Nitta 3394")]))
    assert v["latitude"] == Decimal("22.147603") and v["longitude"] == Decimal("-159.617106")
    assert v["photos"][0]["url"].endswith("/original.jpg")
    assert v["observation_fields"] == {"Collector's number": "Nitta 3394"}
    assert v["observed_on"].isoformat() == "2024-05-20"


def test_paging(monkeypatch):
    monkeypatch.setattr(inat, "PER_PAGE", 2)
    s = FakeSession([obs_json(i) for i in range(1, 6)], per_page=2)
    got = list(inat.fetch_observations("tester", session=s, sleep=lambda _: None))
    assert [o["id"] for o in got] == [1, 2, 3, 4, 5]


def test_sync_creates_and_autolinks(student, make_specimen):
    spec = make_specimen(student, number="3394")
    s = FakeSession([obs_json(1, ofvs=[("Collector's number", "Tester 3394")]), obs_json(2)])
    result = inat.sync("tester", user=student, session=s, sleep=lambda _: None)
    assert result["created"] == 2
    assert INatObservation.objects.get(inat_id=1).specimen == spec
    assert INatObservation.objects.get(inat_id=2).specimen is None
    student.profile.refresh_from_db()
    assert student.profile.inat_last_synced is None  # profile login not set: not incremental


def test_no_autolink_to_specimen_user_cannot_edit(student, other_student, make_specimen):
    make_specimen(other_student, number="3394")
    s = FakeSession([obs_json(1, ofvs=[("Collector's number", "3394")])])
    result = inat.sync("tester", user=student, session=s, sleep=lambda _: None)
    assert INatObservation.objects.get(inat_id=1).specimen is None
    assert "cannot edit" in result["messages"][0]


def test_resync_never_changes_specimen(student, make_specimen):
    spec = make_specimen(student, number="3394", locality="Edited locality", year=2024, month=5, day=20)
    s = FakeSession([obs_json(1, ofvs=[("Collector's number", "3394")])])
    inat.sync("tester", user=student, session=s, sleep=lambda _: None)
    changed = obs_json(1, ofvs=[("Collector's number", "3394")], taxon=("Hymenophyllum recurvum", "species"))
    changed["place_guess"] = "Somewhere else"
    inat.sync("tester", user=student, session=FakeSession([changed]), sleep=lambda _: None)
    spec.refresh_from_db()
    obs = INatObservation.objects.get(inat_id=1)
    assert spec.locality == "Edited locality"
    assert obs.place_guess == "Somewhere else"
    assert obs.specimen == spec


def test_incremental_sync_uses_profile(student):
    student.profile.inat_login = "tester"
    student.profile.save()
    inat.sync("tester", user=student, session=FakeSession([obs_json(1)]), sleep=lambda _: None)
    student.profile.refresh_from_db()
    assert student.profile.inat_last_synced is not None
    s = FakeSession([])
    inat.sync("tester", user=student, session=s, sleep=lambda _: None)
    assert "updated_since" in s.calls[0][1]


def test_create_specimen_from_observation(settings, tmp_path, student):
    settings.MEDIA_ROOT = tmp_path
    student.first_name, student.last_name = "Stu", "Dent"
    student.save()
    inat.sync("tester", user=student, session=FakeSession([obs_json(1, ofvs=[("Collector's number", "12A")])]),
              sleep=lambda _: None)
    obs = INatObservation.objects.get(inat_id=1)
    spec = inat.create_specimen(obs, student, session=FakeSession([]))
    assert spec.label == "Dent 12A"
    assert spec.event_date == "2024-05-20"
    assert spec.decimal_latitude == Decimal("22.147603")
    assert spec.entered_by == student and spec.needs_review
    assert spec.current_determination.taxon.name == "Hymenophyllum polyanthos"
    assert spec.current_determination.taxon.needs_review
    photo = spec.photos.get()
    assert photo.source == "inaturalist" and photo.image and photo.inat_photo_id == 23783
    obs.refresh_from_db()
    assert obs.specimen == spec
    with pytest.raises(ValueError):
        inat.create_specimen(obs, student)


def test_obscured_coordinates_not_copied(settings, tmp_path, student):
    settings.MEDIA_ROOT = tmp_path
    inat.sync("tester", user=student, session=FakeSession([obs_json(1, obscured=True)]), sleep=lambda _: None)
    spec = inat.create_specimen(INatObservation.objects.get(inat_id=1), student, download_photos=False)
    assert spec.decimal_latitude is None and "obscured" in spec.review_notes


def test_family_level_name_kept_informal(settings, tmp_path, student):
    inat.sync("tester", user=student, session=FakeSession([obs_json(1, taxon=("Hymenophyllaceae", "family"))]),
              sleep=lambda _: None)
    spec = inat.create_specimen(INatObservation.objects.get(inat_id=1), student, download_photos=False)
    det = spec.current_determination
    assert det.taxon is None and det.informal_name == "Hymenophyllaceae"


def test_differences(student, make_specimen):
    spec = make_specimen(student, number="3394", year=2023, decimal_latitude="22.1", decimal_longitude="-159.6")
    inat.sync("tester", user=student,
              session=FakeSession([obs_json(1, ofvs=[("Collector's number", "3394")])]), sleep=lambda _: None)
    diffs = inat.differences(INatObservation.objects.get(inat_id=1))
    assert any(d.startswith("date") for d in diffs) and any(d.startswith("coordinates") for d in diffs)


def test_admin_pages(client, student, monkeypatch):
    client.force_login(student)
    inat.sync("tester", user=student, session=FakeSession([obs_json(1)]), sleep=lambda _: None)
    assert client.get(reverse("admin:collection_inatobservation_changelist")).status_code == 200
    assert client.get(reverse("admin:collection_inat_sync")).status_code == 200
    obs = INatObservation.objects.get(inat_id=1)
    assert client.get(reverse("admin:collection_inatobservation_change", args=[obs.pk])).status_code == 200


@pytest.mark.parametrize("description,expected", [
    ("Nitta 4466", ("Nitta", "4466", "")),
    ("Nitta 4466A sterile", ("Nitta", "4466", "A")),
    ("ノコギリヘラシダ?\nMaehashi 2", ("Maehashi", "2", "")),
    ("var. ryukyuensis", None),
    ("Dryopteris x mayebarae \nイワヘゴモドキ", None),
    ("", None),
])
def test_collector_number_from_description(description, expected):
    obs = INatObservation(description=description, observation_fields={})
    assert inat.collector_number(obs) == expected


def test_create_from_description_number_credits_named_collector(settings, tmp_path, student, make_specimen):
    from collection.models import Person

    settings.MEDIA_ROOT = tmp_path
    nitta = Person.objects.create(first_name="Joel", last_name="Nitta")
    raw = [obs_json(1, description="Nitta 4466", place_ids=[6737, 13082, 34568]),
           obs_json(2, description="Maehashi 1")]
    inat.sync("tester", user=student, session=FakeSession(raw), sleep=lambda _: None)
    spec = inat.create_specimen(INatObservation.objects.get(inat_id=1), student, download_photos=False,
                                session=FakeSession([]), sleep=lambda _: None)
    assert spec.recorded_by == nitta and spec.label == "Nitta 4466"
    assert (spec.country, spec.state_province, spec.county) == ("Japan", "Okinawa", "Kunigami")
    assert spec.entered_by == student
    assert "inaturalist.org/observations/1" in spec.notes
    spec2 = inat.create_specimen(INatObservation.objects.get(inat_id=2), student, download_photos=False,
                                 session=FakeSession([]), sleep=lambda _: None)
    assert spec2.recorded_by.last_name == "Maehashi" and "New collector" in spec2.review_notes


def test_second_observation_of_same_number_links_not_duplicates(settings, tmp_path, student):
    settings.MEDIA_ROOT = tmp_path
    raw = [obs_json(1, description="Nitta 4466"), obs_json(2, description="Nitta 4466")]
    inat.sync("tester", user=student, session=FakeSession(raw), sleep=lambda _: None)
    a = inat.create_specimen(INatObservation.objects.get(inat_id=1), student, download_photos=False,
                             session=FakeSession([]), sleep=lambda _: None)
    b = inat.create_specimen(INatObservation.objects.get(inat_id=2), student, download_photos=False,
                             session=FakeSession([]), sleep=lambda _: None)
    assert a == b and Specimen.objects.count() == 1


@pytest.mark.parametrize("description,expected", [
    ("Nitta 4466", ""),
    ("Nitta 4466A sterile", "sterile"),
    ("ノコギリヘラシダ?\nMaehashi 2", "ノコギリヘラシダ?"),
    ("On a mossy trunk.", "On a mossy trunk."),
])
def test_description_without_number(description, expected):
    assert inat.description_without_number(description) == expected
