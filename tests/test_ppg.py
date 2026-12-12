"""PPG taxonomy: import, re-import of a newer release, and name matching."""

import csv

import pytest

from collection import ppg
from collection.models import Determination, Taxon, TaxonomyRelease

from .conftest import PPG_FIXTURE


def test_import(ppg_loaded):
    assert ppg_loaded["names"] == 22 and ppg_loaded["created"] == 22
    sp = Taxon.objects.get(ppg_id="t-sp-1")
    assert (sp.scientific_name, sp.genus, sp.specific_epithet) == ("Callistopteris apiifolia", "Callistopteris", "apiifolia")
    assert sp.family == "Hymenophyllaceae" and sp.order_name == "Hymenophyllales"
    assert sp.parent.scientific_name == "Callistopteris"
    syn = Taxon.objects.get(ppg_id="t-syn-5")
    assert syn.accepted_taxon.scientific_name == "Amauropelta rudis"
    assert syn.family == "Thelypteridaceae"  # synonyms take their accepted name's family
    var = Taxon.objects.get(ppg_id="t-var-6")
    assert (var.infraspecific_rank, var.infraspecific_epithet) == ("var.", "okinawaense")
    assert TaxonomyRelease.objects.get().version == "v-test"


def test_reimport_newer_release_updates_in_place(ppg_loaded, tmp_path, student, make_specimen):
    spec = make_specimen(student)
    det = Determination.objects.create(specimen=spec, taxon=Taxon.objects.get(ppg_id="t-sp-1"))
    rows = list(csv.DictReader(open(PPG_FIXTURE, encoding="utf-8")))
    for r in rows:  # PPG sinks Callistopteris apiifolia into Abrodictyum example; drops the unchecked name
        if r["taxonID"] == "t-sp-1":
            r.update(taxonomicStatus="synonym", acceptedNameUsageID="t-sp-3")
    rows = [r for r in rows if r["taxonID"] != "t-unc-1"]
    newer = tmp_path / "ppg.csv"
    with open(newer, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=rows[0].keys())
        w.writeheader()
        w.writerows(rows)
    summary = ppg.import_release(newer, "v-test2")
    assert summary["created"] == 0 and summary["no_longer_in_ppg"] == 1
    det.refresh_from_db()
    assert det.taxon.ppg_id == "t-sp-1"  # still the name as identified
    assert det.display_name == "Abrodictyum example"  # display follows PPG
    assert not Taxon.objects.get(ppg_id="t-unc-1").in_current_ppg


def test_local_names_merged_when_ppg_has_them(db, student, make_specimen):
    local = Taxon.objects.create(scientific_name="Abrodictyum example", genus="Abrodictyum",
                                 specific_epithet="example")
    det = Determination.objects.create(specimen=make_specimen(student), taxon=local)
    summary = ppg.import_release(PPG_FIXTURE, "v-test")
    assert summary["local_merged"] == 1
    det.refresh_from_db()
    assert det.taxon.ppg_id == "t-sp-3"
    assert not Taxon.objects.filter(pk=local.pk).exists()


class TestMatching:
    @pytest.fixture
    def m(self, ppg_loaded):
        return ppg.Matcher()

    def test_exact(self, m):
        assert m.match("Callistopteris apiifolia").taxon.ppg_id == "t-sp-1"

    def test_homonym_prefers_accepted_without_author(self, m):
        r = m.match("Hymenophyllum polyanthos")
        assert r.taxon.ppg_id == "t-sp-4" and r.method == "ambiguous"

    def test_homonym_author_decides(self, m):
        assert m.match("Hymenophyllum polyanthos", "Hook.").taxon.ppg_id == "t-syn-4"

    def test_variants(self, m):
        assert m.match("Diplazium virescens okinawaense").taxon.ppg_id == "t-var-6"
        assert m.match("Callistopteris apiifolia var. apiifolia").method == "variant"

    def test_spelling(self, m):
        r = m.match("Callistopteris societense")
        assert r.taxon.ppg_id == "t-sp-2" and r.method == "spelling"
        assert not m.match("Callistopteris societense", allow_fuzzy=False)

    def test_genus_typo(self, m):
        r = m.match("Amaurpelta rudis")
        assert r.taxon.ppg_id == "t-sp-5" and r.method == "spelling"

    def test_no_match(self, m):
        assert not m.match("Farfugium japonicum")

    def test_find_or_create_local(self, ppg_loaded):
        t, r = ppg.find_or_create_taxon("Farfugium japonicum")
        assert t.taxonomic_status == "local" and t.needs_review and r.method == "local"
        t2, _ = ppg.find_or_create_taxon("Farfugium japonicum")
        assert t2.pk == t.pk


@pytest.mark.parametrize("name,expected", [
    ("Asplenium x kenzoi", "asplenium × kenzoi"),
    ("Asplenium nidus variety musifolium", "asplenium nidus var. musifolium"),
    ("  Asplenium   nidus ", "asplenium nidus"),
])
def test_normalize(name, expected):
    assert ppg.normalize_name(name) == expected
