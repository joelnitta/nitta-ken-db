"""iNaturalist import against recorded (synthetic) API responses: no live calls."""

import io
from decimal import Decimal

import pytest
from django.urls import reverse
from django.utils import timezone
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
    status_code = 200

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


# ---------------------------------------------------------------------------
# Logged-in sync (API token): true locations of obscured observations
# ---------------------------------------------------------------------------

TOKEN = "eyJhbGciOiJIUzUxMiJ9.eyJ1c2VyX2lkIjoxfQ.c2lnbmF0dXJl"  # synthetic, not a real token
TRUE_LOCATION = "26.718412,128.217659"
OBSCURED_LOCATION = "26.7,128.2"


def private_obs(id, **kw):
    """Obscured observation as the API returns it: with private_location only when logged in."""
    o = obs_json(id, obscured=True, location=OBSCURED_LOCATION, **kw)
    o["geoprivacy"] = "obscured"
    o["private_location"] = TRUE_LOCATION
    o["private_place_guess"] = "Yona, Kunigami, Okinawa, Japan"
    return o


class AuthSession(FakeSession):
    """Like iNaturalist: private_location only with a valid token; /users/me names its owner."""

    def __init__(self, observations, valid=TOKEN, **kw):
        super().__init__(observations, **kw)
        self.valid = valid

    def _authorised(self):
        return self.headers.get("Authorization") == f"Bearer {self.valid}"

    def get(self, url, params=None, timeout=None):
        if url == inat.ME_API:
            self.calls.append((url, params))
            if not self._authorised():
                r = FakeResponse({"error": "Unauthorized"})
                r.status_code = 401
                return r
            r = FakeResponse({"results": [{"login": "tester"}]})
            r.status_code = 200
            return r
        resp = super().get(url, params, timeout)
        if url == inat.API and not self._authorised():
            resp._json = {"results": [{k: v for k, v in o.items() if not k.startswith("private_")}
                                      for o in resp._json["results"]]}
        return resp


@pytest.mark.parametrize("pasted", [TOKEN, f"Bearer {TOKEN}", f'{{"api_token":"{TOKEN}"}}', f"  {TOKEN}\n"])
def test_clean_token_accepts_what_people_paste(pasted):
    assert inat.clean_token(pasted) == TOKEN


def test_parse_uses_private_location_when_given():
    v = inat.parse_observation(private_obs(1))
    assert (v["latitude"], v["longitude"]) == (Decimal("26.718412"), Decimal("128.217659"))
    assert v["true_coordinates"] and v["obscured"]
    assert v["place_guess"] == "Yona, Kunigami, Okinawa, Japan"


def test_public_sync_keeps_obscured_coordinates(student):
    inat.sync("tester", user=student, session=AuthSession([private_obs(1)]), sleep=lambda _: None)
    obs = INatObservation.objects.get(inat_id=1)
    assert obs.latitude == Decimal("26.7") and not obs.true_coordinates


def test_token_sync_gets_true_location_for_token_owner(student):
    s = AuthSession([private_obs(1), obs_json(2)])
    result = inat.sync(user=student, token=f'{{"api_token":"{TOKEN}"}}', session=s, sleep=lambda _: None)
    assert result["located"] == 1
    obs = INatObservation.objects.get(inat_id=1)
    assert obs.true_coordinates and obs.latitude == Decimal("26.718412")
    assert s.headers["Authorization"] == f"Bearer {TOKEN}"
    api_calls = [p for url, p in s.calls if url == inat.API]
    assert api_calls[0]["user_login"] == "tester"  # defaults to the token's owner


def test_token_sync_fetches_everything(student):
    student.profile.inat_login = "tester"
    student.profile.inat_last_synced = timezone.now()
    student.profile.save()
    s = AuthSession([private_obs(1)])
    inat.sync("tester", user=student, token=TOKEN, session=s, sleep=lambda _: None)
    assert all("updated_since" not in p for url, p in s.calls if url == inat.API)


def test_rejected_token_raises_and_fetches_nothing(student):
    s = AuthSession([private_obs(1)])
    with pytest.raises(inat.INatAuthError):
        inat.sync(user=student, token="eyJ.expired.token", session=s, sleep=lambda _: None)
    assert not INatObservation.objects.exists()
    assert all(url != inat.API for url, _p in s.calls)


def test_later_public_sync_keeps_true_location(student):
    inat.sync(user=student, token=TOKEN, session=AuthSession([private_obs(1)]), sleep=lambda _: None)
    inat.sync("tester", user=student, full=True, session=AuthSession([private_obs(1)]), sleep=lambda _: None)
    obs = INatObservation.objects.get(inat_id=1)
    assert obs.true_coordinates and obs.latitude == Decimal("26.718412")
    assert obs.place_guess == "Yona, Kunigami, Okinawa, Japan"


def test_specimen_from_true_location_gets_coordinates(settings, tmp_path, student):
    settings.MEDIA_ROOT = tmp_path
    inat.sync(user=student, token=TOKEN, session=AuthSession([private_obs(1)]), sleep=lambda _: None)
    spec = inat.create_specimen(INatObservation.objects.get(inat_id=1), student, download_photos=False)
    assert spec.decimal_latitude == Decimal("26.718412")
    assert "take care when sharing" in spec.review_notes


def test_linked_specimen_without_coordinates_is_reported_not_changed(student, make_specimen):
    spec = make_specimen(student, number="77")
    inat.sync("tester", user=student, session=AuthSession([private_obs(1, description="Tester 77")]),
              sleep=lambda _: None)
    assert INatObservation.objects.get(inat_id=1).specimen == spec
    result = inat.sync(user=student, token=TOKEN, session=AuthSession([private_obs(1, description="Tester 77")]),
                       sleep=lambda _: None)
    spec.refresh_from_db()
    assert spec.decimal_latitude is None  # never overwritten
    assert any("true coordinates now known" in m for m in result["messages"])
    assert any("specimen none" in d for d in inat.differences(INatObservation.objects.get(inat_id=1)))


def test_admin_sync_with_token(client, student, monkeypatch):
    seen = {}

    def fake_sync(login, project, user, full, token):
        seen.update(login=login, token=token)
        return {"created": 0, "updated": 3, "located": 2, "messages": []}

    monkeypatch.setattr(inat, "sync", fake_sync)
    client.force_login(student)
    r = client.post(reverse("admin:collection_inat_sync"), {"api_token": TOKEN}, follow=True)
    assert seen == {"login": None, "token": TOKEN}
    assert "True coordinates found for 2 observations" in r.content.decode()


def test_admin_sync_shows_rejected_token(client, student, monkeypatch):
    def fake_sync(*a, **kw):
        raise inat.INatAuthError("iNaturalist refused the API token.")

    monkeypatch.setattr(inat, "sync", fake_sync)
    client.force_login(student)
    r = client.post(reverse("admin:collection_inat_sync"), {"api_token": "eyJ.bad.token"})
    assert r.status_code == 200 and "refused the API token" in r.content.decode()
    assert "eyJ.bad.token" not in r.content.decode()  # never echoed back


def test_observation_page_shows_photo_thumbnails(client, student):
    inat.sync("tester", user=student, session=FakeSession([obs_json(1)]), sleep=lambda _: None)
    client.force_login(student)
    obs = INatObservation.objects.get(inat_id=1)
    html = client.get(reverse("admin:collection_inatobservation_change", args=[obs.pk])).content.decode()
    assert '<img src="https://example.org/photos/23783/small.jpg"' in html
    assert "&lt;img" not in html


@pytest.mark.parametrize("token, expected", [
    (None, "obscured: iNaturalist&#x27;s public location"),
    (TOKEN, "exact, fetched with an API token"),
])
def test_observation_page_says_which_coordinates(client, student, token, expected):
    inat.sync("tester", user=student, token=token, session=AuthSession([private_obs(1)]), sleep=lambda _: None)
    client.force_login(student)
    obs = INatObservation.objects.get(inat_id=1)
    html = client.get(reverse("admin:collection_inatobservation_change", args=[obs.pk])).content.decode()
    assert expected in html
    assert '<div class="readonly">exact, public on iNaturalist</div>' not in html
    assert '<div class="readonly">obscured</div>' in html  # observer's geoprivacy, verbatim


def test_open_observation_shows_open_geoprivacy_and_exact(client, student):
    inat.sync("tester", user=student, session=FakeSession([obs_json(1)]), sleep=lambda _: None)
    client.force_login(student)
    obs = INatObservation.objects.get(inat_id=1)
    html = client.get(reverse("admin:collection_inatobservation_change", args=[obs.pk])).content.decode()
    assert '<div class="readonly">exact, public on iNaturalist</div>' in html
    assert html.count('<div class="readonly">open</div>') == 2  # geoprivacy and taxon geoprivacy


@pytest.mark.parametrize("choice, ids", [("exact", [2]), ("token", [1]), ("obscured", [3])])
def test_coordinates_filter(client, student, choice, ids):
    inat.sync(user=student, token=TOKEN, session=AuthSession([private_obs(1), obs_json(2)]), sleep=lambda _: None)
    inat.sync("tester", user=student, session=AuthSession([private_obs(3)]), sleep=lambda _: None)
    client.force_login(student)
    r = client.get(reverse("admin:collection_inatobservation_changelist"), {"coordinates": choice})
    assert sorted(o.inat_id for o in r.context["cl"].result_list) == ids


def test_linked_filter_no(client, student, make_specimen):
    inat.sync("tester", user=student, session=FakeSession([obs_json(1)]), sleep=lambda _: None)
    client.force_login(student)
    r = client.get(reverse("admin:collection_inatobservation_changelist"), {"linked": "no"})
    assert [o.inat_id for o in r.context["cl"].result_list] == [1]


# ---------------------------------------------------------------------------
# Single observation: create a specimen, or update the linked one (by a person)
# ---------------------------------------------------------------------------

@pytest.fixture
def offline(monkeypatch, settings, tmp_path):
    """No live calls: place lookups and photo downloads use the fake session."""
    settings.MEDIA_ROOT = tmp_path
    monkeypatch.setattr(inat, "_session", lambda session=None, token=None: session or FakeSession([]))
    monkeypatch.setattr(inat, "_place_cache", {})


def obs_page(client, obs):
    return client.get(reverse("admin:collection_inatobservation_change", args=[obs.pk])).content.decode()


def test_create_specimen_button(client, student, offline):
    inat.sync("tester", user=student, session=FakeSession([obs_json(1, place_ids=(1, 2))]), sleep=lambda _: None)
    obs = INatObservation.objects.get(inat_id=1)
    client.force_login(student)
    assert "Create specimen from this observation" in obs_page(client, obs)
    url = reverse("admin:collection_inatobservation_create_specimen", args=[obs.pk])
    assert client.get(url).status_code == 302 and not Specimen.objects.exists()  # GET does nothing
    r = client.post(url)
    spec = Specimen.objects.get()
    assert r["Location"] == reverse("admin:collection_specimen_change", args=[spec.pk])
    obs.refresh_from_db()
    assert obs.specimen == spec and spec.country == "Japan" and spec.photos.count() == 1
    page = obs_page(client, obs)
    assert "Create specimen from this observation" not in page
    assert "Update specimen from this observation" in page
    client.post(url)
    assert Specimen.objects.count() == 1  # never a second one


def linked(student, make_specimen, **kw):
    spec = make_specimen(student, number="77", locality="Hand-written locality", field_notes="Own notes",
                         year=2024, month=5, day=19)
    inat.sync("tester", user=student,
              session=FakeSession([obs_json(1, **{"description": "Tester 77\nOn a mossy trunk.", **kw})]),
              sleep=lambda _: None)
    obs = INatObservation.objects.get(inat_id=1)
    assert obs.specimen == spec
    return obs, spec


def test_update_page_warns_and_compares(client, student, make_specimen, offline):
    obs, spec = linked(student, make_specimen)
    client.force_login(student)
    html = client.get(reverse("admin:collection_inatobservation_update_specimen", args=[obs.pk])).content.decode()
    assert "errornote" in html and "This overwrites data in specimen" in html
    assert "Hand-written locality" in html and "Kokee State Park" in html
    assert "2024-05-19" in html and "2024-05-20" in html
    assert "checked" not in html  # nothing ticked to start with
    assert 'value="region"' not in html  # no country from iNat: nothing to overwrite with


def test_update_overwrites_only_ticked_fields_with_history(client, student, make_specimen, offline):
    obs, spec = linked(student, make_specimen)
    client.force_login(student)
    r = client.post(reverse("admin:collection_inatobservation_update_specimen", args=[obs.pk]),
                    {"fields": ["coordinates", "date"]})
    assert r["Location"] == reverse("admin:collection_specimen_change", args=[spec.pk])
    spec.refresh_from_db()
    assert spec.decimal_latitude == Decimal("22.147603") and spec.day == 20
    assert spec.locality == "Hand-written locality" and spec.field_notes == "Own notes"
    last = spec.history.first()
    assert last.history_user == student and "Updated from iNaturalist observation 1" in last.history_change_reason
    assert last.prev_record.decimal_latitude is None  # old values can be restored


def test_update_never_blanks_a_field(student, make_specimen, offline):
    obs, spec = linked(student, make_specimen, description="Tester 77")  # nothing besides the number
    result = inat.update_specimen(obs, student, groups=["field_notes", "region"])
    spec.refresh_from_db()
    assert result["fields"] == [] and spec.field_notes == "Own notes"


def test_update_adds_determination_and_missing_photos(student, make_specimen, offline):
    obs, spec = linked(student, make_specimen)
    result = inat.update_specimen(obs, student, groups=[], add_determination=True, add_photos=True)
    assert result == {"fields": [], "determination": True, "photos": 1}
    assert spec.current_determination.verbatim_name == "Hymenophyllum polyanthos"
    assert inat.update_specimen(obs, student, groups=[], add_photos=True)["photos"] == 0  # not twice


def test_update_needs_edit_rights(client, student, other_student, make_specimen, offline):
    obs, spec = linked(student, make_specimen)
    client.force_login(other_student)
    assert "Update specimen from this observation" not in obs_page(client, obs)
    client.post(reverse("admin:collection_inatobservation_update_specimen", args=[obs.pk]), {"fields": ["date"]})
    spec.refresh_from_db()
    assert spec.day == 19
    with pytest.raises(PermissionError):
        inat.update_specimen(obs, other_student, groups=["date"])


def test_update_page_explains_missing_coordinates_and_same_name(client, student, make_specimen, offline):
    spec = make_specimen(student, number="78")
    o = private_obs(5, description="Tester 78")
    inat.sync("tester", user=student, session=AuthSession([o]), sleep=lambda _: None)  # public: obscured only
    obs = INatObservation.objects.get(inat_id=5)
    inat.update_specimen(obs, student, groups=[], add_determination=True)
    client.force_login(student)
    html = client.get(reverse("admin:collection_inatobservation_update_specimen", args=[obs.pk])).content.decode()
    assert "only the obscured location" in html
    assert 'name="add_determination"' not in html and "the same name" in html
