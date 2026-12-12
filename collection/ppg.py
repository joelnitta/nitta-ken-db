"""Pteridophyte Phylogeny Group (PPG) taxonomy: download, import and name matching.

PPG publishes its database as a Darwin Core taxon CSV at
https://github.com/pteridogroup/ppg (data/ppg.csv), with numbered releases.
Each name has a stable taxonID (a World Flora Online ID), so re-importing a newer
release updates names in place and determinations stay linked.
"""

import csv
import difflib
import re
from collections import defaultdict
from pathlib import Path

import requests
from django.conf import settings
from django.db import transaction

from .models import Determination, Taxon, TaxonomyRelease

REPO = "pteridogroup/ppg"
RAW_URL = "https://raw.githubusercontent.com/{repo}/{version}/data/ppg.csv"
LATEST_URL = "https://api.github.com/repos/{repo}/releases/latest"

STATUS_ORDER = {"accepted": 0, "unchecked": 1, "synonym": 2, "local": 3}
NOM_ORDER = {"conserved": 0, "valid": 0, "": 0, "na": 0, "superfluous": 1, "illegitimate": 2,
             "invalid": 3, "rejected": 4}
INFRA_RANKS = {"subsp.", "var.", "f.", "subvar.", "nothosubsp.", "nothovar."}
RANK_ALIASES = {"var": "var.", "variety": "var.", "subsp": "subsp.", "ssp.": "subsp.", "ssp": "subsp.",
                "fo.": "f.", "fo": "f.", "forma": "f.", "f": "f."}


# ---------------------------------------------------------------------------
# Names
# ---------------------------------------------------------------------------


def normalize_name(name):
    """Comparable form of a scientific name: lower case, standard rank words and hybrid sign."""
    s = (name or "").strip()
    s = re.sub(r"(?<=\s)[xX](?=\s)", "×", s)        # 'Asplenium x kenzoi' -> ×
    s = re.sub(r"×\s*", "× ", s)
    tokens = [RANK_ALIASES.get(t.lower(), t.lower()) for t in s.split()]
    return " ".join(tokens)


def normalize_author(author):
    return re.sub(r"[\s.]", "", (author or "")).lower()


def split_name(scientific_name, rank):
    """'Asplenium nidus var. musifolium' -> (genus, epithet, infra_rank, infra_epithet)."""
    tokens = scientific_name.split()
    if not tokens:
        return "", "", "", ""
    if rank not in ("genus", "subgenus", "section", "subsection", "series", "species", "subspecies",
                    "variety", "subvariety", "form", "nothospecies", "nothosubspecies", "nothovariety"):
        return "", "", "", ""  # family and above
    if tokens[0] == "×" and len(tokens) > 1:  # nothogenus '× Lindsaeosoria flynnii'
        tokens = ["× " + tokens[1]] + tokens[2:]
    genus = tokens[0]
    if rank in ("genus", "subgenus", "section", "subsection", "series") or len(tokens) == 1:
        return genus, "", "", ""
    rest = tokens[1:]
    if rest[0] == "×" and len(rest) > 1:
        rest = ["× " + rest[1]] + rest[2:]
    epithet = rest[0]
    infra_rank = infra = ""
    if len(rest) >= 3 and rest[1] in INFRA_RANKS:
        infra_rank, infra = rest[1], rest[2]
    return genus, epithet, infra_rank, infra


# ---------------------------------------------------------------------------
# Download
# ---------------------------------------------------------------------------


def latest_version(session=None):
    s = session or requests.Session()
    resp = s.get(LATEST_URL.format(repo=REPO), timeout=30,
                 headers={"User-Agent": settings.INAT_USER_AGENT, "Accept": "application/vnd.github+json"})
    resp.raise_for_status()
    return resp.json()["tag_name"]


def download(version, dest_dir, session=None):
    """Download data/ppg.csv for a release tag; returns (path, url). Reuses an existing download."""
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    url = RAW_URL.format(repo=REPO, version=version)
    path = dest_dir / f"ppg-{version}.csv"
    if not path.exists():
        s = session or requests.Session()
        resp = s.get(url, timeout=120, headers={"User-Agent": settings.INAT_USER_AGENT})
        resp.raise_for_status()
        path.write_bytes(resp.content)
    return path, url


# ---------------------------------------------------------------------------
# Import
# ---------------------------------------------------------------------------


def _na(value):
    value = (value or "").strip()
    return "" if value in ("NA", "N/A") else value


@transaction.atomic
def import_release(csv_path, version, source_url=""):
    """Create or update taxa from a PPG CSV. Returns a summary dict.

    Names are matched on taxonID. Names missing from this release are kept
    (determinations may point to them) but marked not in the current release.
    Afterwards, local names that now match a PPG name are merged into it.
    """
    with open(csv_path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    existing = {t.ppg_id: t for t in Taxon.objects.filter(ppg_id__isnull=False)}
    seen = set()
    to_create, to_update = [], []
    fields = ["scientific_name", "authorship", "rank", "genus", "specific_epithet", "infraspecific_rank",
              "infraspecific_epithet", "taxonomic_status", "nomenclatural_status", "name_published_in",
              "ppg_version", "in_current_ppg"]
    for r in rows:
        tid = r["taxonID"].strip()
        seen.add(tid)
        rank = _na(r["taxonRank"]) or "species"
        genus, epithet, irank, infra = split_name(r["scientificName"].strip(), rank)
        status = _na(r["taxonomicStatus"]) or "unchecked"
        values = {
            "scientific_name": r["scientificName"].strip(),
            "authorship": _na(r["scientificNameAuthorship"]),
            "rank": rank,
            "genus": genus, "specific_epithet": epithet,
            "infraspecific_rank": irank, "infraspecific_epithet": infra,
            "taxonomic_status": status if status in STATUS_ORDER else "unchecked",
            "nomenclatural_status": _na(r["nomenclaturalStatus"]),
            "name_published_in": _na(r["namePublishedIn"])[:500],
            "ppg_version": version,
            "in_current_ppg": True,
        }
        t = existing.get(tid)
        if t is None:
            to_create.append(Taxon(ppg_id=tid, **values))
        else:
            for k, v in values.items():
                setattr(t, k, v)
            to_update.append(t)
    Taxon.objects.bulk_create(to_create, batch_size=2000)
    Taxon.objects.bulk_update(to_update, fields, batch_size=2000)
    removed = Taxon.objects.filter(ppg_id__isnull=False, in_current_ppg=True).exclude(ppg_id__in=seen)
    n_removed = removed.update(in_current_ppg=False)

    # Second pass: links and family/order.
    by_id = {t.ppg_id: t for t in Taxon.objects.filter(ppg_id__isnull=False).only(
        "id", "ppg_id", "rank", "scientific_name", "taxonomic_status")}
    rows_by_id = {r["taxonID"].strip(): r for r in rows}
    parent_of = {tid: _na(r["parentNameUsageID"]) for tid, r in rows_by_id.items()}
    higher = {}

    def classification(tid, depth=0):
        if tid in higher:
            return higher[tid]
        result = {"family": "", "order": ""}
        node = by_id.get(tid)
        if node is not None and depth < 30:
            if node.rank == "family":
                result["family"] = node.scientific_name
            if node.rank == "order":
                result["order"] = node.scientific_name
            parent = parent_of.get(tid)
            if parent:
                up = classification(parent, depth + 1)
                result = {k: result[k] or up[k] for k in result}
        higher[tid] = result
        return result

    updates = []
    for tid, r in rows_by_id.items():
        t = by_id[tid]
        accepted_tid = _na(r["acceptedNameUsageID"])
        parent_tid = parent_of[tid]
        t.accepted_id = by_id[accepted_tid].id if t.taxonomic_status == "synonym" and accepted_tid in by_id else None
        t.parent_id = by_id[parent_tid].id if parent_tid in by_id else None
        cls = classification(accepted_tid if t.accepted_id else tid)
        t.family, t.order_name = cls["family"], cls["order"]
        updates.append(t)
    Taxon.objects.bulk_update(updates, ["accepted", "parent", "family", "order_name"], batch_size=2000)

    merged = merge_local_names()
    summary = {
        "names": len(rows), "created": len(to_create), "updated": len(to_update),
        "no_longer_in_ppg": n_removed, "local_merged": merged,
    }
    TaxonomyRelease.objects.create(
        version=version, source_url=source_url, n_names=len(rows),
        summary=", ".join(f"{k}: {v}" for k, v in summary.items()))
    return summary


def merge_local_names():
    """Point determinations on local names to PPG names that now match; delete unused local names."""
    matcher = Matcher()
    merged = 0
    for local in Taxon.objects.filter(ppg_id__isnull=True).order_by("pk"):
        result = matcher.match(local.scientific_name, local.authorship, allow_fuzzy=False)
        if result.taxon is None:
            continue
        Determination.objects.filter(taxon=local).update(taxon=result.taxon)
        Taxon.objects.filter(accepted=local).update(accepted=None, taxonomic_status="local")
        local.delete()
        merged += 1
    return merged


# ---------------------------------------------------------------------------
# Matching names to PPG
# ---------------------------------------------------------------------------


class MatchResult:
    def __init__(self, taxon=None, method="", note=""):
        self.taxon, self.method, self.note = taxon, method, note

    def __bool__(self):
        return self.taxon is not None


class Matcher:
    """Match name strings to PPG taxa (loaded once; ~78k names)."""

    def __init__(self):
        self.by_name = defaultdict(list)
        self.by_genus = defaultdict(set)
        self.taxa = {}
        for t in Taxon.objects.filter(ppg_id__isnull=False).only(
                "id", "scientific_name", "authorship", "taxonomic_status", "nomenclatural_status",
                "accepted_id", "genus", "in_current_ppg"):
            key = normalize_name(t.scientific_name)
            self.by_name[key].append(t)
            if t.genus:
                self.by_genus[t.genus.lower()].add(key)
            self.taxa[t.id] = t

    def _choose(self, cands, author):
        a = normalize_author(author)

        def key(t):
            return (
                0 if a and normalize_author(t.authorship) == a else 1,
                0 if t.in_current_ppg else 1,
                STATUS_ORDER.get(t.taxonomic_status, 9),
                NOM_ORDER.get(t.nomenclatural_status.lower(), 5),
            )

        cands = sorted(cands, key=lambda t: (key(t), t.id))
        best = cands[0]
        author_decided = bool(a) and normalize_author(best.authorship) == a and \
            sum(1 for t in cands if normalize_author(t.authorship) == a) == 1
        pool = [best] if author_decided else cands
        targets = {t.accepted_id or t.id for t in pool}
        note = ""
        if len(targets) > 1:
            note = (f"{len(cands)} PPG names '{best.scientific_name}' (homonyms) point to different taxa; "
                    f"used {best.name_with_author}; check which was meant")
        return best, note

    def variants(self, key, depth=0):
        """Fallback spellings, combined up to two steps: drop a cultivar, add a missing rank
        word, autonym -> species, add or drop the hybrid sign."""
        out = []
        base = re.sub(r"\s+(cultivar|cv\.?)\s+.*$|\s+'[^']*'$", "", key)
        if base != key:
            out.append((base, "cultivar dropped"))
        tokens = base.split()
        if len(tokens) == 3 and tokens[2] not in INFRA_RANKS and tokens[2].islower() and tokens[1] != "×":
            for r in ("var.", "subsp.", "f."):
                out.append((f"{tokens[0]} {tokens[1]} {r} {tokens[2]}", f"read as {r}"))
        if len(tokens) == 4 and tokens[2] in INFRA_RANKS and tokens[1] == tokens[3]:
            out.append((f"{tokens[0]} {tokens[1]}", "autonym matched to species"))
        if len(tokens) >= 2:
            ep = tokens[1]
            if ep == "×" and len(tokens) >= 3:
                out.append((" ".join([tokens[0]] + tokens[2:]), "hybrid sign dropped"))
            else:
                bare = re.sub(r"^x-?(?=[a-z]{3})", "", ep)
                if bare != ep:
                    out.append((" ".join([tokens[0], "×", bare] + tokens[2:]), "read as hybrid"))
                out.append((" ".join([tokens[0], "×", ep] + tokens[2:]), "read as hybrid"))
        if depth == 0:
            out += [(alt2, f"{how}, {how2}") for alt, how in list(out) for alt2, how2 in self.variants(alt, 1)]
        return out

    def match(self, name, author="", allow_fuzzy=True):
        key = normalize_name(name)
        if not key:
            return MatchResult()
        cands = self.by_name.get(key)
        if cands:
            best, note = self._choose(cands, author)
            full = Taxon.objects.select_related("accepted").get(pk=best.id)
            return MatchResult(full, "exact" if not note else "ambiguous", note)
        for alt, how in self.variants(key):
            if alt in self.by_name:
                best, note = self._choose(self.by_name[alt], author)
                full = Taxon.objects.select_related("accepted").get(pk=best.id)
                return MatchResult(full, "variant", f"'{name}' {how}: {best.scientific_name}"
                                   + (f" ({note})" if note else ""))
        if allow_fuzzy and key.split()[0] not in self.by_genus:
            # Misspelt genus: retry with the single closest PPG genus.
            close = difflib.get_close_matches(key.split()[0], self.by_genus.keys(), n=2, cutoff=0.85)
            if len(close) == 1:
                fixed = " ".join([close[0]] + key.split()[1:])
                result = self.match(fixed, author, allow_fuzzy=True)
                if result:
                    capital = close[0].capitalize()
                    result.method = "spelling"
                    result.note = (f"'{name}' not in PPG; genus read as {capital}: {result.taxon.scientific_name}"
                                   + (f" ({result.note})" if result.note else ""))
                    return result
        if allow_fuzzy:
            genus = key.split()[0]
            if len(key.split()) > 1 and genus in self.by_genus:
                close = difflib.get_close_matches(key, self.by_genus[genus], n=2, cutoff=0.9)
                if len(close) == 1 or (len(close) == 2 and difflib.SequenceMatcher(None, key, close[0]).ratio()
                                       - difflib.SequenceMatcher(None, key, close[1]).ratio() > 0.03):
                    best, note = self._choose(self.by_name[close[0]], author)
                    full = Taxon.objects.select_related("accepted").get(pk=best.id)
                    return MatchResult(full, "spelling",
                                       f"'{name}' not in PPG; matched by spelling to {best.scientific_name}"
                                       + (f" ({note})" if note else ""))
        return MatchResult()


_matcher_cache = {}


def get_matcher():
    """A Matcher for the latest imported release (rebuilt after a new import)."""
    latest = TaxonomyRelease.objects.order_by("-imported_at").values_list("pk", flat=True).first()
    if latest not in _matcher_cache:
        _matcher_cache.clear()
        _matcher_cache[latest] = Matcher()
    return _matcher_cache[latest]


def find_or_create_taxon(name, author="", entered_by=None, note_prefix="", allow_fuzzy=True, matcher=None):
    """PPG taxon for a name if possible, else an existing or new local name.

    Returns (taxon, MatchResult). New local names are flagged needs_review.
    """
    name = re.sub(r"\s+", " ", (name or "")).strip()
    if not name:
        return None, MatchResult()
    result = (matcher or get_matcher()).match(name, author, allow_fuzzy=allow_fuzzy)
    if result:
        return result.taxon, result
    local = Taxon.objects.filter(ppg_id__isnull=True, scientific_name__iexact=name).first()
    if local is None:
        tokens = name.split()
        rank = "genus" if len(tokens) == 1 else "species"
        genus, epithet, irank, infra = split_name(name, rank)
        if irank:
            rank = {"var.": "variety", "subsp.": "subspecies", "f.": "form"}.get(irank, rank)
        local = Taxon.objects.create(
            scientific_name=name, authorship=author, rank=rank, genus=genus, specific_epithet=epithet,
            infraspecific_rank=irank, infraspecific_epithet=infra, taxonomic_status="local",
            needs_review=True, entered_by=entered_by,
            notes=(note_prefix + " " if note_prefix else "") + "Not found in PPG.")
    return local, MatchResult(local, "local", f"'{name}' not in PPG; kept as a local name")
