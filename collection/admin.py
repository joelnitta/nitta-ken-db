"""Data-entry interface (Django admin), with record-level permissions."""

import copy
import re

from django import forms
from django.contrib import admin, messages
from django.contrib.admin.options import IncorrectLookupParameters
from django.contrib.auth import get_user_model
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.db.models import Count
from django.http import Http404, HttpResponse, QueryDict
from django.shortcuts import redirect, render
from django.urls import path, reverse
from django.utils.html import format_html, format_html_join
from django.utils.text import format_lazy
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _
from django.utils.translation import ngettext
from django.views.decorators.debug import sensitive_post_parameters
from easy_thumbnails.files import get_thumbnailer
from import_export.admin import ExportMixin, ImportExportMixin
from simple_history.admin import SimpleHistoryAdmin
from simple_history.utils import bulk_update_with_history

from . import inat, labels, people, resources, spreadsheet
from .forms import DeterminationForm, TaxonForm
from .models import (
    Determination,
    DnaExtraction,
    INatObservation,
    Person,
    Photo,
    Plot,
    PlotSurvey,
    Specimen,
    Taxon,
    TaxonomyRelease,
    UserProfile,
)
from .permissions import can_edit, can_edit_all, editable_specimens

admin.site.site_header = _("Nitta Lab Specimen Database")
admin.site.site_title = _("Nitta Lab DB")
admin.site.index_title = _("Data entry")
admin.site.site_url = "/"

User = get_user_model()


def thumbnail_html(photo, size="thumb"):
    if not photo.image:
        return "—"
    try:
        url = get_thumbnailer(photo.image)[size].url
    except Exception:  # missing or unreadable file
        return "(image missing)"
    return format_html('<img src="{}" style="max-height:120px;max-width:160px">', url)


# ---------------------------------------------------------------------------
# Permission mixins
# ---------------------------------------------------------------------------


class RecordPermissionMixin:
    """Applies collection.permissions.can_edit and fills in entered_by."""

    def has_change_permission(self, request, obj=None):
        return super().has_change_permission(request, obj) and can_edit(request.user, obj)

    def has_delete_permission(self, request, obj=None):
        return super().has_delete_permission(request, obj) and can_edit(request.user, obj)

    def save_model(self, request, obj, form, change):
        if not change and not obj.entered_by_id:
            obj.entered_by = request.user
        super().save_model(request, obj, form, change)

    def save_formset(self, request, form, formset, change):
        for f in formset.forms:
            f.request_user = request.user
        for inline_obj in formset.save(commit=False):
            if hasattr(inline_obj, "entered_by_id") and not inline_obj.entered_by_id:
                inline_obj.entered_by = request.user
            inline_obj.save()
        for deleted in formset.deleted_objects:
            deleted.delete()
        formset.save_m2m()
        deleted = set(formset.deleted_forms)
        for f in formset.forms:
            if f in deleted:
                continue
            for w in getattr(f, "name_warnings", []):
                messages.warning(request, gettext("Determination: {warning}").format(warning=w))


class InlinePermissionMixin:
    """Inline rows follow the parent specimen's permission."""

    def has_change_permission(self, request, obj=None):
        return super().has_change_permission(request, obj) and can_edit(request.user, obj)

    def has_delete_permission(self, request, obj=None):
        return super().has_delete_permission(request, obj) and can_edit(request.user, obj)

    def has_add_permission(self, request, obj=None):
        # Adding a photo/DNA row to someone else's specimen counts as editing it.
        return super().has_add_permission(request, obj) and (obj is None or can_edit(request.user, obj))


# ---------------------------------------------------------------------------
# Inlines on the specimen form
# ---------------------------------------------------------------------------


class DeterminationInline(InlinePermissionMixin, admin.StackedInline):
    model = Determination
    form = DeterminationForm
    extra = 0
    autocomplete_fields = ["taxon"]
    fields = [
        ("taxon", "identification_qualifier", "is_current"),
        ("accepted_name", "verbatim_name"),
        "confirm_not_in_ppg",
        ("hybrid_formula", "morphospecies", "informal_name"),
        ("identified_by", "date_identified", "method"),
        "remarks",
    ]
    readonly_fields = ["accepted_name"]

    class Media:
        js = ["collection/admin/confirm_name.js"]  # shows the confirm box only when a name was stopped

    @admin.display(description=_("Current accepted name"))
    def accepted_name(self, obj):
        if obj is None or not obj.taxon_id:
            return "—"
        return obj.display_name


class PhotoInline(InlinePermissionMixin, admin.TabularInline):
    model = Photo
    extra = 0
    fields = ["preview", "image", "original_filename", "zoom", "comments", "match_status"]
    readonly_fields = ["preview", "match_status"]

    @admin.display(description=_("Preview"))
    def preview(self, obj):
        return thumbnail_html(obj)


class DnaExtractionInline(InlinePermissionMixin, admin.TabularInline):
    model = DnaExtraction
    extra = 0
    view_on_site = False  # no per-row "View on site" links in the specimen form
    fields = ["genomic_id", "tissue_source", "extraction_event", "plate", "well", "tube_number", "notes"]


class PlotSurveyInline(InlinePermissionMixin, admin.StackedInline):
    model = PlotSurvey
    extra = 0
    max_num = 1
    can_delete = False
    classes = ["collapse"]
    verbose_name_plural = _("Plot survey (legacy PhD data)")
    fields = [("plot", "in_plot", "square", "dt"), "microhabitat"]


class INatObservationInline(admin.TabularInline):
    model = INatObservation
    extra = 0
    can_delete = False
    fields = ["link", "observed_on", "taxon_name", "place_guess"]
    readonly_fields = fields
    verbose_name_plural = _("iNaturalist observations")

    def has_add_permission(self, request, obj=None):
        return False

    @admin.display(description=_("Observation"))
    def link(self, obj):
        return format_html('<a href="{}" target="_blank">iNat {}</a>', obj.url, obj.inat_id)


# ---------------------------------------------------------------------------
# Specimen
# ---------------------------------------------------------------------------


class GrantEditForm(forms.Form):
    user = forms.ModelChoiceField(label=_("User"), queryset=User.objects.filter(is_active=True).order_by("username"))


class HasRelatedFilter(admin.SimpleListFilter):
    related = None

    def lookups(self, request, model_admin):
        return [("yes", _("Yes")), ("no", _("No"))]

    def queryset(self, request, queryset):
        if self.value() == "yes":
            return queryset.filter(**{f"{self.related}__isnull": False}).distinct()
        if self.value() == "no":
            return queryset.filter(**{f"{self.related}__isnull": True})
        return queryset


class HasPhotoFilter(HasRelatedFilter):
    title = _("has photos")
    parameter_name = "has_photo"
    related = "photos"


class PhotoMatchFilter(admin.SimpleListFilter):
    title = _("photo match")
    parameter_name = "photo_match"

    def lookups(self, request, model_admin):
        return [
            ("unchecked", _("Some photos not checked")),
            ("checked", _("All photos high confidence or confirmed")),
            ("rejected", _("Some photos marked as a wrong match")),
            ("no_image", _("Photo records without an image")),
        ]

    def queryset(self, request, queryset):
        v = self.value()
        if v == "unchecked":
            return queryset.filter(photos__match_status="unchecked").distinct()
        if v == "checked":
            return (queryset.filter(photos__match_status__in=["high", "confirmed"]).distinct()
                    .exclude(photos__match_status__in=["unchecked", "rejected"]))
        if v == "rejected":
            return queryset.filter(photos__match_status="rejected").distinct()
        if v == "no_image":
            return queryset.filter(photos__image="").distinct()
        return queryset


class HasDnaFilter(HasRelatedFilter):
    title = _("has DNA")
    parameter_name = "has_dna"
    related = "dna_extractions"


class EditableFilter(admin.SimpleListFilter):
    title = _("editable by me")
    parameter_name = "mine"

    def lookups(self, request, model_admin):
        return [("yes", _("Yes"))]

    def queryset(self, request, queryset):
        if self.value() == "yes":
            return editable_specimens(request.user, queryset)
        return queryset



class BulkImportMixin(ImportExportMixin):
    """Import from CSV or Excel with a preview (resources.py has the checks), plus a blank template."""

    import_template_name = "admin/collection/bulk_import.html"

    def get_urls(self):
        info = self.opts.app_label, self.opts.model_name
        return [path("import/template.<str:fmt>", self.admin_site.admin_view(self.template_view),
                     name="%s_%s_import_template" % info)] + super().get_urls()

    def template_view(self, request, fmt):
        if not self.has_import_permission(request):
            raise Http404
        resource = self.resource_classes[0]
        kind = self.opts.verbose_name_plural
        filename = f"{self.opts.model_name}_import_template.{fmt}"
        if fmt == "xlsx":
            body = spreadsheet.template_xlsx(resource.columns, str(kind).capitalize()[:31], resource.required_columns)
            content_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        elif fmt == "csv":
            body, content_type = spreadsheet.template_csv(resource.columns), "text/csv; charset=utf-8"
        else:
            raise Http404
        response = HttpResponse(body, content_type=content_type)
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response

    def get_import_context_data(self, **kwargs):
        ctx = super().get_import_context_data(**kwargs)
        ctx["import_columns"] = self.resource_classes[0].columns
        return ctx


# "Save and add next": fields shared by a run of specimens from one outing, copied into the
# next blank form. Never notes, habit, determinations or anything else specific to one plant.
CARRY_OVER_FIELDS = [
    "recorded_by", "other_collectors", "year", "month", "day", "verbatim_event_date",
    "country", "state_province", "county", "locality", "site",
    "decimal_latitude", "decimal_longitude", "verbatim_coordinates", "elevation_m", "elevation_uncertainty_m",
    "verbatim_locality", "life_stage", "herbaria",
]


def next_record_number(number):
    """The number after this one, keeping any prefix and zero padding ('94/059' -> '94/060');
    blank if the number has no digits at its end."""
    match = re.search(r"(\d+)(\D*)$", number or "")
    if not match or match.group(2):
        return ""
    digits = match.group(1)
    return number[:match.start(1)] + str(int(digits) + 1).zfill(len(digits))


@admin.register(Specimen)
class SpecimenAdmin(RecordPermissionMixin, BulkImportMixin, SimpleHistoryAdmin):
    resource_classes = [resources.SpecimenResource]
    list_display = [
        "label_display", "current_name", "country", "county", "event_date_display",
        "n_photos", "n_dna", "needs_review",
    ]
    list_display_links = ["label_display"]
    list_filter = [
        EditableFilter, "needs_review", "life_stage", HasPhotoFilter, PhotoMatchFilter, HasDnaFilter,
        "country", "recorded_by",
    ]
    search_fields = [
        "record_number", "recorded_by__last_name", "recorded_by__full_name", "other_collectors",
        "locality", "site", "county", "determinations__taxon__scientific_name",
        "determinations__taxon__accepted__scientific_name", "determinations__verbatim_name", "determinations__morphospecies",
        "determinations__informal_name", "dna_extractions__genomic_id", "photos__original_filename",
    ]
    search_help_text = _("Number, collector, locality, taxon, JNG ID or photo file name")
    autocomplete_fields = ["recorded_by"]
    filter_horizontal = ["editors"]
    readonly_fields = ["entered_by", "created_at", "updated_at", "openrefine_id"]
    inlines = [DeterminationInline, PhotoInline, DnaExtractionInline, PlotSurveyInline, INatObservationInline]
    actions = ["print_labels", "grant_edit_access", "revoke_edit_access", "mark_reviewed"]
    list_per_page = 50
    save_on_top = True

    class Media:
        js = ["collection/record_nav.js", "collection/carry_over.js"]

    fieldsets = [
        (_("Collection"), {"fields": [
            ("recorded_by", "record_number", "subcollection"),
            "other_collectors",
            ("year", "month", "day", "verbatim_event_date"),
        ]}),
        (_("Locality"), {"fields": [
            ("country", "state_province", "county"),
            "locality", "site",
            ("decimal_latitude", "decimal_longitude", "verbatim_coordinates"),
            ("elevation_m", "elevation_uncertainty_m"),
            "verbatim_locality",
        ]}),
        (_("Description"), {"fields": [("life_stage", "habit"), "field_notes"]}),
        (_("Voucher"), {"fields": [
            ("herbaria", "number_of_duplicates", "number_of_sheets"),
            ("preparations", "sent_to"),
            ("spore_voucher", "chromosome_voucher"),
            ("missing", "no_voucher_remaining", "not_a_fern"),
        ]}),
        (_("Notes"), {"fields": ["notes", "internal_notes", "legacy_edits"]}),
        (_("Review"), {"fields": ["needs_review", "review_notes"]}),
        (_("Access"), {
            "classes": ["collapse"],
            "fields": ["editors", "entered_by", "created_at", "updated_at", "openrefine_id"],
        }),
    ]

    def get_queryset(self, request):
        return (
            super().get_queryset(request)
            .select_related("recorded_by")
            .prefetch_related("determinations__taxon__accepted")
            .annotate(photo_count=Count("photos", distinct=True), dna_count=Count("dna_extractions", distinct=True))
        )

    def carry_source(self, request):
        """The specimen a new form copies from (?_carry_from=<id>), if any."""
        pk = request.GET.get("_carry_from", "")
        return Specimen.objects.select_related("recorded_by").filter(pk=pk).first() if pk.isdigit() else None

    def get_changeform_initial_data(self, request):
        initial = super().get_changeform_initial_data(request)
        source = self.carry_source(request)
        if source is not None:
            initial.pop("_carry_from", None)
            for name in CARRY_OVER_FIELDS:
                value = getattr(source, name + "_id" if name == "recorded_by" else name)
                if value not in (None, ""):
                    initial[name] = value
            initial["record_number"] = next_record_number(source.record_number)
        return initial

    def get_form(self, request, obj=None, change=False, **kwargs):
        form = super().get_form(request, obj, change, **kwargs)
        if obj is not None or self.carry_source(request) is None:
            return form

        class CarriedOverForm(form):
            """A form filled from another specimen saves only once the copied values are confirmed."""

            def clean(self):
                cleaned = super().clean()
                if not self.data.get("_confirm_copied"):
                    raise forms.ValidationError(gettext(
                        "This form was filled in from another specimen. Check the copied values and the "
                        "collection number, then tick the box to confirm them."), code="confirm_copied")
                return cleaned

        return CarriedOverForm

    def add_view(self, request, form_url="", extra_context=None):
        source = self.carry_source(request)
        if source is not None:
            extra_context = {**(extra_context or {}), "carried_from": source,
                             "carried_fields": CARRY_OVER_FIELDS + ["record_number"],
                             "carried_confirmed": bool(request.POST.get("_confirm_copied"))}
        return super().add_view(request, form_url, extra_context)

    def _add_next_redirect(self, request, obj):
        url = reverse("admin:collection_specimen_add") + f"?_carry_from={obj.pk}"
        filters = self.get_preserved_filters(request)
        return redirect(url + ("&" + filters if filters else ""))

    def response_add(self, request, obj, post_url_continue=None):
        if "_addnext" in request.POST:
            self.message_user(request, gettext("Saved {specimen}. The next specimen's form has the shared "
                                               "fields copied from it: check them.").format(specimen=obj),
                              messages.SUCCESS)
            return self._add_next_redirect(request, obj)
        return super().response_add(request, obj, post_url_continue)

    def response_change(self, request, obj):
        if "_addnext" in request.POST:
            self.message_user(request, gettext("Saved {specimen}. The next specimen's form has the shared "
                                               "fields copied from it: check them.").format(specimen=obj),
                              messages.SUCCESS)
            return self._add_next_redirect(request, obj)
        return super().response_change(request, obj)

    def neighbours(self, request, object_id):
        """Previous and next specimen in the list this page was opened from (its filters,
        search and sort, which the admin keeps in _changelist_filters)."""
        list_request = copy.copy(request)
        list_request.GET = QueryDict(request.GET.get("_changelist_filters", ""))
        try:
            changelist = self.get_changelist_instance(list_request)
            ids = list(changelist.get_queryset(list_request).values_list("pk", flat=True))
        except IncorrectLookupParameters:
            return None
        try:
            i = ids.index(int(object_id))
        except ValueError:
            return None  # not in that list (e.g. filtered out after an edit)

        def url(pk):
            return reverse("admin:collection_specimen_change", args=[pk])

        return {"previous_url": url(ids[i - 1]) if i > 0 else "",
                "next_url": url(ids[i + 1]) if i + 1 < len(ids) else "",
                "position": i + 1, "total": len(ids)}

    def change_view(self, request, object_id, form_url="", extra_context=None):
        extra_context = {**(extra_context or {}), "nav": self.neighbours(request, object_id)}
        return super().change_view(request, object_id, form_url, extra_context)

    def get_inlines(self, request, obj):
        inlines = list(self.inlines)
        # The legacy plot panel only appears on specimens that have plot data.
        if obj is None or not PlotSurvey.objects.filter(specimen=obj).exists():
            inlines.remove(PlotSurveyInline)
        if obj is None or not obj.inat_observations.exists():
            inlines.remove(INatObservationInline)
        return inlines

    def get_fieldsets(self, request, obj=None):
        fieldsets = super().get_fieldsets(request, obj)
        # Only people who can edit a record may change who else can edit it.
        if obj is not None and not can_edit(request.user, obj):
            fieldsets = [fs for fs in fieldsets if fs[0] != "Access"]
        return fieldsets

    @admin.display(description=_("Specimen"), ordering="record_number_sort")
    def label_display(self, obj):
        return obj.label or f"#{obj.pk}"

    @admin.display(description=_("Current determination"))
    def current_name(self, obj):
        det = obj.current_determination
        return det.display_name if det else "—"

    @admin.display(description=_("Date"), ordering="year")
    def event_date_display(self, obj):
        return obj.event_date

    @admin.display(description=_("Photos"), ordering="photo_count")
    def n_photos(self, obj):
        return obj.photo_count or ""

    @admin.display(description=_("DNA"), ordering="dna_count")
    def n_dna(self, obj):
        return obj.dna_count or ""

    def _change_editors(self, request, queryset, grant):
        allowed = editable_specimens(request.user, queryset)
        skipped = queryset.count() - allowed.count()
        if "apply" in request.POST:
            form = GrantEditForm(request.POST)
            if form.is_valid():
                user = form.cleaned_data["user"]
                for spec in allowed:
                    (spec.editors.add if grant else spec.editors.remove)(user)
                n = allowed.count()
                if grant:
                    msg = ngettext("Granted edit access for {user} on {n} specimen.",
                                   "Granted edit access for {user} on {n} specimens.", n)
                else:
                    msg = ngettext("Removed edit access for {user} on {n} specimen.",
                                   "Removed edit access for {user} on {n} specimens.", n)
                msg = msg.format(user=user, n=n)
                if skipped:
                    msg += " " + gettext("Skipped {n} you cannot edit.").format(n=skipped)
                self.message_user(request, msg, messages.SUCCESS)
                return None
        else:
            form = GrantEditForm()
        return render(request, "admin/collection/grant_edit.html", {
            **self.admin_site.each_context(request),
            "title": gettext("Grant edit access") if grant else gettext("Revoke edit access"),
            "form": form,
            "queryset": queryset,
            "allowed_count": allowed.count(),
            "skipped": skipped,
            "action": request.POST.get("action"),
            "opts": self.model._meta,
            "grant": grant,
        })

    @admin.action(description=_("Grant edit access to a user…"))
    def grant_edit_access(self, request, queryset):
        return self._change_editors(request, queryset, grant=True)

    @admin.action(description=_("Revoke a user's edit access…"))
    def revoke_edit_access(self, request, queryset):
        return self._change_editors(request, queryset, grant=False)

    @admin.action(description=_("Print herbarium labels (PDF)"))
    def print_labels(self, request, queryset):
        n = queryset.count()
        if n > labels.MAX_LABELS:
            self.message_user(request, gettext("Labels can be made for at most {max} specimens at a time; "
                                               "you selected {n}.").format(max=labels.MAX_LABELS, n=n),
                              messages.ERROR)
            return None
        return labels.labels_response(queryset)

    @admin.action(description=_("Mark as reviewed (clear 'needs review')"))
    def mark_reviewed(self, request, queryset):
        # Save with history (a plain update() would leave no trace of who cleared the flag).
        specimens = list(editable_specimens(request.user, queryset).filter(needs_review=True))
        for spec in specimens:
            spec.needs_review = False
        bulk_update_with_history(specimens, Specimen, ["needs_review"], default_user=request.user,
                                 default_change_reason="Marked as reviewed")
        n = len(specimens)
        self.message_user(request, ngettext("Marked {n} specimen as reviewed.", "Marked {n} specimens as reviewed.", n).format(n=n))


# ---------------------------------------------------------------------------
# Reference data and child records
# ---------------------------------------------------------------------------


@admin.register(Person)
class PersonAdmin(RecordPermissionMixin, SimpleHistoryAdmin):
    list_display = ["display_name", "last_name", "first_name", "other_names_display", "n_specimens"]
    search_fields = ["last_name", "first_name", "full_name", "other_names"]
    readonly_fields = ["entered_by", "created_at", "updated_at"]
    actions = ["merge_people"]

    @admin.display(description=_("Other names"))
    def other_names_display(self, obj):
        return "; ".join(obj.other_names_list)

    def has_merge_permission(self, request):
        # Merging changes other people's specimens, so it needs edit rights on everything.
        return can_edit_all(request.user)

    @admin.action(description=_("Merge selected people into one…"), permissions=["merge"])
    def merge_people(self, request, queryset):
        chosen = list(queryset.annotate(n=Count("specimens")).order_by("-n", "pk"))
        if len(chosen) < 2:
            self.message_user(request, gettext("Select at least two people to merge."), messages.WARNING)
            return None
        keep_pk = request.POST.get("keep", "")
        keep = next((p for p in chosen if str(p.pk) == keep_pk), chosen[0])
        others = [p for p in chosen if p.pk != keep.pk]
        clashes = people.number_clashes(keep, others)
        if "apply" in request.POST and not clashes:
            moved = people.merge_people(keep, others, request.user)
            self.message_user(request, ngettext(
                "Merged {n} person into {keep}; moved {moved} specimens.",
                "Merged {n} people into {keep}; moved {moved} specimens.", len(others)).format(
                    n=len(others), keep=keep, moved=moved), messages.SUCCESS)
            return None
        return render(request, "admin/collection/merge_people.html", {
            **self.admin_site.each_context(request),
            "title": gettext("Merge people"),
            "people": chosen,
            "keep": keep,
            "clashes": sorted(clashes.items()),
            "action": request.POST.get("action"),
            "opts": self.model._meta,
        })

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(spec_count=Count("specimens"))

    @admin.display(description=_("Specimens"), ordering="spec_count")
    def n_specimens(self, obj):
        return obj.spec_count


class SourceFilter(admin.SimpleListFilter):
    title = _("source")
    parameter_name = "source"

    def lookups(self, request, model_admin):
        return [("ppg", _("PPG")), ("wfo", _("WFO")), ("local", _("Local (neither)"))]

    def queryset(self, request, queryset):
        if self.value() == "ppg":
            return queryset.filter(ppg_id__isnull=False)
        if self.value() == "wfo":
            return queryset.filter(wfo_id__isnull=False)
        if self.value() == "local":
            return queryset.filter(ppg_id__isnull=True, wfo_id__isnull=True)
        return queryset


@admin.register(Taxon)
class TaxonAdmin(RecordPermissionMixin, ExportMixin, SimpleHistoryAdmin):
    """PPG and WFO names are read-only here (they are refreshed by the next import);
    local names (in neither list) can be added and edited, with a spelling check
    (``TaxonForm``). There is no CSV import: names come from PPG and WFO."""

    form = TaxonForm

    class Media:
        js = ["collection/admin/confirm_name.js"]

    resource_classes = [resources.TaxonResource]
    list_display = ["scientific_name", "authorship", "rank", "taxonomic_status", "list_source", "accepted_name",
                    "family", "needs_review", "n_dets"]
    list_filter = [SourceFilter, "taxonomic_status", "needs_review", "rank", "in_current_ppg", "family"]
    search_fields = ["^scientific_name", "^genus", "authorship"]
    search_help_text = _("Start of the name, e.g. 'Asplenium nid'")
    autocomplete_fields = ["accepted", "parent"]
    list_select_related = ["accepted"]
    fieldsets = [
        (None, {"fields": [("scientific_name", "authorship"), ("rank", "taxonomic_status"),
                           ("genus", "specific_epithet", "infraspecific_rank", "infraspecific_epithet"),
                           "accepted", "needs_review", "notes"]}),
        (_("Classification and source"), {"fields": [
            ("family", "order_name"), "parent", "nomenclatural_status", "name_published_in", "non_pteridophyte",
            ("ppg_link", "ppg_version", "in_current_ppg"), ("wfo_version", "in_current_wfo")]}),
        (_("Record"), {"classes": ["collapse"], "fields": [("entered_by", "created_at", "updated_at")]}),
    ]
    readonly_fields = ["ppg_link", "ppg_version", "in_current_ppg", "wfo_version", "in_current_wfo",
                       "entered_by", "created_at", "updated_at"]

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(det_count=Count("determinations"))

    def get_fieldsets(self, request, obj=None):
        fieldsets = super().get_fieldsets(request, obj)
        if obj is not None and (obj.ppg_id or obj.wfo_id):
            return fieldsets
        first = dict(fieldsets[0][1])
        first["fields"] = [*first["fields"], "confirm_not_in_ppg"]
        return [(fieldsets[0][0], first), *fieldsets[1:]]

    def save_model(self, request, obj, form, change):
        if not obj.ppg_id and not obj.wfo_id:
            if obj.taxonomic_status != "local":
                obj.taxonomic_status = "local"
            if getattr(form, "name_warnings", None):
                obj.needs_review = True
            if not change and not obj.non_pteridophyte:
                from . import ppg
                obj.non_pteridophyte = ppg.guess_non_pteridophyte(obj.genus or obj.scientific_name.split(" ")[0])
        super().save_model(request, obj, form, change)
        for w in getattr(form, "name_warnings", []):
            messages.warning(request, w)

    def get_search_results(self, request, queryset, search_term):
        qs, distinct = super().get_search_results(request, queryset, search_term)
        if search_term:
            from django.db.models import Case, IntegerField, Value, When
            qs = qs.order_by(Case(
                When(taxonomic_status="accepted", then=Value(0)), When(taxonomic_status="local", then=Value(1)),
                When(taxonomic_status="unchecked", then=Value(2)), default=Value(3),
                output_field=IntegerField()), "scientific_name")
        return qs, distinct

    def has_change_permission(self, request, obj=None):
        if obj is not None and (obj.ppg_id or obj.wfo_id):
            return False  # managed by the PPG / WFO imports
        return super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        if obj is not None and (obj.ppg_id or obj.wfo_id):
            return False
        return super().has_delete_permission(request, obj)

    @admin.display(description=_("Accepted name"), ordering="accepted__scientific_name")
    def accepted_name(self, obj):
        return obj.accepted.name_with_author if obj.accepted_id else ""

    @admin.display(description=_("PPG / WFO record"))
    def ppg_link(self, obj):
        if not obj.external_id:
            return "—"
        return format_html('<a href="{}" target="_blank">{} ({})</a>', obj.external_url, obj.external_id, obj.source)

    @admin.display(description=_("Source"))
    def list_source(self, obj):
        return obj.source

    @admin.display(description=_("Determinations"), ordering="det_count")
    def n_dets(self, obj):
        return obj.det_count


@admin.register(TaxonomyRelease)
class TaxonomyReleaseAdmin(admin.ModelAdmin):
    list_display = ["source", "version", "imported_at", "n_names", "summary"]
    list_filter = ["source"]
    readonly_fields = ["source", "version", "source_url", "imported_at", "n_names", "summary"]

    def has_add_permission(self, request):
        return False


@admin.register(Plot)
class PlotAdmin(RecordPermissionMixin, admin.ModelAdmin):
    list_display = ["name"]
    search_fields = ["name"]


@admin.register(PlotSurvey)
class PlotSurveyAdmin(RecordPermissionMixin, SimpleHistoryAdmin):
    list_display = ["specimen", "plot", "in_plot", "square", "dt"]
    list_filter = ["plot", "in_plot"]
    search_fields = ["specimen__record_number", "plot__name"]
    autocomplete_fields = ["specimen", "plot"]
    list_select_related = ["specimen__recorded_by", "plot"]


@admin.register(Photo)
class PhotoAdmin(RecordPermissionMixin, SimpleHistoryAdmin):
    list_display = ["preview", "original_filename", "specimen", "collection_date", "photo_date",
                    "days_after", "match_status", "source", "has_file"]
    list_filter = ["match_status", "source"]
    search_fields = ["original_filename", "specimen__record_number", "comments"]
    autocomplete_fields = ["specimen"]
    readonly_fields = ["preview_large", "match_status", "photo_date", "library_uuid", "inat_photo_id",
                       "entered_by", "created_at"]
    list_select_related = ["specimen__recorded_by"]
    actions = ["confirm_match", "reject_match"]

    @admin.display(description=_("Collection date"))
    def collection_date(self, obj):
        s = obj.specimen
        return "-".join(f"{v:02d}" if i else str(v) for i, v in enumerate((s.year, s.month, s.day)) if v) or "—"

    @admin.display(description=_("Days after collection"))
    def days_after(self, obj):
        days = obj.days_after_collection
        return "—" if days is None else days

    def _editable(self, request, queryset):
        return [p for p in queryset.select_related("specimen") if can_edit(request.user, p)]

    @admin.action(description=_("Confirm the photo match (the image shows this specimen)"))
    def confirm_match(self, request, queryset):
        photos = [p for p in self._editable(request, queryset) if p.match_status in ("high", "unchecked")]
        for p in photos:
            p.match_status = "confirmed"
        bulk_update_with_history(photos, Photo, ["match_status"], default_user=request.user,
                                 default_change_reason="Photo match confirmed")
        n = len(photos)
        self.message_user(request, ngettext("Confirmed the match of {n} photo.",
                                            "Confirmed the match of {n} photos.", n).format(n=n))

    @admin.action(description=_("Wrong match: remove the image from the photo record"))
    def reject_match(self, request, queryset):
        # The file stays in the media folder, so History can still show and restore it;
        # the "rejected" status stops import_photos from attaching it again.
        photos = [p for p in self._editable(request, queryset) if p.match_status in ("high", "unchecked", "confirmed")]
        for p in photos:
            p.match_status = "rejected"
            p.image = ""
        bulk_update_with_history(photos, Photo, ["match_status", "image"], default_user=request.user,
                                 default_change_reason="Image removed: wrong match with the Photos library")
        n = len(photos)
        self.message_user(request, ngettext("Removed the image from {n} photo record.",
                                            "Removed the images from {n} photo records.", n).format(n=n))

    @admin.display(description="")
    def preview(self, obj):
        return thumbnail_html(obj)

    @admin.display(description=_("Preview"))
    def preview_large(self, obj):
        return thumbnail_html(obj, "medium")

    @admin.display(description=_("File"), boolean=True)
    def has_file(self, obj):
        return bool(obj.image)


@admin.register(DnaExtraction)
class DnaExtractionAdmin(RecordPermissionMixin, BulkImportMixin, SimpleHistoryAdmin):
    resource_classes = [resources.DnaExtractionResource]
    list_display = ["genomic_id", "specimen", "tissue_source", "extraction_event", "plate", "well"]
    list_filter = ["tissue_source", "plate"]
    search_fields = ["genomic_id", "specimen__record_number", "extraction_event", "herbarium_barcode"]
    autocomplete_fields = ["specimen"]
    list_select_related = ["specimen__recorded_by"]
    readonly_fields = ["entered_by", "created_at", "updated_at"]


# ---------------------------------------------------------------------------
# iNaturalist
# ---------------------------------------------------------------------------


class LinkedFilter(admin.SimpleListFilter):
    title = _("linked to a specimen")
    parameter_name = "linked"

    def lookups(self, request, model_admin):
        return [("yes", _("Yes")), ("no", _("No"))]

    def queryset(self, request, queryset):
        if self.value() in ("yes", "no"):
            return queryset.filter(specimen__isnull=self.value() == "no")
        return queryset


class CoordinatesFilter(admin.SimpleListFilter):
    title = _("coordinates")
    parameter_name = "coordinates"

    def lookups(self, request, model_admin):
        return [("exact", _("exact, public on iNaturalist")), ("token", _("exact, fetched with an API token")),
                ("obscured", _("obscured"))]

    def queryset(self, request, queryset):
        if self.value() == "exact":
            return queryset.filter(obscured=False)
        if self.value() == "token":
            return queryset.filter(obscured=True, true_coordinates=True)
        if self.value() == "obscured":
            return queryset.filter(obscured=True, true_coordinates=False)
        return queryset


class InatSyncForm(forms.Form):
    inat_login = forms.CharField(label=_("iNaturalist username"), required=False)
    project = forms.CharField(label=_("or project (slug)"), required=False)
    full = forms.BooleanField(label=_("Fetch everything (not only changes since last sync)"), required=False)
    api_token = forms.CharField(
        label=_("iNaturalist API token (optional)"), required=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "off", "size": 60}),
        help_text=format_lazy(
            _("To get the true location of your observations whose coordinates are obscured: log in to "
              "iNaturalist, open {url} and paste what it shows here. The token is valid for 24 hours, is "
              "used for this sync only and is not stored. With a token, everything is fetched."),
            # help text is rendered unescaped, so the address can be a link
            url=f'<a href="{inat.TOKEN_PAGE}" target="_blank" rel="noopener">{inat.TOKEN_PAGE}</a>'),
    )


@admin.register(INatObservation)
class INatObservationAdmin(admin.ModelAdmin):
    change_list_template = "admin/collection/inatobservation/change_list.html"
    list_display = ["inat_id", "observed_on", "taxon_name", "user_login", "place_guess", "quality_grade",
                    "specimen", "n_photos", "coordinates_status"]
    list_filter = [LinkedFilter, "user_login", "quality_grade", CoordinatesFilter, "geoprivacy"]
    search_fields = ["inat_id", "taxon_name", "place_guess", "user_login", "description"]
    autocomplete_fields = ["specimen"]
    list_select_related = ["specimen__recorded_by"]
    actions = ["create_specimens", "link_by_number"]
    readonly_fields = ["link", "user_login", "observed_on", "place_guess", "latitude", "longitude",
                       "positional_accuracy", "geoprivacy_display", "taxon_geoprivacy", "coordinates_status", "taxon_name", "taxon_rank",
                       "quality_grade", "description", "observation_fields", "photo_previews",
                       "differences_display", "inat_updated_at", "synced_at", "imported_by"]
    fields = ["link", "specimen", "differences_display", ("observed_on", "user_login"),
              ("taxon_name", "taxon_rank", "quality_grade"), "place_guess",
              ("latitude", "longitude", "positional_accuracy"), "coordinates_status",
              ("geoprivacy_display", "taxon_geoprivacy"),
              "description", "observation_fields", "photo_previews",
              ("inat_updated_at", "synced_at", "imported_by")]

    def has_add_permission(self, request):
        return False  # observations come from syncing

    @admin.display(description=_("Observation"))
    def link(self, obj):
        return format_html('<a href="{}" target="_blank">{}</a>', obj.url, obj.url)

    @admin.display(description=_("Coordinates"))
    def coordinates_status(self, obj):
        if obj.latitude is None:
            return gettext("none")
        if not obj.obscured:
            return gettext("exact, public on iNaturalist")
        if obj.true_coordinates:
            return gettext("exact, fetched with an API token (obscured publicly on iNaturalist)")
        return gettext("obscured: iNaturalist's public location, not the exact one. Sync with an API token to get "
                       "the exact location of your own observations.")

    @admin.display(description=_("Geoprivacy (observer's setting on iNaturalist)"))
    def geoprivacy_display(self, obj):
        return obj.geoprivacy or "open"

    @admin.display(description=_("Taxon geoprivacy (set by iNaturalist for threatened taxa)"))
    def taxon_geoprivacy(self, obj):
        return (obj.raw or {}).get("taxon_geoprivacy") or "open"

    @admin.display(description=_("Photos"))
    def n_photos(self, obj):
        return len(obj.photos) or ""

    @admin.display(description=_("Photos"))
    def photo_previews(self, obj):
        return format_html_join(
            "", '<img src="{}" style="height:100px;margin-right:4px">',
            ((p["url"].replace("/original.", "/small."),) for p in obj.photos if p.get("url"))) or "—"

    @admin.display(description=_("Differences from specimen"))
    def differences_display(self, obj):
        diffs = inat.differences(obj)
        if not obj.specimen_id:
            return gettext("not linked")
        return format_html("<br>".join(["{}"] * len(diffs)), *diffs) if diffs else gettext("none")

    def get_urls(self):
        view = sensitive_post_parameters("api_token")(self.sync_view)
        wrap = self.admin_site.admin_view
        return [
            path("sync/", wrap(view), name="collection_inat_sync"),
            path("<path:object_id>/create-specimen/", wrap(self.create_specimen_view),
                 name="collection_inatobservation_create_specimen"),
            path("<path:object_id>/update-specimen/", wrap(self.update_specimen_view),
                 name="collection_inatobservation_update_specimen"),
        ] + super().get_urls()

    def change_view(self, request, object_id, form_url="", extra_context=None):
        obs = self.get_object(request, object_id)
        extra = {}
        if obs is not None:
            extra["can_create_specimen"] = obs.specimen_id is None and request.user.has_perm("collection.add_specimen")
            extra["can_update_specimen"] = obs.specimen_id is not None and can_edit(request.user, obs.specimen)
        return super().change_view(request, object_id, form_url, {**extra, **(extra_context or {})})

    def create_specimen_view(self, request, object_id):
        obs = self.get_object(request, object_id)
        if obs is None:
            raise Http404
        back = reverse("admin:collection_inatobservation_change", args=[obs.pk])
        if request.method != "POST":
            return redirect(back)
        if not request.user.has_perm("collection.add_specimen"):
            self.message_user(request, gettext("You may not add specimens."), messages.ERROR)
            return redirect(back)
        if obs.specimen_id:
            self.message_user(request, gettext("This observation is already linked to {specimen}.").format(
                specimen=obs.specimen), messages.WARNING)
            return redirect(back)
        before = Specimen.objects.count()
        try:
            spec = inat.create_specimen(obs, request.user)
        except Exception as e:  # network error, or several specimens with this number
            self.message_user(request, f"iNat {obs.inat_id}: {e}", messages.ERROR)
            return redirect(back)
        if Specimen.objects.count() > before:
            self.message_user(request, gettext(
                "Created specimen {specimen} from this observation. It is marked 'needs review': check it now."
            ).format(specimen=spec), messages.SUCCESS)
        else:
            self.message_user(request, gettext(
                "Specimen {specimen} already has this collector number, so the observation was linked to it."
            ).format(specimen=spec), messages.SUCCESS)
        return redirect(reverse("admin:collection_specimen_change", args=[spec.pk]))

    def update_specimen_view(self, request, object_id):
        obs = self.get_object(request, object_id)
        if obs is None:
            raise Http404
        back = reverse("admin:collection_inatobservation_change", args=[obs.pk])
        if obs.specimen_id is None:
            self.message_user(request, gettext("This observation is not linked to a specimen."), messages.WARNING)
            return redirect(back)
        spec = obs.specimen
        if not can_edit(request.user, spec):
            self.message_user(request, gettext("You may not edit {specimen}.").format(specimen=spec), messages.ERROR)
            return redirect(back)
        values = inat.observation_values(obs)
        if request.method == "POST":
            result = inat.update_specimen(
                obs, request.user, groups=request.POST.getlist("fields"),
                add_determination=bool(request.POST.get("add_determination")),
                add_photos=bool(request.POST.get("add_photos")), values=values)
            labels = {key: str(label) for key, label, _f in inat.UPDATE_GROUPS}
            done = [labels[k] for k in result["fields"]]
            if result["determination"]:
                done.append(gettext("determination"))
            if result["photos"]:
                done.append(ngettext("{n} photo", "{n} photos", result["photos"]).format(n=result["photos"]))
            if done:
                self.message_user(request, gettext(
                    "Updated {specimen} from iNaturalist: {changes}. The old values are in its History."
                ).format(specimen=spec, changes=", ".join(done)), messages.SUCCESS)
            else:
                self.message_user(request, gettext("Nothing was selected, so {specimen} was not changed.").format(
                    specimen=spec), messages.WARNING)
            return redirect(reverse("admin:collection_specimen_change", args=[spec.pk]))
        det = spec.current_determination
        current_name = (det.display_name if det else "") or ""
        return render(request, "admin/collection/inatobservation/update_specimen.html", {
            **self.admin_site.each_context(request), "opts": self.model._meta, "original": obs,
            "title": gettext("Update {specimen} from iNaturalist").format(specimen=spec),
            "obs": obs, "specimen": spec, "rows": inat.update_rows(obs, values),
            "current_name": current_name,
            "name_differs": bool(obs.taxon_name) and obs.taxon_name not in current_name,
            "photos": inat.new_photos(obs, spec), "back": back,
        })

    def sync_view(self, request):
        profile = getattr(request.user, "profile", None)
        if request.method == "POST":
            form = InatSyncForm(request.POST)
            if form.is_valid():
                login = form.cleaned_data["inat_login"].strip()
                project = form.cleaned_data["project"].strip()
                if not login and not project and not form.cleaned_data["api_token"].strip():
                    form.add_error(None, gettext("Give a username, a project or an API token."))
                else:
                    if login and profile and not profile.inat_login:
                        profile.inat_login = login
                        profile.save(update_fields=["inat_login"])
                    try:
                        result = inat.sync(login or None, project or None, user=request.user,
                                           full=form.cleaned_data["full"],
                                           token=form.cleaned_data["api_token"].strip() or None)
                    except inat.INatAuthError as e:
                        form.add_error("api_token", str(e))
                    except Exception as e:  # network or API error
                        self.message_user(request, gettext("iNaturalist sync failed: {error}").format(error=e), messages.ERROR)
                    else:
                        self.message_user(request, gettext("{new} new and {updated} updated observations.").format(
                            new=result["created"], updated=result["updated"]), messages.SUCCESS)
                        if result["located"]:
                            self.message_user(request, ngettext(
                                "True coordinates found for {n} observation whose public location is obscured.",
                                "True coordinates found for {n} observations whose public location is obscured.",
                                result["located"]).format(n=result["located"]), messages.SUCCESS)
                        for m in result["messages"][:20]:
                            self.message_user(request, m, messages.WARNING)
                        return redirect(reverse("admin:collection_inatobservation_changelist"))
        else:
            form = InatSyncForm(initial={"inat_login": profile.inat_login if profile else ""})
        return render(request, "admin/collection/inatobservation/sync.html", {
            **self.admin_site.each_context(request), "form": form, "title": gettext("Sync from iNaturalist"),
            "opts": self.model._meta, "last": profile.inat_last_synced if profile else None,
        })

    @admin.action(description=_("Create specimens from selected observations (downloads photos)"))
    def create_specimens(self, request, queryset):
        if not request.user.has_perm("collection.add_specimen"):
            self.message_user(request, gettext("You may not add specimens."), messages.ERROR)
            return
        skipped = queryset.filter(specimen__isnull=False).count()
        before = Specimen.objects.count()
        linked = 0
        for obs in queryset.filter(specimen__isnull=True):
            try:
                inat.create_specimen(obs, request.user)
                linked += 1
            except Exception as e:
                self.message_user(request, f"iNat {obs.inat_id}: {e}", messages.ERROR)
        made = Specimen.objects.count() - before
        self.message_user(
            request,
            " ".join(filter(None, [
                ngettext("Created {n} specimen.", "Created {n} specimens.", made).format(n=made),
                gettext("Linked {n} observations to existing specimens.").format(n=linked - made)
                if linked > made else "",
                gettext("{n} already linked were skipped.").format(n=skipped) if skipped else "",
                gettext("New specimens are marked 'needs review'.")])), messages.SUCCESS)

    @admin.action(description=_("Link to specimens by collector number"))
    def link_by_number(self, request, queryset):
        before = queryset.filter(specimen__isnull=False).count()
        msgs = [m for obs in queryset for m in [inat.auto_link(obs, request.user)] if m]
        after = queryset.filter(specimen__isnull=False).count()
        self.message_user(request, gettext("Linked {n} observations.").format(n=after - before), messages.SUCCESS)
        for m in msgs[:20]:
            self.message_user(request, m, messages.WARNING)


# ---------------------------------------------------------------------------
# Users
# ---------------------------------------------------------------------------


class UserProfileInline(admin.StackedInline):
    model = UserProfile
    can_delete = False
    fields = ["inat_login", "inat_last_synced"]
    readonly_fields = ["inat_last_synced"]


admin.site.unregister(User)


@admin.register(User)
class UserAdmin(BaseUserAdmin):
    inlines = [UserProfileInline]
