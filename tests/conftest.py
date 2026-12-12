import pytest
from django.contrib.auth.models import Group

from collection.models import Person, Specimen


@pytest.fixture
def admin_user(db, django_user_model):
    u = django_user_model.objects.create_user("boss", password="pw-boss-123", is_staff=True)
    u.groups.add(Group.objects.get(name="Admin"))
    return u


@pytest.fixture
def student(db, django_user_model):
    u = django_user_model.objects.create_user("student", password="pw-student-123", is_staff=True)
    u.groups.add(Group.objects.get(name="Lab member"))
    return u


@pytest.fixture
def other_student(db, django_user_model):
    u = django_user_model.objects.create_user("other", password="pw-other-123", is_staff=True)
    u.groups.add(Group.objects.get(name="Lab member"))
    return u


@pytest.fixture
def make_specimen(db):
    def make(entered_by, number="1", **kw):
        person, _ = Person.objects.get_or_create(last_name="Tester")
        return Specimen.objects.create(recorded_by=person, record_number=number, entered_by=entered_by, **kw)
    return make
