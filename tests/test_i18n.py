"""English and Japanese interface (issue #5)."""

import gettext
from pathlib import Path

import polib
import pytest
from django.conf import settings
from django.urls import reverse

from collection.models import Person, Specimen, UserProfile
from collection.resources import SpecimenResource

LOCALE = Path(settings.BASE_DIR) / "locale"


def test_language_choices():
    assert dict(settings.LANGUAGES) == {"en": "English", "ja": "日本語"}


def test_browser_language_is_used_without_a_preference(client, student):
    client.force_login(student)
    html = client.get(reverse("collection:specimen_list"), HTTP_ACCEPT_LANGUAGE="ja").content.decode()
    assert '<html lang="ja">' in html and ">標本</a>" in html and "データ入力" in html
    html = client.get(reverse("collection:specimen_list"), HTTP_ACCEPT_LANGUAGE="en").content.decode()
    assert '<html lang="en">' in html and ">Specimens</a>" in html


def test_switch_saves_preference_and_overrides_browser(client, student):
    client.force_login(student)
    resp = client.post(reverse("collection:set_language"), {"language": "ja", "next": "/dna/"})
    assert resp.status_code == 302 and resp["Location"] == "/dna/"
    assert UserProfile.objects.get(user=student).language == "ja"
    assert resp.cookies[settings.LANGUAGE_COOKIE_NAME].value == "ja"
    client.cookies.pop(settings.LANGUAGE_COOKIE_NAME)  # e.g. another browser: the saved preference still applies
    html = client.get("/dna/", HTTP_ACCEPT_LANGUAGE="en").content.decode()
    assert "DNA抽出" in html
    # The switch offers the other language; switching back works.
    assert 'value="en"' in html and ">English</button>" in html
    client.post(reverse("collection:set_language"), {"language": "en", "next": "/"})
    assert "DNA extractions" in client.get("/dna/").content.decode()


def test_switch_rejects_other_sites_and_unknown_languages(client, student):
    client.force_login(student)
    resp = client.post(reverse("collection:set_language"), {"language": "xx", "next": "https://evil.example/"})
    assert resp["Location"] == "/" and UserProfile.objects.get(user=student).language == ""


def test_switch_on_login_page_uses_cookie(client, db):
    resp = client.post(reverse("collection:set_language"), {"language": "ja", "next": "/accounts/login/"})
    assert resp.cookies[settings.LANGUAGE_COOKIE_NAME].value == "ja"
    assert "ログイン" in client.get("/accounts/login/").content.decode()


def test_preferences_page(client, student):
    client.force_login(student)
    url = reverse("collection:preferences")
    assert b"Browser default" in client.get(url).content
    resp = client.post(url, {"language": "ja", "inat_login": "someone"}, follow=True)
    profile = UserProfile.objects.get(user=student)
    assert (profile.language, profile.inat_login) == ("ja", "someone")
    assert "設定を保存しました" in resp.content.decode()
    client.post(url, {"language": "", "inat_login": "someone"})
    assert UserProfile.objects.get(user=student).language == ""
    # The top bar links the user's name to the preferences page.
    assert url in client.get(reverse("collection:specimen_list")).content.decode()


def test_admin_follows_the_preference(client, student):
    UserProfile.objects.update_or_create(user=student, defaults={"language": "ja"})
    client.force_login(student)
    html = client.get(reverse("admin:collection_specimen_add")).content.decode()
    assert "採集者" in html and "採集番号" in html  # model labels
    html = client.get(reverse("admin:collection_specimen_import")).content.decode()
    assert "Excel テンプレート" in html


def test_csv_downloads_stay_in_english(client, student, make_specimen):
    make_specimen(student, number="1", country="Japan")
    UserProfile.objects.update_or_create(user=student, defaults={"language": "ja"})
    client.force_login(student)
    body = client.get(reverse("collection:specimen_list"), {"_export": "csv"}).content.decode()
    assert body.splitlines()[0].startswith("Specimen,Determination,Family")


def test_map_strings_are_translated(client, student):
    UserProfile.objects.update_or_create(user=student, defaults={"language": "ja"})
    client.force_login(student)
    html = client.get(reverse("collection:map")).content.decode()
    assert 'specimens: "標本 {n} 点"' in html and "%" not in html.split("const T = {")[1].split("};")[0]


def test_name_check_message_in_japanese_notes_stored_in_english(student, ppg_loaded):
    from django.utils import translation

    Person.objects.create(first_name="Joel", last_name="Nitta")
    import tablib
    data = tablib.Dataset(["Nitta", "5", "Thelypteris rudis"], headers=["collector", "record_number", "name"])
    with translation.override("ja"):
        result = SpecimenResource().import_data(data, dry_run=False, user=student)
        flagged = [str(note) for _row, notes in result.flagged for note in notes]
    assert "異名" in flagged[0]  # shown to the person importing, in their language
    assert "is a synonym in PPG" in Specimen.objects.get().review_notes  # saved with the record in English


class TestCatalogue:
    @pytest.mark.parametrize("code", [c for c, _ in settings.LANGUAGES if c != "en"])
    def test_complete_and_compiled(self, code):
        po = polib.pofile(LOCALE / code / "LC_MESSAGES" / "django.po")
        untranslated = [e.msgid for e in po.untranslated_entries()]
        fuzzy = [e.msgid for e in po.fuzzy_entries()]
        assert not untranslated and not fuzzy, (untranslated[:5], fuzzy[:5])
        with open(LOCALE / code / "LC_MESSAGES" / "django.mo", "rb") as f:
            mo = gettext.GNUTranslations(f)
        stale = [
            e.msgid
            for e in po
            if not e.msgid_plural
            and (mo.pgettext(e.msgctxt, e.msgid) if e.msgctxt else mo.gettext(e.msgid)) != e.msgstr
        ]
        assert not stale, f"run compilemessages: {stale[:5]}"
