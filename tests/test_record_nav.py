"""Previous / next on the specimen data-entry page (#9)."""

from urllib.parse import urlencode

import pytest
from django.urls import reverse


def change_url(specimen, **filters):
    url = reverse("admin:collection_specimen_change", args=[specimen.pk])
    return url + ("?" + urlencode({"_changelist_filters": urlencode(filters)}) if filters else "")


@pytest.fixture
def specimens(student, make_specimen):
    # Numbers sort numerically in the list: 2, 10, 30 (Japan), 20 (Fiji).
    return {n: make_specimen(student, number=str(n), country=c)
            for n, c in [(10, "Japan"), (2, "Japan"), (30, "Japan"), (20, "Fiji")]}


def test_previous_and_next_follow_the_filtered_list(client, admin_user, specimens):
    client.force_login(admin_user)
    nav = client.get(change_url(specimens[10], country="Japan", o="1")).context["nav"]
    assert nav["position"] == 2 and nav["total"] == 3
    assert nav["previous_url"] == reverse("admin:collection_specimen_change", args=[specimens[2].pk])
    assert nav["next_url"] == reverse("admin:collection_specimen_change", args=[specimens[30].pk])


def test_links_keep_the_list_filters(client, admin_user, specimens):
    client.force_login(admin_user)
    html = client.get(change_url(specimens[10], country="Japan", o="1")).content.decode()
    assert "2 of 3" in html
    assert f'/specimen/{specimens[30].pk}/change/?_changelist_filters=country%3DJapan%26o%3D1"' in html


def test_ends_of_the_list(client, admin_user, specimens):
    client.force_login(admin_user)
    first = client.get(change_url(specimens[2], country="Japan", o="1")).context["nav"]
    last = client.get(change_url(specimens[30], country="Japan", o="1")).context["nav"]
    assert first["previous_url"] == "" and first["next_url"]
    assert last["next_url"] == "" and last["previous_url"]


def test_whole_list_when_opened_directly(client, admin_user, specimens):
    client.force_login(admin_user)
    assert client.get(change_url(specimens[20])).context["nav"]["total"] == 4


def test_no_nav_when_not_in_the_list_or_bad_filters(client, admin_user, specimens):
    client.force_login(admin_user)
    assert client.get(change_url(specimens[20], country="Japan")).context["nav"] is None
    resp = client.get(change_url(specimens[20], no_such_field="x"))
    assert resp.status_code == 200


def test_unsaved_changes_warning(client, admin_user, specimens):
    client.force_login(admin_user)
    html = client.get(change_url(specimens[10])).content.decode()
    assert "collection/record_nav.js" in html and 'data-confirm="You have unsaved changes' in html
