"""World Flora Online (WFO) Plant List: names for plants other than pteridophytes.

WFO publishes a versioned, CC0 checklist of all plants every June and December
on Zenodo. We load its Darwin Core backbone (``_DwC_backbone_R.zip``) into the
``WfoName`` reference table, leaving out pteridophytes: PPG is the standard for
those (PPG IDs are WFO IDs, and WFO takes its fern data from PPG).

Only names that are actually used get a ``Taxon`` row (``taxon_from_wfo``), so
the taxon table stays small. Lookups run in the database: exact matches on a
normalized name, and spelling suggestions with pg_trgm similarity.
"""

import csv
import difflib
import io
import zipfile
from dataclasses import dataclass
from pathlib import Path

import requests
from django.contrib.postgres.search import TrigramSimilarity
from django.utils.text import format_lazy
from django.utils.translation import gettext as gettext_now
from django.utils.translation import gettext_lazy as _
from django.db import connection, transaction

from .models import Determination, Taxon, TaxonomyRelease, WfoName
from .ppg import normalize_author, normalize_name, name_variants, split_name

ZENODO_LATEST = "https://zenodo.org/api/records/7460932/versions/latest"
FILE_NAME = "_DwC_backbone_R.zip"
FERN_GROUPS = {"Polypodiophyta", "Lycopodiophyta"}
STATUS_ORDER = {"accepted": 0, "unchecked": 1, "synonym": 2}
COLUMNS = ["wfo_id", "scientific_name", "name_key", "authorship", "rank", "taxonomic_status",
           "nomenclatural_status", "name_published_in", "accepted_wfo_id", "parent_wfo_id", "family",
           "genus", "major_group"]
TRIGRAM_INDEX_SQL = (f"CREATE INDEX {WfoName.TRIGRAM_INDEX} ON collection_wfoname "
                     f"USING gin (name_key gin_trgm_ops)")


# ---------------------------------------------------------------------------
# Download
# ---------------------------------------------------------------------------


def latest_release(session=None):
    """{'version': '2026-06', 'url': <zip download>, 'doi': ..., 'record': ...} from Zenodo."""
    s = session or requests.Session()
    resp = s.get(ZENODO_LATEST, timeout=60)
    resp.raise_for_status()
    rec = resp.json()
    files = {f["key"]: f["links"]["self"] for f in rec["files"]}
    if FILE_NAME not in files:
        raise ValueError(f"{FILE_NAME} not found in Zenodo record {rec.get('id')}")
    return {"version": rec["metadata"].get("version") or rec["metadata"]["publication_date"][:7],
            "url": files[FILE_NAME], "doi": rec.get("doi", ""), "record": rec["links"].get("html", "")}


def find_release(version, session=None):
    """Like latest_release, for a given release such as '2025-12'."""
    s = session or requests.Session()
    resp = s.get(ZENODO_LATEST.replace("/versions/latest", "/versions"),
                 params={"size": 100, "sort": "version"}, timeout=60)
    resp.raise_for_status()
    for rec in resp.json()["hits"]["hits"]:
        if rec["metadata"].get("version") == version:
            files = {f["key"]: f["links"]["self"] for f in rec["files"]}
            if FILE_NAME in files:
                return {"version": version, "url": files[FILE_NAME], "doi": rec.get("doi", ""),
                        "record": rec["links"].get("html", "")}
    raise ValueError(f"WFO release {version} with {FILE_NAME} not found on Zenodo")


def download(release, dest_dir, session=None):
    dest = Path(dest_dir) / release["version"] / FILE_NAME
    if dest.exists():
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    s = session or requests.Session()
    with s.get(release["url"], stream=True, timeout=600) as resp:
        resp.raise_for_status()
        tmp = dest.with_suffix(".part")
        with open(tmp, "wb") as fh:
            for chunk in resp.iter_content(1 << 20):
                fh.write(chunk)
        tmp.rename(dest)
    return dest


# ---------------------------------------------------------------------------
# Import
# ---------------------------------------------------------------------------


def read_rows(path):
    """Rows of WFO's classification.csv (tab-separated), from the zip or the extracted file.

    A few rows in the release have stray non-UTF-8 bytes; they are replaced, not fatal.
    """
    csv.field_size_limit(1 << 30)
    path = Path(path)
    if path.suffix == ".zip":
        zf = zipfile.ZipFile(path)
        member = next(n for n in zf.namelist() if n.endswith("classification.csv"))
        fh = io.TextIOWrapper(zf.open(member), encoding="utf-8", errors="replace", newline="")
    else:
        fh = open(path, encoding="utf-8", errors="replace", newline="")
    with fh:
        yield from csv.DictReader(fh, delimiter="\t")


def _clean(value, limit):
    value = (value or "").strip()
    return "" if value == "NA" else value[:limit]


def to_record(r):
    status = _clean(r.get("taxonomicStatus"), 20).lower()
    return (
        _clean(r["taxonID"], 40), _clean(r["scientificName"], 300),
        normalize_name(r["scientificName"])[:300], _clean(r.get("scientificNameAuthorship"), 300),
        _clean(r.get("taxonRank"), 30).lower(), status if status in STATUS_ORDER else "unchecked",
        _clean(r.get("nomenclaturalStatus"), 50), _clean(r.get("namePublishedIn"), 1000),
        _clean(r.get("acceptedNameUsageID"), 40), _clean(r.get("parentNameUsageID"), 40),
        _clean(r.get("family"), 100), _clean(r.get("genus"), 100), _clean(r.get("majorGroup"), 40),
    )


def import_release(path, version, source_url="", log=lambda msg: None):
    """Replace the WFO reference table with a release, then refresh the WFO taxa in use."""
    ppg_ids = set(Taxon.objects.filter(ppg_id__isnull=False).values_list("ppg_id", flat=True))
    counts = {"rows": 0, "loaded": 0, "pteridophyte_group": 0, "ppg_id": 0}
    seen = set()
    with transaction.atomic():
        with connection.cursor() as cur:
            cur.execute("TRUNCATE collection_wfoname")
            cur.execute(f"DROP INDEX IF EXISTS {WfoName.TRIGRAM_INDEX}")  # rebuilt after loading: much faster
            with cur.copy(f"COPY collection_wfoname ({', '.join(COLUMNS)}) FROM STDIN") as copy:
                for r in read_rows(path):
                    counts["rows"] += 1
                    if r.get("majorGroup") in FERN_GROUPS:
                        counts["pteridophyte_group"] += 1
                        continue
                    if r.get("taxonID") in ppg_ids:  # e.g. fern names WFO files elsewhere
                        counts["ppg_id"] += 1
                        continue
                    rec = to_record(r)
                    if not rec[0] or not rec[1] or rec[0] in seen:
                        continue
                    seen.add(rec[0])
                    copy.write_row(rec)
                    counts["loaded"] += 1
                    if counts["loaded"] % 200_000 == 0:
                        log(f"  {counts['loaded']:,} names loaded")
            log("  building the spelling index")
            cur.execute("SET LOCAL maintenance_work_mem = '256MB'")
            cur.execute(TRIGRAM_INDEX_SQL)
            cur.execute("ANALYZE collection_wfoname")
        counts["taxa_refreshed"], counts["taxa_missing"] = refresh_taxa(version)
        counts["local_merged"] = merge_local_names()
        TaxonomyRelease.objects.create(
            source="wfo", version=version, source_url=source_url, n_names=counts["loaded"],
            summary=(f"{counts['loaded']:,} non-pteridophyte names loaded of {counts['rows']:,} "
                     f"(left out: {counts['pteridophyte_group']:,} pteridophytes, {counts['ppg_id']:,} PPG IDs); "
                     f"{counts['taxa_refreshed']} WFO taxa in use refreshed, {counts['taxa_missing']} no longer "
                     f"in WFO; {counts['local_merged']} local names matched to WFO."))
    return counts


def current_version():
    return (TaxonomyRelease.objects.filter(source="wfo").order_by("-imported_at")
            .values_list("version", flat=True).first() or "")


def is_loaded():
    return WfoName.objects.exists()


def _apply(taxon, row, version):
    genus, epithet, irank, infra = split_name(row.scientific_name, row.rank)
    taxon.scientific_name = row.scientific_name
    taxon.authorship = row.authorship
    taxon.rank = row.rank or "species"
    taxon.genus, taxon.specific_epithet = genus, epithet
    taxon.infraspecific_rank, taxon.infraspecific_epithet = irank, infra
    taxon.taxonomic_status = row.taxonomic_status or "unchecked"
    taxon.nomenclatural_status = row.nomenclatural_status[:30]
    taxon.name_published_in = row.name_published_in[:500]
    taxon.family = row.family
    taxon.non_pteridophyte = True
    taxon.wfo_version = version
    taxon.in_current_wfo = True


def taxon_from_wfo(row, entered_by=None, version=None, _depth=0):
    """The Taxon for a WfoName row, created on first use (with its accepted name, if a synonym)."""
    version = version if version is not None else current_version()
    taxon = Taxon.objects.filter(wfo_id=row.wfo_id).first() or Taxon(wfo_id=row.wfo_id, entered_by=entered_by)
    _apply(taxon, row, version)
    accepted = None
    if row.taxonomic_status == "synonym" and row.accepted_wfo_id and _depth == 0:
        acc_row = WfoName.objects.filter(pk=row.accepted_wfo_id).first()
        if acc_row is not None and acc_row.pk != row.pk:
            accepted = taxon_from_wfo(acc_row, entered_by, version, _depth=1)
            taxon.family = taxon.family or accepted.family
    taxon.accepted = accepted
    if taxon.pk is None:
        taxon._change_reason = f"Added from WFO {version}"
    taxon.save()
    return taxon


def refresh_taxa(version):
    """Update the WFO taxa in use from the newly loaded release (re-linking synonyms)."""
    refreshed = missing = 0
    taxa = list(Taxon.objects.filter(wfo_id__isnull=False))
    rows = WfoName.objects.in_bulk([t.wfo_id for t in taxa])
    for t in taxa:
        row = rows.get(t.wfo_id)
        if row is None:
            if t.in_current_wfo:
                t.in_current_wfo = False
                t.needs_review = True
                t.save(update_fields=["in_current_wfo", "needs_review"])
            missing += 1
            continue
        taxon_from_wfo(row, version=version)
        refreshed += 1
    return refreshed, missing


def merge_local_names():
    """Local names that are (now) in WFO: move their determinations to the WFO taxon."""
    merged = 0
    for local in Taxon.objects.filter(ppg_id__isnull=True, wfo_id__isnull=True, synonyms__isnull=True):
        found = match(local.scientific_name, local.authorship)
        if not found:
            continue
        taxon = taxon_from_wfo(found.row, entered_by=local.entered_by)
        Determination.objects.filter(taxon=local).update(taxon=taxon)
        local.delete()
        merged += 1
    return merged


# ---------------------------------------------------------------------------
# Lookup
# ---------------------------------------------------------------------------


@dataclass
class WfoMatch:
    row: WfoName
    method: str = "exact"   # exact | variant | ambiguous
    note: str = ""


def _choose(cands, author):
    a = normalize_author(author)

    def key(r):
        return (0 if a and normalize_author(r.authorship) == a else 1, STATUS_ORDER.get(r.taxonomic_status, 9),
                r.wfo_id)

    cands = sorted(cands, key=key)
    best = cands[0]
    decided = bool(a) and normalize_author(best.authorship) == a and \
        sum(1 for r in cands if normalize_author(r.authorship) == a) == 1
    targets = {r.accepted_wfo_id or r.wfo_id for r in ([best] if decided else cands)}
    note = ""
    if len(targets) > 1:
        note = (f"WFO has {len(cands)} names '{best.scientific_name}' with different authors; "
                f"used {best}")
    return best, note


def match(name, author="", allow_variants=True):
    """Best WfoName for a name string (exact, or a standard variant), or None."""
    key = normalize_name(name)
    if not key:
        return None
    keys = [(key, "")] + (name_variants(key) if allow_variants else [])
    rows = {}
    for r in WfoName.objects.filter(name_key__in=[k for k, _ in keys]):
        rows.setdefault(r.name_key, []).append(r)
    for k, how in keys:
        if k in rows:
            best, note = _choose(rows[k], author)
            if how:
                return WfoMatch(best, "variant", f"'{name}' {how}: {best.scientific_name} (WFO)"
                                + (f"; {note}" if note else ""))
            return WfoMatch(best, "ambiguous" if note else "exact", note)
    return None


def accepted_row(row):
    if row.taxonomic_status == "synonym" and row.accepted_wfo_id:
        return WfoName.objects.filter(pk=row.accepted_wfo_id).first()
    return None


def row_warnings(row):
    """Warnings about a WFO name chosen during data entry (synonym, unchecked)."""
    if row.taxonomic_status == "synonym":
        acc = accepted_row(row)
        return [format_lazy(_("'{name}' is a synonym in WFO; it is shown as the accepted name {accepted}."),
                            name=row, accepted=str(acc).rstrip(".") if acc else _("(unknown)"))]
    if row.taxonomic_status == "unchecked":
        return [format_lazy(_("'{name}' is 'unchecked' in {source} (its status is not settled yet)."),
                            name=row, source="WFO")]
    return []


def suggest(name, n=5, min_similarity=0.45):
    """WFO names spelt like ``name``, most similar first (labelled with the accepted name for synonyms)."""
    key = normalize_name(name)
    if not key:
        return []
    qs = (WfoName.objects.filter(name_key__trigram_similar=key)
          .annotate(sim=TrigramSimilarity("name_key", key)).filter(sim__gte=min_similarity)
          .order_by("-sim", "name_key")[: n * 4])
    by_key = {}
    for r in qs:
        if r.name_key != key:
            by_key.setdefault(r.name_key, []).append(r)
    best = [_choose(rows, "")[0] for rows in by_key.values()]
    best.sort(key=lambda r: -difflib.SequenceMatcher(None, key, r.name_key).ratio())
    best = best[:n]
    accepted = WfoName.objects.in_bulk([r.accepted_wfo_id for r in best if r.taxonomic_status == "synonym"])
    for r in best:
        acc = accepted.get(r.accepted_wfo_id)
        r.label = f"{r} [{gettext_now('synonym of')} {acc.scientific_name}]" if acc else str(r)
    return best


def genus_family(genus):
    """Family of a non-pteridophyte genus in WFO, '' if the genus is in WFO without one, None if absent."""
    row = (WfoName.objects.filter(name_key=normalize_name(genus), rank="genus")
           .order_by("taxonomic_status").first())
    return None if row is None else row.family
