"""The OpenRefine import, run on a small synthetic fixture."""

import csv
from decimal import Decimal
from pathlib import Path

import pytest
from django.core.management import call_command

from collection.models import Determination, DnaExtraction, Photo, PlotSurvey, Specimen, Taxon

FIXTURES = Path(__file__).parent / "fixtures" / "openrefine"


@pytest.fixture
def imported(db, admin_user, ppg_loaded, tmp_path):
    report = tmp_path / "report.csv"
    call_command("import_openrefine", owner="boss", data_dir=FIXTURES, report=report, wipe=True)
    return list(csv.DictReader(open(report, encoding="utf-8")))


def test_counts(imported):
    assert Specimen.objects.count() == 7
    assert DnaExtraction.objects.count() == 2  # JNG0003 points at a missing specimen
    assert Photo.objects.count() == 2  # photo 3 has no specimen
    assert PlotSurvey.objects.count() == 1


def test_specimen_fields(imported):
    s = Specimen.objects.get(openrefine_id=1)
    assert s.label == "Collector 100"
    assert s.event_date == "2006-11-06"
    assert s.verbatim_event_date == ""
    assert abs(s.decimal_latitude - Decimal("-17.540278")) < Decimal("0.00001")
    assert s.decimal_longitude < 0
    assert s.elevation_uncertainty_m == 6
    assert s.entered_by.username == "boss"
    assert s.current_determination.taxon.name == "Callistopteris apiifolia"
    assert not s.needs_review
    assert s.history.first().history_change_reason == "Imported from OpenRefine"


def test_placeholder_epithet_becomes_morphospecies(imported):
    det = Determination.objects.get(specimen__openrefine_id=2)
    assert det.taxon.name == "Diplazium" and det.taxon.ppg_id == "t-gen-dip"
    assert det.morphospecies == "sp1"
    assert det.identification_qualifier == "cf."


def test_repaired_coordinates_are_flagged(imported):
    s = Specimen.objects.get(openrefine_id=2)
    assert s.needs_review and "missing zero" in s.review_notes
    assert s.life_stage == "gametophyte" and s.habit == "epiphytic"
    assert s.plot_survey.plot.name == "Plot_A" and s.plot_survey.square == "3"


def test_sn_and_country(imported):
    s = Specimen.objects.get(openrefine_id=3)
    assert s.record_number == "s.n." and s.country == "United States"
    assert str(s.recorded_by) == "Example Exp."
    assert s.current_determination.informal_name == "Liverwort"


def test_text_number_kept(imported):
    assert Specimen.objects.get(openrefine_id=4).record_number == "94/059"


def test_names_come_from_ppg(imported):
    det = Determination.objects.get(specimen__openrefine_id=1, is_current=True)
    assert det.taxon.ppg_id == "t-sp-1" and det.verbatim_name == "Callistopteris apiifolia"
    assert det.current_taxon.family == "Hymenophyllaceae"
    newgenus = Taxon.objects.get(scientific_name="Newgenus novus")
    assert newgenus.taxonomic_status == "local" and newgenus.needs_review
    assert newgenus.non_pteridophyte  # genus not in PPG: a guess, flagged for review


def test_display_is_accepted_ppg_name(imported):
    det = Determination.objects.get(specimen__openrefine_id=5, is_current=True)
    assert det.display_name == "Amauropelta rudis" and det.identified_as == ""


def test_legacy_author_picks_homonym(imported):
    # The old taxonomy list gives 'Hook.', so this is the synonym of Callistopteris societensis.
    det = Determination.objects.get(specimen__openrefine_id=6, is_current=True)
    assert det.taxon.ppg_id == "t-syn-4"
    assert det.display_name == "Callistopteris societensis"
    assert det.identified_as == "Hymenophyllum polyanthos"


def test_earlier_determination_from_edit_note(imported):
    earlier = Determination.objects.get(specimen__openrefine_id=5, is_current=False)
    assert earlier.verbatim_name == "Thelypteris rudis" and earlier.taxon.ppg_id == "t-syn-5"
    assert "2016-12-30" in earlier.remarks and "name change" in earlier.remarks


def test_numbered_morphospecies(imported):
    det = Determination.objects.get(specimen__openrefine_id=7, is_current=True)
    assert det.taxon.ppg_id == "t-sp-6" and det.morphospecies == "minutum2"
    earlier = Determination.objects.get(specimen__openrefine_id=7, is_current=False)
    assert earlier.taxon is None and earlier.morphospecies == "ribbon gameto"


def test_requires_ppg(db, admin_user, tmp_path):
    from django.core.management.base import CommandError

    with pytest.raises(CommandError, match="import_ppg"):
        call_command("import_openrefine", owner="boss", data_dir=FIXTURES, report=tmp_path / "r.csv", wipe=True)


def test_report(imported):
    issues = " | ".join(r["issue"] for r in imported)
    assert "JNG0003" in {r["legacy_id"] for r in imported}
    assert "differs from linked specimen" in issues
    assert "no matching specimen" in issues


def test_reimport_is_idempotent(imported, tmp_path):
    n_ppg = Taxon.objects.filter(ppg_id__isnull=False).count()
    call_command("import_openrefine", owner="boss", data_dir=FIXTURES, report=tmp_path / "r2.csv", wipe=True)
    assert Specimen.objects.count() == 7
    assert Taxon.objects.filter(ppg_id__isnull=False).count() == n_ppg  # PPG names survive --wipe


def test_number_sort_key(imported):
    assert Specimen.number_sort_key("94/059") == 94059
    assert Specimen.number_sort_key("s.n.") is None
    assert Specimen.objects.get(openrefine_id=4).record_number_sort == 94059


def test_created_history_includes_review_flags(imported):
    """A later edit's history shows only that edit, not the import's review notes."""
    s = Specimen.objects.exclude(review_notes="").first()
    created = s.history.get(history_type="+")
    assert created.review_notes == s.review_notes and created.needs_review == s.needs_review
    s.notes = "edited"
    s.save()
    latest = s.history.first()
    assert [c.field for c in latest.diff_against(latest.prev_record).changes] == ["notes"]
