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
