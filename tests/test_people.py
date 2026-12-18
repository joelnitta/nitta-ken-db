"""Merging duplicate collectors (#11)."""

import pytest
from django.urls import reverse

from collection import people
from collection.models import Person, Specimen
from collection.resources import CollectorWidget


@pytest.fixture
def ebiharas(student):
    full = Person.objects.create(first_name="Atsushi", last_name="Ebihara", notes="Kahaku")
    bare = Person.objects.create(last_name="Ebihara")
    initial = Person.objects.create(first_name="A.", last_name="Ebihara", other_names="海老原 淳")
    for person, number in [(full, "1"), (full, "2"), (bare, "3"), (initial, "4")]:
        Specimen.objects.create(recorded_by=person, record_number=number, entered_by=student)
    return full, bare, initial


def test_merge_moves_specimens_and_keeps_names(admin_user, ebiharas):
    full, bare, initial = ebiharas
    moved = people.merge_people(full, [bare, initial], admin_user)
    assert moved == 2
    assert set(Specimen.objects.values_list("recorded_by", flat=True)) == {full.pk}
    assert not Person.objects.filter(pk__in=[bare.pk, initial.pk]).exists()
    full.refresh_from_db()
    assert full.other_names_list == ["Ebihara", "A. Ebihara", "海老原 淳"]
    spec = Specimen.objects.get(record_number="3")
    last = spec.history.first()
    assert last.history_user == admin_user and last.history_change_reason == "Merged collector 'Ebihara' into 'Atsushi Ebihara'"
    assert spec.label == "Ebihara 3"


def test_merge_refused_when_numbers_clash(admin_user, student, ebiharas):
    full, bare, _ = ebiharas
    Specimen.objects.create(recorded_by=bare, record_number="1", entered_by=student)
    assert list(people.number_clashes(full, [bare])) == [("1", "")]
    with pytest.raises(ValueError):
        people.merge_people(full, [bare], admin_user)
    assert Person.objects.filter(pk=bare.pk).exists()


def test_bulk_import_matches_other_names(admin_user, ebiharas):
    full, bare, initial = ebiharas
    people.merge_people(full, [bare, initial], admin_user)
    widget = CollectorWidget()
    for written in ("海老原 淳", "A. Ebihara", "Ebihara", "Atsushi Ebihara"):
        assert widget.clean(written) == full


def test_admin_merge_action(client, admin_user, ebiharas):
    full, bare, initial = ebiharas
    client.force_login(admin_user)
    url = reverse("admin:collection_person_changelist")
    data = {"action": "merge_people", "_selected_action": [full.pk, bare.pk, initial.pk]}
    resp = client.post(url, data)
    assert resp.status_code == 200 and b"Choose the person to keep" in resp.content
    assert resp.context["keep"] == full  # most specimens first
    resp = client.post(url, {**data, "keep": str(full.pk), "apply": "1"})
    assert resp.status_code == 302
    assert Person.objects.filter(last_name="Ebihara").count() == 1


def test_lab_members_cannot_merge(client, student, ebiharas):
    client.force_login(student)
    resp = client.get(reverse("admin:collection_person_changelist"))
    assert b"merge_people" not in resp.content


@pytest.mark.parametrize("entry, first, others", [
    ("吴磊 欧阳海波", "吴磊", ["欧阳海波"]),
    ("严岳鸿 席建明 秦林川", "严岳鸿", ["席建明", "秦林川"]),
    ("张代贵等", "张代贵", ["等"]),
    ("简焯坡 马成功 张清其等", "简焯坡", ["马成功", "张清其", "等"]),
    ("金方张华", "金方", ["张华"]),
    ("周喜乐", "周喜乐", []),
])
def test_split_names(entry, first, others):
    assert people.split_names(entry, {"金方张华": ["金方", "张华"]}) == (first, others)


def test_split_person_uses_existing_person(admin_user, student):
    alone = Person.objects.create(full_name="吴磊")
    Specimen.objects.create(recorded_by=alone, record_number="1", entered_by=student)
    pair = Person.objects.create(full_name="吴磊 欧阳海波")
    spec = Specimen.objects.create(recorded_by=pair, record_number="2", entered_by=student)
    assert people.split_person(pair, admin_user) == alone
    spec.refresh_from_db()
    assert spec.recorded_by == alone and spec.other_collectors == "欧阳海波"
    assert spec.history.first().history_change_reason == "Split collector '吴磊 欧阳海波' into '吴磊' and other collectors"
    assert not Person.objects.filter(pk=pair.pk).exists()


def test_split_person_creates_new_person(admin_user, student):
    trio = Person.objects.create(full_name="张代贵等")
    spec = Specimen.objects.create(recorded_by=trio, record_number="5", entered_by=student)
    new = people.split_person(trio, admin_user)
    spec.refresh_from_db()
    assert new.full_name == "张代贵" and spec.recorded_by == new and spec.other_collectors == "等"
