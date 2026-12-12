"""Match OpenRefine photo records to the Apple Photos library, and optionally export them.

The library is a read-only archive: osxphotos only reads it, never writes.

Camera file names repeat (e.g. IMGP4758 from two different cameras or years), so
each photo record is matched to the library copy with the same file name whose
title mentions the specimen's collection number, or failing that, whose date is
closest to the collection date (within --max-gap days). This is the rule from
~/repos/photo_import/export_genus.py, generalised to every photo record.

Default is a DRY RUN: it writes only the manifest and reports, and copies no
image files. Add --export to export the matched originals into
<out>/files/<uuid>/ for `manage.py import_photos`.

Usage:
  uv run python scripts/export_specimen_photos.py                 # dry run
  uv run python scripts/export_specimen_photos.py --genus Callistopteris --export

Outputs in --out (default data/photo_export):
  library.json            cached `osxphotos query --json` (delete to refresh)
  manifest.csv            one row per matched photo record
  photo_report.csv        photo records not matched, or matched with doubt
  candidate_photos.csv    library assets whose title names a specimen but that
                          no photo record points to (review; not imported)
"""

import argparse
import collections
import csv
import datetime as dt
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

DEFAULT_LIBRARY = "/Volumes/joel/Nitta_Specimens.photoslibrary"


def read_csv(path):
    with open(path, newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def parse_day(s):
    try:
        return dt.date.fromisoformat(str(s)[:10])
    except ValueError:
        return None


def collection_date(spec):
    try:
        return dt.date(int(spec["year"]), int(spec["month"]), int(spec["day"]))
    except (ValueError, TypeError, KeyError):
        return None


def norm_label(text):
    """'Nitta_3290 Prosaptia' -> 'nitta 3290 prosaptia' (lowercase, single spaces)."""
    return re.sub(r"[\s_]+", " ", (text or "").strip().lower())


def title_mentions(title, spec):
    """True if the title starts with the specimen label, e.g. 'Nitta 189 Microsorum - 01'."""
    label = norm_label(spec.get("specimen"))
    t = norm_label(title)
    if not label or not t.startswith(label):
        return False
    rest = t[len(label):]
    return rest == "" or not rest[0].isalnum()


def title_label(title):
    """Leading '<collector> <number><letter>' of a library title, normalised, or ''."""
    m = re.match(r"^(\S+ \S*\d\S*?)(?=$|[^\w/-])", norm_label(title))
    return m.group(1) if m else ""


def load_library(library, cache):
    if cache.exists():
        print(f"Using cached library listing {cache} (delete it to refresh)")
    else:
        print(f"Reading library listing from {library} (read-only; takes a few minutes)…")
        with open(cache, "w") as f:
            subprocess.run(["osxphotos", "query", "--library", library, "--json"],
                           stdout=f, stderr=subprocess.DEVNULL, check=True)
    return json.loads(cache.read_text())


def match_photo(row, spec, cands, max_gap):
    """Return (asset or None, method, confidence, gap_days, note)."""
    if not cands:
        return None, "", "", "", "file name not in library"
    collected = collection_date(spec) if spec else None

    def gap(p):
        d = parse_day(p.get("date"))
        return abs((d - collected).days) if d and collected else None

    titled = [p for p in cands if spec and title_mentions(p.get("title"), spec)]
    if titled:
        if len(titled) == 1:
            p = titled[0]
            return p, "title", "high", gap(p), ""
        if collected:
            best = min(titled, key=lambda p: gap(p) if gap(p) is not None else 10**6)
            return best, "title+date", "high", gap(best), f"{len(titled)} copies with matching title"
        return titled[0], "title", "medium", "", f"{len(titled)} copies with matching title; picked first"

    if collected is None:
        if len(cands) == 1:
            return cands[0], "only copy", "medium", "", "no collection date; only one library copy"
        return None, "", "", "", f"no collection date and {len(cands)} library copies"

    dated = sorted(((gap(p), i, p) for i, p in enumerate(cands) if gap(p) is not None), key=lambda t: t[:2])
    within = [(g, p) for g, _, p in dated if g <= max_gap]
    if not within:
        nearest = dated[0][0] if dated else "?"
        return None, "", "", "", f"no copy within {max_gap} days of collection (nearest {nearest} days)"
    g, p = within[0]
    if len(within) > 1 and within[1][0] - g <= 1:
        return p, "date", "low", g, f"{len(within)} copies within {max_gap} days; picked nearest"
    return p, "date", "high" if g <= 2 else "medium", g, ""


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--library", default=DEFAULT_LIBRARY)
    ap.add_argument("--raw", type=Path, default=Path("data/raw"), help="Folder with the OpenRefine snapshot CSVs")
    ap.add_argument("--out", type=Path, default=Path("data/photo_export"))
    ap.add_argument("--max-gap", type=int, default=7, help="Max days between collection and photo date")
    ap.add_argument("--genus", help="Only photos of specimens in this genus (for testing)")
    ap.add_argument("--limit", type=int, help="Only the first N matching photo records (for testing)")
    ap.add_argument("--library-json", type=Path,
                    help="Cached library listing to use (default: <out>/library.json)")
    ap.add_argument("--export", action="store_true", help="Actually export image files (default: dry run)")
    args = ap.parse_args()

    args.out.mkdir(parents=True, exist_ok=True)
    specimens = {r["specimenID"]: r for r in read_csv(args.raw / "specimens.csv")}
    photos = read_csv(args.raw / "photos.csv")
    if args.genus:
        photos = [r for r in photos
                  if specimens.get(r["specimenID"], {}).get("genus", "").lower() == args.genus.lower()]

    library = load_library(args.library, args.library_json or args.out / "library.json")
    by_stem = collections.defaultdict(list)
    for p in library:
        if p.get("ismissing"):
            continue
        by_stem[os.path.splitext(p.get("original_filename") or p.get("filename") or "")[0].upper()].append(p)

    if args.limit:
        photos = photos[: args.limit]

    manifest, report = [], []
    used = collections.Counter()
    for r in photos:
        spec = specimens.get(r["specimenID"])
        stem = r["file"].strip().upper()
        asset, method, conf, gap, note = match_photo(r, spec, by_stem.get(stem, []), args.max_gap)
        label = spec["specimen"] if spec else ""
        base = {"photoID": r["photoID"], "specimenID": r["specimenID"], "specimen": label, "file": r["file"]}
        if asset is None:
            report.append({**base, "problem": note})
            continue
        used[asset["uuid"]] += 1
        manifest.append({
            **base,
            "uuid": asset["uuid"],
            "original_filename": asset.get("original_filename", ""),
            "photo_date": str(asset.get("date", ""))[:10],
            "collection_date": (collection_date(spec) or "") if spec else "",
            "gap_days": gap,
            "title": asset.get("title") or "",
            "method": method,
            "confidence": conf,
            "has_edited": bool(asset.get("hasadjustments")),
        })
        if note or conf == "low":
            report.append({**base, "problem": f"matched ({method}, {conf}): {note}"})

    for m in manifest:
        if used[m["uuid"]] > 1:
            report.append({k: m[k] for k in ("photoID", "specimenID", "specimen", "file")}
                          | {"problem": f"library photo {m['uuid']} matched by {used[m['uuid']]} photo records"})

    # Library photos titled with a specimen number that no record points to.
    candidates = []
    if not (args.genus or args.limit):
        by_label = collections.defaultdict(list)
        for s in specimens.values():
            if s.get("specimen"):
                by_label[norm_label(s["specimen"])].append(s)
        matched = set(used)
        for p in library:
            if p["uuid"] in matched or not p.get("title"):
                continue
            hits = by_label.get(title_label(p["title"]), [])
            if hits:
                candidates.append({
                    "uuid": p["uuid"], "original_filename": p.get("original_filename", ""),
                    "photo_date": str(p.get("date", ""))[:10], "title": p["title"],
                    "specimenID": "; ".join(s["specimenID"] for s in hits),
                    "possible_specimens": "; ".join(sorted({s["specimen"] for s in hits})),
                })

    def write(name, rows, fields):
        with open(args.out / name, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=fields)
            w.writeheader()
            w.writerows(rows)

    write("manifest.csv", manifest, ["photoID", "specimenID", "specimen", "file", "uuid", "original_filename",
                                     "photo_date", "collection_date", "gap_days", "title", "method",
                                     "confidence", "has_edited"])
    write("photo_report.csv", report, ["photoID", "specimenID", "specimen", "file", "problem"])
    if not (args.genus or args.limit):
        write("candidate_photos.csv", candidates,
              ["uuid", "original_filename", "photo_date", "title", "specimenID", "possible_specimens"])

    conf = collections.Counter(m["confidence"] for m in manifest)
    print(f"{len(photos)} photo records: {len(manifest)} matched "
          f"({', '.join(f'{k} {v}' for k, v in conf.most_common())}), "
          f"{len(photos) - len(manifest)} unmatched; {len(set(used))} distinct library photos.")
    if not (args.genus or args.limit):
        print(f"{len(candidates)} candidate extra photos (titled with a specimen number) -> candidate_photos.csv")
    print(f"Wrote {args.out}/manifest.csv and photo_report.csv")

    if not args.export:
        print("Dry run: no image files exported. Re-run with --export to export them.")
        return

    files_dir = args.out / "files"
    files_dir.mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
        f.write("\n".join(sorted(set(used))) + "\n")
        uuid_file = f.name
    print(f"Exporting {len(set(used))} photos to {files_dir} …")
    subprocess.run(["osxphotos", "export", str(files_dir), "--library", args.library,
                    "--uuid-from-file", uuid_file, "--directory", "{uuid}", "--update"],
                   check=True)
    os.unlink(uuid_file)
    print("Done. Next: uv run python manage.py import_photos "
          f"--manifest {args.out}/manifest.csv --dir {files_dir}")


if __name__ == "__main__":
    sys.exit(main())
