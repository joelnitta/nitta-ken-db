"""Record-level edit permissions, in the rule itself and through the admin."""

import pytest
from django.contrib.auth.models import Permission
from django.urls import reverse

from collection.models import DnaExtraction, Photo
from collection.permissions import can_edit


def test_owner_can_edit_others_cannot(student, other_student, make_specimen):
    spec = make_specimen(student)
    assert can_edit(student, spec)
    assert not can_edit(other_student, spec)


def test_admin_can_edit_everything(admin_user, student, make_specimen):
    assert can_edit(admin_user, make_specimen(student))


def test_editors_list_grants_access(student, other_student, make_specimen):
    spec = make_specimen(student)
    spec.editors.add(other_student)
    assert can_edit(other_student, spec)


def test_edit_all_permission_on_single_user(student, other_student, make_specimen, django_user_model):
    spec = make_specimen(student)
    other_student.user_permissions.add(Permission.objects.get(codename="edit_all_records"))
    other = django_user_model.objects.get(pk=other_student.pk)  # reset permission cache
    assert can_edit(other, spec)


def test_child_records_follow_specimen(student, other_student, make_specimen):
    spec = make_specimen(student)
    dna = DnaExtraction.objects.create(genomic_id="JNG9999", specimen=spec, entered_by=student)
    photo = Photo.objects.create(specimen=spec, original_filename="X", entered_by=student)
    assert not can_edit(other_student, dna) and not can_edit(other_student, photo)
    spec.editors.add(other_student)
    assert can_edit(other_student, dna) and can_edit(other_student, photo)


def test_inactive_user_cannot_edit(student, make_specimen):
    spec = make_specimen(student)
    student.is_active = False
    assert not can_edit(student, spec)


class TestAdmin:
    def test_student_cannot_save_others_specimen(self, client, student, other_student, make_specimen):
        spec = make_specimen(other_student, locality="original")
        client.force_login(student)
        url = reverse("admin:collection_specimen_change", args=[spec.pk])
        resp = client.get(url)
        assert resp.status_code == 200  # can view, read-only
        assert b'name="locality"' not in resp.content
        resp = client.post(url, {"locality": "changed"})
        assert resp.status_code == 403
        spec.refresh_from_db()
        assert spec.locality == "original"

    def test_student_can_edit_own_and_entered_by_set(self, client, student):
        client.force_login(student)
        resp = client.get(reverse("admin:collection_specimen_add"))
        assert resp.status_code == 200
        from collection.models import Specimen

        data = {
            "record_number": "55", "life_stage": "sporophyte", "locality": "new place",
            **{f"{p}-TOTAL_FORMS": "0" for p in ("determinations", "photos", "dna_extractions")},
            **{f"{p}-INITIAL_FORMS": "0" for p in ("determinations", "photos", "dna_extractions")},
        }
        resp = client.post(reverse("admin:collection_specimen_add"), data)
        assert resp.status_code == 302, resp.content[:2000]
        spec = Specimen.objects.get(record_number="55")
        assert spec.entered_by == student
        assert spec.history.count() == 1

    def test_grant_action(self, client, admin_user, student, other_student, make_specimen):
        specs = [make_specimen(student, number=str(i)) for i in range(3)]
        client.force_login(admin_user)
        url = reverse("admin:collection_specimen_changelist")
        resp = client.post(url, {
            "action": "grant_edit_access", "_selected_action": [s.pk for s in specs],
            "apply": "1", "user": other_student.pk,
        })
        assert resp.status_code == 302
        assert all(can_edit(other_student, s) for s in specs)

    def test_student_grant_skips_records_they_cannot_edit(self, client, student, other_student, make_specimen):
        mine = make_specimen(student, number="1")
        theirs = make_specimen(other_student, number="2")
        client.force_login(student)
        client.post(reverse("admin:collection_specimen_changelist"), {
            "action": "grant_edit_access", "_selected_action": [mine.pk, theirs.pk],
            "apply": "1", "user": other_student.pk,
        })
        assert mine.editors.filter(pk=other_student.pk).exists()
        assert not theirs.editors.filter(pk=student.pk).exists()


def test_mark_reviewed_is_recorded_in_history(client, admin_user, student, make_specimen):
    s = make_specimen(student, needs_review=True, review_notes="check coordinates")
    client.force_login(admin_user)
    client.post(reverse("admin:collection_specimen_changelist"),
                {"action": "mark_reviewed", "_selected_action": [s.pk]})
    s.refresh_from_db()
    assert not s.needs_review
    latest = s.history.first()
    assert latest.history_user == admin_user and latest.history_change_reason == "Marked as reviewed"
    assert [c.field for c in latest.diff_against(latest.prev_record).changes] == ["needs_review"]
