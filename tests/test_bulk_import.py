"""Bulk data entry (issue #4): CSV/Excel import with the same checks as hand entry."""

import datetime
import io

import pytest
import tablib
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from openpyxl import load_workbook

from collection.models import Determination, DnaExtraction, Person, Specimen
from collection.resources import DnaExtractionResource, SpecimenResource


@pytest.fixture
def nitta(db):
    return Person.objects.create(first_name="Joel", last_name="Nitta")


def dataset(header, *rows):
    return tablib.Dataset(*rows, headers=header)


def run(resource_class, data, user, dry_run=True):
    return resource_class().import_data(data, dry_run=dry_run, user=user, raise_errors=False)


def errors_of(result):
    """{row number: {column: [messages]}} of the invalid rows, plus base errors under 0."""
    out = {r.number: {k: [str(m) for m in v] for k, v in r.error_dict.items()} for r in result.invalid_rows}
    if result.base_errors:
        out[0] = [str(e.error) for e in result.base_errors]
    for line, errs in result.row_errors():
        out.setdefault(line, {})["error"] = [str(e.error) for e in errs]
    return out


HEADER = ["collector", "record_number", "year", "month", "day", "country", "decimal_latitude",
          "decimal_longitude", "name", "keep_name"]


class TestSpecimens:
    def test_new_specimens_with_names(self, student, nitta, ppg_loaded):
        data = dataset(HEADER,
                       ["Nitta", "5001", 2024, 5, 17, "Japan", "35.6", "139.2", "Callistopteris apiifolia", ""],
                       ["Joel Nitta", 5002.0, "2024", "", "", "French Polynesia", "", "", "Thelypteris rudis", ""])
        result = run(SpecimenResource, data, student, dry_run=False)
        assert not result.has_errors() and not result.has_validation_errors(), errors_of(result)
        a = Specimen.objects.get(record_number="5001")
        b = Specimen.objects.get(record_number="5002")  # Excel's 5002.0 is kept as 5002
        assert a.recorded_by == nitta and a.entered_by == student and a.event_date == "2024-05-17"
        det = a.current_determination
        assert det.taxon.ppg_id and det.verbatim_name == "Callistopteris apiifolia" and not a.needs_review
        # A synonym is accepted, marked for review with the reason.
        assert b.needs_review and "synonym" in b.review_notes
        assert b.current_determination.display_name != "Thelypteris rudis"

    def test_dry_run_saves_nothing(self, student, nitta, ppg_loaded):
        result = run(SpecimenResource, dataset(HEADER, ["Nitta", "5001", 2024, "", "", "", "", "", "", ""]), student)
        assert not result.has_validation_errors(), errors_of(result)
        assert not Specimen.objects.exists()

    def test_misspelt_name_blocks_until_kept(self, student, nitta, ppg_loaded):
        row = ["Nitta", "5001", 2024, "", "", "", "", "", "Callistopteris apifolia", ""]
        errs = errors_of(run(SpecimenResource, dataset(HEADER, row), student))
        assert "Did you mean" in errs[1]["name"][0] and "apiifolia" in errs[1]["name"][0]
        row[-1] = "yes"
        result = run(SpecimenResource, dataset(HEADER, row), student, dry_run=False)
        assert not result.has_validation_errors(), errors_of(result)
        spec = Specimen.objects.get()
        assert spec.needs_review and spec.current_determination.taxon.source == "local"

    def test_unknown_collector_is_an_error_not_a_new_person(self, student, nitta, ppg_loaded):
        errs = errors_of(run(SpecimenResource, dataset(HEADER, ["Nita", "1", "", "", "", "", "", "", "", ""]), student))
        assert "No person 'Nita'" in errs[1]["collector"][0] and "Joel Nitta" in errs[1]["collector"][0]
        assert Person.objects.count() == 1

    @pytest.mark.parametrize("row, column, message", [
        (["Nitta", "", 2024, "", "", "", "", "", "", ""], "record_number", "Required"),
        (["", "7", 2024, "", "", "", "", "", "", ""], "collector", "Required"),
        (["Nitta", "7", 2024, 13, "", "", "", "", "", ""], "month", "1-12"),
        (["Nitta", "7", 2023, 2, 30, "", "", "", "", ""], "day", "not a date"),
        (["Nitta", "7", datetime.date.today().year + 1, "", "", "", "", "", "", ""], "year", "not plausible"),
        (["Nitta", "7", 2024, "", "", "", "95", "10", "", ""], "decimal_latitude", "between -90 and 90"),
        (["Nitta", "7", 2024, "", "", "", "35", "", "", ""], "decimal_longitude", "both"),
        (["Nitta", "7", 2024, "", "", "", "abc", "1", "", ""], "decimal_latitude", "not a number"),
    ])
    def test_row_checks(self, student, nitta, ppg_loaded, row, column, message):
        errs = errors_of(run(SpecimenResource, dataset(HEADER, row), student))
        assert column in errs[1] and message in " ".join(errs[1][column]), errs

    def test_coordinates_outside_country_are_flagged(self, student, nitta, ppg_loaded):
        row = ["Nitta", "7", 2010, "", "", "French Polynesia", "17.5", "149.8", "", ""]  # signs missing
        run(SpecimenResource, dataset(HEADER, row), student, dry_run=False)
        spec = Specimen.objects.get()
        assert spec.needs_review and "outside French Polynesia" in spec.review_notes

    def test_duplicates_in_file_and_database(self, student, nitta, ppg_loaded):
        Specimen.objects.create(recorded_by=nitta, record_number="100", entered_by=student)
        data = dataset(HEADER, ["Nitta", "100", "", "", "", "", "", "", "", ""],
                       ["Nitta", "101", "", "", "", "", "", "", "", ""],
                       ["Nitta", "101", "", "", "", "", "", "", "", ""])
        errs = errors_of(run(SpecimenResource, data, student))
        assert "already in the database" in errs[1]["record_number"][0]
        assert 2 not in errs and "also in row 2" in errs[3]["record_number"][0]

    def test_unknown_column_is_reported(self, student, nitta, ppg_loaded):
        data = dataset(["collector", "record_numbr"], ["Nitta", "1"])
        errs = errors_of(run(SpecimenResource, data, student))
        assert "Unknown column: record_numbr" in errs[0][0]

    def test_headers_are_forgiving_about_case_and_spaces(self, student, nitta, ppg_loaded):
        data = dataset(["Collector", "Record number", "Year"], ["Nitta", "9", 2001])
        result = run(SpecimenResource, data, student, dry_run=False)
        assert not result.has_errors() and not result.has_validation_errors(), errors_of(result)
        assert Specimen.objects.get().year == 2001

    def test_export_reimport_round_trip_changes_nothing(self, student, nitta, ppg_loaded):
        run(SpecimenResource, dataset(HEADER, ["Nitta", "5001", 2024, 5, 17, "Japan", "35.6", "139.2",
                                               "Callistopteris apiifolia", ""]), student, dry_run=False)
        exported = SpecimenResource().export()
        result = run(SpecimenResource, exported, student, dry_run=False)
        assert not result.has_validation_errors(), errors_of(result)
        assert result.totals["skip"] == 1 and result.totals["update"] == 0
        assert Determination.objects.count() == 1

    def test_reimport_with_new_name_redetermines(self, student, nitta, ppg_loaded):
        run(SpecimenResource, dataset(HEADER, ["Nitta", "5001", 2024, "", "", "", "", "",
                                               "Callistopteris apiifolia", ""]), student, dry_run=False)
        spec = Specimen.objects.get()
        data = dataset(["id", "collector", "record_number", "name", "identified_by"],
                       [spec.pk, "Nitta", "5001", "Thelypteris rudis", "J. Nitta"])
        result = run(SpecimenResource, data, student, dry_run=False)
        assert not result.has_validation_errors(), errors_of(result)
        dets = list(spec.determinations.order_by("created_at"))
        assert len(dets) == 2 and not dets[0].is_current and dets[1].is_current
        assert dets[1].verbatim_name == "Thelypteris rudis" and dets[1].identified_by == "J. Nitta"

    def test_cannot_update_someone_elses_specimen(self, student, other_student, nitta, ppg_loaded):
        spec = Specimen.objects.create(recorded_by=nitta, record_number="1", entered_by=other_student)
        data = dataset(["id", "collector", "record_number", "notes"], [spec.pk, "Nitta", "1", "changed"])
        result = run(SpecimenResource, data, student)
        assert result.has_errors() and "may not edit" in str(result.row_errors()[0][1][0].error)


class TestDna:
    def test_dna_rows_by_specimen_label(self, student, nitta, ppg_loaded):
        spec = Specimen.objects.create(recorded_by=nitta, record_number="3394", subcollection="A", entered_by=student)
        data = dataset(["genomic_id", "specimen", "plate", "well"], ["jng9001", "Nitta 3394A", 4.0, "b7"])
        result = run(DnaExtractionResource, data, student, dry_run=False)
        assert not result.has_validation_errors(), errors_of(result)
        dna = DnaExtraction.objects.get()
        assert (dna.genomic_id, dna.specimen, dna.plate, dna.well) == ("JNG9001", spec, "4", "B7")

    def test_dna_checks(self, student, nitta, ppg_loaded):
        Specimen.objects.create(recorded_by=nitta, record_number="1", entered_by=student)
        data = dataset(["genomic_id", "specimen", "well"],
                       ["JNG1", "Nitta 2", ""], ["JNG2", "Nitta 1", "Z9"], ["JNG3", "Nitta 1", ""],
                       ["JNG3", "Nitta 1", ""])
        errs = errors_of(run(DnaExtractionResource, data, student))
        assert "No specimen 'Nitta 2'" in errs[1]["specimen"][0]
        assert "not a well" in errs[2]["well"][0]
        assert "also in row 3" in errs[4]["genomic_id"][0]


class TestAdmin:
    def test_template_downloads(self, client, student, nitta):
        client.force_login(student)
        resp = client.get(reverse("admin:collection_specimen_import_template", args=["xlsx"]))
        wb = load_workbook(io.BytesIO(resp.content))
        assert wb.sheetnames == ["Specimens", "Help", "People"]
        assert [c.value for c in wb["Specimens"][1]][:3] == ["id", "collector", "record_number"]
        assert "Joel Nitta" in [c.value for c in wb["People"]["A"]]
        resp = client.get(reverse("admin:collection_dnaextraction_import_template", args=["csv"]))
        assert resp.content.decode("utf-8-sig").startswith("genomic_id,specimen,")

    def test_import_page_has_instructions(self, client, student):
        client.force_login(student)
        html = client.get(reverse("admin:collection_specimen_import")).content.decode()
        assert "Excel template" in html and "preview" in html and "keep_name" in html

    def test_upload_preview_then_confirm(self, client, student, nitta, ppg_loaded):
        client.force_login(student)
        csv = "collector,record_number,year,name\nNitta,6001,2020,Callistopteris apiifolia\n"
        resp = client.post(reverse("admin:collection_specimen_import"), {
            "resource": 0, "format": 1,  # IMPORT_EXPORT_FORMATS = [XLSX, CSV]
            "import_file": SimpleUploadedFile("new.csv", csv.encode(), content_type="text/csv")})
        html = resp.content.decode()
        assert "Confirm import" in html and "Callistopteris apiifolia" in html, html[-3000:]
        assert not Specimen.objects.exists()
        form = resp.context["confirm_form"]
        resp = client.post(reverse("admin:collection_specimen_process_import"), form.initial)
        assert resp.status_code == 302
        assert Specimen.objects.get().current_determination.taxon.ppg_id

    def test_upload_with_errors_cannot_be_confirmed(self, client, student, nitta, ppg_loaded):
        client.force_login(student)
        csv = "collector,record_number\nNita,6001\n"
        resp = client.post(reverse("admin:collection_specimen_import"), {
            "resource": 0, "format": 1,
            "import_file": SimpleUploadedFile("bad.csv", csv.encode(), content_type="text/csv")})
        html = resp.content.decode()
        assert 'value="Confirm import"' not in html and "No person &#x27;Nita&#x27;" in html


def test_browse_lists_link_to_bulk_import(client, student):
    client.force_login(student)
    assert reverse("admin:collection_specimen_import") in client.get(reverse("collection:specimen_list")).content.decode()
    assert reverse("admin:collection_dnaextraction_import") in client.get(reverse("collection:dna_list")).content.decode()
