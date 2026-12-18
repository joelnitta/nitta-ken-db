"""Herbarium labels as PDF (issue #6)."""

import re
from decimal import Decimal

import pytest
from django.urls import reverse

from collection import labels
from collection.models import Determination, DnaExtraction, Person, Specimen, Taxon


@pytest.fixture
def specimen(student, make_specimen):
    fern = Taxon.objects.create(genus="Hymenophyllum", specific_epithet="polyanthos", authorship="(Sw.) Sw.",
                                family="Hymenophyllaceae")
    syn = Taxon.objects.create(genus="Mecodium", specific_epithet="polyanthos", accepted=fern)
    s = make_specimen(student, number="4145", subcollection="A", country="French Polynesia",
                      state_province="Society Islands", county="Tahiti", locality="Mt. Example", site="1000 m site",
                      decimal_latitude=Decimal("-17.601234"), decimal_longitude=Decimal("-149.456789"),
                      elevation_m=970, habit="Epiphytic", field_notes="On tree trunk",
                      notes="Sori abundant", internal_notes="Check with the curator", other_collectors="P. Sample",
                      year=2014, month=7, day=22, herbaria="UC, GH")
    Determination.objects.create(specimen=s, taxon=syn, identified_by="J. Nitta", date_identified="2014",
                                 method="morphology")
    DnaExtraction.objects.create(genomic_id="JNG0557", specimen=s, entered_by=student)
    return s


def n_pages(pdf):
    return len(re.findall(rb"/Type /Page\b", pdf))


def test_label_text(specimen):
    p = labels.label_parts(specimen)
    assert p["title"] == "PLANTS OF FRENCH POLYNESIA"
    assert p["family"] == "Hymenophyllaceae"
    assert p["name"] == "Hymenophyllum polyanthos"  # accepted name, not the synonym as determined
    assert p["authorship"] == "(Sw.) Sw."
    assert p["determiner"] == "Det. J. Nitta, 2014 (morphology)"
    assert p["locality"] == "Society Islands, Tahiti. Mt. Example. 1000 m site."
    assert p["position"] == "17.601234° S, 149.456789° W; elev. 970 m"
    assert p["description"] == "Epiphytic. On tree trunk."
    assert p["notes"] == "Sori abundant."
    assert p["collector"] == "Tester 4145A, with P. Sample"
    assert p["date"] == "22 Jul 2014"
    assert p["extra"] == "DNA: JNG0557 · Herbaria: UC, GH"
    assert "curator" not in " ".join(str(v) for v in p.values())  # internal notes never go on labels


def test_label_text_when_little_is_known(student, make_specimen):
    s = make_specimen(student, number="", verbatim_event_date="summer 1989", verbatim_coordinates="17 32 S",
                      life_stage="gametophyte")
    p = labels.label_parts(s)
    assert p["title"] == "PLANTS"
    assert p["name"] == "" and p["family"] == "" and p["determiner"] == ""
    assert p["collector"] == "Tester s.n."
    assert p["date"] == "summer 1989"
    assert p["position"] == "17 32 S"
    assert p["description"] == "Gametophyte."


@pytest.mark.parametrize("year, month, day, expected", [
    (2014, 7, 22, "22 Jul 2014"), (2014, 7, None, "Jul 2014"), (2014, None, 5, "2014"), (None, None, None, ""),
])
def test_format_date(student, make_specimen, year, month, day, expected):
    s = make_specimen(student, year=year, month=month, day=day)
    assert labels.format_date(s) == expected


def test_markup_escapes_and_switches_fonts():
    assert labels.markup("A & B <c>") == "A &amp; B &lt;c&gt;"
    assert labels.markup("Mo‘orea é") == "Mo‘orea é"
    assert labels.markup("Tester 田中") == f'Tester <font name="{labels.JAPANESE_FONT}">田中</font>'
    # A Chinese name keeps one font even though some of its characters are also Japanese.
    assert labels.markup("王小乐") == f'<font name="{labels.CHINESE_FONT}">王小乐</font>'
    assert labels.markup("ʻokina") == "‘okina"


def test_italic_name_keeps_qualifiers_upright():
    assert labels.italic_name("Diplazium cf. grantii") == "<i>Diplazium</i> cf. <i>grantii</i>"
    assert labels.italic_name("Asplenium nidus var. nidus") == "<i>Asplenium</i> <i>nidus</i> var. <i>nidus</i>"


@pytest.mark.parametrize("n, pages", [(1, 1), (8, 1), (9, 2), (17, 3)])
def test_same_number_of_labels_on_every_page(student, make_specimen, n, pages):
    for i in range(n):
        # Labels of very different lengths still take one cell each.
        make_specimen(student, number=str(i), country="Japan", locality="Somewhere " * (i % 3) * 30)
    pdf = labels.labels_pdf(labels.label_queryset(Specimen.objects.all()))
    assert pdf.startswith(b"%PDF")
    assert n_pages(pdf) == pages
    assert labels.PER_PAGE == 8


def test_very_long_label_still_fits(student, make_specimen):
    s = make_specimen(student, field_notes="Long notes. " * 1500)
    assert labels.labels_pdf([s]).startswith(b"%PDF")


def test_labels_view_for_one_specimen(client, student, specimen):
    assert client.get(reverse("collection:specimen_labels"), {"ids": specimen.pk}).status_code == 302  # login
    client.force_login(student)
    resp = client.get(reverse("collection:specimen_labels"), {"ids": str(specimen.pk)})
    assert resp.status_code == 200
    assert resp["Content-Type"] == "application/pdf"
    assert resp["Content-Disposition"] == 'inline; filename="label-Tester_4145A.pdf"'
    assert resp.content.startswith(b"%PDF")


def test_labels_view_uses_list_filters(client, student, make_specimen):
    for i in range(3):
        make_specimen(student, number=str(i), country="Japan")
    make_specimen(student, number="99", country="Fiji")
    client.force_login(student)
    resp = client.get(reverse("collection:specimen_labels"), {"country": "Japan"})
    assert resp.status_code == 200
    assert resp["Content-Disposition"] == 'inline; filename="labels.pdf"'


def test_labels_view_refuses_too_many(client, student, make_specimen, monkeypatch):
    monkeypatch.setattr("collection.views.MAX_LABELS", 2)
    for i in range(3):
        make_specimen(student, number=str(i), country="Japan")
    client.force_login(student)
    resp = client.get(reverse("collection:specimen_labels"), {"country": "Japan"}, follow=True)
    assert resp.redirect_chain[-1][0] == reverse("collection:specimen_list") + "?country=Japan"
    assert "at most 2" in resp.content.decode()


def test_buttons_on_browse_pages(client, student, specimen):
    client.force_login(student)
    html = client.get(reverse("collection:specimen_list"), {"country": "French Polynesia"}).content.decode()
    assert reverse("collection:specimen_labels") + "?country=French+Polynesia" in html
    html = client.get(specimen.get_absolute_url()).content.decode()
    assert f'{reverse("collection:specimen_labels")}?ids={specimen.pk}' in html


def test_admin_action_prints_selected(client, admin_user, specimen, make_specimen, student):
    other = make_specimen(student, number="5")
    client.force_login(admin_user)
    resp = client.post(reverse("admin:collection_specimen_changelist"),
                       {"action": "print_labels", "_selected_action": [specimen.pk, other.pk]})
    assert resp.status_code == 200
    assert resp["Content-Type"] == "application/pdf"


def test_label_institution_setting(settings, specimen):
    settings.LABEL_INSTITUTION = "Herbarium of the Nitta Lab"
    assert labels.label_parts(specimen)["institution"] == "Herbarium of the Nitta Lab"


def test_cjk_person_name(db):
    Person.objects.create(full_name="王小乐")
    assert labels.markup(Person.objects.get().display_name).startswith("<font")


@pytest.mark.parametrize("text, expected", [
    ("Some fertile. Near stream. Images: 2464, 2466, 2467", "Some fertile. Near stream."),
    ("Leaves thick. images: 2891, 2892.", "Leaves thick."),
    ("5 x 5 grid, rock face, 3 pines 200m, pic 2288", "5 x 5 grid, rock face, 3 pines 200m"),
    ("5x5 grid, terrestrial, grid pic 2099", "5x5 grid, terrestrial"),
    ("Same pop as Yamada paper. Pics 1379-1386.", "Same pop as Yamada paper."),
    ("SW side of tree. No field pic.", "SW side of tree."),
    ("Hydathodes obvious. SPECIMEN PICS MISLABELED.", "Hydathodes obvious."),
    ("specimen pics have wrong label", ""),
    # Observations that mention pictures are kept.
    ("Image (MO-207472) matches well at least", "Image (MO-207472) matches well at least"),
    ("Rhizome in my pictures looks radial.", "Rhizome in my pictures looks radial."),
    ("Epiphytic; 3 pics taken later", "Epiphytic; 3 pics taken later"),
])
def test_photo_references_left_off_labels(text, expected):
    assert labels.without_photo_references(text) == expected


def test_label_notes_without_photo_numbers(student, make_specimen):
    s = make_specimen(student, field_notes="Terrestrial. pic 2703", notes="Images: 2964, 2967")
    p = labels.label_parts(s)
    assert p["description"] == "Terrestrial."
    assert p["notes"] == ""



def test_label_preview_on_specimen_page(client, student, specimen):
    client.force_login(student)
    html = client.get(specimen.get_absolute_url()).content.decode()
    assert 'class="nk-label"' in html
    assert "PLANTS OF FRENCH POLYNESIA" in html
    assert "<b><i>Hymenophyllum</i> <i>polyanthos</i> (Sw.) Sw.</b>" in html
    assert "Tester 4145A, with P. Sample" in html and "22 Jul 2014" in html
    assert "Check with the curator</p>" in html  # internal note shown in its own section, not in the label
    label = html.split('class="nk-label"', 1)[1].split("</div></div>", 1)[0]
    assert "curator" not in label


def test_label_preview_escapes_names(student, make_specimen):
    taxon = Taxon.objects.create(genus="<script>", specific_epithet="x&y")
    s = make_specimen(student, number="1")
    Determination.objects.create(specimen=s, taxon=taxon)
    name = labels.label_preview(s)["name_html"]
    assert "<script>" not in name and "&lt;script&gt;" in name and "&amp;" in name
