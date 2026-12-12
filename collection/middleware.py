from django.utils import translation


class UserLanguageMiddleware:
    """Use the language saved in the user's preferences, if any (after LocaleMiddleware and auth).

    Without a saved preference, LocaleMiddleware's choice stands: the language cookie set by the
    switch in the top bar, else the browser's Accept-Language.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        profile = getattr(user, "profile", None) if user is not None and user.is_authenticated else None
        if profile is not None and profile.language:
            translation.activate(profile.language)
            request.LANGUAGE_CODE = profile.language
        return self.get_response(request)
