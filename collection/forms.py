"""Admin forms that check hand-entered names against PPG (pteridophytes) and WFO (other plants).

The goal is correct spelling. Names found in either list go through quietly;
synonyms and other names that need a second look are saved with a warning. A
name in neither list that looks like a misspelt PPG or WFO name stops the form
once, with suggestions, until the person fixes it or ticks the confirm box
(which only appears then). Other names in neither list (unpublished, comb. ined.)
are allowed with a clear warning.

Warnings are collected on ``form.name_warnings`` and shown by the admin after
saving (see ``RecordPermissionMixin.save_formset`` / ``TaxonAdmin.save_model``).
"""

from django import forms
from django.utils.text import format_lazy
from django.utils.translation import gettext_lazy as _

from . import ppg, wfo
from .models import Determination, Taxon

CONFIRM_LABEL = _("Keep this name even though it is not in PPG or WFO")


class DeterminationForm(forms.ModelForm):
    confirm_not_in_ppg = forms.BooleanField(required=False, label=CONFIRM_LABEL)

    class Meta:
        model = Determination
        fields = "__all__"
        help_texts = {
            "verbatim_name": _("The identification as written. If Taxon is left empty, this name is looked up "
                               "in PPG and WFO when you save (e.g. 'Asplenium cf. nidus', 'Hymenophyllum sp. 2', "
                               "'Clethra mexicana')."),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name_warnings = []
        self._pending = None

    def show_confirm(self):
        """Mark the confirm box to be shown: confirm_name.js hides it unless the form stopped on a name."""
        self.fields["confirm_not_in_ppg"].widget.attrs["data-name-stopped"] = "1"

    def clean(self):
        cd = super().clean()
        self.name_warnings = []
        self._pending = None
        if not ({"taxon", "verbatim_name"} & set(self.changed_data)):
            return cd  # unchanged rows (e.g. legacy data) are not re-checked
        taxon = cd.get("taxon")
        typed = (cd.get("verbatim_name") or "").strip()
        if taxon is not None:
            self.name_warnings = ppg.taxon_warnings(taxon)
            return cd
        if not typed:
            return cd
        check = ppg.check_typed_name(typed)
        if check.needs_confirmation and not cd.get("confirm_not_in_ppg"):
            self.add_error("verbatim_name", format_lazy(
                _("'{name}' is not in PPG or WFO. Did you mean: {suggestions}? Fix the spelling or pick the name "
                  "in Taxon. If the name is right, tick '{confirm}' and save again."),
                name=check.name, suggestions=ppg.format_suggestions(check.suggestions), confirm=CONFIRM_LABEL))
            self.show_confirm()
            return cd
        if check.qualifier and not cd.get("identification_qualifier"):
            cd["identification_qualifier"] = check.qualifier
        if check.morphospecies and not cd.get("morphospecies"):
            cd["morphospecies"] = check.morphospecies
        if check.taxon is not None:
            cd["taxon"] = check.taxon
        else:
            self._pending = check  # taxon created in save(), once the whole form is valid
        self.name_warnings = check.warnings
        return cd

    def save(self, commit=True):
        if self._pending is not None and self.instance.taxon_id is None:
            self.instance.taxon = ppg.resolve_check(
                self._pending, entered_by=getattr(self, "request_user", None),
                note="Entered by hand on a determination.")
            self._pending = None
        return super().save(commit)


class TaxonForm(forms.ModelForm):
    """Adding or editing a local name (one that is in neither PPG nor WFO)."""

    confirm_not_in_ppg = forms.BooleanField(required=False, label=CONFIRM_LABEL)

    class Meta:
        model = Taxon
        fields = "__all__"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name_warnings = []

    def show_confirm(self):
        """Mark the confirm box to be shown: confirm_name.js hides it unless the form stopped on a name."""
        self.fields["confirm_not_in_ppg"].widget.attrs["data-name-stopped"] = "1"

    def full_name(self, cd):
        if cd.get("scientific_name"):
            return cd["scientific_name"].strip()
        parts = [cd.get("genus"), cd.get("specific_epithet"), cd.get("infraspecific_rank"),
                 cd.get("infraspecific_epithet")]
        return " ".join(p for p in parts if p)

    def clean(self):
        cd = super().clean()
        self.name_warnings = []
        if self.instance.ppg_id or self.instance.wfo_id:
            return cd
        name = self.full_name(cd)
        if not name:
            raise forms.ValidationError(_("Give the scientific name (or at least the genus)."))
        name_fields = {"scientific_name", "genus", "specific_epithet", "infraspecific_rank",
                       "infraspecific_epithet"}
        if self.instance.pk and not (name_fields & set(self.changed_data)):
            return cd
        matcher = ppg.get_matcher()
        found = matcher.match(name, cd.get("authorship", ""), allow_fuzzy=False)
        if found:
            self.add_error("scientific_name", format_lazy(
                _("'{name}' is already in PPG as {taxon}. Use that name instead of adding a local one."),
                name=name, taxon=found.taxon))
            return cd
        in_wfo = wfo.match(name, cd.get("authorship", ""))
        if in_wfo:
            self.add_error("scientific_name", format_lazy(
                _("'{name}' is already in WFO as {wfo_name}. No need to add it: type it in 'Name as written' "
                  "on the determination and it is added from WFO automatically."), name=name, wfo_name=in_wfo.row))
            return cd
        suggestions = ppg.suggest_all(name, matcher)
        if suggestions and not cd.get("confirm_not_in_ppg"):
            self.add_error("scientific_name", format_lazy(
                _("'{name}' is not in PPG or WFO. Did you mean: {suggestions}? If the name is right, tick "
                  "'{confirm}' and save again."),
                name=name, suggestions=ppg.format_suggestions(suggestions), confirm=CONFIRM_LABEL))
            self.show_confirm()
            return cd
        genus = name.split()[0]
        if genus.lower() not in matcher.by_genus and wfo.genus_family(genus) is None:
            msg = _("'{name}' is NOT in PPG or WFO. It was saved as a local name and flagged for review. "
                    "Its genus '{genus}' is not in PPG or WFO either.")
        else:
            msg = _("'{name}' is NOT in PPG or WFO. It was saved as a local name and flagged for review.")
        self.name_warnings = [format_lazy(msg, name=name, genus=genus)]
        return cd
