import django_tables2 as tables
from django.urls import reverse
from django.utils.html import format_html

from .models import Specimen
from .sorting import BlanksLastData


class SpecimenTable(tables.Table):
    label = tables.Column(verbose_name="Specimen", linkify=True, order_by=("recorded_by__last_name", "record_number_sort", "record_number", "subcollection"),
                          accessor="pk")
    # sort_name / sort_family are annotated by views.specimen_queryset().
    determination = tables.Column(verbose_name="Determination", empty_values=(), order_by=("sort_name",),
                                  attrs={"td": {"class": "fst-italic"}})
    family = tables.Column(verbose_name="Family", empty_values=(), order_by=("sort_family", "sort_name"))
    event_date = tables.Column(verbose_name="Date", order_by=("year", "month", "day"), accessor="year")
    photo_count = tables.Column(verbose_name="Photos")
    dna_count = tables.Column(verbose_name="DNA")
    edit = tables.Column(verbose_name="", empty_values=(), orderable=False, exclude_from_export=True,
                         attrs={"td": {"class": "text-end"}})

    class Meta:
        model = Specimen
        fields = ["label", "determination", "family", "country", "county", "locality", "event_date",
                  "life_stage", "photo_count", "dna_count", "edit"]
        attrs = {"class": "table table-sm table-striped table-hover"}
        per_page = 50

    def __init__(self, data=None, *args, can_edit=None, **kwargs):
        # can_edit: callable(specimen pk) -> bool; no edit links if not given (e.g. CSV export).
        self.can_edit = can_edit or (lambda pk: False)
        if data is not None and hasattr(data, "query"):
            data = BlanksLastData(data)  # missing values sort last, both directions
        super().__init__(data, *args, **kwargs)

    def render_edit(self, record):
        if not self.can_edit(record.pk):
            return ""
        url = reverse("admin:collection_specimen_change", args=[record.pk])
        return format_html('<a class="btn btn-sm btn-outline-success py-0" href="{}" title="Edit in data entry">'
                           '✎ Edit</a>', url)

    def render_label(self, record):
        return record.label or f"#{record.pk}"

    def render_determination(self, record):
        det = record.current_determination
        return det.display_name if det else "—"

    def render_family(self, record):
        det = record.current_determination
        return det.current_taxon.family if det and det.current_taxon and det.current_taxon.family else "—"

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
    identified_as = tables.Column(verbose_name="Identified as", empty_values=())
    authorship = tables.Column(verbose_name="Accepted name authorship", empty_values=())
    decimal_latitude = tables.Column()
    decimal_longitude = tables.Column()
    elevation_m = tables.Column()
    other_collectors = tables.Column()
    herbaria = tables.Column()
    field_notes = tables.Column()

    class Meta(SpecimenTable.Meta):
        fields = SpecimenTable.Meta.fields + [
            "authorship", "identified_as", "state_province", "site", "decimal_latitude", "decimal_longitude", "elevation_m",
            "other_collectors", "herbaria", "field_notes", "notes",
        ]

    def value_identified_as(self, record):
        det = record.current_determination
        return (det.verbatim_name or (det.taxon.name if det.taxon else "")) if det else ""

    def value_authorship(self, record):
        det = record.current_determination
        return det.current_taxon.authorship if det and det.current_taxon else ""

    def value_family(self, record):
        det = record.current_determination
        return det.current_taxon.family if det and det.current_taxon else ""
