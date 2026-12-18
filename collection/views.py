"""Read-only browse pages for logged-in users."""

import copy
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.auth.views import redirect_to_login
from django.db.models import Case, Count, F, OuterRef, Prefetch, Q, Subquery, Value, When
from django.db.models.functions import Coalesce, NullIf
from django.http import HttpResponse, JsonResponse, QueryDict
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import translation
from django.utils.translation import gettext as _
from django.views.generic import DetailView, ListView, TemplateView
from django_filters.views import FilterView
from django_tables2 import RequestConfig, SingleTableMixin
from django_tables2.export import TableExport

from .filters import DnaFilter, SpecimenFilter
from .labels import MAX_LABELS, label_preview, labels_response
from .models import Determination, DnaExtraction, Specimen, Taxon, TaxonomyRelease
from .permissions import can_edit, edit_checker
from .tables import DnaExportTable, DnaTable, SpecimenExportTable, SpecimenTable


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


def current_name_annotations(specimen_ref="pk"):
    """sort_name / sort_family: the current determination's accepted name and family, for sorting."""
    current = Determination.objects.filter(specimen=OuterRef(specimen_ref), is_current=True).order_by("pk")
    accepted = Case(When(taxon__accepted__isnull=True, then=F("taxon__scientific_name")),
                    default=F("taxon__accepted__scientific_name"))
    family = Case(When(taxon__accepted__isnull=True, then=F("taxon__family")), default=F("taxon__accepted__family"))
    return {
        "sort_name": Subquery(current.annotate(n=Coalesce(
            accepted, NullIf("informal_name", Value("")), NullIf("morphospecies", Value("")))).values("n")[:1]),
        "sort_family": Subquery(current.annotate(f=family).values("f")[:1]),
    }


NEWEST_FIRST = [F(f).desc(nulls_last=True) for f in ("year", "month", "day")]


def specimen_queryset():
    return (
        Specimen.objects.select_related("recorded_by")
        .prefetch_related(Prefetch("determinations", queryset=Determination.objects.select_related("taxon__accepted")))
        .annotate(photo_count=Count("photos", distinct=True), dna_count=Count("dna_extractions", distinct=True),
                  **current_name_annotations())
        # Newest first; undated specimens last. Explicit, because Django drops Meta.ordering from
        # GROUP BY queries, which left the list (and its pages) in no fixed order. pk last makes
        # ties stable.
        .order_by(*NEWEST_FIRST, *Specimen._meta.ordering, "pk")
    )


def dna_queryset():
    return (
        DnaExtraction.objects.select_related("specimen__recorded_by")
        .prefetch_related(Prefetch("specimen__determinations",
                                   queryset=Determination.objects.select_related("taxon__accepted")))
        .annotate(**current_name_annotations("specimen_id"))
    )


class PerPageMixin:
    """Rows per page from the ?per_page= selector (collection/_per_page.html)."""

    def get_table_pagination(self, table):
        n = per_page(self.request)
        return False if n is None else {"per_page": n}

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        query = self.request.GET.copy()
        query.pop("page", None)
        ctx["querystring"] = query.urlencode()
        ctx.update(per_page_context(self.request, per_page(self.request)))
        return ctx


class SpecimenListView(LoginRequiredMixin, PerPageMixin, SingleTableMixin, FilterView):
    model = Specimen
    table_class = SpecimenTable
    filterset_class = SpecimenFilter
    template_name = "collection/specimen_list.html"

    def get_queryset(self):
        return specimen_queryset()

    def get_table_kwargs(self):
        return {"can_edit": edit_checker(self.request.user),
                "list_query": querystring_without(self.request, "page", "per_page", "_export")}

    def get(self, request, *args, **kwargs):
        if request.GET.get("_export") == "csv":
            filterset = self.filterset_class(request.GET, queryset=self.get_queryset(), request=request)
            with translation.override("en"):  # downloaded data has the same headers for everyone
                table = SpecimenExportTable(filterset.qs)
                RequestConfig(request, paginate=False).configure(table)
                return TableExport("csv", table).response("specimens.csv")
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["querystring_without_bbox"] = querystring_without(self.request, "bbox", "page")
        ctx["total"] = Specimen.objects.count()
        return ctx


def browse_neighbours(request, specimen):
    """Previous and next specimen in the browse list this page was opened from: its filters and
    sort come in ?list=..., and are applied exactly as the list applies them (SpecimenTable).
    Without ?list=, the whole collection in the list's default order."""
    list_query = request.GET.get("list", "")
    list_request = copy.copy(request)
    list_request.GET = QueryDict(list_query)
    filterset = SpecimenFilter(list_request.GET, queryset=specimen_queryset(), request=list_request)
    table = SpecimenTable(filterset.qs)
    RequestConfig(list_request, paginate=False).configure(table)
    ids = list(table.data.data.values_list("pk", flat=True))
    try:
        i = ids.index(specimen.pk)
    except ValueError:
        return None  # not in that list (e.g. edited since, so no longer matches the filters)
    suffix = "?" + urlencode({"list": list_query}) if list_query else ""

    def url(pk):
        return reverse("collection:specimen_detail", args=[pk]) + suffix

    return {"previous_url": url(ids[i - 1]) if i > 0 else "",
            "next_url": url(ids[i + 1]) if i + 1 < len(ids) else "",
            "position": i + 1, "total": len(ids),
            "list_url": reverse("collection:specimen_list") + ("?" + list_query if list_query else "")}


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
        ctx["label"] = label_preview(spec)
        ctx["nav"] = browse_neighbours(self.request, spec)
        return ctx


@login_required
def specimen_labels(request):
    """Herbarium labels (PDF) for ?ids=1,2,3, or else for the specimen list's current filters."""
    if "ids" in request.GET:
        ids = [int(i) for i in request.GET["ids"].split(",") if i.strip().isdigit()]
        queryset = Specimen.objects.filter(pk__in=ids)
    else:
        queryset = SpecimenFilter(request.GET, queryset=Specimen.objects.all(), request=request).qs
    n = queryset.count()
    if n > MAX_LABELS:
        messages.error(request, _("That is {n} specimens; labels can be made for at most {max} at a time. "
                                  "Narrow the filters and try again.").format(n=n, max=MAX_LABELS))
        return redirect(reverse("collection:specimen_list") + "?" + querystring_without(request, "ids"))
    return labels_response(queryset)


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
            "edit_url": reverse("admin:collection_specimen_change", args=[s.pk]) if may_edit(s) else "",
        })
    return JsonResponse({"points": points})


class DnaListView(LoginRequiredMixin, PerPageMixin, SingleTableMixin, FilterView):
    model = DnaExtraction
    table_class = DnaTable
    filterset_class = DnaFilter
    template_name = "collection/dna_list.html"

    def get_queryset(self):
        return dna_queryset()

    def get_table_kwargs(self):
        return {"can_edit": edit_checker(self.request.user)}

    def get(self, request, *args, **kwargs):
        if request.GET.get("_export") == "csv":
            filterset = self.filterset_class(request.GET, queryset=self.get_queryset(), request=request)
            with translation.override("en"):
                table = DnaExportTable(filterset.qs)
                RequestConfig(request, paginate=False).configure(table)
                return TableExport("csv", table).response("dna_extractions.csv")
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["total"] = DnaExtraction.objects.count()
        return ctx


class DnaDetailView(LoginRequiredMixin, DetailView):
    model = DnaExtraction
    template_name = "collection/dna_detail.html"
    context_object_name = "dna"

    def get_queryset(self):
        return DnaExtraction.objects.select_related("specimen__recorded_by", "entered_by").prefetch_related(
            "specimen__determinations__taxon__accepted", "specimen__dna_extractions")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["can_edit"] = can_edit(self.request.user, self.object)
        ctx["others"] = [x for x in self.object.specimen.dna_extractions.all() if x.pk != self.object.pk]
        ctx["history"] = self.object.history.select_related("history_user")[:20]
        return ctx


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


def media_auth(request):
    """Answer the web server's check before it serves an uploaded file (photos).

    On the server, Caddy serves /media/ itself but first asks this view (see
    deploy/Caddyfile): logged-in users get 204 and the file; anyone else is sent
    to the login page, then back to the file.
    """
    if request.user.is_authenticated:
        return HttpResponse(status=204)
    return redirect_to_login(request.headers.get("X-Forwarded-Uri") or "/")
