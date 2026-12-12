import django_filters as df
from django import forms
from django.db.models import Q

from .models import Person, Specimen


def family_choices():
    from .models import Taxon

    values = (Taxon.objects.filter(determinations__is_current=True).exclude(family="")
              .order_by("family").values_list("family", flat=True).distinct())
    return [(f, f) for f in values]


def country_choices():
    values = Specimen.objects.exclude(country="").order_by("country").values_list("country", flat=True).distinct()
    return [(c, c) for c in values]


class SpecimenFilter(df.FilterSet):
    q = df.CharFilter(method="search", label="Search",
                      widget=forms.TextInput(attrs={"placeholder": "number, taxon, locality, JNG ID, photo file…"}))
    taxon = df.CharFilter(method="filter_taxon", label="Taxon (accepted name)",
                          widget=forms.TextInput(attrs={"placeholder": "e.g. Hymenophyllum"}))
    family = df.ChoiceFilter(label="Family", choices=family_choices, method="filter_family")
    country = df.ChoiceFilter(choices=country_choices)
    recorded_by = df.ModelChoiceFilter(queryset=Person.objects.all(), label="Collector")
    year_min = df.NumberFilter(field_name="year", lookup_expr="gte", label="Year from")
    year_max = df.NumberFilter(field_name="year", lookup_expr="lte", label="Year to")
    life_stage = df.ChoiceFilter(choices=Specimen.LIFE_STAGES)
    has_photo = df.BooleanFilter(method="filter_has", label="Has photos")
    has_dna = df.BooleanFilter(method="filter_has", label="Has DNA")
    needs_review = df.BooleanFilter()
    bbox = df.CharFilter(method="filter_bbox", widget=forms.HiddenInput,
                         label="Map area (west,south,east,north)")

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

    def filter_has(self, qs, name, value):
        related = {"has_photo": "photos", "has_dna": "dna_extractions"}[name]
        if value is None:
            return qs
        return qs.filter(**{f"{related}__isnull": not value}).distinct()
