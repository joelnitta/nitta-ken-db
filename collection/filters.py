import django_filters as df
from django import forms
from django.db.models import Q
from django.utils.translation import gettext_lazy as _

from .models import DnaExtraction, Person, Specimen


def family_choices():
    from .models import Taxon

    values = (Taxon.objects.filter(determinations__is_current=True).exclude(family="")
              .order_by("family").values_list("family", flat=True).distinct())
    return [(f, f) for f in values]


PHOTO_MATCH_CHOICES = [
    ("unchecked", _("Some photos not checked")),
    ("checked", _("All photos high confidence or confirmed")),
    ("rejected", _("Some photos marked as a wrong match")),
    ("no_image", _("Photo records without an image")),
]


def filter_photo_match(qs, value):
    """Specimens by how their photos were matched to the Photos library (Photo.match_status)."""
    from .models import Photo

    def having(**kw):
        return Photo.objects.filter(**kw).values("specimen_id")

    if value == "unchecked":
        return qs.filter(pk__in=having(match_status="unchecked"))
    if value == "checked":
        return (qs.filter(pk__in=having(match_status__in=["high", "confirmed"]))
                .exclude(pk__in=having(match_status__in=["unchecked", "rejected"])))
    if value == "rejected":
        return qs.filter(pk__in=having(match_status="rejected"))
    if value == "no_image":
        return qs.filter(pk__in=having(image=""))
    return qs


def country_choices():
    values = Specimen.objects.exclude(country="").order_by("country").values_list("country", flat=True).distinct()
    return [(c, c) for c in values]


class SpecimenFilter(df.FilterSet):
    q = df.CharFilter(method="search", label=_("Search"),
                      widget=forms.TextInput(attrs={"placeholder": _("number, taxon, locality, JNG ID, photo file…")}))
    taxon = df.CharFilter(method="filter_taxon", label=_("Taxon (accepted name)"),
                          widget=forms.TextInput(attrs={"placeholder": _("e.g. Hymenophyllum")}))
    family = df.ChoiceFilter(label=_("Family"), choices=family_choices, method="filter_family")
    country = df.ChoiceFilter(label=_("Country"), choices=country_choices)
    recorded_by = df.ModelChoiceFilter(queryset=Person.objects.all(), label=_("Collector"))
    year_min = df.NumberFilter(field_name="year", lookup_expr="gte", label=_("Year from"))
    year_max = df.NumberFilter(field_name="year", lookup_expr="lte", label=_("Year to"))
    life_stage = df.ChoiceFilter(label=_("Life stage"), choices=Specimen.LIFE_STAGES)
    has_photo = df.BooleanFilter(method="filter_has", label=_("Has photos"))
    photo_match = df.ChoiceFilter(label=_("Photo match"), choices=PHOTO_MATCH_CHOICES,
                                  method="filter_photo_match")
    has_dna = df.BooleanFilter(method="filter_has", label=_("Has DNA"))
    needs_review = df.BooleanFilter(label=_("Needs review"))
    bbox = df.CharFilter(method="filter_bbox", widget=forms.HiddenInput,
                         label=_("Map area (west,south,east,north)"))

    class Meta:
        model = Specimen
        fields = []

    def search(self, qs, name, value):
        for word in value.split():
            qs = qs.filter(
                Q(record_number__iexact=word)
                | Q(recorded_by__last_name__icontains=word)
                | Q(recorded_by__full_name__icontains=word)
                | Q(other_collectors__icontains=word)
                | Q(locality__icontains=word)
                | Q(site__icontains=word)
                | Q(county__icontains=word)
                | Q(country__icontains=word)
                | Q(determinations__taxon__scientific_name__icontains=word)
                | Q(determinations__taxon__accepted__scientific_name__icontains=word)
                | Q(determinations__verbatim_name__icontains=word)
                | Q(determinations__morphospecies__icontains=word)
                | Q(determinations__informal_name__icontains=word)
                | Q(dna_extractions__genomic_id__iexact=word)
                | Q(photos__original_filename__iexact=word)
            )
        return qs.distinct()

    def filter_taxon(self, qs, name, value):
        """Specimens whose current determination's accepted name starts with the value."""
        value = " ".join(value.split())
        return qs.filter(
            Q(determinations__is_current=True)
            & (Q(determinations__taxon__accepted__isnull=True,
                 determinations__taxon__scientific_name__istartswith=value)
               | Q(determinations__taxon__accepted__scientific_name__istartswith=value))
        ).distinct()

    def filter_family(self, qs, name, value):
        return qs.filter(determinations__is_current=True, determinations__taxon__family=value).distinct()

    def filter_bbox(self, qs, name, value):
        """Specimens inside a map area 'west,south,east,north' (degrees; may cross the antimeridian)."""
        try:
            west, south, east, north = (float(v) for v in value.split(","))
        except ValueError:
            return qs
        qs = qs.filter(decimal_latitude__gte=south, decimal_latitude__lte=north)
        if east - west >= 360:
            return qs  # the whole world is in view
        west, east = ((west + 180) % 360) - 180, ((east + 180) % 360) - 180
        if west <= east:
            return qs.filter(decimal_longitude__gte=west, decimal_longitude__lte=east)
        return qs.filter(Q(decimal_longitude__gte=west) | Q(decimal_longitude__lte=east))

    def filter_photo_match(self, qs, name, value):
        return filter_photo_match(qs, value)

    def filter_has(self, qs, name, value):
        related = {"has_photo": "photos", "has_dna": "dna_extractions"}[name]
        if value is None:
            return qs
        return qs.filter(**{f"{related}__isnull": not value}).distinct()


def dna_choices(field):
    def choices():
        values = (DnaExtraction.objects.exclude(**{field: ""}).order_by(field)
                  .values_list(field, flat=True).distinct())
        return sorted(((v, v) for v in values), key=lambda c: (len(c[0]), c[0]) if c[0].isdigit() else (99, c[0]))
    return choices


class DnaFilter(df.FilterSet):
    q = df.CharFilter(method="search", label=_("Search"),
                      widget=forms.TextInput(attrs={"placeholder": _("JNG ID, specimen number, taxon, barcode…")}))
    taxon = df.CharFilter(method="filter_specimen", label=_("Taxon (accepted name)"),
                          widget=forms.TextInput(attrs={"placeholder": _("e.g. Hymenophyllum")}))
    family = df.ChoiceFilter(label=_("Family"), choices=family_choices, method="filter_specimen")
    country = df.ChoiceFilter(field_name="specimen__country", label=_("Country"), choices=country_choices)
    tissue_source = df.ChoiceFilter(label=_("Tissue"), choices=dna_choices("tissue_source"))
    extraction_event = df.ChoiceFilter(label=_("Extraction"), choices=dna_choices("extraction_event"))
    plate = df.ChoiceFilter(label=_("Plate"), choices=dna_choices("plate"))

    class Meta:
        model = DnaExtraction
        fields = []

    def search(self, qs, name, value):
        for word in value.split():
            qs = qs.filter(
                Q(genomic_id__icontains=word)
                | Q(herbarium_barcode__iexact=word)
                | Q(extraction_event__icontains=word)
                | Q(notes__icontains=word)
                | Q(specimen__record_number__iexact=word)
                | Q(specimen__recorded_by__last_name__icontains=word)
                | Q(specimen__recorded_by__full_name__icontains=word)
                | Q(specimen__determinations__taxon__scientific_name__icontains=word)
                | Q(specimen__determinations__taxon__accepted__scientific_name__icontains=word)
                | Q(specimen__determinations__verbatim_name__icontains=word)
            )
        return qs.distinct()

    def filter_specimen(self, qs, name, value):
        """Taxon and family: the same rules as on the specimen list."""
        specimens = getattr(SpecimenFilter(), f"filter_{name}")(Specimen.objects.all(), name, value)
        return qs.filter(specimen__in=specimens.values("pk"))
