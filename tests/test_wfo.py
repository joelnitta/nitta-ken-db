"""WFO Plant List for non-pteridophytes (synthetic fixture, no downloads)."""

import zipfile

import pytest
from django.contrib.messages import get_messages
from django.urls import reverse

from collection import ppg, wfo
from collection.models import Determination, Taxon, TaxonomyRelease, WfoName
from tests.conftest import WFO_FIXTURE
from tests.test_name_check import specimen_post


class TestImport:
    def test_pteridophytes_and_ppg_ids_left_out(self, wfo_loaded):
        assert wfo_loaded["rows"] == 14 and wfo_loaded["loaded"] == 11
        assert wfo_loaded["pteridophyte_group"] == 2 and wfo_loaded["ppg_id"] == 1
        assert not WfoName.objects.filter(scientific_name__in=["Pteridium aquilinum", "Amauropelta"]).exists()
        assert WfoName.objects.filter(scientific_name="Fooia").exists()  # unplaced names are kept
        rel = TaxonomyRelease.objects.get(source="wfo")
        assert rel.version == "w-test" and rel.n_names == 11

    def test_reads_zip(self, ppg_loaded, tmp_path):
        z = tmp_path / wfo.FILE_NAME
        with zipfile.ZipFile(z, "w") as zf:
            zf.write(WFO_FIXTURE, "classification.csv")
        assert wfo.import_release(z, "w-zip")["loaded"] == 11

    def test_ppg_matcher_ignores_wfo_releases(self, wfo_loaded):
        assert ppg.get_matcher().match("Callistopteris apiifolia").taxon.ppg_id == "t-sp-1"

    def test_reimport_refreshes_taxa_in_use(self, wfo_loaded):
        t = wfo.taxon_from_wfo(WfoName.objects.get(pk="wfo-t-4"))
        assert t.accepted.wfo_id == "wfo-t-1" and t.wfo_version == "w-test"
        WfoName.objects.filter(pk="wfo-t-1").update(family="Changedaceae")
        c = wfo.import_release(WFO_FIXTURE, "w-test-2")
        t.refresh_from_db()
        assert c["taxa_refreshed"] == 2 and t.wfo_version == "w-test-2" and t.in_current_wfo
        assert t.accepted.family == "Clethraceae"

    def test_local_names_linked_on_import(self, ppg_loaded):
        local = Taxon.objects.create(scientific_name="Clethra mexicana", taxonomic_status="local")
        c = wfo.import_release(WFO_FIXTURE, "w-test")
        assert c["local_merged"] == 1 and not Taxon.objects.filter(pk=local.pk).exists()
        assert Taxon.objects.get(wfo_id="wfo-t-1").non_pteridophyte


class TestLookup:
    def test_exact_and_synonym(self, wfo_loaded):
        assert wfo.match("Clethra mexicana").row.wfo_id == "wfo-t-1"
        c = ppg.check_typed_name("Clethra lanata")
        assert c.wfo_row.wfo_id == "wfo-t-4" and "synonym in WFO" in c.warnings[0]
        assert "Clethra mexicana DC." in c.warnings[0]

    def test_homonym_prefers_accepted_and_author_decides(self, wfo_loaded):
        assert wfo.match("Clethra tomentosa").row.wfo_id == "wfo-t-2"
        assert wfo.match("Clethra tomentosa").method == "ambiguous"
        assert wfo.match("Clethra tomentosa", "Hort.").row.wfo_id == "wfo-t-3"

    def test_variant(self, wfo_loaded):
        r = wfo.match("Farfugium japonicum giganteum")
        assert r.row.wfo_id == "wfo-t-6" and r.method == "variant"

    def test_suggestions(self, wfo_loaded):
        c = ppg.check_typed_name("Clethra mexicanna")
        assert c.needs_confirmation and c.suggestions[0].scientific_name == "Clethra mexicana"
        assert "Clethra mexicana DC." in c.warnings[0]
        labels = ppg.format_suggestions(wfo.suggest("Clethra lanatta"))
        assert "Clethra lanata M.Martens & Galeotti [synonym of Clethra mexicana]" in labels

    def test_ppg_comes_first(self, wfo_loaded):
        assert ppg.check_typed_name("Callistopteris apiifolia").taxon.ppg_id == "t-sp-1"

    def test_imports_use_wfo_before_fuzzy_ppg(self, wfo_loaded):
        t, r = ppg.find_or_create_taxon("Marchantia polymorpha")
        assert t.wfo_id == "wfo-t-8" and t.non_pteridophyte and t.family == "Marchantiaceae"
        assert r.method == "exact" and t.taxonomic_status == "accepted"
        t, _ = ppg.find_or_create_taxon("Clethra lanata")
        assert t.is_synonym and t.accepted_taxon.scientific_name == "Clethra mexicana"

    def test_local_guess_uses_wfo_genus(self, wfo_loaded):
        t, r = ppg.find_or_create_taxon("Clethra novaspecies")
        assert t.source == "local" and t.non_pteridophyte and t.needs_review
        t, r = ppg.find_or_create_taxon("Callistopteris novaspecies")
        assert t.source == "local" and not t.non_pteridophyte

    def test_warnings_for_wfo_taxa(self, wfo_loaded):
        assert ppg.taxon_warnings(wfo.taxon_from_wfo(WfoName.objects.get(pk="wfo-t-1"))) == []
        unchecked = wfo.taxon_from_wfo(WfoName.objects.get(pk="wfo-t-7"))
        assert "'unchecked' in WFO" in ppg.taxon_warnings(unchecked)[0]


@pytest.mark.usefixtures("wfo_loaded")
class TestDataEntry:
    def post(self, client, spec, rows):
        return client.post(reverse("admin:collection_specimen_change", args=[spec.pk]), specimen_post(spec, rows))

    def test_typed_wfo_name_creates_taxon(self, client, student, make_specimen):
        spec = make_specimen(student)
        client.force_login(student)
        resp = self.post(client, spec, [{"verbatim_name": "Clethra cf. mexicana"}])
        assert resp.status_code == 302, resp.content[-3000:]
        det = Determination.objects.get(specimen=spec)
        assert det.taxon.wfo_id == "wfo-t-1" and det.identification_qualifier == "cf."
        assert det.taxon.entered_by == student
        assert not [m for m in get_messages(resp.wsgi_request) if "Determination" in str(m)]

    def test_wfo_synonym_saved_with_warning(self, client, student, make_specimen):
        spec = make_specimen(student)
        client.force_login(student)
        resp = self.post(client, spec, [{"verbatim_name": "Clethra lanata"}])
        assert resp.status_code == 302
        assert Determination.objects.get(specimen=spec).display_name == "Clethra mexicana"
        assert any("synonym in WFO" in str(m) for m in get_messages(resp.wsgi_request))

    def test_wfo_typo_stops_form(self, client, student, make_specimen):
        spec = make_specimen(student)
        client.force_login(student)
        resp = self.post(client, spec, [{"verbatim_name": "Clethra mexicanna"}])
        assert resp.status_code == 200 and "Did you mean" in resp.content.decode()
        assert not Determination.objects.filter(specimen=spec).exists()

    def test_no_non_pteridophyte_box(self, client, student, make_specimen):
        spec = make_specimen(student)
        client.force_login(student)
        html = client.get(reverse("admin:collection_specimen_change", args=[spec.pk])).content.decode()
        assert "non_pteridophyte" not in html and "confirm_name.js" in html

    def test_taxon_form_refuses_wfo_name(self, client, student):
        client.force_login(student)
        resp = client.post(reverse("admin:collection_taxon_add"), {
            "scientific_name": "Clethra mexicana", "rank": "species", "taxonomic_status": "local"})
        assert resp.status_code == 200 and "already in WFO" in resp.content.decode()

    def test_taxon_form_new_local_name_guesses_group(self, client, student):
        client.force_login(student)
        resp = client.post(reverse("admin:collection_taxon_add"), {
            "scientific_name": "Clethra ined", "rank": "species", "taxonomic_status": "local",
            "confirm_not_in_ppg": "on"})
        assert resp.status_code == 302
        t = Taxon.objects.get(scientific_name="Clethra ined")
        assert t.source == "local" and t.non_pteridophyte and t.needs_review

    def test_wfo_taxa_read_only(self, client, admin_user):
        t = wfo.taxon_from_wfo(WfoName.objects.get(pk="wfo-t-1"))
        client.force_login(admin_user)
        resp = client.post(reverse("admin:collection_taxon_change", args=[t.pk]), {"scientific_name": "X"})
        t.refresh_from_db()
        assert t.scientific_name == "Clethra mexicana"
