"""Admin forms that check hand-entered names against PPG.

The goal is correct spelling. PPG names go through quietly. Synonyms and other
names that need a second look are saved with a warning. A name that is not in
PPG but looks like a misspelt PPG name stops the form once, with suggestions,
until the person fixes it or ticks the confirm box. Names that are not in PPG
(unpublished, comb. ined., non-ferns) are allowed with a clear warning.

Warnings are collected on ``form.name_warnings`` and shown by the admin after
saving (see ``RecordPermissionMixin.save_formset`` / ``TaxonAdmin.save_model``).
"""

from django import forms

from . import ppg
from .models import Determination, Taxon

CONFIRM_LABEL = "Keep this name even though it is not in PPG"


class DeterminationForm(forms.ModelForm):
    confirm_not_in_ppg = forms.BooleanField(
        required=False, label=CONFIRM_LABEL,
        help_text="Tick only after checking the spelling (e.g. an unpublished name).")

    class Meta:
        model = Determination
        fields = "__all__"
        help_texts = {
            "verbatim_name": "The identification as written. If Taxon is left empty, this name is looked up "
                             "in PPG when you save (e.g. 'Asplenium cf. nidus', 'Hymenophyllum sp. 2').",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name_warnings = []
        self._pending_local = None

    def clean(self):
        cd = super().clean()
        self.name_warnings = []
        self._pending_local = None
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
            self.add_error("verbatim_name", (
                f"'{check.name}' is not in PPG. Did you mean: {ppg.format_suggestions(check.suggestions)}? "
                f"Fix the spelling or pick the name in Taxon. If the name is right, tick "
                f"'{CONFIRM_LABEL}' and save again."))
            return cd
        if check.qualifier and not cd.get("identification_qualifier"):
            cd["identification_qualifier"] = check.qualifier
        if check.morphospecies and not cd.get("morphospecies"):
            cd["morphospecies"] = check.morphospecies
        if check.taxon is not None:
            cd["taxon"] = check.taxon
        else:
            self._pending_local = check  # created in save(), once the whole form is valid
        self.name_warnings = check.warnings
        return cd

    def save(self, commit=True):
        if self._pending_local is not None and self.instance.taxon_id is None:
            self.instance.taxon = ppg.create_local_taxon(
                self._pending_local, entered_by=getattr(self, "request_user", None),
                note="Entered by hand on a determination.")
            self._pending_local = None
        return super().save(commit)


class TaxonForm(forms.ModelForm):
    """Adding or editing a local (non-PPG) name."""

    confirm_not_in_ppg = forms.BooleanField(
        required=False, label=CONFIRM_LABEL,
        help_text="Tick only after checking the spelling (e.g. an unpublished name or a non-fern).")

    class Meta:
        model = Taxon
        fields = "__all__"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name_warnings = []

    def full_name(self, cd):
        if cd.get("scientific_name"):
            return cd["scientific_name"].strip()
        parts = [cd.get("genus"), cd.get("specific_epithet"), cd.get("infraspecific_rank"),
                 cd.get("infraspecific_epithet")]
        return " ".join(p for p in parts if p)

    def clean(self):
        cd = super().clean()
        self.name_warnings = []
        if self.instance.ppg_id:
            return cd
        name = self.full_name(cd)
        if not name:
            raise forms.ValidationError("Give the scientific name (or at least the genus).")
        name_fields = {"scientific_name", "genus", "specific_epithet", "infraspecific_rank",
                       "infraspecific_epithet"}
        if self.instance.pk and not (name_fields & set(self.changed_data)):
            return cd
        matcher = ppg.get_matcher()
        found = matcher.match(name, cd.get("authorship", ""), allow_fuzzy=False)
        if found:
            self.add_error("scientific_name", (
                f"'{name}' is already in PPG as {found.taxon}. Use that name instead of adding a local one."))
            return cd
        suggestions = matcher.suggest(name)
        if suggestions and not cd.get("confirm_not_in_ppg"):
            self.add_error("scientific_name", (
                f"'{name}' is not in PPG. Did you mean: {ppg.format_suggestions(suggestions)}? "
                f"If the name is right, tick '{CONFIRM_LABEL}' and save again."))
            return cd
        msg = f"'{name}' {ppg.NOT_IN_PPG}. It was saved as a local name and flagged for review."
        if name.split()[0].lower() not in matcher.by_genus:
            msg += f" Its genus '{name.split()[0]}' is not in PPG either."
        self.name_warnings = [msg]
        return cd
