"""Pure functions that clean legacy (OpenRefine) values.

Every function returns the cleaned value(s) plus a note describing anything a
human should check. The import command collects the notes into the review
report and the specimen's ``review_notes``.
"""

import re
from dataclasses import dataclass, field
from decimal import Decimal, ROUND_HALF_UP

# ---------------------------------------------------------------------------
# Countries
# ---------------------------------------------------------------------------

# Legacy spelling -> (country, value to put in county/island if any, needs review)
COUNTRY_FIXES = {
    "U.S.A.": ("United States", None, False),
    "USA": ("United States", None, False),
    "West Samoa": ("Samoa", None, False),
    "Korea": ("South Korea", None, True),
    "S. Korea": ("South Korea", None, False),
    "Rarotonga": ("Cook Islands", "Rarotonga", False),
    "Espiritu Santo": ("Vanuatu", "Espiritu Santo", False),
    # Left as is but flagged: historical or ambiguous names.
    "Indochine": ("Indochine", None, True),
    "Caroline Islands": ("Caroline Islands", None, True),
}


def normalize_country(raw):
    """Return (country, island_or_none, note, needs_review)."""
    raw = (raw or "").strip()
    if raw in COUNTRY_FIXES:
        country, island, review = COUNTRY_FIXES[raw]
        note = f"country was '{raw}'" if country != raw else f"check country '{raw}'"
        return country, island, note, review
    return raw, None, "", False


# Approximate bounding boxes (min_lat, max_lat, min_lon, max_lon), used to check
# coordinates and to decide hemisphere for unsigned values.
COUNTRY_BOUNDS = {
    "French Polynesia": (-28.5, -7.0, -155.0, -134.0),
    "Costa Rica": (5.3, 11.3, -87.2, -82.5),
    "Japan": (20.0, 46.0, 122.0, 154.0),
    "Taiwan": (21.8, 26.5, 118.0, 122.5),
    "China": (18.0, 54.0, 73.0, 135.0),
    "Indonesia": (-11.5, 6.5, 94.5, 141.5),
    "United States": (18.0, 72.0, -180.0, -66.0),
    "Malaysia": (0.8, 7.5, 99.5, 119.5),
    "Brazil": (-34.0, 5.5, -74.5, -34.0),
    "Nepal": (26.3, 30.5, 80.0, 88.3),
    "South Korea": (33.0, 39.0, 124.5, 131.0),
    "Samoa": (-14.2, -13.3, -173.0, -171.3),
    "Australia": (-44.0, -10.0, 112.0, 154.0),
    "New Zealand": (-47.5, -34.0, 166.0, 179.0),
    "Philippines": (4.5, 21.5, 116.5, 127.0),
    "Vietnam": (8.0, 23.5, 102.0, 110.0),
    "Thailand": (5.5, 20.5, 97.3, 105.7),
    "Ecuador": (-5.0, 1.7, -92.1, -75.2),
    "Fiji": (-21.0, -12.0, 176.0, -178.0),  # crosses the antimeridian; not checked
}


def in_bounds(lat, lon, country):
    """True/False if the point is inside the country's box; None if unknown."""
    box = COUNTRY_BOUNDS.get(country)
    if box is None or box[2] > box[3]:
        return None
    return box[0] <= lat <= box[1] and box[2] <= lon <= box[3]


# ---------------------------------------------------------------------------
# Coordinates
# ---------------------------------------------------------------------------


@dataclass
class CoordResult:
    latitude: Decimal | None = None
    longitude: Decimal | None = None
    verbatim: str = ""
    notes: list = field(default_factory=list)
    needs_review: bool = False


def _q6(x):
    return Decimal(str(x)).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)


def _dms_digits_to_decimal(digits):
    """'173225' -> 17.540278 (DDMMSS or DDDMMSS). None if minutes/seconds invalid."""
    if not digits.isdigit() or len(digits) < 5:
        return None
    deg, mins, secs = int(digits[:-4]), int(digits[-4:-2]), int(digits[-2:])
    if mins >= 60 or secs >= 60:
        return None
    return deg + mins / 60 + secs / 3600


def _packed_candidates(digits, is_lat):
    """Possible readings of a packed DMS integer, including a lost leading zero
    in minutes or seconds (e.g. '10930' = 10°09'30", '82571' = 82°57'01")."""
    out = []
    plain = _dms_digits_to_decimal(digits)
    if plain is not None:
        out.append(("DMS", plain))
    max_deg = 90 if is_lat else 180
    for i in range(len(digits) + 1):
        fixed = digits[:i] + "0" + digits[i:]
        value = _dms_digits_to_decimal(fixed)
        if value is not None and value <= max_deg:
            out.append((f"DMS with missing zero ({fixed})", value))
    return out


def _signs_for(country):
    box = COUNTRY_BOUNDS.get(country)
    if box is None:
        return None
    lat_sign = -1 if box[1] <= 0 else 1
    lon_sign = -1 if box[3] <= 0 and box[2] <= box[3] else 1
    return lat_sign, lon_sign


def parse_coordinates(lat_raw, lon_raw, country):
    """Convert legacy latitude/longitude to signed decimal degrees.

    Handles signed decimal degrees, and packed degrees-minutes-seconds integers
    without a hemisphere (e.g. 173225 / 1494936 for 17°32'25"S 149°49'36"W),
    taking the hemisphere from the country. Anything not certain is flagged.
    """
    lat_s, lon_s = str(lat_raw or "").strip(), str(lon_raw or "").strip()
    res = CoordResult()
    if not lat_s and not lon_s:
        return res
    res.verbatim = f"{lat_s}, {lon_s}"
    try:
        lat_f, lon_f = float(lat_s), float(lon_s)
    except ValueError:
        res.notes.append(f"unreadable coordinates '{res.verbatim}'")
        res.needs_review = True
        return res

    packed = abs(lat_f) > 90 or abs(lon_f) > 180
    if not packed:
        lat, lon = lat_f, lon_f
        ok = in_bounds(lat, lon, country)
        if ok is False:
            res.notes.append(f"coordinates {lat}, {lon} fall outside {country}")
            res.needs_review = True
        res.latitude, res.longitude = _q6(lat), _q6(lon)
        res.verbatim = ""  # plain decimal degrees: nothing extra to keep
        return res

    signs = _signs_for(country)
    if signs is None:
        res.notes.append(f"packed DMS coordinates '{res.verbatim}' but no known hemisphere for country '{country}'")
        res.needs_review = True
        return res

    def pick(digits, is_lat):
        sign = signs[0] if is_lat else signs[1]
        cands = [(how, sign * v) for how, v in _packed_candidates(digits, is_lat)]
        return cands

    lat_digits = lat_s.split(".")[0].lstrip("-")
    lon_digits = lon_s.split(".")[0].lstrip("-")
    lat_cands = pick(lat_digits, True) if abs(lat_f) > 90 else [("decimal", lat_f)]
    lon_cands = pick(lon_digits, False) if abs(lon_f) > 180 else [("decimal", lon_f)]

    good = [
        (lh, la, oh, lo)
        for lh, la in lat_cands
        for oh, lo in lon_cands
        if in_bounds(la, lo, country) is not False
    ]
    if not good:
        res.notes.append(f"packed coordinates '{res.verbatim}' could not be read as a point in {country}")
        res.needs_review = True
        return res

    lh, la, oh, lo = good[0]
    spread = max(max(abs(g[1] - la), abs(g[3] - lo)) for g in good)
    res.latitude, res.longitude = _q6(la), _q6(lo)
    if spread > 0.01:
        res.notes.append(
            f"packed coordinates '{res.verbatim}' have several readings; used {la:.5f}, {lo:.5f}"
        )
        res.needs_review = True
    elif lh != "DMS" or oh != "DMS":
        res.notes.append(f"packed coordinates '{res.verbatim}' read as {la:.5f}, {lo:.5f} ({lh}; {oh})")
        res.needs_review = True
    return res


# ---------------------------------------------------------------------------
# Dates and numbers
# ---------------------------------------------------------------------------

JAVA_DATE = re.compile(
    r"^(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun) (\w{3}) (\d{2}) \d{2}:\d{2}:\d{2} \w+ (\d{4})$"
)
MONTHS = {m: i for i, m in enumerate(
    ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], start=1)}


def parse_int(value):
    """'12' / '12.0' -> 12; blanks and junk -> None."""
    s = str(value or "").strip()
    if not s:
        return None
    try:
        f = float(s)
    except ValueError:
        return None
    return int(f) if f == int(f) else None


def parse_bool(value):
    return str(value or "").strip().lower() in ("1", "1.0", "true", "yes", "y", "x")


def parse_partial_date(year, month, day, verbatim):
    """Return (year, month, day, verbatim_to_keep, note).

    The year/month/day columns are authoritative. The verbatim value is kept
    only when it says something the columns don't (it was usually generated by
    OpenRefine). Disagreements are noted.
    """
    y, m, d = parse_int(year), parse_int(month), parse_int(day)
    v = str(verbatim or "").strip()
    note = ""
    if m is not None and not 1 <= m <= 12:
        note, m, d = f"invalid month '{month}'", None, None
    if d is not None and not 1 <= d <= 31:
        note, d = f"invalid day '{day}'", None
    parsed = None
    if v:
        mj = JAVA_DATE.match(v)
        if mj:
            parsed = (int(mj.group(3)), MONTHS.get(mj.group(1)), int(mj.group(2)))
        else:
            mi = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})$", v)
            if mi:
                parsed = tuple(int(x) for x in mi.groups())
    if parsed:
        if y is None:
            y, m, d = parsed
            return y, m, d, "", "date taken from verbatim date"
        if parsed != (y, m, d):
            return y, m, d, v, f"verbatim date '{v}' differs from {y}-{m}-{d}"
        return y, m, d, "", note
    return y, m, d, v, note


def parse_elevation_uncertainty(value):
    """'20' -> 20 (m); '19 ft' -> 6 (m). Returns (metres or None, note)."""
    s = str(value or "").strip().lower()
    if not s:
        return None, ""
    mft = re.match(r"^(\d+(?:\.\d+)?)\s*(ft|feet|')$", s)
    if mft:
        return round(float(mft.group(1)) * 0.3048), ""
    mm = re.match(r"^(\d+(?:\.\d+)?)\s*(m)?$", s)
    if mm:
        return round(float(mm.group(1))), ""
    return None, f"elevation uncertainty '{value}' not understood"


# ---------------------------------------------------------------------------
# Names
# ---------------------------------------------------------------------------

RANKS = {"var": "var.", "var.": "var.", "variety": "var.", "subsp": "subsp.", "subsp.": "subsp.",
         "ssp.": "subsp.", "f.": "f.", "fo.": "f.", "forma": "f."}
QUALIFIERS = {"cf": "cf.", "cf.": "cf.", "aff": "aff.", "aff.": "aff.", "vel. aff.": "vel. aff.", "?": "?"}


def normalize_rank(value):
    s = str(value or "").strip().lower()
    return RANKS.get(s, s)


def normalize_qualifier(value):
    s = str(value or "").strip().lower()
    return QUALIFIERS.get(s, s)


PLACEHOLDER_EPITHET = re.compile(r"^(spp?\.?|species)(\s*\d+\w*|\s+\S.*)?$", re.IGNORECASE)


def split_placeholder_epithet(value):
    """'sp1' -> ('', 'sp1'); 'sp.' -> ('', ''); 'repens' -> ('repens', '').

    Placeholder epithets mean "an unnamed species of this genus"; the code (if
    any) is a morphospecies label, not part of a scientific name.
    """
    s = clean_text(value)
    m = PLACEHOLDER_EPITHET.match(s)
    if not m:
        return s, ""
    return "", s if m.group(2) else ""


MORPHO_EPITHET = re.compile(r"^([a-z][a-z\-]*?[a-z])(\d+)$")


def split_morpho_epithet(value):
    """'minutum2' -> ('minutum', 'minutum2'): a numbered morphospecies within a species.

    Placeholders ('sp1') are handled by split_placeholder_epithet instead.
    """
    s = clean_text(value)
    m = MORPHO_EPITHET.match(s)
    if not m or m.group(1) in ("sp", "spp"):
        return s, ""
    return m.group(1), s


def normalize_record_number(value):
    """Keep collector numbers as text; standardise 'sine numero'."""
    s = str(value or "").strip()
    if s.lower().replace(" ", "") in ("s.n.", "sn", "s.n"):
        return "s.n."
    return s


def clean_text(value):
    return re.sub(r"\s+", " ", str(value or "")).strip()


# ---------------------------------------------------------------------------
# Earlier determinations recorded in OpenRefine "edits" notes
# ---------------------------------------------------------------------------

EDIT_DATE = re.compile(r"^\s*(?P<date>\d{4}-\d{1,2}-\d{1,2}|\d{1,2}/\d{1,2}/\d{2,4})\s*:?\s*(?P<text>.*)$")
_END = r"(?=\s+(?:per|as per|based on|following|because|in)\b|\s*[.;,)](?:\s|$)|\s*$)"
FROM_TO = re.compile(r"\bfrom\s+(?P<old>.+?)\s+to\s+(?P<new>.+?)" + _END, re.IGNORECASE)
TO_FROM = re.compile(r"\bto\s+(?P<new>.+?)\s+from\s+(?P<old>.+?)" + _END, re.IGNORECASE)
NAME_STOP = {"vel", "aff", "aff.", "cf", "cf."}


def parse_edit_date(s):
    """'10/25/17' -> '2017-10-25' (US month/day); '2018-02-20' unchanged."""
    if "-" in s:
        y, m, d = (int(x) for x in s.split("-"))
    else:
        m, d, y = (int(x) for x in s.split("/"))
        if y < 100:
            y += 2000
    try:
        import datetime as _dt
        return _dt.date(y, m, d).isoformat()
    except ValueError:
        return ""


def _name_tokens(text):
    """Name-like tokens: stop at authors '(Blume) C. Presl' and at qualifiers like 'vel aff'."""
    out = []
    for i, tok in enumerate(text.replace("_", " ").split()):
        if tok.startswith("(") or tok.lower() in NAME_STOP:
            break
        if i > 0 and tok[0].isupper() and not out[-1].endswith("."):
            break  # an author, e.g. 'Diels'
        if i > 1 and tok[0].isupper():
            break
        out.append(tok.strip(",;"))
    return out


def _complete(old, keyword, state):
    """Fill in an abbreviated earlier name using the name that replaced it."""
    genus, rest = (state.split(" ", 1) + [""])[:2]
    tokens = _name_tokens(old)
    if not tokens:
        return ""
    first = tokens[0]
    if keyword == "genus" or (len(tokens) == 1 and first[0].isupper() and not first.endswith(".")):
        return f"{first} {rest}".strip()
    if keyword == "species" or (len(tokens) == 1 and first[0].islower()):
        return f"{genus} {' '.join(tokens)}"
    if first.endswith(".") and len(first) <= 3:  # 'A. macraei'
        return f"{genus} {' '.join(tokens[1:])}".strip()
    return " ".join(tokens)


def parse_redeterminations(edits, current_name):
    """Earlier names recorded in an OpenRefine 'edits' note.

    Returns a list (earliest first) of dicts: name, morphospecies, identified_on
    (when the specimen was changed to that name, if recorded), superseded_on,
    note, kind ('redetermination', 'name change' for nomenclatural updates, or
    'morphospecies change' for quoted field names such as "ribbon gameto").
    """
    changes = []
    for order, line in enumerate((edits or "").splitlines()):
        line = line.strip()
        if not line:
            continue
        m = EDIT_DATE.match(line)
        date = parse_edit_date(m.group("date")) if m else ""
        text = m.group("text") if m else line
        ft = FROM_TO.search(text) or TO_FROM.search(text)
        if not ft:
            continue
        before = text[: ft.start()].lower()
        keyword = "genus" if "genus" in before else ("species" if "species" in before else "")
        kind = "name change" if re.search(r"taxonom|synonym", text, re.I) else "redetermination"
        changes.append({"date": date, "order": order, "old": ft.group("old"), "keyword": keyword,
                        "kind": kind, "note": line})
    changes.sort(key=lambda c: (c["date"] or "0000", c["order"]))

    state = current_name
    out = []
    for i in range(len(changes) - 1, -1, -1):
        c = changes[i]
        old = c["old"].strip()
        if old.startswith(('"', "“")):
            # A change of field/morphotype name such as "ribbon gameto" -> "cordate".
            out.append({
                "name": "", "morphospecies": old.strip('"“”').replace(",", "").strip(),
                "identified_on": changes[i - 1]["date"] if i > 0 else "",
                "superseded_on": c["date"], "note": c["note"], "kind": "morphospecies change",
            })
            continue
        name = _complete(old, c["keyword"], state)
        if not name or name == state:
            continue
        out.append({
            "name": name,
            "morphospecies": "",
            "identified_on": changes[i - 1]["date"] if i > 0 else "",
            "superseded_on": c["date"],
            "note": c["note"],
            "kind": c["kind"],
        })
        state = name
    return list(reversed(out))
