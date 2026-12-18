from urllib.parse import urlencode

import django_tables2 as tables
from django.urls import reverse
from django.utils.html import format_html
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from .models import DnaExtraction, Specimen
from .sorting import BlanksLastData


class BrowseTable(tables.Table):
    """Missing values sort last; an edit link on rows the user may edit (``edit_url_name``)."""

    edit_url_name = None
    edit = tables.Column(verbose_name="", empty_values=(), orderable=False, exclude_from_export=True,
                         attrs={"td": {"class": "text-end"}})

    def __init__(self, data=None, *args, can_edit=None, **kwargs):
        # can_edit: callable(record) -> bool (permissions.edit_checker); no edit links if not given.
        self.can_edit = can_edit or (lambda record: False)
        if data is not None and hasattr(data, "query"):
            data = BlanksLastData(data)
        super().__init__(data, *args, **kwargs)

    def render_edit(self, record):
        if not self.can_edit(record):
            return ""
        url = reverse(self.edit_url_name, args=[record.pk])
        return format_html('<a class="btn btn-sm btn-outline-success py-0 text-nowrap" href="{}" title="{}">✎ {}</a>',
                           url, _("Edit in data entry"), _("Edit"))


def current_name(specimen):
    det = specimen.current_determination
    return det.display_name if det else "—"


def current_family(specimen):
    det = specimen.current_determination
    return det.current_taxon.family if det and det.current_taxon and det.current_taxon.family else "—"


class SpecimenTable(BrowseTable):
    edit_url_name = "admin:collection_specimen_change"
    # Links carry the list's filters and sort (?list=...), for previous / next on the specimen page.
    label = tables.Column(verbose_name=gettext_lazy("Specimen"),
                          linkify=lambda record, table: table.detail_url(record), order_by=("recorded_by__last_name", "record_number_sort", "record_number", "subcollection"),
                          accessor="pk")
    # sort_name / sort_family are annotated by views.specimen_queryset().
    determination = tables.Column(verbose_name=gettext_lazy("Determination"), empty_values=(), order_by=("sort_name",),
                                  attrs={"td": {"class": "fst-italic"}})
    family = tables.Column(verbose_name=gettext_lazy("Family"), empty_values=(), order_by=("sort_family", "sort_name"))
    event_date = tables.Column(verbose_name=gettext_lazy("Date"), order_by=("year", "month", "day"), accessor="year")
    photo_count = tables.Column(verbose_name=gettext_lazy("Photos"))
    dna_count = tables.Column(verbose_name=gettext_lazy("DNA"))

    class Meta:
        model = Specimen
        fields = ["label", "determination", "family", "country", "county", "locality", "event_date",
                  "life_stage", "photo_count", "dna_count", "edit"]
        attrs = {"class": "table table-sm table-striped table-hover"}
        per_page = 50

    def __init__(self, data=None, *args, list_query="", **kwargs):
        self.list_query = list_query
        super().__init__(data, *args, **kwargs)

    def detail_url(self, record):
        url = record.get_absolute_url()
        return f"{url}?{urlencode({'list': self.list_query})}" if self.list_query else url

    def render_label(self, record):
        return record.label or f"#{record.pk}"

    def render_determination(self, record):
        return current_name(record)

    def render_family(self, record):
        return current_family(record)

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
    identified_as = tables.Column(verbose_name=gettext_lazy("Identified as"), empty_values=())
    authorship = tables.Column(verbose_name=gettext_lazy("Accepted name authorship"), empty_values=())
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


class DnaTable(BrowseTable):
    edit_url_name = "admin:collection_dnaextraction_change"
    genomic_id = tables.Column(verbose_name=gettext_lazy("Genomic ID"), linkify=True)
    specimen = tables.Column(verbose_name=gettext_lazy("Specimen"), linkify=lambda record: record.specimen.get_absolute_url(),
                             order_by=("specimen__recorded_by__last_name", "specimen__record_number_sort",
                                       "specimen__record_number", "specimen__subcollection"))
    # sort_name / sort_family are annotated by views.dna_queryset().
    determination = tables.Column(verbose_name=gettext_lazy("Determination"), empty_values=(), order_by=("sort_name",),
                                  attrs={"td": {"class": "fst-italic"}})
    family = tables.Column(verbose_name=gettext_lazy("Family"), empty_values=(), order_by=("sort_family", "sort_name"))
    country = tables.Column(accessor="specimen__country", verbose_name=gettext_lazy("Country"))
    year = tables.Column(accessor="specimen__year", verbose_name=gettext_lazy("Collected"))
    tissue_source = tables.Column(verbose_name=gettext_lazy("Tissue"))
    extraction_event = tables.Column(verbose_name=gettext_lazy("Extraction"))
    tube_number = tables.Column(verbose_name=gettext_lazy("Tube"))
    herbarium_barcode = tables.Column(verbose_name=gettext_lazy("Barcode"))

    class Meta:
        model = DnaExtraction
        fields = ["genomic_id", "specimen", "determination", "family", "country", "year", "tissue_source",
                  "extraction_event", "plate", "well", "tube_number", "herbarium_barcode", "edit"]
        attrs = {"class": "table table-sm table-striped table-hover"}
        per_page = 50

    def render_specimen(self, record):
        return record.specimen.label or f"#{record.specimen_id}"

    def render_determination(self, record):
        return current_name(record.specimen)

    def render_family(self, record):
        return current_family(record.specimen)

    def value_specimen(self, record):
        return record.specimen.label

    def value_family(self, record):
        det = record.specimen.current_determination
        return det.current_taxon.family if det and det.current_taxon else ""


class DnaExportTable(DnaTable):
    authorship = tables.Column(verbose_name=gettext_lazy("Accepted name authorship"), empty_values=())
    locality = tables.Column(accessor="specimen__locality")
    decimal_latitude = tables.Column(accessor="specimen__decimal_latitude")
    decimal_longitude = tables.Column(accessor="specimen__decimal_longitude")
    notes = tables.Column()

    class Meta(DnaTable.Meta):
        fields = DnaTable.Meta.fields + ["authorship", "locality", "decimal_latitude", "decimal_longitude", "notes"]

    def value_authorship(self, record):
        det = record.specimen.current_determination
        return det.current_taxon.authorship if det and det.current_taxon else ""
