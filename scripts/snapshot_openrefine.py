"""Snapshot the OpenRefine projects to CSV files for import.

Reads each project's data.zip in the OpenRefine workspace directly (OpenRefine
does not need to be running) and writes data/raw/<name>.csv. Nothing in the
workspace is modified.

Usage:  uv run python scripts/snapshot_openrefine.py [--workspace DIR] [--out DIR]
"""

import argparse
import csv
import io
import json
import zipfile
from pathlib import Path

PROJECTS = {
    "specimens": "specimens",
    "photos": "photos",
    "DNA_accessions": "dna",
    "taxonomy": "taxonomy",
}
DEFAULT_WORKSPACE = Path.home() / "Library/Application Support/OpenRefine"


def read_project(project_dir):
    """Return (column names, list of row dicts) for one OpenRefine project."""
    with zipfile.ZipFile(project_dir / "data.zip") as z:
        text = z.read("data.txt").decode("utf-8")
    columns = {}  # cellIndex -> name, in display order
    rows = []
    in_rows = False
    for line in io.StringIO(text):
        line = line.rstrip("\n")
        if line.startswith('{"cellIndex"'):
            col = json.loads(line)
            columns[col["cellIndex"]] = col["name"]
        elif line.startswith("rowCount="):
            in_rows = True
        elif in_rows and line.startswith("{"):
            cells = json.loads(line)["cells"]
            row = {}
            for idx, name in columns.items():
                cell = cells[idx] if idx < len(cells) else None
                value = (cell or {}).get("v")
                row[name] = "" if value is None else str(value)
            rows.append(row)
    return list(columns.values()), rows


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--workspace", type=Path, default=DEFAULT_WORKSPACE)
    ap.add_argument("--out", type=Path, default=Path("data/raw"))
    args = ap.parse_args()

    args.out.mkdir(parents=True, exist_ok=True)
    found = {}
    for meta in args.workspace.glob("*.project/metadata.json"):
        name = json.loads(meta.read_text(encoding="utf-8")).get("name")
        if name in PROJECTS:
            found[name] = meta.parent
    missing = set(PROJECTS) - set(found)
    if missing:
        raise SystemExit(f"Projects not found in {args.workspace}: {', '.join(sorted(missing))}")

    for name, out_name in PROJECTS.items():
        columns, rows = read_project(found[name])
        path = args.out / f"{out_name}.csv"
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=columns)
            w.writeheader()
            w.writerows(rows)
        print(f"{name:15s} {len(rows):6d} rows -> {path}")


if __name__ == "__main__":
    main()
