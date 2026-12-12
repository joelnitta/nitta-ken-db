"""The user's preferences (interface language, iNaturalist username) and the top bar's language switch."""

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpResponseRedirect
from django.shortcuts import redirect, render
from django.utils import translation
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.decorators.http import require_POST

from .models import UserProfile

LANGUAGE_CODES = {code for code, _name in settings.LANGUAGES}


class PreferencesForm(forms.ModelForm):
    class Meta:
        model = UserProfile
        fields = ["language", "inat_login"]
        labels = {"language": gettext_lazy("Language"), "inat_login": gettext_lazy("iNaturalist username")}
        help_texts = {
            "language": gettext_lazy("Language of the pages. If empty, your browser's language is used."),
            "inat_login": gettext_lazy("Used when you sync your observations from iNaturalist."),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["language"].choices = [("", _("Browser default"))] + list(settings.LANGUAGES)


@login_required
def preferences(request):
    profile, _created = UserProfile.objects.get_or_create(user=request.user)
    form = PreferencesForm(request.POST or None, instance=profile)
    if request.method == "POST" and form.is_valid():
        form.save()
        if profile.language:
            translation.activate(profile.language)
        messages.success(request, _("Preferences saved."))
        response = redirect("collection:preferences")
        set_language_cookie(response, profile.language)
        return response
    return render(request, "collection/preferences.html", {"form": form})


def set_language_cookie(response, code):
    if code:
        response.set_cookie(settings.LANGUAGE_COOKIE_NAME, code, max_age=365 * 24 * 3600, samesite="Lax")
    else:
        response.delete_cookie(settings.LANGUAGE_COOKIE_NAME)


@require_POST
def set_language(request):
    """The language switch: saved in the user's preferences (when logged in) and in a cookie."""
    code = request.POST.get("language", "")
    next_url = request.POST.get("next") or "/"
    if not url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()},
                                           require_https=request.is_secure()):
        next_url = "/"
    response = HttpResponseRedirect(next_url)
    if code in LANGUAGE_CODES:
        if request.user.is_authenticated:
            UserProfile.objects.update_or_create(user=request.user, defaults={"language": code})
        set_language_cookie(response, code)
    return response
