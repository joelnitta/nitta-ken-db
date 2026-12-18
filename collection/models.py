"""Data model for the specimen collection database.

Field names follow Darwin Core (https://dwc.tdwg.org/terms/) where a term fits,
so that a Darwin Core / GBIF export can be added later without renaming.
"""

import datetime
import re

from django.conf import settings
from django.contrib.postgres.indexes import GinIndex, OpClass
from django.db import models
from django.db.models import F
from django.db.models import Q
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from simple_history.models import HistoricalRecords


class TrackedModel(models.Model):
    """Common bookkeeping: who entered a record and when it changed.

    `entered_by` drives the edit permissions (see collection/permissions.py).
    """

    entered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        help_text=_("User who entered this record. Set automatically."), verbose_name=_("entered by"),
    )
    created_at = models.DateTimeField(_("created at"), auto_now_add=True)
    updated_at = models.DateTimeField(_("updated at"), auto_now=True)

    class Meta:
        abstract = True


class Person(TrackedModel):
    """A collector."""

    first_name = models.CharField(_("first name"), max_length=100, blank=True)
    last_name = models.CharField(_("last name"), max_length=100, blank=True)
    full_name = models.CharField(_("full name"),
        max_length=200,
        blank=True,
        help_text=_("Display name; leave blank to use first + last name. "
        "Use for names that don't split, e.g. 'Fukien Exp.'"),
    )
    other_names = models.TextField(_("other names"), blank=True, help_text=_(
        "Other ways this name is written, one per line (e.g. 'A. Ebihara', '海老原 淳'). "
        "Bulk imports match these too. Merging people adds the merged names here."))
    notes = models.TextField(_("notes"), blank=True)
    history = HistoricalRecords()

    class Meta:
        ordering = ["last_name", "first_name", "full_name"]
        verbose_name_plural = _("people")
        verbose_name = _("person")

    def __str__(self):
        return self.display_name

    @property
    def display_name(self):
        if self.full_name:
            return self.full_name
        return " ".join(p for p in [self.first_name, self.last_name] if p) or "(unnamed)"

    @property
    def other_names_list(self):
        return [n.strip() for n in self.other_names.splitlines() if n.strip()]

    @property
    def label_name(self):
        """Name used in specimen labels such as 'Nitta 68'."""
        return self.last_name or self.full_name or ""


class Taxon(TrackedModel):
    """A scientific name.

    Pteridophyte names come from the Pteridophyte Phylogeny Group (PPG) database
    (``ppg_id`` set; refreshed by ``manage.py import_ppg``). Other plants come from
    the World Flora Online Plant List (``wfo_id`` set): only names that are used
    get a Taxon row, created from the ``WfoName`` reference table. Names in
    neither list are "local" names. Synonyms point to their accepted name.
    """

    STATUSES = [
        ("accepted", _("Accepted")),
        ("synonym", _("Synonym")),
        ("unchecked", _("Unchecked")),
        ("local", _("Local name (not in PPG or WFO)")),
    ]

    scientific_name = models.CharField(_("scientific name"),
        max_length=300, db_index=True, default="", help_text=_("Full name without author, e.g. 'Asplenium nidus'.")
    )
    authorship = models.CharField(_("authorship"), max_length=300, blank=True)
    rank = models.CharField(_("rank"), max_length=30, default="species")
    genus = models.CharField(_("genus"), max_length=100, blank=True)
    specific_epithet = models.CharField(_("specific epithet"),
        max_length=100, blank=True, help_text=_("Leave blank for genus-level names.")
    )
    infraspecific_rank = models.CharField(_("infraspecific rank"), max_length=20, blank=True)
    infraspecific_epithet = models.CharField(_("infraspecific epithet"), max_length=100, blank=True)
    taxonomic_status = models.CharField(_("taxonomic status"), max_length=20, choices=STATUSES, default="local")
    nomenclatural_status = models.CharField(_("nomenclatural status"), max_length=30, blank=True)
    name_published_in = models.CharField(_("name published in"), max_length=500, blank=True)
    accepted = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="synonyms",
        help_text=_("If this name is a synonym, the accepted name."), verbose_name=_("accepted"),
    )
    parent = models.ForeignKey(
        "self", on_delete=models.SET_NULL, null=True, blank=True, related_name="children", verbose_name=_("parent")
    )
    family = models.CharField(_("family"), max_length=100, blank=True, db_index=True)
    order_name = models.CharField(max_length=100, blank=True, verbose_name=_("order"))
    ppg_id = models.CharField(
        max_length=40, unique=True, null=True, blank=True, editable=False,
        verbose_name=_("PPG taxon ID"), help_text=_("taxonID in the PPG database (a WFO ID)."),
    )
    ppg_version = models.CharField(_("PPG version"),
        max_length=30, blank=True, editable=False, help_text=_("PPG release this name was last updated from.")
    )
    in_current_ppg = models.BooleanField(_("in current PPG release"),
        default=False, editable=False, help_text=_("Present in the most recently imported PPG release.")
    )
    wfo_id = models.CharField(
        max_length=40, unique=True, null=True, blank=True, editable=False,
        verbose_name=_("WFO taxon ID"), help_text=_("taxonID in the WFO Plant List (non-pteridophytes only)."),
    )
    wfo_version = models.CharField(_("WFO version"),
        max_length=30, blank=True, editable=False, help_text=_("WFO release this name was last updated from.")
    )
    in_current_wfo = models.BooleanField(_("in current WFO release"),
        default=False, editable=False, help_text=_("Present in the most recently imported WFO release.")
    )
    needs_review = models.BooleanField(_("needs review"),
        default=False,
        help_text=_("Set by imports when a name could not be matched to PPG or WFO with confidence."),
    )
    non_pteridophyte = models.BooleanField(
        default=False, verbose_name=_("not a pteridophyte"),
        help_text=_("Seed plant, bryophyte, etc. Set automatically for WFO names."),
    )
    notes = models.TextField(_("notes"), blank=True)
    history = HistoricalRecords()

    class Meta:
        ordering = ["scientific_name", "authorship"]
        verbose_name_plural = _("taxa")
        indexes = [models.Index(fields=["genus", "specific_epithet"])]
        verbose_name = _("taxon")

    def __str__(self):
        label = self.name_with_author
        if self.accepted_id:
            label += f" [synonym of {self.accepted.name}]"
        elif self.non_pteridophyte:
            label += " [not a pteridophyte]"
        elif self.taxonomic_status in ("unchecked", "local"):
            label += f" [{self.taxonomic_status}]"
        return label

    def save(self, *args, **kwargs):
        if not self.scientific_name:
            parts = [self.genus, self.specific_epithet]
            if self.infraspecific_epithet:
                parts += [self.infraspecific_rank, self.infraspecific_epithet]
            self.scientific_name = " ".join(p for p in parts if p)
        super().save(*args, **kwargs)

    @property
    def name(self):
        return self.scientific_name

    @property
    def name_with_author(self):
        return f"{self.scientific_name} {self.authorship}".strip()

    @property
    def is_synonym(self):
        return self.accepted_id is not None

    @property
    def is_from_ppg(self):
        return bool(self.ppg_id)

    @property
    def accepted_taxon(self):
        """The currently accepted name for this taxon (itself unless it is a synonym)."""
        return self.accepted if self.is_synonym else self

    @property
    def source(self):
        return "PPG" if self.ppg_id else "WFO" if self.wfo_id else "local"

    @property
    def external_id(self):
        return self.ppg_id or self.wfo_id or ""

    @property
    def in_current_release(self):
        return self.in_current_ppg if self.ppg_id else self.in_current_wfo if self.wfo_id else True

    @property
    def external_url(self):
        """PPG and WFO share WFO IDs, so both resolve on the WFO Plant List."""
        return f"https://list.worldfloraonline.org/{self.external_id}" if self.external_id else ""

    ppg_url = external_url

    def get_absolute_url(self):
        return reverse("collection:taxon_detail", args=[self.pk])


class TaxonomyRelease(models.Model):
    """A PPG or WFO release imported into the database."""

    SOURCES = [("ppg", _("PPG")), ("wfo", _("WFO Plant List"))]

    source = models.CharField(_("source"), max_length=10, choices=SOURCES, default="ppg")
    version = models.CharField(_("version"), max_length=30)
    source_url = models.URLField(_("source URL"), max_length=500)
    imported_at = models.DateTimeField(_("imported at"), auto_now_add=True)
    n_names = models.PositiveIntegerField(_("number of names"), default=0)
    summary = models.TextField(_("summary"), blank=True)

    class Meta:
        ordering = ["-imported_at"]
        get_latest_by = "imported_at"
        verbose_name = _("taxonomy release")
        verbose_name_plural = _("taxonomy releases")

    def __str__(self):
        return f"PPG {self.version} ({self.imported_at:%Y-%m-%d})"



class WfoName(models.Model):
    """One name from the WFO Plant List, pteridophytes excluded (PPG covers those).

    A plain reference table (~1.6M rows), replaced in bulk by ``manage.py
    import_wfo``. Only names actually used become ``Taxon`` rows.
    """

    TRIGRAM_INDEX = "collection_wfoname_key_trgm"

    wfo_id = models.CharField(max_length=40, primary_key=True)
    scientific_name = models.CharField(max_length=300)
    name_key = models.CharField(max_length=300, help_text="Normalized name used for matching.")
    authorship = models.CharField(max_length=300, blank=True)
    rank = models.CharField(max_length=30, blank=True)
    taxonomic_status = models.CharField(max_length=20, blank=True)
    nomenclatural_status = models.CharField(max_length=50, blank=True)
    name_published_in = models.CharField(max_length=1000, blank=True)
    accepted_wfo_id = models.CharField(max_length=40, blank=True)
    parent_wfo_id = models.CharField(max_length=40, blank=True)
    family = models.CharField(max_length=100, blank=True)
    genus = models.CharField(max_length=100, blank=True)
    major_group = models.CharField(max_length=40, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["name_key"], name="collection_wfoname_key"),
            GinIndex(OpClass(F("name_key"), name="gin_trgm_ops"), name="collection_wfoname_key_trgm"),
        ]

    def __str__(self):
        return f"{self.scientific_name} {self.authorship}".strip()

class Specimen(TrackedModel):
    LIFE_STAGES = [("sporophyte", _("Sporophyte")), ("gametophyte", _("Gametophyte"))]

    # --- Collector and number ---
    recorded_by = models.ForeignKey(
        Person,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="specimens",
        verbose_name=_("collector"),
        help_text=_("Primary collector (the person whose number this is)."),
    )
    other_collectors = models.CharField(_("other collectors"), max_length=500, blank=True)
    record_number = models.CharField(
        max_length=50,
        blank=True,
        verbose_name=_("collection number"),
        help_text=_("Collector's number as written, e.g. '3394' or '94/059'."),
    )
    subcollection = models.CharField(_("subcollection"),
        max_length=10, blank=True, help_text=_("Letter for split collections (A, B…).")
    )
    record_number_sort = models.BigIntegerField(_("record number sort"),
        null=True, blank=True, editable=False, help_text=_("Numeric part of the number, for sorting.")
    )

    # --- Date (partial dates allowed) ---
    year = models.PositiveSmallIntegerField(_("year"), null=True, blank=True)
    month = models.PositiveSmallIntegerField(_("month"), null=True, blank=True)
    day = models.PositiveSmallIntegerField(_("day"), null=True, blank=True)
    verbatim_event_date = models.CharField(_("verbatim event date"), max_length=100, blank=True)

    # --- Locality ---
    country = models.CharField(_("country"), max_length=100, blank=True)
    state_province = models.CharField(
        max_length=100, blank=True, verbose_name=_("state / province / island group")
    )
    county = models.CharField(max_length=100, blank=True, verbose_name=_("county / island"))
    locality = models.TextField(_("locality"), blank=True)
    site = models.CharField(_("site"), max_length=300, blank=True)
    verbatim_locality = models.TextField(_("verbatim locality"), blank=True, help_text=_("Locality as written on the original label."))
    decimal_latitude = models.DecimalField(_("decimal latitude"),
        max_digits=9, decimal_places=6, null=True, blank=True, help_text=_("WGS84; south is negative.")
    )
    decimal_longitude = models.DecimalField(_("decimal longitude"),
        max_digits=9, decimal_places=6, null=True, blank=True, help_text=_("WGS84; west is negative.")
    )
    verbatim_coordinates = models.CharField(_("verbatim coordinates"), max_length=200, blank=True)
    elevation_m = models.IntegerField(null=True, blank=True, verbose_name=_("elevation (m)"))
    elevation_uncertainty_m = models.IntegerField(
        null=True, blank=True, verbose_name=_("elevation uncertainty (m)")
    )

    # --- Description ---
    life_stage = models.CharField(_("life stage"), max_length=20, choices=LIFE_STAGES, default="sporophyte")
    habit = models.CharField(_("habit"),
        max_length=100, blank=True, help_text=_("e.g. terrestrial, epiphytic, epipetric")
    )
    field_notes = models.TextField(_("field notes"), blank=True, help_text=_("Habitat and observations from the field."))

    # --- Voucher ---
    herbaria = models.CharField(_("herbaria"),
        max_length=200, blank=True, help_text=_("Where vouchers are deposited, e.g. 'UC, GH'.")
    )
    number_of_duplicates = models.PositiveSmallIntegerField(_("number of duplicates"), null=True, blank=True)
    number_of_sheets = models.CharField(_("number of sheets"), max_length=100, blank=True)
    preparations = models.CharField(_("preparations"),
        max_length=200, blank=True, help_text=_("e.g. 'packet with DNA', '70% EtOH', 'slide'")
    )
    spore_voucher = models.BooleanField(_("spore voucher"), default=False)
    chromosome_voucher = models.CharField(_("chromosome voucher"), max_length=200, blank=True)
    sent_to = models.CharField(_("sent to"), max_length=200, blank=True)
    missing = models.BooleanField(_("missing"), default=False, help_text=_("Sample could not be found."))
    no_voucher_remaining = models.BooleanField(_("no voucher remaining"), default=False)
    not_a_fern = models.BooleanField(default=False, verbose_name=_("not a pteridophyte"))

    # --- Notes ---
    notes = models.TextField(_("notes"), blank=True)
    internal_notes = models.TextField(_("internal notes"), blank=True, help_text=_("Lab-internal notes (not for labels)."))
    legacy_edits = models.TextField(_("legacy edits"), blank=True, help_text=_("Change notes carried over from OpenRefine."))

    # --- Bookkeeping ---
    editors = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        blank=True,
        related_name="editable_specimens",
        help_text=_("Users allowed to edit this record in addition to the person who entered it."), verbose_name=_("editors"),
    )
    needs_review = models.BooleanField(_("needs review"), default=False)
    review_notes = models.TextField(_("review notes"), blank=True, help_text=_("Problems found by the data import."))
    openrefine_id = models.PositiveIntegerField(_("OpenRefine ID"),
        null=True, blank=True, unique=True, editable=False, help_text=_("specimenID in OpenRefine.")
    )
    history = HistoricalRecords(excluded_fields=["updated_at"])

    class Meta:
        ordering = ["recorded_by__last_name", "record_number_sort", "record_number", "subcollection"]
        permissions = [
            ("edit_all_records", "Can edit and delete all records, whoever entered them"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["recorded_by", "record_number", "subcollection"],
                condition=Q(recorded_by__isnull=False) & ~Q(record_number__in=["", "s.n."]),
                name="unique_collector_number",
            )
        ]
        indexes = [
            models.Index(fields=["country"]),
            models.Index(fields=["year"]),
            models.Index(fields=["record_number"]),
        ]
        verbose_name = _("specimen")
        verbose_name_plural = _("specimens")

    def __str__(self):
        return self.label or f"Specimen #{self.pk}"

    @staticmethod
    def number_sort_key(record_number):
        """'94/059' -> 94059, '3394' -> 3394, 's.n.' -> None."""
        digits = re.sub(r"\D", "", record_number or "")[:18]
        return int(digits) if digits else None

    def save(self, *args, **kwargs):
        self.record_number_sort = self.number_sort_key(self.record_number)
        super().save(*args, **kwargs)

    @property
    def label(self):
        """Short label such as 'Nitta 3394A'."""
        if not self.record_number:
            return ""
        name = self.recorded_by.label_name if self.recorded_by else ""
        return f"{name} {self.record_number}{self.subcollection}".strip()

    @property
    def event_date(self):
        """ISO 8601 date, as precise as known: '1989-08-03', '1989-08' or '1989'."""
        if not self.year:
            return ""
        out = f"{self.year:04d}"
        if self.month:
            out += f"-{self.month:02d}"
            if self.day:
                out += f"-{self.day:02d}"
        return out

    @property
    def current_determination(self):
        dets = [d for d in self.determinations.all() if d.is_current]
        return dets[0] if dets else None

    def get_absolute_url(self):
        return reverse("collection:specimen_detail", args=[self.pk])


class Determination(TrackedModel):
    """An identification of a specimen. A specimen can have several over time.

    ``taxon`` is the name the identifier used, matched to a PPG (or local) name;
    it may be a synonym. Displays use the currently accepted name
    (``current_taxon``), so they follow PPG updates automatically.
    """

    QUALIFIERS = [("cf.", _("cf.")), ("aff.", _("aff.")), ("vel. aff.", _("vel. aff.")), ("?", _("?"))]

    specimen = models.ForeignKey(Specimen, on_delete=models.CASCADE, related_name="determinations", verbose_name=_("specimen"))
    taxon = models.ForeignKey(
        Taxon, on_delete=models.PROTECT, null=True, blank=True, related_name="determinations",
        help_text=_("Name as identified (may be a synonym; the accepted name is shown automatically)."), verbose_name=_("taxon"),
    )
    verbatim_name = models.CharField(
        max_length=300, blank=True, verbose_name=_("name as written"),
        help_text=_("The identification exactly as originally written, e.g. on the label or in OpenRefine."),
    )
    identification_qualifier = models.CharField(
        max_length=20, blank=True, choices=QUALIFIERS, verbose_name=_("qualifier")
    )
    hybrid_formula = models.CharField(_("hybrid formula"), max_length=200, blank=True)
    morphospecies = models.CharField(_("morphospecies"),
        max_length=100, blank=True, help_text=_("Field or working name, e.g. 'ribbon gameto'.")
    )
    informal_name = models.CharField(_("informal name"),
        max_length=100,
        blank=True,
        help_text=_("Name for things without a scientific name, e.g. 'Liverwort', ハシゴシダ."),
    )
    identified_by = models.CharField(_("identified by"), max_length=200, blank=True)
    date_identified = models.CharField(_("date identified"), max_length=30, blank=True, help_text=_("Year or ISO date."))
    method = models.CharField(_("method"),
        max_length=100, blank=True, help_text=_("e.g. morphology, BLAST rbcL-a")
    )
    is_current = models.BooleanField(_("is current"), default=True, help_text=_("The determination currently accepted."))
    remarks = models.TextField(_("remarks"), blank=True)
    history = HistoricalRecords()

    class Meta:
        ordering = ["-is_current", "-date_identified", "-created_at"]
        verbose_name = _("determination")
        verbose_name_plural = _("determinations")

    def __str__(self):
        return self.display_name

    @property
    def current_taxon(self):
        return self.taxon.accepted_taxon if self.taxon else None

    def _format(self, taxon):
        name = taxon.name
        if self.hybrid_formula:
            return f"{taxon.genus} {self.hybrid_formula}".strip()
        if self.identification_qualifier and taxon.specific_epithet and " " in name:
            genus, rest = name.split(" ", 1)
            return f"{genus} {self.identification_qualifier} {rest}"
        return name

    @property
    def display_name(self):
        """Currently accepted name (PPG), with qualifier."""
        if self.taxon:
            return self._format(self.current_taxon)
        return self.informal_name or self.morphospecies or "(undetermined)"

    @property
    def identified_as(self):
        """The name as identified, if it differs from the displayed accepted name."""
        as_written = self.verbatim_name or (self._format(self.taxon) if self.taxon else "")
        return as_written if as_written and as_written != self.display_name else ""


class Plot(TrackedModel):
    """Survey plot (legacy: PhD gametophyte/sporophyte surveys)."""

    name = models.CharField(_("name"), max_length=100, unique=True)
    notes = models.TextField(_("notes"), blank=True)

    class Meta:
        ordering = ["name"]
        verbose_name = _("plot")
        verbose_name_plural = _("plots")

    def __str__(self):
        return self.name


class PlotSurvey(TrackedModel):
    """Plot-survey details for a specimen (legacy PhD data; not part of normal data entry)."""

    specimen = models.OneToOneField(Specimen, on_delete=models.CASCADE, related_name="plot_survey", verbose_name=_("specimen"))
    plot = models.ForeignKey(Plot, on_delete=models.PROTECT, null=True, blank=True, related_name="surveys", verbose_name=_("plot"))
    in_plot = models.BooleanField(_("in plot"), null=True)
    square = models.CharField(_("square"), max_length=20, blank=True)
    dt = models.CharField(max_length=20, blank=True, verbose_name=_("DT"))
    microhabitat = models.TextField(_("microhabitat"), blank=True, help_text=_("'Gameto Net Location' in OpenRefine."))
    history = HistoricalRecords()

    class Meta:
        verbose_name = _("plot survey record")
        verbose_name_plural = _("plot surveys")

    def __str__(self):
        return f"{self.specimen} @ {self.plot or '?'}"


def photo_upload_to(instance, filename):
    return f"photos/{instance.specimen_id or 'unlinked'}/{filename}"


class Photo(TrackedModel):
    SOURCES = [("camera", _("Camera / upload")), ("inaturalist", _("iNaturalist"))]
    MATCH_STATUSES = [
        ("high", _("Matched with high confidence")),
        ("unchecked", _("Match not checked")),
        ("confirmed", _("Match confirmed")),
        ("rejected", _("Wrong match: image removed")),
    ]

    specimen = models.ForeignKey(Specimen, on_delete=models.CASCADE, related_name="photos", verbose_name=_("specimen"))
    image = models.ImageField(_("image"), upload_to=photo_upload_to, blank=True)
    original_filename = models.CharField(_("original filename"),
        max_length=200, blank=True, help_text=_("Camera file name, e.g. IMGP4758 (used in field notes).")
    )
    zoom = models.DecimalField(_("zoom"), max_digits=6, decimal_places=2, null=True, blank=True)
    comments = models.TextField(_("comments"), blank=True)
    source = models.CharField(_("source"), max_length=20, choices=SOURCES, default="camera")
    library_uuid = models.CharField(_("library UUID"),
        max_length=64, blank=True, help_text=_("Apple Photos asset UUID, for photos imported from the library.")
    )
    inat_photo_id = models.BigIntegerField(_("iNaturalist photo ID"), null=True, blank=True)
    match_status = models.CharField(_("photo match"),
        max_length=12, choices=MATCH_STATUSES, blank=True,
        help_text=_("How the image was matched to this photo record when it was imported from the Photos "
                    "library. Empty for photos added by hand or from iNaturalist."),
    )
    photo_date = models.DateField(_("photo date"), null=True, blank=True,
        help_text=_("Date the photo was taken, from the Photos library."))
    openrefine_id = models.PositiveIntegerField(_("OpenRefine ID"), null=True, blank=True, unique=True, editable=False)
    history = HistoricalRecords()

    class Meta:
        ordering = ["specimen", "original_filename"]
        verbose_name = _("photo")
        verbose_name_plural = _("photos")

    def __str__(self):
        return self.original_filename or (self.image.name if self.image else f"Photo #{self.pk}")

    @property
    def days_after_collection(self):
        """Days from the specimen's collection date to the photo date, or None if either is unknown."""
        spec = self.specimen
        if not (self.photo_date and spec.year and spec.month and spec.day):
            return None
        try:
            return (self.photo_date - datetime.date(spec.year, spec.month, spec.day)).days
        except ValueError:
            return None


class DnaExtraction(TrackedModel):
    genomic_id = models.CharField(_("genomic ID"), max_length=30, unique=True, help_text=_("e.g. JNG0001"))
    specimen = models.ForeignKey(Specimen, on_delete=models.PROTECT, related_name="dna_extractions", verbose_name=_("specimen"))
    tissue_source = models.CharField(_("tissue source"),
        max_length=100, blank=True, help_text=_("e.g. silica gel sample, herbarium specimen")
    )
    extraction_event = models.CharField(_("extraction event"), max_length=100, blank=True)
    plate = models.CharField(_("plate"), max_length=20, blank=True)
    well = models.CharField(_("well"), max_length=5, blank=True, help_text=_("e.g. A1"))
    tube_number = models.PositiveIntegerField(_("tube number"), null=True, blank=True)
    herbarium_barcode = models.CharField(_("herbarium barcode"), max_length=50, blank=True)
    notes = models.TextField(_("notes"), blank=True)
    history = HistoricalRecords()

    class Meta:
        ordering = ["genomic_id"]
        verbose_name = _("DNA extraction")
        verbose_name_plural = _("DNA extractions")

    def __str__(self):
        return self.genomic_id

    def get_absolute_url(self):
        return reverse("collection:dna_detail", args=[self.pk])


class INatObservation(models.Model):
    """An observation pulled from iNaturalist. Linked to a specimen when it vouchers one."""

    inat_id = models.BigIntegerField(unique=True, verbose_name=_("iNaturalist ID"))
    url = models.URLField(_("URL"))
    user_login = models.CharField(_("iNaturalist user"), max_length=100)
    observed_on = models.DateField(_("observed on"), null=True, blank=True)
    place_guess = models.CharField(_("place guess"), max_length=500, blank=True)
    latitude = models.DecimalField(_("latitude"), max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(_("longitude"), max_digits=9, decimal_places=6, null=True, blank=True)
    positional_accuracy = models.IntegerField(_("positional accuracy"), null=True, blank=True, help_text=_("metres"))
    geoprivacy = models.CharField(_("geoprivacy"), max_length=20, blank=True)
    obscured = models.BooleanField(_("obscured"),
        default=False, help_text=_("Ticked if iNaturalist shows only an obscured location publicly.")
    )
    true_coordinates = models.BooleanField(_("true coordinates"),
        default=False,
        help_text=_("Ticked if the coordinates here are the observer's true location, fetched while logged in "
                    "to iNaturalist, although iNaturalist shows only an obscured location publicly."),
    )
    taxon_name = models.CharField(_("taxon name"), max_length=200, blank=True)
    taxon_rank = models.CharField(_("taxon rank"), max_length=30, blank=True)
    inat_taxon_id = models.BigIntegerField(_("iNaturalist taxon ID"), null=True, blank=True)
    quality_grade = models.CharField(_("quality grade"), max_length=20, blank=True)
    description = models.TextField(_("description"), blank=True)
    observation_fields = models.JSONField(_("observation fields"), default=dict, blank=True)
    photos = models.JSONField(_("photos"), default=list, blank=True, help_text=_("List of {id, url, license}."))
    raw = models.JSONField(_("raw data"), default=dict, blank=True)
    inat_updated_at = models.DateTimeField(_("iNaturalist updated at"), null=True, blank=True)
    synced_at = models.DateTimeField(_("synced at"), auto_now=True)
    specimen = models.ForeignKey(
        Specimen, on_delete=models.SET_NULL, null=True, blank=True, related_name="inat_observations", verbose_name=_("specimen")
    )
    imported_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+", verbose_name=_("imported by")
    )

    class Meta:
        ordering = ["-observed_on", "-inat_id"]
        verbose_name = _("iNaturalist observation")
        verbose_name_plural = _("iNaturalist observations")

    def __str__(self):
        return f"iNat {self.inat_id}: {self.taxon_name or '?'} ({self.observed_on or 'no date'})"


class UserProfile(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="profile", verbose_name=_("user"))
    inat_login = models.CharField(
        max_length=100, blank=True, verbose_name=_("iNaturalist username")
    )
    inat_last_synced = models.DateTimeField(_("iNaturalist last synced"), null=True, blank=True)
    language = models.CharField(_("language"),
        max_length=10, blank=True, choices=settings.LANGUAGES,
        help_text=_("Interface language. Empty: follow the browser's language."))

    def __str__(self):
        return f"Profile of {self.user}"
