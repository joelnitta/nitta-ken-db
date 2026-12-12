"""Admin forms that check hand-entered names against PPG.

The goal is correct spelling. PPG names go through quietly. Synonyms and other
names that need a second look are saved with a warning. A name that is not in
PPG but looks like a misspelt PPG name stops the form once, with suggestions,
until the person fixes it or ticks the confirm box. Names that are not in PPG
(unpublished, comb. ined.) are allowed with a clear warning. Ticking "Not a
pteridophyte" skips the checks: PPG has no data for seed plants, bryophytes, etc.

Warnings are collected on ``form.name_warnings`` and shown by the admin after
saving (see ``RecordPermissionMixin.save_formset`` / ``TaxonAdmin.save_model``).
"""

from django import forms

from . import ppg
from .models import Determination, Taxon

CONFIRM_LABEL = "Keep this name even though it is not in PPG"
NON_PTERIDOPHYTE_HELP = "Seed plant, bryophyte, etc.: the name is not checked against PPG."


class DeterminationForm(forms.ModelForm):
    confirm_not_in_ppg = forms.BooleanField(
        required=False, label=CONFIRM_LABEL,
        help_text="Tick only after checking the spelling (e.g. an unpublished name).")
    non_pteridophyte = forms.BooleanField(required=False, label="Not a pteridophyte",
                                          help_text=NON_PTERIDOPHYTE_HELP)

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
        self._mark_non_pteridophyte = False
        taxon = self.instance.taxon if self.instance.pk and self.instance.taxon_id else None
        if taxon is not None and taxon.non_pteridophyte:
            self.initial["non_pteridophyte"] = True

    def specimen_flagged(self):
        try:
            return bool(self.instance.specimen.not_a_fern)
        except Determination.specimen.RelatedObjectDoesNotExist:
            return False

    def clean(self):
        cd = super().clean()
        self.name_warnings = []
        self._pending_local = None
        self._mark_non_pteridophyte = False
        if not ({"taxon", "verbatim_name", "non_pteridophyte"} & set(self.changed_data)):
            return cd  # unchanged rows (e.g. legacy data) are not re-checked
        taxon = cd.get("taxon")
        typed = (cd.get("verbatim_name") or "").strip()
        if cd.get("non_pteridophyte") or self.specimen_flagged():
            return self._clean_without_ppg(cd, taxon, typed)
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

    def _clean_without_ppg(self, cd, taxon, typed):
        """No PPG checks: use the chosen taxon, or keep the typed name as a local name."""
        if taxon is not None:
            if taxon.ppg_id:
                self.name_warnings = [f"'{taxon.name_with_author}' is a PPG (pteridophyte) name, so "
                                      f"'Not a pteridophyte' was ignored for it."]
            else:
                self._mark_non_pteridophyte = True
            return cd
        if typed:
            name, author, qualifier, morpho = ppg.parse_typed_name(typed)
            if qualifier and not cd.get("identification_qualifier"):
                cd["identification_qualifier"] = qualifier
            if morpho and not cd.get("morphospecies"):
                cd["morphospecies"] = morpho
            self._pending_local = ppg.NameCheck(name=name, author=author)
            self._mark_non_pteridophyte = True
        return cd

    def save(self, commit=True):
        user = getattr(self, "request_user", None)
        if self._pending_local is not None and self.instance.taxon_id is None:
            self.instance.taxon = ppg.create_local_taxon(
                self._pending_local, entered_by=user, note="Entered by hand on a determination.",
                non_pteridophyte=self._mark_non_pteridophyte)
            self._pending_local = None
        taxon = self.instance.taxon
        if self._mark_non_pteridophyte and taxon is not None and not taxon.ppg_id:
            if not taxon.non_pteridophyte:
                taxon.non_pteridophyte, taxon.needs_review = True, False
                taxon.save()
            spec = self.instance.specimen
            if self.instance.is_current and not spec.not_a_fern:
                spec.not_a_fern = True
                spec._change_reason = "Marked 'not a pteridophyte' from its determination"
                spec.save()
        return super().save(commit)


class TaxonForm(forms.ModelForm):
    """Adding or editing a local (non-PPG) name."""

    confirm_not_in_ppg = forms.BooleanField(
        required=False, label=CONFIRM_LABEL,
        help_text="Tick only after checking the spelling (e.g. an unpublished name).")

    class Meta:
        model = Taxon
        fields = "__all__"
        help_texts = {"non_pteridophyte": NON_PTERIDOPHYTE_HELP}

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
        if cd.get("non_pteridophyte"):
            return cd  # PPG has nothing to check it against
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
