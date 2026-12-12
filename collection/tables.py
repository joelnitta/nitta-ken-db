import django_tables2 as tables

from .models import Specimen


class SpecimenTable(tables.Table):
    label = tables.Column(verbose_name="Specimen", linkify=True, order_by=("recorded_by__last_name", "record_number_sort", "record_number", "subcollection"),
                          accessor="pk")
    determination = tables.Column(verbose_name="Determination", empty_values=(), orderable=False)
    event_date = tables.Column(verbose_name="Date", order_by=("year", "month", "day"), accessor="year")
    photo_count = tables.Column(verbose_name="Photos")
    dna_count = tables.Column(verbose_name="DNA")

    class Meta:
        model = Specimen
        fields = ["label", "determination", "country", "county", "locality", "event_date",
                  "life_stage", "photo_count", "dna_count"]
        attrs = {"class": "table table-sm table-striped table-hover"}
        per_page = 50

    def render_label(self, record):
        return record.label or f"#{record.pk}"

    def render_determination(self, record):
        det = record.current_determination
        return det.display_name if det else "—"

    def render_event_date(self, record):
        return record.event_date

    def render_locality(self, value):
        return value if len(value) < 60 else value[:57] + "…"

    def render_photo_count(self, value):
        return value or ""

    def render_dna_count(self, value):
        return value or ""

    # CSV export: full values, coordinates included.
    def value_label(self, record):
        return record.label

    def value_event_date(self, record):
        return record.event_date

    def value_locality(self, value):
        return value


class SpecimenExportTable(SpecimenTable):
    decimal_latitude = tables.Column()
    decimal_longitude = tables.Column()
    elevation_m = tables.Column()
    other_collectors = tables.Column()
    herbaria = tables.Column()
    field_notes = tables.Column()

    class Meta(SpecimenTable.Meta):
        fields = SpecimenTable.Meta.fields + [
            "state_province", "site", "decimal_latitude", "decimal_longitude", "elevation_m",
            "other_collectors", "herbaria", "field_notes", "notes",
        ]
