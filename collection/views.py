"""Read-only browse pages for logged-in users."""

from django.contrib.auth.mixins import LoginRequiredMixin
from django.db.models import Case, Count, F, OuterRef, Prefetch, Q, Subquery, Value, When
from django.db.models.functions import Coalesce, NullIf
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.views.generic import DetailView, ListView, TemplateView
from django_filters.views import FilterView
from django_tables2 import RequestConfig, SingleTableMixin
from django_tables2.export import TableExport

from .filters import SpecimenFilter
from .models import Determination, Specimen, Taxon, TaxonomyRelease
from .permissions import can_edit, can_edit_all, editable_specimens
from .tables import SpecimenExportTable, SpecimenTable


def edit_checker(user):
    """callable(specimen pk) -> may this user edit it? One query, for list and map pages."""
    if can_edit_all(user):
        return lambda pk: True
    ids = set(editable_specimens(user, Specimen.objects.all()).values_list("pk", flat=True))
    return ids.__contains__


PER_PAGE_CHOICES = [25, 50, 100, 250, 500, 1000]
MAX_PER_PAGE = 10000


def per_page(request, default=50):
    """Rows per page from ?per_page= (an integer or "all"), remembered for the session. None = all."""
    value = request.GET.get("per_page")
    if value is not None:
        request.session["per_page"] = value
    else:
        value = request.session.get("per_page", default)
    if value == "all":
        return None
    try:
        return max(10, min(int(value), MAX_PER_PAGE))
    except (TypeError, ValueError):
        return default


def per_page_context(request, current):
    return {
        "per_page": "all" if current is None else current,
        "per_page_choices": sorted(set(PER_PAGE_CHOICES) | ({current} if current else set())),
        "per_page_hidden": [(k, v) for k, values in request.GET.lists() if k not in ("per_page", "page")
                            for v in values],
    }


def querystring_without(request, *names):
    params = request.GET.copy()
    for name in names:
        params.pop(name, None)
    return params.urlencode()


def specimen_queryset():
    # Current determination's accepted name and family, for sorting the table by them.
    current = Determination.objects.filter(specimen=OuterRef("pk"), is_current=True).order_by("pk")
    accepted = Case(When(taxon__accepted__isnull=True, then=F("taxon__scientific_name")),
                    default=F("taxon__accepted__scientific_name"))
    family = Case(When(taxon__accepted__isnull=True, then=F("taxon__family")), default=F("taxon__accepted__family"))
    return (
        Specimen.objects.select_related("recorded_by")
        .prefetch_related(Prefetch("determinations", queryset=Determination.objects.select_related("taxon__accepted")))
        .annotate(
            photo_count=Count("photos", distinct=True), dna_count=Count("dna_extractions", distinct=True),
            sort_name=Subquery(current.annotate(n=Coalesce(
                accepted, NullIf("informal_name", Value("")), NullIf("morphospecies", Value("")))).values("n")[:1]),
            sort_family=Subquery(current.annotate(f=family).values("f")[:1]),
        )
    )


class SpecimenListView(LoginRequiredMixin, SingleTableMixin, FilterView):
    model = Specimen
    table_class = SpecimenTable
    filterset_class = SpecimenFilter
    template_name = "collection/specimen_list.html"

    def get_queryset(self):
        return specimen_queryset()

    def get_table_kwargs(self):
        return {"can_edit": edit_checker(self.request.user)}

    def get_table_pagination(self, table):
        n = per_page(self.request)
        return False if n is None else {"per_page": n}

    def get(self, request, *args, **kwargs):
        if request.GET.get("_export") == "csv":
            filterset = self.filterset_class(request.GET, queryset=self.get_queryset(), request=request)
            table = SpecimenExportTable(filterset.qs)
            RequestConfig(request, paginate=False).configure(table)
            return TableExport("csv", table).response("specimens.csv")
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        query = self.request.GET.copy()
        query.pop("page", None)
        ctx["querystring"] = query.urlencode()
        ctx["querystring_without_bbox"] = querystring_without(self.request, "bbox", "page")
        ctx["total"] = Specimen.objects.count()
        ctx.update(per_page_context(self.request, per_page(self.request)))
        return ctx


class SpecimenDetailView(LoginRequiredMixin, DetailView):
    model = Specimen
    template_name = "collection/specimen_detail.html"

    def get_queryset(self):
        return Specimen.objects.select_related("recorded_by", "entered_by").prefetch_related(
            "determinations__taxon__accepted", "photos", "dna_extractions", "inat_observations")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        spec = self.object
        ctx["can_edit"] = can_edit(self.request.user, spec)
        ctx["plot_survey"] = getattr(spec, "plot_survey", None) if hasattr(spec, "plot_survey") else None
        ctx["history"] = spec.history.select_related("history_user")[:20]
        return ctx


class MapView(LoginRequiredMixin, TemplateView):
    template_name = "collection/map.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["filter"] = SpecimenFilter(self.request.GET, queryset=Specimen.objects.none())
        ctx["querystring"] = self.request.GET.urlencode()
        ctx["querystring_without_bbox"] = querystring_without(self.request, "bbox")
        return ctx


def map_points(request):
    if not request.user.is_authenticated:
        return JsonResponse({"error": "login required"}, status=403)
    qs = SpecimenFilter(request.GET, queryset=specimen_queryset()).qs.filter(decimal_latitude__isnull=False)
    may_edit = edit_checker(request.user)
    points = []
    for s in qs:
        det = s.current_determination
        taxon = det.current_taxon if det else None
        points.append({
            "id": s.pk,
            "label": s.label or f"#{s.pk}",
            "name": det.display_name if det else "",
            "lat": float(s.decimal_latitude),
            "lon": float(s.decimal_longitude),
            "url": s.get_absolute_url(),
            "taxon_id": taxon.pk if taxon else None,
            "taxon": taxon.name if taxon else "",
            "taxon_url": taxon.get_absolute_url() if taxon else "",
            "family": taxon.family if taxon else "",
            "edit_url": reverse("admin:collection_specimen_change", args=[s.pk]) if may_edit(s.pk) else "",
        })
    return JsonResponse({"points": points})


def specimen_counts_by_accepted_taxon():
    """{accepted taxon id: number of specimens currently determined as it or a synonym}."""
    from collections import Counter

    counts = Counter()
    for taxon_id, accepted_id in Determination.objects.filter(is_current=True, taxon__isnull=False).values_list(
            "taxon_id", "taxon__accepted_id"):
        counts[accepted_id or taxon_id] += 1
    return counts


class TaxonListView(LoginRequiredMixin, ListView):
    model = Taxon
    template_name = "collection/taxon_list.html"
    paginate_by = 200

    def get_queryset(self):
        self.show_all = self.request.GET.get("all") == "1"
        q = " ".join(self.request.GET.get("q", "").split())
        self.counts = specimen_counts_by_accepted_taxon()
        qs = Taxon.objects.select_related("accepted")
        if not self.show_all:
            qs = qs.filter(pk__in=list(self.counts))
        if q:
            qs = qs.filter(Q(scientific_name__istartswith=q) | Q(family__iexact=q))
        elif self.show_all:
            qs = qs.none()  # 78k names: ask for a search term
        return qs.order_by("scientific_name", "authorship")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        for t in ctx["object_list"]:
            t.n_specimens = self.counts.get(t.pk, 0)
        ctx["show_all"] = self.show_all
        ctx["release"] = TaxonomyRelease.objects.filter(source="ppg").order_by("-imported_at").first()
        ctx["wfo_release"] = TaxonomyRelease.objects.filter(source="wfo").order_by("-imported_at").first()
        return ctx


class TaxonDetailView(LoginRequiredMixin, DetailView):
    model = Taxon
    template_name = "collection/taxon_detail.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        taxon = self.object.accepted_taxon
        ids = [taxon.pk] + list(taxon.synonyms.values_list("pk", flat=True))
        specs = specimen_queryset().filter(determinations__taxon__in=ids, determinations__is_current=True).distinct()
        table = SpecimenTable(specs, can_edit=edit_checker(self.request.user))
        n = per_page(self.request, default=100)
        RequestConfig(self.request, paginate=False if n is None else {"per_page": n}).configure(table)
        ctx["table"] = table
        ctx.update(per_page_context(self.request, n))
        return ctx
