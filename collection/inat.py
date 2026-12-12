"""iNaturalist import: fetch observations, link them to specimens, create specimens.

Uses the public iNaturalist API v1 (no login). Observations with obscured or
private geoprivacy only show obscured coordinates publicly; these are flagged.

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

from .models import Determination, INatObservation, Person, Photo, Specimen, Taxon
from .permissions import can_edit

API = "https://api.inaturalist.org/v1/observations"
PLACES_API = "https://api.inaturalist.org/v1/places/"
PER_PAGE = 200
REQUEST_INTERVAL = 1.0  # seconds; iNat asks for at most ~1 request per second


def _session(session=None):
    s = session or requests.Session()
    s.headers.setdefault("User-Agent", settings.INAT_USER_AGENT)
    return s


def fetch_observations(user_login=None, project=None, updated_since=None, session=None, sleep=time.sleep):
    """Yield raw observation dicts, oldest id first, paging with id_above."""
    if not user_login and not project:
        raise ValueError("Give an iNaturalist user login or project")
    s = _session(session)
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
    if raw.get("location"):
        lat_s, lon_s = raw["location"].split(",")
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
        "place_guess": raw.get("place_guess") or "",
        "latitude": lat,
        "longitude": lon,
        "positional_accuracy": raw.get("positional_accuracy"),
        "geoprivacy": raw.get("geoprivacy") or "",
        "obscured": bool(raw.get("obscured")) or raw.get("taxon_geoprivacy") in ("obscured", "private"),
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
        return f"iNat {obs.inat_id}: no specimen with number {label}"
    if len(matches) > 1:
        return f"iNat {obs.inat_id}: several specimens with number {label}; link by hand"
    spec = matches[0]
    if user is not None and not can_edit(user, spec):
        return f"iNat {obs.inat_id}: matches {spec}, which you cannot edit"
    obs.specimen = spec
    obs.save(update_fields=["specimen"])
    return ""


# ---------------------------------------------------------------------------
# Sync
# ---------------------------------------------------------------------------


def sync(user_login=None, project=None, user=None, full=False, session=None, sleep=time.sleep):
    """Fetch and store observations; returns a summary dict.

    Incremental by default: for a user login with a profile, only observations
    updated since the last sync are fetched.
    """
    since = None
    profile = getattr(user, "profile", None) if user is not None else None
    if not full and profile and profile.inat_last_synced and user_login == profile.inat_login and not project:
        since = profile.inat_last_synced
    started = timezone.now()
    created = updated = 0
    messages = []
    for raw in fetch_observations(user_login, project, since, session=session, sleep=sleep):
        values = parse_observation(raw)
        obs, was_created = INatObservation.objects.get_or_create(
            inat_id=values["inat_id"], defaults={**values, "imported_by": user})
        if was_created:
            created += 1
        else:
            for k, v in values.items():
                setattr(obs, k, v)
            obs.save()
            updated += 1
        msg = auto_link(obs, user)
        if msg:
            messages.append(msg)
    if profile and user_login == profile.inat_login and not project:
        profile.inat_last_synced = started
        profile.save(update_fields=["inat_last_synced"])
    return {"created": created, "updated": updated, "messages": messages}


# ---------------------------------------------------------------------------
# Specimen from observation
# ---------------------------------------------------------------------------

RANK_WORDS = {"variety": "var.", "subspecies": "subsp.", "form": "f."}


def taxon_for(obs):
    """Find or create the Taxon for an iNat name (created ones need review)."""
    parts = obs.taxon_name.split()
    if not parts:
        return None
    genus = parts[0]
    epithet = parts[1] if len(parts) > 1 else ""
    rank = RANK_WORDS.get(obs.taxon_rank, "")
    infra = parts[2] if len(parts) > 2 else ""
    if obs.taxon_rank not in ("genus", "species", "variety", "subspecies", "form", "hybrid"):
        return None  # family or higher: no Taxon; kept as informal name
    taxon = Taxon.objects.filter(genus=genus, specific_epithet=epithet,
                                 infraspecific_epithet=infra).first()
    if taxon is None:
        taxon = Taxon.objects.create(genus=genus, specific_epithet=epithet, infraspecific_rank=rank if infra else "",
                                     infraspecific_epithet=infra, needs_review=True,
                                     notes=f"Created from iNaturalist observation {obs.inat_id}.")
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
    if obs.obscured:
        review.append("iNat coordinates are obscured; enter the true location.")
    if cn and cn[0]:
        collector = collector_for(cn[0], user, review)
    else:
        collector = person_for(user)
        if not cn:
            review.append("No collector number found in the observation.")
    try:
        places = place_names(obs, session=session, sleep=sleep)
    except requests.RequestException:
        places = {}
    if not places.get("country"):
        review.append("Country could not be looked up; please fill it in.")
    provenance = f"From iNaturalist observation {obs.url}"
    if obs.positional_accuracy:
        provenance += f" (positional accuracy {obs.positional_accuracy} m)"

    with transaction.atomic():
        spec = Specimen(
            recorded_by=collector,
            record_number=cn[1] if cn else "",
            subcollection=cn[2] if cn else "",
            year=obs.observed_on.year if obs.observed_on else None,
            month=obs.observed_on.month if obs.observed_on else None,
            day=obs.observed_on.day if obs.observed_on else None,
            country=places.get("country", ""),
            state_province=places.get("state_province", ""),
            county=places.get("county", ""),
            locality=obs.place_guess,
            decimal_latitude=None if obs.obscured else obs.latitude,
            decimal_longitude=None if obs.obscured else obs.longitude,
            field_notes=description_without_number(obs.description),
            notes=provenance,
            needs_review=True,
            review_notes="\n".join(review),
            entered_by=user,
        )
        spec._change_reason = f"Created from iNaturalist observation {obs.inat_id}"
        spec.save()
        taxon = taxon_for(obs)
        Determination.objects.create(
            specimen=spec, taxon=taxon,
            informal_name="" if taxon else obs.taxon_name,
            identified_by="iNaturalist", method=f"iNaturalist ({obs.quality_grade or 'unknown'} grade)",
            date_identified=obs.observed_on.isoformat() if obs.observed_on else "",
            entered_by=user,
        )
        obs.specimen = spec
        obs.save(update_fields=["specimen"])
    if download_photos:
        s = _session(session)
        for p in obs.photos:
            if not p.get("url"):
                continue
            resp = s.get(p["url"], timeout=60)
            resp.raise_for_status()
            photo = Photo(specimen=spec, source="inaturalist", inat_photo_id=p.get("id"),
                          original_filename=f"inat-{p.get('id')}", entered_by=user,
                          comments=" ".join(x for x in [p.get("attribution"), p.get("license")] if x))
            ext = p["url"].rsplit(".", 1)[-1].split("?")[0][:4] or "jpg"
            photo.image.save(f"inat-{p.get('id')}.{ext}", ContentFile(resp.content), save=True)
    return spec


def differences(obs):
    """Fields where the observation and its linked specimen disagree."""
    spec = obs.specimen
    if spec is None:
        return []
    out = []
    if obs.observed_on and spec.event_date and spec.event_date != obs.observed_on.isoformat()[: len(spec.event_date)]:
        out.append(f"date: specimen {spec.event_date}, iNat {obs.observed_on}")
    if obs.latitude is not None and spec.decimal_latitude is not None and not obs.obscured:
        if abs(obs.latitude - spec.decimal_latitude) > Decimal("0.01") or \
                abs(obs.longitude - spec.decimal_longitude) > Decimal("0.01"):
            out.append(f"coordinates: specimen {spec.decimal_latitude}, {spec.decimal_longitude}; "
                       f"iNat {obs.latitude}, {obs.longitude}")
    det = spec.current_determination
    if det and det.taxon and obs.taxon_name and det.taxon.name != obs.taxon_name:
        out.append(f"name: specimen {det.taxon.name}, iNat {obs.taxon_name}")
    return out
