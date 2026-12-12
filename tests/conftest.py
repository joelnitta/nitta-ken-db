import pytest
from django.conf import settings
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


PPG_FIXTURE = __import__("pathlib").Path(__file__).parent / "fixtures" / "ppg" / "ppg.csv"


@pytest.fixture
def ppg_loaded(db):
    from collection import ppg

    return ppg.import_release(PPG_FIXTURE, "v-test", "")


WFO_FIXTURE = PPG_FIXTURE.parent.parent / "wfo" / "classification.csv"


@pytest.fixture
def wfo_loaded(ppg_loaded):
    from collection import wfo

    return wfo.import_release(WFO_FIXTURE, "w-test", "")


@pytest.fixture(autouse=True)
def reset_language():
    """A request in Japanese leaves Japanese active in the thread; start each test in English."""
    from django.utils import translation

    yield
    translation.activate(settings.LANGUAGE_CODE)
