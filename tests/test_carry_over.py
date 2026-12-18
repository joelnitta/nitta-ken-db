"""'Save and add next': shared fields carried into the next blank specimen form (#10)."""

from decimal import Decimal

import pytest
from django.urls import reverse

from collection.admin import next_record_number
from collection.models import Specimen

ADD = reverse("admin:collection_specimen_add")


@pytest.mark.parametrize("number, expected", [
    ("4145", "4146"), ("94/059", "94/060"), ("099", "100"), ("JN-7", "JN-8"), ("12a", ""), ("s.n.", ""), ("", ""),
])
def test_next_record_number(number, expected):
    assert next_record_number(number) == expected


@pytest.fixture
def source(student, make_specimen):
    return make_specimen(student, number="4145", subcollection="A", other_collectors="P. Sample",
                         year=2014, month=7, day=22, country="French Polynesia", state_province="Society Islands",
                         county="Tahiti", locality="Mt. Example", decimal_latitude=Decimal("-17.601234"),
                         decimal_longitude=Decimal("-149.456789"), elevation_m=970, herbaria="UC",
                         habit="Epiphytic", field_notes="On tree trunk", notes="Sori abundant")


def form_data(**fields):
    data = {"life_stage": "sporophyte"}
    for prefix in ("determinations", "photos", "dna_extractions"):
        data.update({f"{prefix}-TOTAL_FORMS": "0", f"{prefix}-INITIAL_FORMS": "0"})
    data.update(fields)
    return data


def test_save_and_add_next_opens_a_copied_form(client, student, source):
    client.force_login(student)
    change = reverse("admin:collection_specimen_change", args=[source.pk])
    fields = {f: getattr(source, f) for f in ("record_number", "subcollection", "other_collectors", "year", "month",
                                              "day", "country", "state_province", "county", "locality",
                                              "decimal_latitude", "decimal_longitude", "elevation_m", "herbaria",
                                              "habit", "field_notes", "notes")}
    resp = client.post(change, form_data(recorded_by=source.recorded_by_id, _addnext="1", **fields))
    assert resp.status_code == 302 and resp["Location"] == f"{ADD}?_carry_from={source.pk}"

    resp = client.get(resp["Location"])
    initial = resp.context["adminform"].form.initial
    assert initial["record_number"] == "4146"
    assert initial["recorded_by"] == source.recorded_by_id
    assert initial["locality"] == "Mt. Example" and initial["year"] == 2014 and initial["herbaria"] == "UC"
    for not_copied in ("subcollection", "habit", "field_notes", "notes"):
        assert not_copied not in initial
    html = resp.content.decode()
    assert "Shared fields copied from Tester 4145A." in html and 'name="_confirm_copied"' in html


def test_copied_form_saves_only_when_confirmed(client, student, source):
    client.force_login(student)
    url = f"{ADD}?_carry_from={source.pk}"
    data = form_data(recorded_by=source.recorded_by_id, record_number="4146", locality="Mt. Example")
    resp = client.post(url, data)
    assert resp.status_code == 200 and "tick the box to confirm" in resp.content.decode()
    assert not Specimen.objects.filter(record_number="4146").exists()

    resp = client.post(url, {**data, "_confirm_copied": "1"})
    assert resp.status_code == 302
    new = Specimen.objects.get(record_number="4146")
    assert new.entered_by == student and new.locality == "Mt. Example"


def test_plain_add_form_unchanged(client, student, source):
    client.force_login(student)
    resp = client.get(ADD)
    assert "carried_from" not in resp.context and 'name="_addnext"' in resp.content.decode()
    data = form_data(recorded_by=source.recorded_by_id, record_number="1")
    assert client.post(ADD, data).status_code == 302  # no confirmation needed
