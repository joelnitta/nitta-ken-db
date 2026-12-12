"""Create the 'Admin' and 'Lab member' groups.

Lab members may view and add everything, and change/delete records subject to
the record-level rule in collection/permissions.py. Admins additionally hold
edit_all_records and may manage user accounts.

Group membership and permissions can be changed later in the admin.
"""

from django.contrib.auth.management import create_permissions
from django.db import migrations

COLLECTION_MODELS = [
    "person", "taxon", "specimen", "determination", "plot", "plotsurvey",
    "photo", "dnaextraction", "inatobservation", "userprofile",
]


def create_groups(apps, schema_editor):
    # Permissions are normally created after migrations; make sure they exist now.
    for app_config in apps.get_app_configs():
        app_config.models_module = True
        create_permissions(app_config, verbosity=0)
        app_config.models_module = None

    Group = apps.get_model("auth", "Group")
    Permission = apps.get_model("auth", "Permission")

    member_codenames = [
        f"{action}_{model}"
        for model in COLLECTION_MODELS
        for action in ("view", "add", "change", "delete")
    ]
    member_perms = Permission.objects.filter(
        content_type__app_label="collection", codename__in=member_codenames
    )
    lab, _ = Group.objects.get_or_create(name="Lab member")
    lab.permissions.set(member_perms)

    admin_perms = list(member_perms) + list(
        Permission.objects.filter(content_type__app_label="collection", codename="edit_all_records")
    ) + list(
        Permission.objects.filter(
            content_type__app_label="auth",
            codename__in=["view_user", "add_user", "change_user", "view_group"],
        )
    )
    adm, _ = Group.objects.get_or_create(name="Admin")
    adm.permissions.set(admin_perms)


def remove_groups(apps, schema_editor):
    apps.get_model("auth", "Group").objects.filter(name__in=["Admin", "Lab member"]).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("collection", "0001_initial"),
        ("auth", "0012_alter_user_first_name_max_length"),
    ]
    operations = [migrations.RunPython(create_groups, remove_groups)]
