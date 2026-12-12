"""Record-level edit permissions: the single place the rule lives.

A user may change or delete a record if any of these is true:

1. they hold the ``collection.edit_all_records`` permission (the "Admin" group
   has it; superusers have every permission; it can also be given to one user
   on their user page in the admin);
2. they entered the record (``entered_by``);
3. they are listed in the specimen's ``editors``.

Photos, DNA extractions, determinations and plot-survey records belong to a
specimen: whoever may edit the specimen may edit them too, as may the person
who entered that row.

Everyone who can log in may view everything and add new records.
"""

EDIT_ALL_PERM = "collection.edit_all_records"
ADMIN_GROUP = "Admin"
LAB_MEMBER_GROUP = "Lab member"


def can_edit_all(user):
    return bool(user and user.is_active and user.has_perm(EDIT_ALL_PERM))


def _specimen_of(obj):
    from .models import Specimen

    if isinstance(obj, Specimen):
        return obj
    return getattr(obj, "specimen", None)


def can_edit(user, obj):
    """True if ``user`` may change or delete ``obj``."""
    if not (user and user.is_authenticated and user.is_active):
        return False
    if can_edit_all(user):
        return True
    if obj is None:
        return True  # model-level check; object checks happen per row
    if getattr(obj, "entered_by_id", None) == user.pk:
        return True
    specimen = _specimen_of(obj)
    if specimen is not None and specimen.pk:
        if specimen.entered_by_id == user.pk:
            return True
        return specimen.editors.filter(pk=user.pk).exists()
    return False


def editable_specimens(user, queryset):
    """Filter a Specimen queryset to the rows ``user`` may edit."""
    from django.db.models import Q

    if can_edit_all(user):
        return queryset
    return queryset.filter(Q(entered_by=user) | Q(editors=user)).distinct()


def edit_checker(user):
    """``can_edit`` for many rows at once (list pages, map): returns callable(obj) -> bool.

    ``obj`` is a Specimen or a row that belongs to one (``specimen_id``); one query in all.
    """
    from .models import Specimen

    if can_edit_all(user):
        return lambda obj: True
    if not (user and user.is_authenticated and user.is_active):
        return lambda obj: False
    ids = set(editable_specimens(user, Specimen.objects.all()).values_list("pk", flat=True))

    def check(obj):
        if getattr(obj, "entered_by_id", None) == user.pk:
            return True
        return (obj.pk if isinstance(obj, Specimen) else getattr(obj, "specimen_id", None)) in ids

    return check
