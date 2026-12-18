"""Browse pages: login required, filters, detail page, CSV and map JSON."""

import re

import pytest
from django.urls import reverse

from collection.models import Determination, DnaExtraction, Photo, Taxon

from . import js_check


@pytest.fixture
def data(student, other_student, make_specimen):
    taxon = Taxon.objects.create(genus="Hymenophyllum", specific_epithet="polyanthos")
    syn = Taxon.objects.create(genus="Mecodium", specific_epithet="polyanthos", accepted=taxon)
    a = make_specimen(student, number="10", country="Japan", locality="Takao",
                      decimal_latitude="35.6", decimal_longitude="139.2", year=2020)
    b = make_specimen(other_student, number="11", country="French Polynesia", year=2006)
    Determination.objects.create(specimen=a, taxon=taxon)
    Determination.objects.create(specimen=b, taxon=syn)
    DnaExtraction.objects.create(genomic_id="JNG0042", specimen=a)
    Photo.objects.create(specimen=b, original_filename="IMGP0001")
    return a, b, taxon


def test_login_required(client, db):
    resp = client.get(reverse("collection:specimen_list"))
    assert resp.status_code == 302 and "/accounts/login/" in resp["Location"]


def test_list_and_filters(client, student, data):
    client.force_login(student)
    url = reverse("collection:specimen_list")
    assert b"Tester 10" in client.get(url).content
    resp = client.get(url, {"country": "Japan"})
    assert b"Tester 10" in resp.content and b"Tester 11" not in resp.content
    assert b"Tester 10" in client.get(url, {"q": "JNG0042"}).content
    assert b"Tester 11" in client.get(url, {"q": "IMGP0001"}).content
    resp = client.get(url, {"has_dna": "true"})
    assert b"Tester 10" in resp.content and b"Tester 11" not in resp.content
    # The taxon filter also finds specimens determined under a synonym of the genus searched.
    assert b"Tester 11" in client.get(url, {"taxon": "Hymenophyllum"}).content


def test_csv_export(client, student, data):
    client.force_login(student)
    resp = client.get(reverse("collection:specimen_list"), {"_export": "csv", "country": "Japan"})
    assert resp["Content-Type"].startswith("text/csv")
    body = resp.content.decode()
    assert "Tester 10" in body and "35.6" in body and "Tester 11" not in body


def test_detail_edit_button_only_for_editors(client, student, other_student, data):
    a, b, _ = data
    client.force_login(student)
    assert "Edit in data entry</a>" in client.get(a.get_absolute_url()).content.decode()
    resp = client.get(b.get_absolute_url())
    assert "Edit in data entry</a>" not in resp.content.decode() and b"read-only for you" in resp.content


def test_map_points(client, student, data):
    client.force_login(student)
    pts = client.get(reverse("collection:map_points")).json()["points"]
    assert len(pts) == 1 and pts[0]["label"] == "Tester 10"
    assert client.get(reverse("collection:map")).status_code == 200


def test_taxon_pages_include_synonyms(client, student, data):
    _, _, taxon = data
    client.force_login(student)
    assert b"polyanthos" in client.get(reverse("collection:taxon_list")).content
    resp = client.get(taxon.get_absolute_url())
    assert b"Tester 10" in resp.content and b"Tester 11" in resp.content


def test_referrer_policy_lets_map_tiles_load(client):
    # OpenStreetMap blocks tile requests without a Referer; send our origin only.
    assert client.get("/accounts/login/")["Referrer-Policy"] == "strict-origin-when-cross-origin"


def test_map_points_carry_accepted_taxon(client, student, data, make_specimen):
    a, b, taxon = data
    c = make_specimen(student, number="12", decimal_latitude="-17.5", decimal_longitude="-149.8")
    syn = Taxon.objects.get(genus="Mecodium")
    Determination.objects.create(specimen=c, taxon=syn)
    client.force_login(student)
    pts = {p["label"]: p for p in client.get(reverse("collection:map_points")).json()["points"]}
    assert pts["Tester 12"]["taxon_id"] == taxon.pk and pts["Tester 12"]["taxon"] == "Hymenophyllum polyanthos"
    assert pts["Tester 12"]["taxon_url"] == taxon.get_absolute_url()


@pytest.mark.parametrize("bbox, expected", [
    ("130,30,145,40", {"Tester 10"}),                      # Japan only
    ("-160,-25,-140,-10", {"Tester 12"}),                 # Tahiti only
    ("120,-30,220,45", {"Tester 10", "Tester 12"}),       # across the antimeridian (map panned east)
    ("-240,-30,-140,45", {"Tester 10", "Tester 12"}),     # across the antimeridian (map panned west)
    ("-400,-90,400,90", {"Tester 10", "Tester 12"}),      # whole world
    ("0,0,10,10", set()),
])
def test_map_area_filter(client, student, data, make_specimen, bbox, expected):
    make_specimen(student, number="12", decimal_latitude="-17.5", decimal_longitude="-149.8")
    client.force_login(student)
    pts = client.get(reverse("collection:map_points"), {"bbox": bbox}).json()["points"]
    assert {p["label"] for p in pts} == expected


def test_list_limited_to_map_area(client, student, data):
    client.force_login(student)
    resp = client.get(reverse("collection:specimen_list"), {"bbox": "0,0,10,10", "country": "Japan"})
    html = resp.content.decode()
    assert "Tester 10" not in html and "Limited to an area chosen on the map" in html
    assert "?country=Japan" in html  # the 'remove the area limit' link keeps the other filters
    assert 'type="hidden" name="bbox"' in html  # refining the filters keeps the area


def test_map_page_has_in_view_panel(client, student, data):
    client.force_login(student)
    html = client.get(reverse("collection:map")).content.decode()
    assert 'id="in-view"' in html and "List these specimens" in html


@pytest.mark.parametrize("url, active", [
    ("/", "Specimens"), ("/map/", "Map"), ("/taxa/", "Taxa"), ("/dna/", "DNA"),
    ("/admin/", "Data entry"), ("/admin/collection/specimen/", "Data entry"),
])
def test_same_top_bar_everywhere(client, student, url, active):
    client.force_login(student)
    html = client.get(url).content.decode()
    assert 'class="nk-topbar"' in html and "collection/site.css" in html
    assert f'class="active">{active}</a>' in html
    assert html.count('class="active"') == 1
    assert "View site" not in html
    # One light/dark switch, with the same script on browse and data-entry pages.
    assert html.count('class="nk-theme-toggle"') == 1 and "collection/theme.js" in html
    assert "admin/js/theme.js" not in html


def test_edit_links_only_where_allowed(client, student, data):
    a, b, taxon = data  # a was entered by student, b by other_student
    edit_a = reverse("admin:collection_specimen_change", args=[a.pk])
    edit_b = reverse("admin:collection_specimen_change", args=[b.pk])
    client.force_login(student)
    html = client.get(reverse("collection:specimen_list")).content.decode()
    assert edit_a in html and edit_b not in html
    assert "Edit in data entry" in client.get(a.get_absolute_url()).content.decode()
    detail_b = client.get(b.get_absolute_url()).content.decode()
    assert edit_b not in detail_b and "read-only for you" in detail_b
    pts = {p["id"]: p for p in client.get(reverse("collection:map_points")).json()["points"]}
    assert pts[a.pk]["edit_url"] == edit_a
    csv = client.get(reverse("collection:specimen_list"), {"_export": "csv"}).content.decode()
    assert "Edit" not in csv.splitlines()[0]


def test_admin_links_back_to_browse_mode(client, student, data):
    a, _, _ = data
    client.force_login(student)
    html = client.get(reverse("admin:collection_specimen_change", args=[a.pk])).content.decode()
    assert "View in browse mode" in html and "View on site" not in html


def _row_labels(resp):
    return [str(row.record.label) for row in resp.context["table"].page.object_list]


@pytest.mark.parametrize("sort", ["event_date", "-event_date", "country", "-country", "determination",
                                  "-determination", "family", "-family"])
def test_missing_values_sort_last_both_ways(client, student, make_specimen, sort):
    # Issue #1: a descending date sort must start with the newest specimen, not the undated ones.
    fern = Taxon.objects.create(genus="Asplenium", specific_epithet="nidus", family="Aspleniaceae")
    old = make_specimen(student, number="1", year=1990, country="Japan")
    new = make_specimen(student, number="2", year=2024, country="Tonga")
    blank = make_specimen(student, number="3")
    Determination.objects.create(specimen=old, taxon=fern)
    Determination.objects.create(specimen=new, taxon=Taxon.objects.create(genus="Blechnum", family="Blechnaceae"))
    client.force_login(student)
    labels = _row_labels(client.get(reverse("collection:specimen_list"), {"sort": sort}))
    expected = ["Tester 1", "Tester 2"] if not sort.startswith("-") else ["Tester 2", "Tester 1"]
    assert labels == expected + ["Tester 3"], labels
    assert blank.year is None


def test_rows_per_page_is_selectable_and_remembered(client, student, make_specimen):
    # Issue #2
    for i in range(30):
        make_specimen(student, number=str(i + 1))
    client.force_login(student)
    url = reverse("collection:specimen_list")
    assert len(_row_labels(client.get(url, {"per_page": "25"}))) == 25
    resp = client.get(url)  # remembered for the session
    assert len(_row_labels(resp)) == 25 and b'<option value="25" selected>' in resp.content
    resp = client.get(url, {"per_page": "all", "country": ""})
    assert len(resp.context["table"].rows) == 30 and b'<option value="all" selected>' in resp.content
    assert b'<input type="hidden" name="country" value="">' in resp.content
    assert len(_row_labels(client.get(url, {"per_page": "junk"}))) == 30  # bad value: default 50


@pytest.mark.skipif(not js_check.node_available(), reason="needs node")
def test_map_page_script_runs(client, student, data):
    # Regression: a helper used before it was defined stopped the whole map script.
    client.force_login(student)
    html = client.get(reverse("collection:map")).content.decode()
    points = client.get(reverse("collection:map_points")).json()
    ok, err = js_check.run_inline_scripts(html, points)
    assert ok, err


@pytest.mark.skipif(not js_check.node_available(), reason="needs node")
@pytest.mark.parametrize("page", ["list", "detail", "preferences"])
def test_page_scripts_run(client, student, data, page):
    client.force_login(student)
    url = {"list": reverse("collection:specimen_list"), "detail": data[0].get_absolute_url(),
           "preferences": reverse("collection:preferences")}[page]
    ok, err = js_check.run_inline_scripts(client.get(url).content.decode())
    assert ok, err


THEME_CYCLE = r"""
let store = {}, listeners = {};
const dark = process.argv[1] === 'dark';
globalThis.localStorage = {getItem: k => store[k] ?? null, setItem: (k, v) => { store[k] = v; }};
globalThis.window = {matchMedia: () => ({matches: dark, addEventListener() {}})};
const root = {dataset: {}};
globalThis.document = {documentElement: root, addEventListener: (t, f) => { listeners[t] = f; }};
require(process.argv[2]);
const seq = [root.dataset.theme + '/' + root.dataset.bsTheme];
for (let i = 0; i < 3; i++) {
  listeners.click({target: {closest: () => true}});
  seq.push(root.dataset.theme + '/' + root.dataset.bsTheme);
}
console.log(seq.join(' '));
"""


@pytest.mark.skipif(not js_check.node_available(), reason="needs node")
@pytest.mark.parametrize("system, expected", [
    ("light", "light/light dark/dark light/light dark/dark"),
    ("dark", "dark/dark light/light dark/dark light/light"),
])
def test_theme_switch_cycles(system, expected):
    import subprocess
    from pathlib import Path
    script = Path(__file__).resolve().parent.parent / "collection/static/collection/theme.js"
    out = subprocess.run(["node", "-e", THEME_CYCLE, system, str(script)], capture_output=True, text=True)
    assert out.stdout.strip() == expected, out.stderr


def test_static_urls_carry_a_version_in_development(client, student, settings):
    # A changed site.css or theme.js gets a new URL, so browsers never keep an old copy.
    client.force_login(student)
    html = client.get("/").content.decode()
    assert re.search(r"collection/site\.css\?v=\d+", html) and re.search(r"collection/theme\.js\?v=\d+", html)


@pytest.fixture
def numbered(student, make_specimen):
    # Specimen numbers sort numerically: 2, 10, 30 (Japan); 20 (Fiji).
    return {n: make_specimen(student, number=str(n), country=c)
            for n, c in [(10, "Japan"), (2, "Japan"), (30, "Japan"), (20, "Fiji")]}


def test_list_links_carry_filters_and_sort(client, student, numbered):
    client.force_login(student)
    html = client.get(reverse("collection:specimen_list"), {"country": "Japan", "sort": "label", "page": "1"}).content.decode()
    assert f'{numbered[10].get_absolute_url()}?list=country%3DJapan%26sort%3Dlabel"' in html  # no page number


def test_detail_previous_next_follow_the_list(client, student, numbered):
    client.force_login(student)
    url = numbered[10].get_absolute_url() + "?list=country%3DJapan%26sort%3Dlabel"
    nav = client.get(url).context["nav"]
    assert nav["position"] == 2 and nav["total"] == 3
    assert nav["previous_url"] == numbered[2].get_absolute_url() + "?list=country%3DJapan%26sort%3Dlabel"
    assert nav["next_url"].startswith(numbered[30].get_absolute_url())
    assert nav["list_url"] == reverse("collection:specimen_list") + "?country=Japan&sort=label"
    # Reverse sort turns the order round.
    nav = client.get(numbered[10].get_absolute_url() + "?list=country%3DJapan%26sort%3D-label").context["nav"]
    assert nav["previous_url"].startswith(numbered[30].get_absolute_url())


def test_detail_nav_ends_and_whole_collection(client, student, numbered):
    client.force_login(student)
    nav = client.get(numbered[2].get_absolute_url() + "?list=country%3DJapan").context["nav"]
    assert nav["previous_url"] == "" and nav["position"] == 1
    nav = client.get(numbered[20].get_absolute_url()).context["nav"]  # opened directly
    assert nav["total"] == 4 and nav["list_url"] == reverse("collection:specimen_list")
    assert client.get(numbered[20].get_absolute_url() + "?list=country%3DJapan").context["nav"] is None


def test_undated_specimens_are_in_field_book_order(client, student, numbered):
    client.force_login(student)
    html = client.get(reverse("collection:specimen_list")).content.decode()
    positions = [html.index(f">Tester {n}<") for n in (2, 10, 20, 30)]
    assert positions == sorted(positions)


def test_unsorted_list_is_newest_first(client, student, make_specimen):
    for n, (y, m, d) in enumerate([(2019, 5, 2), (None, None, None), (2024, 3, None), (2019, 5, 20), (2024, 11, 1)]):
        make_specimen(student, number=str(n + 1), year=y, month=m, day=d)
    client.force_login(student)
    labels = _row_labels(client.get(reverse("collection:specimen_list")))
    # 2024-11-01, 2024-03, 2019-05-20, 2019-05-02, then undated (in field-book order).
    assert labels == ["Tester 5", "Tester 3", "Tester 4", "Tester 1", "Tester 2"]


@pytest.mark.parametrize("url", ["/", "/admin/", "/admin/collection/specimen/"])
def test_footer_links_to_issues(client, student, url):
    client.force_login(student)
    html = client.get(url).content.decode()
    assert 'class="nk-footer"' in html and "github.com/joelnitta/nitta-ken-db/issues/new?body=Page%3A+http" in html


def test_footer_hidden_without_issues_url(client, student, settings):
    settings.ISSUES_URL = ""
    client.force_login(student)
    assert 'class="nk-footer"' not in client.get("/").content.decode()


def test_admin_palette_wins_over_django_light_theme():
    # theme.js sets html[data-theme="light"], which Django's base.css styles in blue; the lab
    # palette must use the same selector (site.css loads later, so it wins).
    from pathlib import Path
    css = (Path(__file__).resolve().parent.parent / "collection/static/collection/site.css").read_text()
    assert ':root, html[data-theme="light"] {\n  --primary' in css
