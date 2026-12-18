"""iNaturalist import: fetch observations, link them to specimens, create specimens.

Uses the iNaturalist API v1. Without a login only public data is returned:
observations with obscured or private geoprivacy show obscured coordinates (flagged).
With an API token (a JWT from https://www.inaturalist.org/users/api_token, valid
24 hours) the observer's own observations also carry their true location, which is
stored and marked `true_coordinates`. Tokens are used for one sync and never stored.

Re-syncing never changes specimen fields: it only updates the INatObservation
row. Differences between an observation and its linked specimen are shown in the
admin for a person to resolve.
"""

import datetime as dt
import re
import time
from decimal import Decimal

import requests
from django.conf import settings
from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from .models import Determination, INatObservation, Person, Photo, Specimen, Taxon
from .permissions import can_edit

API = "https://api.inaturalist.org/v1/observations"
ME_API = "https://api.inaturalist.org/v1/users/me"
TOKEN_PAGE = "https://www.inaturalist.org/users/api_token"
PLACES_API = "https://api.inaturalist.org/v1/places/"
PER_PAGE = 200
REQUEST_INTERVAL = 1.0  # seconds; iNat asks for at most ~1 request per second


class INatAuthError(Exception):
    """The API token was refused (wrong, or older than 24 hours)."""


JWT_RE = re.compile(r"eyJ[\w-]+\.[\w-]+\.[\w-]+")


def clean_token(text):
    """The JWT from what was pasted: the bare token, 'Bearer <token>' or the page's JSON."""
    m = JWT_RE.search(text or "")
    return m.group(0) if m else (text or "").strip()


def _session(session=None, token=None):
    s = session or requests.Session()
    s.headers.setdefault("User-Agent", settings.INAT_USER_AGENT)
    if token:
        s.headers["Authorization"] = f"Bearer {token}"
    return s


def token_login(token, session=None):
    """The iNaturalist login the token belongs to; INatAuthError if it is refused."""
    s = _session(session, token)
    resp = s.get(ME_API, timeout=60)
    if resp.status_code in (401, 403):
        raise INatAuthError(_("iNaturalist refused the API token. Tokens expire after 24 hours: get a new one."))
    resp.raise_for_status()
    results = resp.json().get("results") or []
    if not results or not results[0].get("login"):
        raise INatAuthError(_("iNaturalist did not say whose API token this is."))
    return results[0]["login"]


def fetch_observations(user_login=None, project=None, updated_since=None, session=None, sleep=time.sleep,
                       token=None):
    """Yield raw observation dicts, oldest id first, paging with id_above."""
    if not user_login and not project:
        raise ValueError("Give an iNaturalist user login or project")
    s = _session(session, token)
    params = {"per_page": PER_PAGE, "order_by": "id", "order": "asc"}
    if user_login:
        params["user_login"] = user_login
    if project:
        params["project_id"] = project
    if updated_since:
        params["updated_since"] = updated_since.isoformat()
    last_id = 0
    while True:
        resp = s.get(API, params={**params, "id_above": last_id}, timeout=60)
        resp.raise_for_status()
        results = resp.json().get("results", [])
        if not results:
            return
        yield from results
        last_id = results[-1]["id"]
        if len(results) < PER_PAGE:
            return
        sleep(REQUEST_INTERVAL)


def _dec(x):
    return Decimal(str(round(float(x), 6)))


def parse_observation(raw):
    """Map an API observation to INatObservation field values."""
    lat = lon = None
    # private_location is only present for a logged-in viewer allowed to see it (the observer).
    true_location = raw.get("private_location") or ""
    location = true_location or raw.get("location")
    if location:
        lat_s, lon_s = location.split(",")
        lat, lon = _dec(lat_s), _dec(lon_s)
    taxon = raw.get("taxon") or {}
    photos = []
    for p in raw.get("photos") or []:
        url = p.get("url") or ""
        photos.append({
            "id": p.get("id"),
            "url": re.sub(r"/square\.", "/original.", url),
            "license": p.get("license_code") or "",
            "attribution": p.get("attribution") or "",
        })
    observed_on = raw.get("observed_on")
    return {
        "inat_id": raw["id"],
        "url": raw.get("uri") or f"https://www.inaturalist.org/observations/{raw['id']}",
        "user_login": (raw.get("user") or {}).get("login", ""),
        "observed_on": dt.date.fromisoformat(observed_on) if observed_on else None,
        "place_guess": (raw.get("private_place_guess") if true_location else "") or raw.get("place_guess") or "",
        "latitude": lat,
        "longitude": lon,
        "positional_accuracy": raw.get("positional_accuracy"),
        "geoprivacy": raw.get("geoprivacy") or "",
        "obscured": bool(raw.get("obscured")) or raw.get("taxon_geoprivacy") in ("obscured", "private"),
        "true_coordinates": bool(true_location),
        "taxon_name": taxon.get("name", ""),
        "taxon_rank": taxon.get("rank", ""),
        "inat_taxon_id": taxon.get("id"),
        "quality_grade": raw.get("quality_grade") or "",
        "description": raw.get("description") or "",
        "observation_fields": {o["name"]: o.get("value") for o in raw.get("ofvs") or [] if o.get("name")},
        "photos": photos,
        "raw": raw,
        "inat_updated_at": parse_datetime(raw["updated_at"]) if raw.get("updated_at") else None,
    }


# ---------------------------------------------------------------------------
# Linking
# ---------------------------------------------------------------------------

NUMBER_RE = re.compile(r"^\s*(?:(?P<name>[^\d]*?)[\s_]*)?(?P<number>\d[\d/\-]*)(?P<sub>[A-Za-z]?)\s*$")
# In a description: a line that starts with "<Name> <number>", e.g. "Nitta 4466" or "Nitta 4466A sterile".
DESCRIPTION_NUMBER_RE = re.compile(
    r"^[ \t]*(?P<name>[^\W\d_][\w.'\-]*)[ \t_]+(?P<number>\d[\d/\-]*)(?P<sub>[A-Za-z]?)(?=[\s,;:.)]|$)",
    re.MULTILINE,
)


def description_without_number(description):
    """The description minus a leading 'Nitta 4466' line (already stored as the number)."""
    m = DESCRIPTION_NUMBER_RE.search(description or "")
    if not m:
        return (description or "").strip()
    line_end = description.find("\n", m.start())
    line = description[m.start(): line_end if line_end != -1 else len(description)]
    rest = line[m.end() - m.start():].strip(" \t,;:.")
    return "\n".join(x for x in [description[: m.start()].strip(), rest,
                                  description[line_end:].strip() if line_end != -1 else ""] if x)


def collector_number(obs):
    """(name, number, subcollection) from the observation, or None.

    Looks first in the collector-number observation fields
    (settings.INAT_COLLECTOR_NUMBER_FIELDS), then for a line in the description
    that starts with a name and a number, such as "Nitta 4466".
    """
    for field in settings.INAT_COLLECTOR_NUMBER_FIELDS:
        for name, value in obs.observation_fields.items():
            if name.lower() == field.lower() and value:
                m = NUMBER_RE.match(str(value))
                if m:
                    return (m.group("name") or "").strip(), m.group("number"), m.group("sub").upper()
    m = DESCRIPTION_NUMBER_RE.search(obs.description or "")
    if m:
        return m.group("name"), m.group("number"), m.group("sub").upper()
    return None


def find_specimen(obs):
    """Specimens matching the observation's collector number (may be several or none)."""
    cn = collector_number(obs)
    if not cn:
        return None, []
    name, number, sub = cn
    qs = Specimen.objects.filter(record_number=number, subcollection=sub)
    if name:
        qs = qs.filter(recorded_by__last_name__iexact=name)
    return cn, list(qs[:5])


def auto_link(obs, user):
    """Link to the single matching specimen the user may edit. Returns a message or ''."""
    if obs.specimen_id:
        return ""
    cn, matches = find_specimen(obs)
    if not cn:
        return ""
    label = " ".join(x for x in cn[:2] if x) + cn[2]
    if not matches:
        return _("iNat {id}: no specimen with number {label}").format(id=obs.inat_id, label=label)
    if len(matches) > 1:
        return _("iNat {id}: several specimens with number {label}; link by hand").format(id=obs.inat_id, label=label)
    spec = matches[0]
    if user is not None and not can_edit(user, spec):
        return _("iNat {id}: matches {specimen}, which you cannot edit").format(id=obs.inat_id, specimen=spec)
    obs.specimen = spec
    obs.save(update_fields=["specimen"])
    return ""


# ---------------------------------------------------------------------------
# Sync
# ---------------------------------------------------------------------------


TRUE_LOCATION_FIELDS = ("latitude", "longitude", "positional_accuracy", "place_guess", "true_coordinates")


def sync(user_login=None, project=None, user=None, full=False, session=None, sleep=time.sleep, token=None):
    """Fetch and store observations; returns a summary dict.

    Incremental by default: for a user login with a profile, only observations
    updated since the last sync are fetched. With a token everything is fetched,
    since true locations do not change an observation's update time; with no user
    login given, the token owner's observations are fetched.

    A true location, once stored, is kept when a later sync without a token
    returns only the obscured one.
    """
    if token:
        token = clean_token(token)
        login = token_login(token, session=session)
        if not user_login and not project:
            user_login = login
        full = True
    since = None
    profile = getattr(user, "profile", None) if user is not None else None
    if not full and profile and profile.inat_last_synced and user_login == profile.inat_login and not project:
        since = profile.inat_last_synced
    started = timezone.now()
    created = updated = located = 0
    messages = []
    for raw in fetch_observations(user_login, project, since, session=session, sleep=sleep, token=token):
        values = parse_observation(raw)
        obs, was_created = INatObservation.objects.get_or_create(
            inat_id=values["inat_id"], defaults={**values, "imported_by": user})
        if was_created:
            created += 1
            located += values["true_coordinates"]
        else:
            if obs.true_coordinates and not values["true_coordinates"]:
                for k in TRUE_LOCATION_FIELDS:
                    values.pop(k)
            elif values["true_coordinates"] and not obs.true_coordinates:
                located += 1
            for k, v in values.items():
                setattr(obs, k, v)
            obs.save()
            updated += 1
        if values.get("true_coordinates") and obs.specimen_id and obs.specimen.decimal_latitude is None:
            messages.append(_("iNat {id}: true coordinates now known, but {specimen} has none; copy them by hand "
                              "if they are right").format(id=obs.inat_id, specimen=obs.specimen))
        msg = auto_link(obs, user)
        if msg:
            messages.append(msg)
    if profile and user_login == profile.inat_login and not project:
        profile.inat_last_synced = started
        profile.save(update_fields=["inat_last_synced"])
    return {"created": created, "updated": updated, "located": located, "messages": messages}


# ---------------------------------------------------------------------------
# Specimen from observation
# ---------------------------------------------------------------------------

RANK_WORDS = {"variety": "var.", "subspecies": "subsp.", "form": "f."}


def taxon_for(obs):
    """PPG taxon for an iNat name (or a local name, flagged for review); None above genus."""
    from . import ppg

    if obs.taxon_rank not in ("genus", "species", "variety", "subspecies", "form", "hybrid"):
        return None  # family or higher: kept as an informal name
    name = obs.taxon_name
    if obs.taxon_rank in RANK_WORDS:
        parts = name.split()
        if len(parts) == 3:
            name = f"{parts[0]} {parts[1]} {RANK_WORDS[obs.taxon_rank]} {parts[2]}"
    taxon, _match = ppg.find_or_create_taxon(name, note_prefix=f"From iNaturalist observation {obs.inat_id}.")
    return taxon


def person_for(user):
    last = user.last_name.strip()
    first = user.first_name.strip()
    if not last:
        return None
    person = Person.objects.filter(last_name__iexact=last, first_name__iexact=first).first()
    return person or Person.objects.create(first_name=first, last_name=last, entered_by=user)


def collector_for(name, user, review):
    """Person for the name in a collector number ('Nitta'); creates one if new."""
    people = list(Person.objects.filter(last_name__iexact=name))
    if len(people) == 1:
        return people[0]
    if people:
        mine = [p for p in people if p.first_name.lower() == user.first_name.strip().lower()]
        if len(mine) == 1:
            return mine[0]
        review.append(f"Several collectors named {name}; picked {people[0].display_name}.")
        return people[0]
    review.append(f"New collector '{name}' created: add their first name.")
    return Person.objects.create(last_name=name, entered_by=user)


_place_cache = {}


def place_names(obs, session=None, sleep=time.sleep):
    """{'country': .., 'state_province': .., 'county': ..} from iNaturalist's place records."""
    ids = tuple(sorted((obs.raw or {}).get("place_ids") or []))
    if not ids:
        return {}
    if ids not in _place_cache:
        s = _session(session)
        resp = s.get(PLACES_API + ",".join(map(str, ids)), params={"admin_level": "0,10,20"}, timeout=60)
        resp.raise_for_status()
        levels = {p.get("admin_level"): p.get("name", "") for p in resp.json().get("results", [])}
        _place_cache[ids] = {"country": levels.get(0, ""), "state_province": levels.get(10, ""),
                             "county": levels.get(20, "")}
        sleep(REQUEST_INTERVAL)
    return _place_cache[ids]


def observation_values(obs, session=None, sleep=time.sleep):
    """Specimen field values from an observation (as used to create or update a specimen).

    Coordinates are None when only the obscured location is known. Country,
    state/province and county come from iNaturalist's place records and are left
    out when they cannot be looked up.
    """
    hidden = obs.obscured and not obs.true_coordinates
    d = obs.observed_on
    values = {
        "year": d.year if d else None, "month": d.month if d else None, "day": d.day if d else None,
        "decimal_latitude": None if hidden else obs.latitude,
        "decimal_longitude": None if hidden else obs.longitude,
        "locality": obs.place_guess,
        "field_notes": description_without_number(obs.description),
    }
    try:
        places = place_names(obs, session=session, sleep=sleep)
    except requests.RequestException:
        places = {}
    if places.get("country"):
        values.update(places)
    return values


def _add_determination(spec, obs, user):
    taxon = taxon_for(obs)
    return Determination.objects.create(
        specimen=spec, taxon=taxon,
        verbatim_name=obs.taxon_name,
        informal_name="" if taxon else obs.taxon_name,
        identified_by="iNaturalist", method=f"iNaturalist ({obs.quality_grade or 'unknown'} grade)",
        date_identified=obs.observed_on.isoformat() if obs.observed_on else "",
        entered_by=user,
    )


def new_photos(obs, spec):
    """The observation's photos not yet attached to the specimen."""
    have = set(spec.photos.exclude(inat_photo_id=None).values_list("inat_photo_id", flat=True))
    return [p for p in obs.photos if p.get("url") and p.get("id") not in have]


def _download_photos(spec, obs, user, photos, session=None):
    s = _session(session)
    for p in photos:
        resp = s.get(p["url"], timeout=60)
        resp.raise_for_status()
        photo = Photo(specimen=spec, source="inaturalist", inat_photo_id=p.get("id"),
                      original_filename=f"inat-{p.get('id')}", entered_by=user,
                      comments=" ".join(x for x in [p.get("attribution"), p.get("license")] if x))
        ext = p["url"].rsplit(".", 1)[-1].split("?")[0][:4] or "jpg"
        photo.image.save(f"inat-{p.get('id')}.{ext}", ContentFile(resp.content), save=True)


def create_specimen(obs, user, download_photos=True, session=None, sleep=time.sleep):
    """Create a specimen pre-filled from an observation, and link the two.

    If a specimen with the observation's collector number already exists (for
    example made from another observation of the same plant), the observation
    is linked to it instead and no new specimen is created.
    """
    if obs.specimen_id:
        raise ValueError(f"Observation {obs.inat_id} is already linked to {obs.specimen}")
    cn, matches = find_specimen(obs)
    if len(matches) == 1:
        obs.specimen = matches[0]
        obs.save(update_fields=["specimen"])
        return matches[0]
    if len(matches) > 1:
        raise ValueError(f"Several specimens match number {' '.join(cn[:2])}{cn[2]}; link by hand")

    review = ["Created from iNaturalist: check locality and other fields."]
    values = observation_values(obs, session=session, sleep=sleep)
    hidden = obs.obscured and not obs.true_coordinates
    if hidden:
        review.append("iNat coordinates are obscured; enter the true location.")
    elif obs.obscured:
        review.append("Coordinates are the observer's true location from iNaturalist, where they are obscured "
                      "publicly: take care when sharing them.")
    if cn and cn[0]:
        collector = collector_for(cn[0], user, review)
    else:
        collector = person_for(user)
        if not cn:
            review.append("No collector number found in the observation.")
    if not values.get("country"):
        review.append("Country could not be looked up; please fill it in.")
    provenance = f"From iNaturalist observation {obs.url}"
    if obs.positional_accuracy:
        provenance += f" (positional accuracy {obs.positional_accuracy} m)"

    with transaction.atomic():
        spec = Specimen(
            recorded_by=collector,
            record_number=cn[1] if cn else "",
            subcollection=cn[2] if cn else "",
            **{k: values.get(k, "") for k in ("country", "state_province", "county")},
            **{k: values[k] for k in ("year", "month", "day", "locality", "decimal_latitude",
                                      "decimal_longitude", "field_notes")},
            notes=provenance,
            needs_review=True,
            review_notes="\n".join(review),
            entered_by=user,
        )
        spec._change_reason = f"Created from iNaturalist observation {obs.inat_id}"
        spec.save()
        _add_determination(spec, obs, user)
        obs.specimen = spec
        obs.save(update_fields=["specimen"])
    if download_photos:
        _download_photos(spec, obs, user, new_photos(obs, spec), session=session)
    return spec


# ---------------------------------------------------------------------------
# Update a linked specimen from its observation (only when a person asks)
# ---------------------------------------------------------------------------

UPDATE_GROUPS = [
    ("date", gettext_lazy("Date"), ("year", "month", "day")),
    ("coordinates", gettext_lazy("Coordinates"), ("decimal_latitude", "decimal_longitude")),
    ("region", gettext_lazy("Country, state/province, county"), ("country", "state_province", "county")),
    ("locality", gettext_lazy("Locality"), ("locality",)),
    ("field_notes", gettext_lazy("Field notes"), ("field_notes",)),
]


def _show(key, vals):
    if key == "date":
        y, m, d = vals
        return "-".join(f"{x:02d}" if i else str(x) for i, x in enumerate([y, m, d]) if x) if y else ""
    return ", ".join(str(v) for v in vals if v not in (None, ""))


def _same(a, b):
    if isinstance(a, Decimal) or isinstance(b, Decimal):
        return a is not None and b is not None and abs(Decimal(a) - Decimal(b)) < Decimal("0.000001")
    return (a or "") == (b or "")


def update_rows(obs, values):
    """For each group of fields: the specimen's value, iNaturalist's, and whether they differ."""
    spec = obs.specimen
    rows = []
    for key, label, fields in UPDATE_GROUPS:
        current = [getattr(spec, f) for f in fields]
        new = [values.get(f) for f in fields]
        available = all(f in values for f in fields) and any(v not in (None, "") for v in new)
        note = ""
        if not available:
            note = (_("only the obscured location: sync with an API token to get the exact one")
                    if key == "coordinates" and obs.obscured and not obs.true_coordinates
                    else _("nothing on iNaturalist"))
        rows.append({
            "key": key, "label": label, "current": _show(key, current), "new": _show(key, new) if available else "",
            "available": available, "note": note,
            "differs": available and not all(_same(a, b) for a, b in zip(current, new)),
        })
    return rows


def update_specimen(obs, user, groups, add_determination=False, add_photos=False, values=None, session=None):
    """Overwrite the chosen groups of the linked specimen's fields with the observation's values.

    Recorded in the specimen's history (old values can be restored there). Fields
    for which iNaturalist has nothing are never blanked. Returns what was done.
    """
    spec = obs.specimen
    if spec is None:
        raise ValueError(f"Observation {obs.inat_id} is not linked to a specimen")
    if not can_edit(user, spec):
        raise PermissionError(f"{user} may not edit {spec}")
    values = values if values is not None else observation_values(obs, session=session)
    available = {r["key"] for r in update_rows(obs, values) if r["available"]}
    changed = []
    with transaction.atomic():
        for key, _label, fields in UPDATE_GROUPS:
            if key in groups and key in available:
                for f in fields:
                    setattr(spec, f, values[f])
                changed.append(key)
        if changed:
            spec._history_user = user
            spec._change_reason = f"Updated from iNaturalist observation {obs.inat_id}: {', '.join(changed)}"
            spec.save()
        if add_determination:
            for det in spec.determinations.filter(is_current=True):
                det.is_current = False
                det._history_user = user
                det._change_reason = f"Replaced by the identification of iNaturalist observation {obs.inat_id}"
                det.save()
            _add_determination(spec, obs, user)
    photos = new_photos(obs, spec) if add_photos else []
    _download_photos(spec, obs, user, photos, session=session)
    return {"fields": changed, "determination": bool(add_determination), "photos": len(photos)}


def differences(obs):
    """Fields where the observation and its linked specimen disagree."""
    spec = obs.specimen
    if spec is None:
        return []
    out = []
    if obs.observed_on and spec.event_date and spec.event_date != obs.observed_on.isoformat()[: len(spec.event_date)]:
        out.append(_("date: specimen {specimen}, iNat {inat}").format(specimen=spec.event_date, inat=obs.observed_on))
    usable = obs.latitude is not None and (obs.true_coordinates or not obs.obscured)
    if usable and spec.decimal_latitude is None:
        out.append(_("coordinates: specimen none; iNat {inat}").format(inat=f"{obs.latitude}, {obs.longitude}"))
    elif usable and spec.decimal_latitude is not None:
        if abs(obs.latitude - spec.decimal_latitude) > Decimal("0.01") or \
                abs(obs.longitude - spec.decimal_longitude) > Decimal("0.01"):
            out.append(_("coordinates: specimen {specimen}; iNat {inat}").format(
                specimen=f"{spec.decimal_latitude}, {spec.decimal_longitude}", inat=f"{obs.latitude}, {obs.longitude}"))
    det = spec.current_determination
    if det and det.taxon and obs.taxon_name and det.taxon.name != obs.taxon_name:
        out.append(_("name: specimen {specimen}, iNat {inat}").format(specimen=det.taxon.name, inat=obs.taxon_name))
    return out
