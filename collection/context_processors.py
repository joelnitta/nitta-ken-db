from django.conf import settings


def navigation(request):
    """Which top-bar item is current: the same bar is used on browse pages and in the admin."""
    match = getattr(request, "resolver_match", None)
    active = ""
    if match is not None:
        name = match.url_name or ""
        if match.namespace == "admin":
            active = "data"
        elif name.startswith("map"):
            active = "map"
        elif name.startswith("dna"):
            active = "dna"
        elif name.startswith("taxon"):
            active = "taxa"
        elif name.startswith("specimen"):
            active = "specimens"
    return {"nav_active": active}


def issues_link(request):
    """The footer's 'report a problem' link, with the page it was clicked on filled in."""
    url = getattr(settings, "ISSUES_URL", "")
    if not url:
        return {}
    from urllib.parse import urlencode

    page = request.build_absolute_uri()
    return {"issues_url": f"{url}?{urlencode({'body': f'Page: {page}' + chr(10) * 2})}"}
