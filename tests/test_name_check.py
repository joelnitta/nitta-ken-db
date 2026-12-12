"""Spelling checks for names entered by hand (PPG fixture, no real data)."""

import pytest
from django.contrib.messages import get_messages
from django.urls import reverse

from collection import ppg
from collection.models import Determination, Specimen, Taxon


@pytest.fixture
def m(ppg_loaded):
    return ppg.get_matcher()


class TestParse:
    @pytest.mark.parametrize("text, expected", [
        ("Callistopteris apiifolia", ("Callistopteris apiifolia", "", "", "")),
        ("Callistopteris apiifolia (C.Presl) Copel.", ("Callistopteris apiifolia", "(C.Presl) Copel.", "", "")),
        ("Callistopteris cf. apiifolia", ("Callistopteris apiifolia", "", "cf.", "")),
        ("Hymenophyllum aff polyanthos Hook.", ("Hymenophyllum polyanthos", "Hook.", "aff.", "")),
        ("Diplazium virescens var. okinawaense (Tagawa) Sa.Kurata",
         ("Diplazium virescens var. okinawaense", "(Tagawa) Sa.Kurata", "", "")),
        ("Hymenophyllum sp. 2", ("Hymenophyllum", "", "", "sp. 2")),
        ("Hymenophyllum", ("Hymenophyllum", "", "", "")),
        ("Crepidomanes humile and minutum", ("Crepidomanes humile and minutum", "", "", "")),
    ])
    def test_parse(self, text, expected):
        assert ppg.parse_typed_name(text) == expected


class TestCheck:
    def test_accepted_name_is_quiet(self, m):
        c = ppg.check_typed_name("Callistopteris apiifolia", m)
        assert c.taxon.ppg_id == "t-sp-1" and c.warnings == [] and not c.needs_confirmation

    def test_synonym_warns_with_accepted_name(self, m):
        c = ppg.check_typed_name("Thelypteris rudis", m)
        assert c.taxon.ppg_id == "t-syn-5"
        assert "synonym" in c.warnings[0] and "Amauropelta rudis" in c.warnings[0]

    def test_unchecked_warns(self, m):
        c = ppg.check_typed_name("Pteris oddname", m)
        assert c.taxon.ppg_id == "t-unc-1" and "unchecked" in c.warnings[0]

    def test_misspelling_needs_confirmation(self, m):
        c = ppg.check_typed_name("Callistopteris apifolia", m)
        assert c.taxon is None and c.needs_confirmation
        assert [t.ppg_id for t in c.suggestions][:1] == ["t-sp-1"]
        assert ppg.NOT_IN_PPG in c.warnings[0]

    def test_misspelt_genus_suggests(self, m):
        c = ppg.check_typed_name("Calistopteris apiifolia", m)
        assert c.needs_confirmation and c.suggestions[0].ppg_id == "t-sp-1"
        assert "genus 'Calistopteris' is not in PPG" in c.warnings[0]

    def test_unknown_name_is_allowed_with_warning(self, m):
        c = ppg.check_typed_name("Abrodictyum moorea", m)  # nothing similar in the fixture
        assert c.taxon is None and not c.needs_confirmation
        assert ppg.NOT_IN_PPG in c.warnings[0] and "local name" in c.warnings[0]

    def test_homonym_without_author_warns(self, m):
        c = ppg.check_typed_name("Hymenophyllum polyanthos", m)
        assert c.taxon.ppg_id == "t-sp-4" and "different authors" in c.warnings[0]
        c = ppg.check_typed_name("Hymenophyllum polyanthos Hook.", m)
        assert c.taxon.ppg_id == "t-syn-4" and "synonym" in c.warnings[0]

    def test_existing_local_name(self, m):
        Taxon.objects.create(scientific_name="Clethra mexicana", taxonomic_status="local")
        c = ppg.check_typed_name("Clethra mexicana", m)
        assert c.taxon.scientific_name == "Clethra mexicana" and ppg.NOT_IN_PPG in c.warnings[0]

    def test_chosen_taxon_warnings(self, m):
        assert ppg.taxon_warnings(Taxon.objects.get(ppg_id="t-sp-1")) == []
        assert "synonym" in ppg.taxon_warnings(Taxon.objects.get(ppg_id="t-syn-3"))[0]


def specimen_post(spec, det_rows):
    """POST data for the specimen change form with determination inline rows."""
    data = {
        "record_number": spec.record_number, "life_stage": "sporophyte", "recorded_by": spec.recorded_by_id,
        **{f"{p}-TOTAL_FORMS": "0" for p in ("photos", "dna_extractions")},
        **{f"{p}-INITIAL_FORMS": "0" for p in ("photos", "dna_extractions")},
        "determinations-TOTAL_FORMS": str(len(det_rows)), "determinations-INITIAL_FORMS": "0",
    }
    for i, row in enumerate(det_rows):
        data.update({f"determinations-{i}-{k}": v for k, v in row.items()})
        data.setdefault(f"determinations-{i}-is_current", "on")
    return data


@pytest.mark.usefixtures("ppg_loaded")
class TestSpecimenForm:
    def post(self, client, spec, rows):
        return client.post(reverse("admin:collection_specimen_change", args=[spec.pk]), specimen_post(spec, rows))

    def test_typed_ppg_name_is_linked(self, client, student, make_specimen):
        spec = make_specimen(student)
        client.force_login(student)
        resp = self.post(client, spec, [{"verbatim_name": "Callistopteris cf. apiifolia"}])
        assert resp.status_code == 302, resp.content[-3000:]
        det = Determination.objects.get(specimen=spec)
        assert det.taxon.ppg_id == "t-sp-1" and det.identification_qualifier == "cf."
        assert det.entered_by == student

    def test_synonym_saved_with_warning(self, client, student, make_specimen):
        spec = make_specimen(student)
        client.force_login(student)
        rudis = Taxon.objects.get(ppg_id="t-syn-5")
        resp = self.post(client, spec, [{"taxon": rudis.pk}])
        assert resp.status_code == 302
        assert Determination.objects.get(specimen=spec).display_name == "Amauropelta rudis"
        msgs = [str(x) for x in get_messages(resp.wsgi_request)]
        assert any("synonym" in x and "Amauropelta rudis" in x for x in msgs)

    def test_misspelling_blocks_until_confirmed(self, client, student, make_specimen):
        spec = make_specimen(student)
        client.force_login(student)
        resp = self.post(client, spec, [{"verbatim_name": "Callistopteris apifolia"}])
        assert resp.status_code == 200
        assert "Did you mean" in resp.content.decode() and "Callistopteris apiifolia" in resp.content.decode()
        assert not Determination.objects.filter(specimen=spec).exists()
        assert not Taxon.objects.filter(scientific_name="Callistopteris apifolia").exists()

        resp = self.post(client, spec, [{"verbatim_name": "Callistopteris apifolia", "confirm_not_in_ppg": "on"}])
        assert resp.status_code == 302
        det = Determination.objects.get(specimen=spec)
        assert det.taxon.taxonomic_status == "local" and det.taxon.needs_review
        assert det.taxon.entered_by == student
        msgs = [str(x) for x in get_messages(resp.wsgi_request)]
        assert any(ppg.NOT_IN_PPG in x for x in msgs)

    def test_unknown_name_saved_with_warning(self, client, student, make_specimen):
        spec = make_specimen(student)
        client.force_login(student)
        resp = self.post(client, spec, [{"verbatim_name": "Abrodictyum moorea comb. ined."}])
        assert resp.status_code == 302
        det = Determination.objects.get(specimen=spec)
        assert det.taxon.scientific_name == "Abrodictyum moorea" and det.taxon.authorship == "comb. ined."
        assert det.taxon.taxonomic_status == "local"
        msgs = [str(x) for x in get_messages(resp.wsgi_request)]
        assert any(ppg.NOT_IN_PPG in x for x in msgs)

    def test_unchanged_legacy_rows_are_not_rechecked(self, client, student, make_specimen):
        spec = make_specimen(student)
        det = Determination.objects.create(specimen=spec, verbatim_name="Callistopteris apifolia",
                                           entered_by=student)
        client.force_login(student)
        data = specimen_post(spec, [])
        data.update({"determinations-TOTAL_FORMS": "1", "determinations-INITIAL_FORMS": "1",
                     "determinations-0-id": det.pk, "determinations-0-specimen": spec.pk,
                     "determinations-0-verbatim_name": "Callistopteris apifolia",
                     "determinations-0-is_current": "on", "locality": "edited"})
        resp = client.post(reverse("admin:collection_specimen_change", args=[spec.pk]), data)
        assert resp.status_code == 302
        assert Specimen.objects.get(pk=spec.pk).locality == "edited"


@pytest.mark.usefixtures("ppg_loaded")
class TestTaxonForm:
    url = staticmethod(lambda: reverse("admin:collection_taxon_add"))

    def test_existing_ppg_name_is_refused(self, client, student):
        client.force_login(student)
        resp = client.post(self.url(), {"scientific_name": "Thelypteris rudis", "rank": "species",
                                        "taxonomic_status": "local"})
        assert resp.status_code == 200 and "already in PPG" in resp.content.decode()

    def test_misspelling_needs_confirmation(self, client, student):
        client.force_login(student)
        data = {"scientific_name": "Amauropelta rudiss", "rank": "species", "taxonomic_status": "local"}
        resp = client.post(self.url(), data)
        assert resp.status_code == 200 and "Amauropelta rudis" in resp.content.decode()
        resp = client.post(self.url(), {**data, "confirm_not_in_ppg": "on"})
        assert resp.status_code == 302
        t = Taxon.objects.get(scientific_name="Amauropelta rudiss")
        assert t.needs_review and t.taxonomic_status == "local" and t.entered_by == student

    def test_new_name_saved_with_warning(self, client, student):
        client.force_login(student)
        resp = client.post(self.url(), {"scientific_name": "Clethra mexicana", "rank": "species",
                                        "taxonomic_status": "accepted"})
        assert resp.status_code == 302
        t = Taxon.objects.get(scientific_name="Clethra mexicana")
        assert t.taxonomic_status == "local" and t.needs_review
        msgs = [str(x) for x in get_messages(resp.wsgi_request)]
        assert any(ppg.NOT_IN_PPG in x and "genus 'Clethra'" in x for x in msgs)


@pytest.mark.usefixtures("ppg_loaded")
class TestNonPteridophyte:
    def post(self, client, spec, rows, **extra):
        data = specimen_post(spec, rows)
        data.update(extra)
        return client.post(reverse("admin:collection_specimen_change", args=[spec.pk]), data)

    def test_box_skips_checks(self, client, student, make_specimen):
        spec = make_specimen(student)
        client.force_login(student)
        # Close to a PPG name, but ticked as non-pteridophyte: no confirmation, no warning.
        resp = self.post(client, spec, [{"verbatim_name": "Callistopteris apifolia Smith",
                                         "non_pteridophyte": "on"}])
        assert resp.status_code == 302, resp.content[-3000:]
        det = Determination.objects.get(specimen=spec)
        assert det.taxon.scientific_name == "Callistopteris apifolia" and det.taxon.authorship == "Smith"
        assert det.taxon.non_pteridophyte and not det.taxon.needs_review
        assert Specimen.objects.get(pk=spec.pk).not_a_fern
        assert not [m for m in get_messages(resp.wsgi_request) if "Determination" in str(m)]

    def test_specimen_flag_skips_checks(self, client, student, make_specimen):
        spec = make_specimen(student, not_a_fern=True)
        client.force_login(student)
        resp = self.post(client, spec, [{"verbatim_name": "Clethra mexicana"}], not_a_fern="on")
        assert resp.status_code == 302
        assert Determination.objects.get(specimen=spec).taxon.non_pteridophyte

    def test_box_reuses_existing_local_name(self, client, student, make_specimen):
        Taxon.objects.create(scientific_name="Clethra mexicana", taxonomic_status="local", needs_review=True)
        spec = make_specimen(student)
        client.force_login(student)
        self.post(client, spec, [{"verbatim_name": "Clethra mexicana", "non_pteridophyte": "on"}])
        t = Taxon.objects.get(scientific_name="Clethra mexicana")
        assert t.non_pteridophyte and not t.needs_review

    def test_box_ignored_for_ppg_taxon(self, client, student, make_specimen):
        spec = make_specimen(student)
        client.force_login(student)
        resp = self.post(client, spec, [{"taxon": Taxon.objects.get(ppg_id="t-sp-1").pk,
                                         "non_pteridophyte": "on"}])
        assert resp.status_code == 302
        assert not Specimen.objects.get(pk=spec.pk).not_a_fern
        assert any("was ignored" in str(m) for m in get_messages(resp.wsgi_request))

    def test_taxon_form_box_skips_checks(self, client, student):
        client.force_login(student)
        resp = client.post(reverse("admin:collection_taxon_add"), {
            "scientific_name": "Amauropelta rudiss", "rank": "species", "taxonomic_status": "local",
            "non_pteridophyte": "on"})
        assert resp.status_code == 302
        t = Taxon.objects.get(scientific_name="Amauropelta rudiss")
        assert t.non_pteridophyte and not t.needs_review
        assert not list(get_messages(resp.wsgi_request))[1:]  # only the 'added' message

    def test_imports_treat_unknown_genus_as_non_pteridophyte(self):
        t, r = ppg.find_or_create_taxon("Clethra mexicana")
        assert t.non_pteridophyte and t.needs_review and "non-pteridophyte" in r.note  # a guess
        t, r = ppg.find_or_create_taxon("Callistopteris moorea")
        assert not t.non_pteridophyte and t.needs_review

    def test_no_warnings_for_non_pteridophyte_taxon(self):
        t = Taxon.objects.create(scientific_name="Aster", taxonomic_status="local", non_pteridophyte=True)
        assert ppg.taxon_warnings(t) == []
        assert str(t) == "Aster [not a pteridophyte]"
