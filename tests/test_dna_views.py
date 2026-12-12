"""DNA browse pages (issue #3): list, filters, sorting, CSV, detail and edit links."""

import pytest
from django.urls import reverse

from collection.models import Determination, DnaExtraction, Taxon


@pytest.fixture
def dna(student, other_student, make_specimen):
    fern = Taxon.objects.create(genus="Hymenophyllum", specific_epithet="polyanthos", family="Hymenophyllaceae")
    syn = Taxon.objects.create(genus="Mecodium", specific_epithet="polyanthos", accepted=fern)
    other = Taxon.objects.create(genus="Asplenium", specific_epithet="nidus", family="Aspleniaceae")
    a = make_specimen(student, number="10", country="Japan", year=2020)
    b = make_specimen(other_student, number="11", country="French Polynesia", year=2006)
    Determination.objects.create(specimen=a, taxon=syn)
    Determination.objects.create(specimen=b, taxon=other)
    x = DnaExtraction.objects.create(genomic_id="JNG0042", specimen=a, tissue_source="silica gel sample",
                                     plate="4", well="A1", entered_by=student)
    y = DnaExtraction.objects.create(genomic_id="JNG0043", specimen=a, entered_by=student)
    z = DnaExtraction.objects.create(genomic_id="JNG0100", specimen=b, herbarium_barcode="TI-123",
                                     entered_by=other_student)
    return x, y, z


def ids(resp):
    return [row.record.genomic_id for row in resp.context["table"].page.object_list]


def test_dna_list_needs_login(client, db):
    assert client.get(reverse("collection:dna_list")).status_code == 302


@pytest.mark.parametrize("params, expected", [
    ({}, ["JNG0042", "JNG0043", "JNG0100"]),
    ({"q": "jng0100"}, ["JNG0100"]),
    ({"q": "TI-123"}, ["JNG0100"]),
    ({"q": "Mecodium"}, ["JNG0042", "JNG0043"]),
    ({"taxon": "Hymenophyllum"}, ["JNG0042", "JNG0043"]),  # accepted name of a synonym determination
    ({"family": "Aspleniaceae"}, ["JNG0100"]),
    ({"country": "Japan"}, ["JNG0042", "JNG0043"]),
    ({"tissue_source": "silica gel sample"}, ["JNG0042"]),
    ({"plate": "4"}, ["JNG0042"]),
    ({"sort": "-genomic_id"}, ["JNG0100", "JNG0043", "JNG0042"]),
    ({"sort": "family"}, ["JNG0100", "JNG0042", "JNG0043"]),
    ({"sort": "-plate"}, ["JNG0042", "JNG0043", "JNG0100"]),  # blank plates last
])
def test_dna_list_filters_and_sorting(client, student, dna, params, expected):
    client.force_login(student)
    resp = client.get(reverse("collection:dna_list"), params)
    got = ids(resp)
    if "sort" in params and params["sort"] != "-genomic_id":
        assert got[0] == expected[0] and got[-1] == expected[-1]
    else:
        assert got == expected


def test_dna_list_shows_accepted_name_and_links(client, student, dna):
    x, _, _ = dna
    client.force_login(student)
    html = client.get(reverse("collection:dna_list")).content.decode()
    assert "Hymenophyllum polyanthos" in html and "Mecodium" not in html
    assert f'href="{x.get_absolute_url()}"' in html and f'href="{x.specimen.get_absolute_url()}"' in html


def test_dna_csv_export(client, student, dna):
    client.force_login(student)
    resp = client.get(reverse("collection:dna_list"), {"_export": "csv", "country": "Japan"})
    assert resp["Content-Type"].startswith("text/csv")
    body = resp.content.decode()
    assert "JNG0042" in body and "Hymenophyllaceae" in body and "JNG0100" not in body


def test_dna_edit_links_only_where_allowed(client, student, dna):
    x, _, z = dna  # z belongs to other_student's specimen
    client.force_login(student)
    html = client.get(reverse("collection:dna_list")).content.decode()
    assert reverse("admin:collection_dnaextraction_change", args=[x.pk]) in html
    assert reverse("admin:collection_dnaextraction_change", args=[z.pk]) not in html


def test_dna_detail(client, student, dna):
    x, y, z = dna
    client.force_login(student)
    html = client.get(x.get_absolute_url()).content.decode()
    assert "JNG0042" in html and "silica gel sample" in html and "Hymenophyllum polyanthos" in html
    assert "Edit in data entry</a>" in html and y.get_absolute_url() in html  # other DNA from the same specimen
    html = client.get(z.get_absolute_url()).content.decode()
    assert "Edit in data entry</a>" not in html and "read-only for you" in html


def test_specimen_page_links_to_dna(client, student, dna):
    x, _, _ = dna
    client.force_login(student)
    assert f'href="{x.get_absolute_url()}"' in client.get(x.specimen.get_absolute_url()).content.decode()


def test_admin_dna_form_links_to_browse_mode(client, admin_user, dna):
    x, _, _ = dna
    client.force_login(admin_user)
    html = client.get(reverse("admin:collection_dnaextraction_change", args=[x.pk])).content.decode()
    assert "View in browse mode" in html
    link = html.split('class="viewsitelink"')[0].rsplit('href="', 1)[1].split('"')[0]
    assert client.get(link)["Location"].endswith(x.get_absolute_url())
