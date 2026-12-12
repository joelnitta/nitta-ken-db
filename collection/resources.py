"""CSV/Excel import and export definitions (django-import-export).

Imports respect the record-level edit rule: a row that would update an existing
record the user may not edit is rejected; new rows are credited to the user.
"""

from django.core.exceptions import PermissionDenied
from import_export import fields, resources, widgets

from .models import DnaExtraction, Person, Specimen, Taxon
from .permissions import can_edit


class PermissionAwareResource(resources.ModelResource):
    def after_init_instance(self, instance, new, row, **kwargs):
        user = kwargs.get("user")
        if new:
            if user is not None and hasattr(instance, "entered_by_id"):
                instance.entered_by = user
        elif user is not None and not can_edit(user, instance):
            raise PermissionDenied(f"You may not edit {instance} (row {kwargs.get('row_number')}).")
        super().after_init_instance(instance, new, row, **kwargs)


class PersonWidget(widgets.ForeignKeyWidget):
    """Match a collector by display name ('Joel Nitta'); create one if missing."""

    def __init__(self):
        super().__init__(Person)

    def clean(self, value, row=None, **kwargs):
        value = (value or "").strip()
        if not value:
            return None
        for p in Person.objects.all():
            if p.display_name.lower() == value.lower():
                return p
        first, _, last = value.rpartition(" ")
        return Person.objects.create(first_name=first, last_name=last or value)

    def render(self, value, obj=None, **kwargs):
        return value.display_name if value else ""


class SpecimenResource(PermissionAwareResource):
    collector = fields.Field(attribute="recorded_by", column_name="collector", widget=PersonWidget())
    current_name = fields.Field(column_name="current_determination", readonly=True)

    class Meta:
        model = Specimen
        fields = (
            "id", "collector", "other_collectors", "record_number", "subcollection",
            "year", "month", "day", "verbatim_event_date",
            "country", "state_province", "county", "locality", "site",
            "decimal_latitude", "decimal_longitude", "verbatim_coordinates",
            "elevation_m", "elevation_uncertainty_m", "life_stage", "habit", "field_notes",
            "herbaria", "number_of_duplicates", "number_of_sheets", "preparations",
            "notes", "current_name",
        )
        export_order = fields
        skip_unchanged = True
        report_skipped = False

    def dehydrate_current_name(self, obj):
        det = obj.current_determination
        return det.display_name if det else ""


class TaxonResource(PermissionAwareResource):
    class Meta:
        model = Taxon
        fields = (
            "id", "scientific_name", "authorship", "rank", "genus", "specific_epithet",
            "infraspecific_rank", "infraspecific_epithet", "taxonomic_status", "accepted", "family", "notes",
        )
        skip_unchanged = True


class DnaExtractionResource(PermissionAwareResource):
    specimen = fields.Field(
        attribute="specimen", column_name="specimen_id",
        widget=widgets.ForeignKeyWidget(Specimen, "pk"),
    )

    class Meta:
        model = DnaExtraction
        import_id_fields = ("genomic_id",)
        fields = (
            "genomic_id", "specimen", "tissue_source", "extraction_event", "plate", "well",
            "tube_number", "herbarium_barcode", "notes",
        )
        skip_unchanged = True
