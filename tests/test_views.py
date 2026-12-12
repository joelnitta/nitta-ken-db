"""Browse pages: login required, filters, detail page, CSV and map JSON."""

import pytest
from django.urls import reverse

from collection.models import Determination, DnaExtraction, Photo, Taxon


@pytest.fixture
def data(student, other_student, make_specimen):
    taxon = Taxon.objects.create(genus="Hymenophyllum", specific_epithet="polyanthos")
    syn = Taxon.objects.create(genus="Mecodium", specific_epithet="polyanthos", accepted=taxon)
    a = make_specimen(student, number="10", country="Japan", locality="Takao",
                      decimal_latitude="35.6", decimal_longitude="139.2", year=2020)
    b = make_specimen(other_student, number="11", country="French Polynesia", year=2006)
    Determination.objects.create(specimen=a, taxon=taxon)
    Determination.objects.create(specimen=b, taxon=syn)
    DnaExtraction.objects.create(genomic_id="JNG0042", specimen=a)
    Photo.objects.create(specimen=b, original_filename="IMGP0001")
    return a, b, taxon


def test_login_required(client, db):
    resp = client.get(reverse("collection:specimen_list"))
    assert resp.status_code == 302 and "/accounts/login/" in resp["Location"]


def test_list_and_filters(client, student, data):
    client.force_login(student)
    url = reverse("collection:specimen_list")
    assert b"Tester 10" in client.get(url).content
    resp = client.get(url, {"country": "Japan"})
    assert b"Tester 10" in resp.content and b"Tester 11" not in resp.content
    assert b"Tester 10" in client.get(url, {"q": "JNG0042"}).content
    assert b"Tester 11" in client.get(url, {"q": "IMGP0001"}).content
    resp = client.get(url, {"has_dna": "true"})
    assert b"Tester 10" in resp.content and b"Tester 11" not in resp.content
    # The taxon filter also finds specimens determined under a synonym of the genus searched.
    assert b"Tester 11" in client.get(url, {"taxon": "Hymenophyllum"}).content


def test_csv_export(client, student, data):
    client.force_login(student)
    resp = client.get(reverse("collection:specimen_list"), {"_export": "csv", "country": "Japan"})
    assert resp["Content-Type"].startswith("text/csv")
    body = resp.content.decode()
    assert "Tester 10" in body and "35.6" in body and "Tester 11" not in body


def test_detail_edit_button_only_for_editors(client, student, other_student, data):
    a, b, _ = data
    client.force_login(student)
    assert b">Edit</a>" in client.get(a.get_absolute_url()).content
    resp = client.get(b.get_absolute_url())
    assert b">Edit</a>" not in resp.content and b"read-only for you" in resp.content


def test_map_points(client, student, data):
    client.force_login(student)
    pts = client.get(reverse("collection:map_points")).json()["points"]
    assert len(pts) == 1 and pts[0]["label"] == "Tester 10"
    assert client.get(reverse("collection:map")).status_code == 200


def test_taxon_pages_include_synonyms(client, student, data):
    _, _, taxon = data
    client.force_login(student)
    assert b"polyanthos" in client.get(reverse("collection:taxon_list")).content
    resp = client.get(taxon.get_absolute_url())
    assert b"Tester 10" in resp.content and b"Tester 11" in resp.content


def test_referrer_policy_lets_map_tiles_load(client):
    # OpenStreetMap blocks tile requests without a Referer; send our origin only.
    assert client.get("/accounts/login/")["Referrer-Policy"] == "strict-origin-when-cross-origin"
