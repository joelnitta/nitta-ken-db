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
from dataclasses import dataclass, field
from pathlib import Path

import requests
from django.conf import settings
from django.db import transaction
from django.utils.text import format_lazy
from django.utils.translation import gettext_lazy as _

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
    for local in Taxon.objects.filter(ppg_id__isnull=True, wfo_id__isnull=True).order_by("pk"):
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


def name_variants(key, depth=0):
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
        out += [(alt2, f"{how}, {how2}") for alt, how in list(out) for alt2, how2 in name_variants(alt, 1)]
    return out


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
        return name_variants(key, depth)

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

    def suggest(self, name, n=5):
        """PPG names spelt like ``name`` (for 'did you mean' hints), most similar first."""
        key = normalize_name(name)
        if not key:
            return []
        tokens = key.split()
        genus = tokens[0]
        genera = [genus] if genus in self.by_genus else \
            difflib.get_close_matches(genus, self.by_genus.keys(), n=3, cutoff=0.75)
        keys = []
        for g in genera:
            if len(tokens) == 1:
                if g in self.by_name:
                    keys.append(g)
                continue
            fixed = " ".join([g] + tokens[1:])
            if fixed in self.by_name and fixed != key:
                keys.append(fixed)
            keys += difflib.get_close_matches(fixed, self.by_genus[g], n=n, cutoff=0.8)
        keys = sorted(dict.fromkeys(k for k in keys if k != key),
                      key=lambda k: -difflib.SequenceMatcher(None, key, k).ratio())[:n]
        ids = [self._choose(self.by_name[k], "")[0].id for k in keys]
        found = Taxon.objects.select_related("accepted").in_bulk(ids)
        return [found[i] for i in ids]


_matcher_cache = {}


def get_matcher():
    """A Matcher for the latest imported release (rebuilt after a new import)."""
    latest = (TaxonomyRelease.objects.filter(source="ppg").order_by("-imported_at")
              .values_list("pk", flat=True).first())
    if latest not in _matcher_cache:
        _matcher_cache.clear()
        _matcher_cache[latest] = Matcher()
    return _matcher_cache[latest]


def find_or_create_taxon(name, author="", entered_by=None, note_prefix="", allow_fuzzy=True, matcher=None):
    """Taxon for a name from an import: PPG, then WFO, then an existing or new local name.

    PPG spelling corrections (``allow_fuzzy``) are only tried after WFO, so a
    non-fern name is never "corrected" to a similar fern name. Returns
    (taxon, MatchResult). New local names are flagged needs_review.
    """
    from . import wfo

    name = re.sub(r"\s+", " ", (name or "")).strip()
    if not name:
        return None, MatchResult()
    matcher = matcher or get_matcher()
    result = matcher.match(name, author, allow_fuzzy=False)
    if result:
        return result.taxon, result
    found = wfo.match(name, author)
    if found:
        taxon = wfo.taxon_from_wfo(found.row, entered_by=entered_by)
        return taxon, MatchResult(taxon, found.method, found.note)
    if allow_fuzzy:
        result = matcher.match(name, author, allow_fuzzy=True)
        if result:
            return result.taxon, result
    local = get_or_create_local(name, author, entered_by, note_prefix, matcher=matcher)
    if local.non_pteridophyte:
        return local, MatchResult(local, "local", f"'{name}' not in PPG or WFO; its genus is not in PPG, "
                                                  "so it is assumed to be a non-pteridophyte")
    return local, MatchResult(local, "local", f"'{name}' not in PPG or WFO; kept as a local name")


def local_names():
    return Taxon.objects.filter(ppg_id__isnull=True, wfo_id__isnull=True)


def guess_non_pteridophyte(genus, matcher=None):
    """For a name in neither list: is it a non-pteridophyte? (genus in WFO, or at least not in PPG)."""
    from . import wfo

    genera = (matcher or get_matcher()).by_genus
    if not genera:
        return False  # PPG not loaded: no basis for a guess
    if genus.lower() in genera:
        return False
    return True if wfo.genus_family(genus) is not None else bool(genus)


def get_or_create_local(name, author="", entered_by=None, note_prefix="", non_pteridophyte=None, matcher=None):
    """Existing or new local taxon (in neither PPG nor WFO) for a name. New ones are flagged for review.

    ``non_pteridophyte=None`` guesses from the genus (see ``guess_non_pteridophyte``).
    """
    name = re.sub(r"\s+", " ", (name or "")).strip()
    local = local_names().filter(scientific_name__iexact=name).first()
    if local is not None:
        return local
    tokens = name.split()
    rank = "genus" if len(tokens) == 1 else "species"
    genus, epithet, irank, infra = split_name(name, rank)
    if irank:
        rank = {"var.": "variety", "subsp.": "subspecies", "f.": "form"}.get(irank, rank)
    if non_pteridophyte is None:
        non_pteridophyte = guess_non_pteridophyte(genus, matcher)
    note = "Not found in PPG or WFO."
    if non_pteridophyte:
        note += " Genus not in PPG: assumed to be a non-pteridophyte (please confirm)."
    return Taxon.objects.create(
        scientific_name=name, authorship=author, rank=rank, genus=genus, specific_epithet=epithet,
        infraspecific_rank=irank, infraspecific_epithet=infra, taxonomic_status="local",
        non_pteridophyte=non_pteridophyte, needs_review=True, entered_by=entered_by,
        notes=(note_prefix + " " if note_prefix else "") + note)


# ---------------------------------------------------------------------------
# Checks for names entered by hand
# ---------------------------------------------------------------------------

NOT_IN_PPG = "is NOT in PPG or WFO"  # in the English messages below (tests look for it)

# Messages are lazy (gettext_lazy/format_lazy): shown in the reader's language, and stored in English
# where they are saved with a record (see resources.py).


def format_suggestions(names):
    return "; ".join(getattr(t, "label", None) or str(t) for t in names)


def suggest_all(name, matcher=None, n=5):
    """Spelling suggestions from PPG and WFO together, most similar first."""
    from . import wfo

    key = normalize_name(name)
    found = list((matcher or get_matcher()).suggest(name, n)) + wfo.suggest(name, n)
    found.sort(key=lambda t: -difflib.SequenceMatcher(None, key, normalize_name(t.scientific_name)).ratio())
    return found[:n]


def taxon_warnings(taxon, matcher=None):
    """Warnings about a chosen name: synonym, unchecked, dropped from its list, or in neither list."""
    if taxon is None:
        return []
    source, name = taxon.source, taxon.name_with_author
    if source == "local":
        sugg = suggest_all(taxon.scientific_name, matcher)
        if sugg:
            return [format_lazy(_("'{name}' is NOT in PPG or WFO (local name). It is kept, but please make sure "
                                  "the spelling is right. Similar names: {suggestions}."),
                                name=name, suggestions=format_suggestions(sugg))]
        return [format_lazy(_("'{name}' is NOT in PPG or WFO (local name). It is kept, but please make sure "
                              "the spelling is right."), name=name)]
    out = []
    if taxon.is_synonym:
        out.append(format_lazy(_("'{name}' is a synonym in {source}; it is shown as the accepted name {accepted}."),
                               name=name, source=source, accepted=taxon.accepted.name_with_author.rstrip(".")))
    elif taxon.taxonomic_status == "unchecked":
        out.append(format_lazy(_("'{name}' is 'unchecked' in {source} (its status is not settled yet)."),
                               name=name, source=source))
    if not taxon.in_current_release:
        out.append(format_lazy(_("'{name}' is no longer in the current {source} release."), name=name, source=source))
    return out


QUALIFIER_RE = re.compile(r"\s+(cf\.?|aff\.?)(?=\s)", re.I)


PLACEHOLDER_RE = re.compile(r"^spp?\.?$|^sp\.?\d+\w*$", re.I)


def parse_typed_name(text):
    """Split a typed identification into (name, author, qualifier, morphospecies).

    'Asplenium cf. nidus L.' -> ('Asplenium nidus', 'L.', 'cf.', ''). The author is
    whatever follows the name: two words for a species, four for an infraspecific
    name, one for a genus. 'Asplenium sp. 1' -> ('Asplenium', '', '', 'sp. 1').
    """
    text = re.sub(r"\s+", " ", (text or "")).strip()
    tokens = text.split()
    if len(tokens) > 1 and PLACEHOLDER_RE.match(tokens[1]):
        return tokens[0], "", "", " ".join(tokens[1:])
    qualifier = ""
    m = QUALIFIER_RE.search(text)
    if m:
        qualifier = m.group(1).lower().rstrip(".") + "."
        text = (text[:m.start()] + text[m.end():]).strip()
    tokens = text.split()
    n = 1
    if len(tokens) > 1 and tokens[1][:1].islower() or (len(tokens) > 1 and tokens[1] in ("×", "x")):
        n = 2
        if tokens[1] in ("×", "x") and len(tokens) > 2:
            n = 3
        if len(tokens) >= n + 2 and normalize_name(tokens[n]) in INFRA_RANKS:
            n += 2
    author = " ".join(tokens[n:])
    # an author starts with a capital or '(' ; also allow annotations like 'comb. ined.', 'nom. nud.'
    if author and not re.match(r"[A-Z(\u00C0-\u024F]|(comb|ined|nom|stat|ms)\.", author):
        return text, "", qualifier, ""  # not an author: keep the whole text as the name
    return " ".join(tokens[:n]), author, qualifier, ""


@dataclass
class NameCheck:
    taxon: Taxon | None = None   # existing taxon the name matched (PPG or local)
    wfo_row: object = None       # WFO name to use (its Taxon is created on save)
    name: str = ""               # name to create as a local taxon when neither is set
    author: str = ""
    qualifier: str = ""
    morphospecies: str = ""
    warnings: list = field(default_factory=list)
    suggestions: list = field(default_factory=list)  # set when the name may be misspelt

    @property
    def found(self):
        return self.taxon is not None or self.wfo_row is not None

    @property
    def needs_confirmation(self):
        return not self.found and bool(self.suggestions)


def check_typed_name(text, matcher=None):
    """Look up a typed name for hand data entry: PPG, then WFO, then local names.

    Exact names (or a standard variant such as a missing 'var.') are used directly;
    spelling is never corrected silently. A name in neither list comes back with
    ``suggestions`` if similar names exist (probably a typo: the person must
    confirm), and with a warning either way.
    """
    from . import wfo

    m = matcher or get_matcher()
    name, author, qualifier, morpho = parse_typed_name(text)
    check = NameCheck(name=name, author=author, qualifier=qualifier, morphospecies=morpho)
    if not name:
        return check
    result = m.match(name, author, allow_fuzzy=False)
    if result:
        check.taxon = result.taxon
        if result.method == "variant":
            check.warnings.append(format_lazy(_("'{name}' was read as the PPG name {ppg_name}."),
                                              name=name, ppg_name=result.taxon.scientific_name))
        if result.method == "ambiguous":
            n = len(m.by_name[normalize_name(result.taxon.scientific_name)])
            check.warnings.append(format_lazy(
                _("PPG has {n} names '{name}' with different authors; used {used}. If you meant another, add the "
                  "author or pick it in the Taxon field."),
                n=n, name=result.taxon.scientific_name, used=result.taxon.name_with_author.rstrip(".")))
        check.warnings += taxon_warnings(result.taxon, m)
        return check
    found = wfo.match(name, author)
    if found:
        check.wfo_row = found.row
        if found.method == "variant":
            check.warnings.append(format_lazy(_("'{name}' was read as the WFO name {wfo_name}."),
                                              name=name, wfo_name=found.row.scientific_name))
        if found.method == "ambiguous":
            n = wfo.WfoName.objects.filter(name_key=found.row.name_key).count()
            check.warnings.append(format_lazy(
                _("WFO has {n} names '{name}' with different authors; used {used}. If you meant another, add the "
                  "author."), n=n, name=found.row.scientific_name, used=str(found.row).rstrip(".")))
        check.warnings += wfo.row_warnings(found.row)
        return check
    local = local_names().filter(scientific_name__iexact=name).first()
    if local:
        check.taxon = local
        check.warnings += taxon_warnings(local, m)
        return check
    check.suggestions = suggest_all(name, m)
    genus = name.split()[0]
    parts = [format_lazy(_("'{name}' is NOT in PPG or WFO."), name=name)]
    if genus.lower() not in m.by_genus and wfo.genus_family(genus) is None:
        parts.append(format_lazy(_("Its genus '{genus}' is not in PPG or WFO either."), genus=genus))
    if check.suggestions:
        parts.append(format_lazy(_("Did you mean: {suggestions}?"), suggestions=format_suggestions(check.suggestions)))
    else:
        parts.append(_("It was kept as a new local name and flagged for review."))
    check.warnings.append(format_lazy(" ".join("{}" for _p in parts), *parts))
    return check


def resolve_check(check, entered_by=None, note="Entered by hand."):
    """The Taxon for a NameCheck: the matched one, a WFO taxon (created on first use) or a new local name."""
    from . import wfo

    if check.taxon is not None:
        return check.taxon
    if check.wfo_row is not None:
        return wfo.taxon_from_wfo(check.wfo_row, entered_by=entered_by)
    return get_or_create_local(check.name, check.author, entered_by=entered_by, note_prefix=note)
