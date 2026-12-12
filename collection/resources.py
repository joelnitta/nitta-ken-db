"""Bulk data entry: CSV/Excel import and export (django-import-export).

The admin's Import button shows a preview of every row before anything is saved; a
file with any invalid row cannot be imported until it is fixed. The checks here are
the ones hand entry gets:

* the identification (``name``) is looked up in PPG and WFO like a typed name on the
  specimen form; a name that looks misspelt stops the row unless ``keep_name`` is yes;
* the collector must already be under People (a typo must not create a new person);
* a new specimen may not repeat a collector + number that is in the database or
  earlier in the file;
* dates must exist and not be in the future; coordinates must be in range, and are
  checked against the country.

Problems that should not stop the import (a synonym, a name in neither list,
coordinates outside the country) mark the specimen "needs review" with a note, and
show in the preview's review_notes column.

Imports respect the record-level edit rule: a row that would update a record the
user may not edit is rejected; new rows are credited to the user.
"""

import datetime
import difflib
import re

from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q
from django.utils import translation
from django.utils.text import format_lazy
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from import_export import fields, resources, widgets

from . import cleaning, ppg
from .models import Determination, DnaExtraction, Person, Specimen, Taxon
from .permissions import can_edit


class PermissionAwareResource(resources.ModelResource):
    def after_init_instance(self, instance, new, row, **kwargs):
        user = kwargs.get("user")
        if new:
            if user is not None and hasattr(instance, "entered_by_id"):
                instance.entered_by = user
        elif user is not None and not can_edit(user, instance):
            raise PermissionDenied(_("You may not edit {record} (row {n}).").format(record=instance, n=kwargs.get("row_number")))
        super().after_init_instance(instance, new, row, **kwargs)


class DehydratingDiff(resources.Diff):
    """Preview values as exported, so computed columns (the specimen's name) show in the preview too."""

    def __init__(self, resource, instance, new):
        self.left = self.values(resource, instance)
        self.right = []
        self.new = new

    def compare_with(self, resource, instance):
        self.right = self.values(resource, instance)
        if self.new:  # the id given in a dry run is not the one the record will get
            fields = resource.get_import_fields()
            self.right = ["(new)" if f.attribute == "id" else v for f, v in zip(fields, self.right)]

    @staticmethod
    def values(resource, instance):
        return [resource.export_field(f, instance) for f in resource.get_import_fields()]


class SpreadsheetImportMixin:
    """Header checks and readable errors for a resource with a ``columns`` list (name, help)."""

    columns = []

    def get_diff_class(self):
        return DehydratingDiff

    def before_import(self, dataset, **kwargs):
        self._seen = {}  # duplicate keys -> first row number, for repeats within the file
        dataset.headers = [text(h).lower().replace(" ", "_") for h in dataset.headers]
        known = {c for c, _ in self.columns} | {f.column_name for f in self.get_export_fields()}
        unknown = [h for h in dataset.headers if h and h not in known]
        if unknown:
            raise ValueError(
                _("Unknown column: {unknown}. Check the spelling against the template (download it from this "
                  "page); expected columns are: {expected}.").format(
                    unknown=", ".join(unknown), expected=", ".join(c for c, _h in self.columns)))
        for name in self.get_import_id_fields():
            column = self.fields[name].column_name
            if column not in dataset.headers:  # e.g. a hand-made file of new specimens has no id column
                dataset.append_col([""] * len(dataset), header=column)
        super().before_import(dataset, **kwargs)

    def validate_instance(self, instance, import_validation_errors=None, validate_unique=True):
        """Report errors under the spreadsheet's column names (collector, not recorded_by)."""
        try:
            super().validate_instance(instance, import_validation_errors, validate_unique)
        except ValidationError as e:
            columns = {f.attribute: f.column_name for f in self.get_import_fields() if f.attribute}
            raise ValidationError({columns.get(k, k): v for k, v in e.error_dict.items()}) from None


def text(value):
    """A cell as text: Excel gives numbers for cells such as '4466' (sometimes as 4466.0)."""
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return re.sub(r"\s+", " ", str(value)).strip()


class TextWidget(widgets.CharWidget):
    def clean(self, value, row=None, **kwargs):
        return text(value)


class NumberWidget(widgets.DecimalWidget):
    def clean(self, value, row=None, **kwargs):
        try:
            return super().clean(text(value), row, **kwargs)
        except Exception:
            raise ValueError(_("'{value}' is not a number.").format(value=value)) from None


class CollectorWidget(widgets.ForeignKeyWidget):
    """A collector already under People, by full name ('Joel Nitta') or surname ('Nitta')."""

    def __init__(self):
        super().__init__(Person)

    def clean(self, value, row=None, **kwargs):
        value = text(value)
        if not value:
            return None
        people = list(Person.objects.all())
        exact = [p for p in people if value.lower() in {p.display_name.lower(), (p.full_name or "").lower()}]
        if len(exact) == 1:
            return exact[0]
        by_surname = [p for p in people if (p.last_name or "").lower() == value.lower()]
        if len(by_surname) == 1:
            return by_surname[0]
        if len(exact) > 1 or len(by_surname) > 1:
            names = "; ".join(sorted(p.display_name for p in exact or by_surname))
            raise ValueError(_("'{value}' matches more than one person ({names}): use the full name.").format(
                value=value, names=names))
        keys = {}
        for p in people:
            for key in (p.display_name, p.full_name, p.last_name):
                if key:
                    keys.setdefault(key.lower(), set()).add(p.display_name)
        close = difflib.get_close_matches(value.lower(), keys, n=3, cutoff=0.6)
        hint = ""
        if close:
            names = sorted(set().union(*(keys[k] for k in close)))
            hint = " " + _("Did you mean: {suggestions}?").format(suggestions="; ".join(names))
        raise ValueError(_("No person '{value}' under People.").format(value=value) + hint + " "
                         + _("New collectors are added under Data entry → People first."))

    def render(self, value, obj=None, **kwargs):
        return value.display_name if value else ""


def find_specimen(label):
    """The specimen with a label such as 'Nitta 4466' or 'Nitta 3394A' (collector surname or full name)."""
    label = text(label)
    name, _sep, number = label.rpartition(" ")
    if not name or not number:
        return None
    candidates = Specimen.objects.filter(
        Q(recorded_by__last_name__iexact=name) | Q(recorded_by__full_name__iexact=name)).select_related("recorded_by")
    matches = [s for s in candidates if f"{s.record_number}{s.subcollection}".lower() == number.lower()]
    return matches[0] if len(matches) == 1 else None


class SpecimenLabelWidget(widgets.ForeignKeyWidget):
    def __init__(self):
        super().__init__(Specimen)

    def clean(self, value, row=None, **kwargs):
        value = text(value)
        if not value:
            return None
        spec = find_specimen(value)
        if spec is None:
            raise ValueError(_("No specimen '{value}'. Use the label shown on the specimen page, e.g. 'Nitta 4466'.")
                             .format(value=value))
        return spec

    def render(self, value, obj=None, **kwargs):
        return value.label if value else ""


# Columns of the specimen template, with the help text shown in its "Help" sheet.
SPECIMEN_COLUMNS = [
    ("id", gettext_lazy("Leave empty for new specimens. Filled in when you export specimens to correct them; keep it then.")),
    ("collector", gettext_lazy("Required. Main collector as listed under People: full name (Joel Nitta) or surname (Nitta).")),
    ("record_number", gettext_lazy("Required. Collection number, kept as written (4466, 94/059). s.n. if none.")),
    ("subcollection", gettext_lazy("Letter for parts of one collection: A, B…")),
    ("other_collectors", gettext_lazy("Other people present, as written.")),
    ("year", gettext_lazy("Year collected, e.g. 2024.")),
    ("month", gettext_lazy("Month (1-12), if known.")),
    ("day", gettext_lazy("Day of the month, if known.")),
    ("country", gettext_lazy("e.g. Japan, French Polynesia.")),
    ("state_province", gettext_lazy("Prefecture, state or province.")),
    ("county", gettext_lazy("County, municipality or island.")),
    ("locality", gettext_lazy("Where it was collected.")),
    ("site", gettext_lazy("Finer site description.")),
    ("decimal_latitude", gettext_lazy("Decimal degrees; south is negative (-17.5402).")),
    ("decimal_longitude", gettext_lazy("Decimal degrees; west is negative (-149.8270).")),
    ("elevation_m", gettext_lazy("Elevation in metres.")),
    ("elevation_uncertainty_m", gettext_lazy("Uncertainty of the elevation, in metres.")),
    ("life_stage", gettext_lazy("sporophyte (if empty) or gametophyte.")),
    ("habit", gettext_lazy("e.g. terrestrial, epiphytic, epipetric.")),
    ("field_notes", gettext_lazy("Habitat and observations from the field.")),
    ("herbaria", gettext_lazy("Herbaria holding the specimen, e.g. TI, PTBG.")),
    ("number_of_duplicates", gettext_lazy("Number of duplicates.")),
    ("preparations", gettext_lazy("e.g. pressed, silica gel.")),
    ("notes", gettext_lazy("Anything else.")),
    ("name", gettext_lazy("The identification as written: Asplenium nidus, Asplenium cf. nidus, Hymenophyllum sp. 2. "
             "Checked against PPG (pteridophytes) and WFO (other plants).")),
    ("identified_by", gettext_lazy("Who identified it.")),
    ("date_identified", gettext_lazy("Year or date (2024 or 2024-05-17).")),
    ("keep_name", gettext_lazy("Put yes to keep a name that is in neither PPG nor WFO when the import suggests "
                  "similar names (it is then flagged for review).")),
]


class SpecimenResource(SpreadsheetImportMixin, PermissionAwareResource):
    columns = SPECIMEN_COLUMNS
    required_columns = {"collector", "record_number"}
    collector = fields.Field(attribute="recorded_by", column_name="collector", widget=CollectorWidget())
    record_number = fields.Field(attribute="record_number", column_name="record_number", widget=TextWidget())
    subcollection = fields.Field(attribute="subcollection", column_name="subcollection", widget=TextWidget())
    decimal_latitude = fields.Field(attribute="decimal_latitude", column_name="decimal_latitude", widget=NumberWidget())
    decimal_longitude = fields.Field(attribute="decimal_longitude", column_name="decimal_longitude",
                                     widget=NumberWidget())
    # Identification: not specimen fields. A new name becomes the current determination (after_save_instance).
    name = fields.Field(column_name="name")
    identified_by = fields.Field(column_name="identified_by")
    date_identified = fields.Field(column_name="date_identified")
    keep_name = fields.Field(column_name="keep_name")
    accepted_name = fields.Field(column_name="accepted_name", readonly=True)

    class Meta:
        model = Specimen
        fields = tuple(c for c, _ in SPECIMEN_COLUMNS) + ("accepted_name", "needs_review", "review_notes")
        export_order = fields
        skip_unchanged = True
        report_skipped = False

    # --- export ----------------------------------------------------------------------------------

    def _current(self, obj):
        return obj.current_determination if obj.pk else None

    def dehydrate_name(self, obj):
        det = self._current(obj)
        return (det.verbatim_name or det.display_name) if det else ""

    def dehydrate_identified_by(self, obj):
        det = self._current(obj)
        return det.identified_by if det else ""

    def dehydrate_date_identified(self, obj):
        det = self._current(obj)
        return det.date_identified if det else ""

    def dehydrate_keep_name(self, obj):
        return ""

    def dehydrate_accepted_name(self, obj):
        det = self._current(obj)
        return det.display_name if det else ""

    # --- import ----------------------------------------------------------------------------------

    def before_import(self, dataset, **kwargs):
        self._flagged = []  # (row number, [notes]) of rows that will be marked needs review
        super().before_import(dataset, **kwargs)

    def after_import(self, dataset, result, **kwargs):
        result.flagged = self._flagged  # listed above the preview (admin/collection/bulk_import.html)
        super().after_import(dataset, result, **kwargs)

    def import_field(self, field, instance, row, is_m2m=False, **kwargs):
        if field.attribute in ("needs_review", "review_notes"):
            return  # set by the checks below, not by the file
        super().import_field(field, instance, row, is_m2m, **kwargs)

    def import_instance(self, instance, row, **kwargs):
        errors = {}
        try:
            super().import_instance(instance, row, **kwargs)
        except ValidationError as e:
            errors = e.update_error_dict(errors)
        warnings = []
        self.check_specimen(instance, row, errors, warnings, kwargs.get("row_number"))
        self.check_name(instance, row, errors, warnings)
        with translation.override("en"):  # notes saved with the record are in English for everyone
            english = [str(w) for w in warnings]
        new = [(w, en) for w, en in zip(warnings, english) if en not in instance.review_notes]
        if new:
            self._flagged.append((kwargs.get("row_number"), [w for w, _en in new]))
            instance.needs_review = True
            instance.review_notes = "\n".join(filter(None, [instance.review_notes, *(en for _w, en in new)]))
        if errors:
            raise ValidationError(errors)

    def check_specimen(self, spec, row, errors, warnings, row_number):
        def error(field, message):
            errors.setdefault(field, []).append(ValidationError(message))

        spec.record_number = cleaning.normalize_record_number(spec.record_number)
        spec.subcollection = spec.subcollection.upper()
        if spec.recorded_by_id is None and "recorded_by" not in errors:
            error("recorded_by", _("Required: the main collector."))
        if not spec.record_number:
            error("record_number", _("Required (s.n. if the specimen has no number)."))
        if spec.recorded_by_id and spec.record_number and spec.record_number != "s.n.":
            key = (spec.recorded_by_id, spec.record_number, spec.subcollection)
            label = f"{spec.recorded_by.label_name} {spec.record_number}{spec.subcollection}"
            if key in self._seen and self._seen[key] != row_number:
                error("record_number", _("{label} is also in row {n} of this file.").format(label=label, n=self._seen[key]))
            elif Specimen.objects.filter(recorded_by_id=key[0], record_number=key[1],
                                         subcollection=key[2]).exclude(pk=spec.pk).exists():
                error("record_number", _("{label} is already in the database. To correct it, edit it in data "
                                         "entry, or export it and import it again with its id.").format(label=label))
            self._seen.setdefault(key, row_number)

        # Date
        y, m, d = spec.year, spec.month, spec.day
        today = datetime.date.today()
        if m is not None and not 1 <= m <= 12:
            error("month", _("Month must be 1-12, not {month}.").format(month=m))
        elif d is not None and m is None:
            error("day", _("A day needs a month."))
        elif m is not None and y is None:
            error("month", _("A month needs a year."))
        elif y is not None:
            if not 1800 <= y <= today.year:
                error("year", _("Year {year} is not plausible.").format(year=y))
            else:
                try:
                    if datetime.date(y, m or 1, d or 1) > today:
                        error("year", _("The date is in the future."))
                except ValueError:
                    error("day", _("{date} is not a date.").format(date=f"{y}-{m}-{d}"))

        # Place
        if spec.country:
            country, island, note, review = cleaning.normalize_country(spec.country)
            spec.country = country
            if island and not spec.county:
                spec.county = island
            if review:
                warnings.append(format_lazy(gettext_lazy("Check the country: {note}."), note=note))
        lat, lon = spec.decimal_latitude, spec.decimal_longitude
        if (lat is None) != (lon is None):
            error("decimal_latitude" if lat is None else "decimal_longitude",
                  _("Give both latitude and longitude, or neither."))
        elif lat is not None:
            if not -90 <= lat <= 90:
                error("decimal_latitude", _("Latitude must be between -90 and 90."))
            elif not -180 <= lon <= 180:
                error("decimal_longitude", _("Longitude must be between -180 and 180."))
            elif lat == 0 and lon == 0:
                warnings.append(gettext_lazy("Coordinates are 0, 0: probably missing."))
            elif cleaning.in_bounds(float(lat), float(lon), spec.country) is False:
                warnings.append(format_lazy(gettext_lazy(
                    "Coordinates {lat}, {lon} are outside {country}: check the signs (south and west are negative)."),
                    lat=lat, lon=lon, country=spec.country))
        if spec.elevation_m is not None and not -500 <= spec.elevation_m <= 9000:
            error("elevation_m", _("Elevation {m} m is not plausible.").format(m=spec.elevation_m))

        stage = (spec.life_stage or "").strip().lower()
        spec.life_stage = stage or "sporophyte"

    def check_name(self, spec, row, errors, warnings):
        spec._pending_name = None
        typed = text(row.get("name"))
        if not typed:
            return
        det = spec.current_determination if spec.pk else None
        if det is not None:
            same = {det.verbatim_name, det.display_name, det.taxon.name if det.taxon else "",
                    det.current_taxon.name if det.current_taxon else ""}
            if typed.lower() in {s.lower() for s in same if s}:
                return  # unchanged (e.g. a re-imported export)
        check = ppg.check_typed_name(typed)
        if check.needs_confirmation and not cleaning.parse_bool(row.get("keep_name")):
            errors.setdefault("name", []).append(ValidationError(
                _("'{name}' is not in PPG or WFO. Did you mean: {suggestions}? Fix the spelling, or put yes in "
                  "keep_name if the name is right.").format(
                    name=check.name, suggestions=ppg.format_suggestions(check.suggestions))))
            return
        warnings.extend(format_lazy(gettext_lazy("Name '{name}': {warning}"), name=typed, warning=w)
                        for w in check.warnings)
        spec._pending_name = (typed, check, text(row.get("identified_by")), text(row.get("date_identified")))

    def skip_row(self, instance, original, row, import_validation_errors=None):
        if getattr(instance, "_pending_name", None):
            return False  # a new identification is a change even if no specimen field changed
        return super().skip_row(instance, original, row, import_validation_errors)

    def after_save_instance(self, instance, row, **kwargs):
        super().after_save_instance(instance, row, **kwargs)
        pending = getattr(instance, "_pending_name", None)
        if not pending:
            return
        typed, check, identified_by, date_identified = pending
        user = kwargs.get("user")
        taxon = ppg.resolve_check(check, entered_by=user, note="Bulk import.")
        instance.determinations.filter(is_current=True).update(is_current=False)
        Determination.objects.create(
            specimen=instance, taxon=taxon, verbatim_name=typed, identification_qualifier=check.qualifier,
            morphospecies=check.morphospecies, identified_by=identified_by, date_identified=date_identified,
            is_current=True, entered_by=user)
        instance._pending_name = None
        if hasattr(instance, "_prefetched_objects_cache"):
            instance._prefetched_objects_cache.pop("determinations", None)


class TaxonResource(PermissionAwareResource):
    class Meta:
        model = Taxon
        fields = (
            "id", "scientific_name", "authorship", "rank", "genus", "specific_epithet",
            "infraspecific_rank", "infraspecific_epithet", "taxonomic_status", "accepted", "family", "notes",
        )
        skip_unchanged = True


DNA_COLUMNS = [
    ("genomic_id", gettext_lazy("Required. Unique DNA ID, e.g. JNG0001. An existing ID updates that record.")),
    ("specimen", gettext_lazy("Required. Specimen label as on its page, e.g. Nitta 4466 or Nitta 3394A.")),
    ("tissue_source", gettext_lazy("e.g. silica gel sample, herbarium specimen.")),
    ("extraction_event", gettext_lazy("Extraction batch, e.g. Nectandra-1.")),
    ("plate", gettext_lazy("Plate number or name.")),
    ("well", gettext_lazy("Well on the plate, A1 to P24.")),
    ("tube_number", gettext_lazy("Tube number, if not on a plate.")),
    ("herbarium_barcode", gettext_lazy("Barcode of the herbarium sheet sampled.")),
    ("notes", gettext_lazy("Anything else.")),
]
WELL_RE = re.compile(r"^[A-P](0?[1-9]|1[0-9]|2[0-4])$")


class DnaExtractionResource(SpreadsheetImportMixin, PermissionAwareResource):
    columns = DNA_COLUMNS
    required_columns = {"genomic_id", "specimen"}
    genomic_id = fields.Field(attribute="genomic_id", column_name="genomic_id", widget=TextWidget())
    specimen = fields.Field(attribute="specimen", column_name="specimen", widget=SpecimenLabelWidget())
    plate = fields.Field(attribute="plate", column_name="plate", widget=TextWidget())
    well = fields.Field(attribute="well", column_name="well", widget=TextWidget())

    class Meta:
        model = DnaExtraction
        import_id_fields = ("genomic_id",)
        fields = tuple(c for c, _ in DNA_COLUMNS)
        export_order = fields
        skip_unchanged = True

    def import_instance(self, instance, row, **kwargs):
        errors = {}
        try:
            super().import_instance(instance, row, **kwargs)
        except ValidationError as e:
            errors = e.update_error_dict(errors)
        gid = instance.genomic_id = instance.genomic_id.upper()
        row_number = kwargs.get("row_number")
        if not gid:
            errors.setdefault("genomic_id", []).append(ValidationError(_("Required.")))
        elif self._seen.setdefault(gid, row_number) != row_number:
            errors.setdefault("genomic_id", []).append(
                ValidationError(_("{label} is also in row {n} of this file.").format(label=gid, n=self._seen[gid])))
        if instance.specimen_id is None and "specimen" not in errors:
            errors.setdefault("specimen", []).append(ValidationError(_("Required: the specimen label, e.g. Nitta 4466.")))
        instance.well = instance.well.upper()
        if instance.well and not WELL_RE.match(instance.well):
            errors.setdefault("well", []).append(ValidationError(_("'{well}' is not a well (A1 to P24).").format(well=instance.well)))
        if errors:
            raise ValidationError(errors)
