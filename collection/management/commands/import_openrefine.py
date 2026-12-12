"""Import the OpenRefine snapshot (data/raw/*.csv) into the database.

    uv run python manage.py import_openrefine --owner joel --wipe

--wipe deletes all existing collection data first (specimens, taxa, people,
photos, DNA, plots), so the import can be re-run during development. Without
--wipe the command refuses to run if specimens already exist.

Every problem a human should look at is written to data/import_report.csv and
to the affected specimen's "review notes" (with "needs review" ticked).
"""

import csv
from collections import Counter, defaultdict
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from simple_history.utils import bulk_create_with_history

from collection import cleaning as c
from collection.models import (
    Determination,
    DnaExtraction,
    INatObservation,
    Person,
    Photo,
    Plot,
    PlotSurvey,
    Specimen,
    Taxon,
)

REASON = "Imported from OpenRefine"


def read_csv(path):
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


class Report:
    def __init__(self):
        self.rows = []

    def add(self, table, legacy_id, label, issue, needs_review=True):
        self.rows.append({"table": table, "legacy_id": legacy_id, "label": label,
                          "needs_review": "yes" if needs_review else "no", "issue": issue})

    def write(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=["table", "legacy_id", "label", "needs_review", "issue"])
            w.writeheader()
            w.writerows(self.rows)


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument("--data-dir", default="data/raw", type=Path)
        parser.add_argument("--report", default="data/import_report.csv", type=Path)
        parser.add_argument("--owner", required=True, help="Username credited as entering the legacy records.")
        parser.add_argument("--wipe", action="store_true", help="Delete existing collection data first.")

    def handle(self, *args, **opts):
        data = opts["data_dir"]
        try:
            self.owner = get_user_model().objects.get(username=opts["owner"])
        except get_user_model().DoesNotExist:
            raise CommandError(f"No user '{opts['owner']}'. Create it first (manage.py createsuperuser).")
        for name in ("specimens", "photos", "dna", "taxonomy"):
            if not (data / f"{name}.csv").exists():
                raise CommandError(f"Missing {data / name}.csv; run scripts/snapshot_openrefine.py first.")
        if Specimen.objects.exists() and not opts["wipe"]:
            raise CommandError("The database already has specimens. Use --wipe to replace them.")

        self.report = Report()
        with transaction.atomic():
            if opts["wipe"]:
                self.wipe()
            self.import_taxonomy(read_csv(data / "taxonomy.csv"))
            spec_by_legacy = self.import_specimens(read_csv(data / "specimens.csv"))
            self.import_dna(read_csv(data / "dna.csv"), spec_by_legacy)
            self.import_photos(read_csv(data / "photos.csv"), spec_by_legacy)
            self.flag_specimens()

        self.report.write(opts["report"])
        counts = Counter(r["table"] for r in self.report.rows if r["needs_review"] == "yes")
        self.stdout.write(self.style.SUCCESS(
            f"Imported {Specimen.objects.count()} specimens, {Determination.objects.count()} determinations, "
            f"{Taxon.objects.count()} taxa, {Person.objects.count()} people, "
            f"{Photo.objects.count()} photos, {DnaExtraction.objects.count()} DNA extractions, "
            f"{PlotSurvey.objects.count()} plot-survey records on {Plot.objects.count()} plots."
        ))
        self.stdout.write(
            f"{len(self.report.rows)} notes ({sum(counts.values())} need review) -> {opts['report']} "
            + ", ".join(f"{k}: {v}" for k, v in sorted(counts.items()))
        )

    # ------------------------------------------------------------------

    def wipe(self):
        INatObservation.objects.update(specimen=None)
        Determination.objects.all().delete()
        Taxon.objects.update(accepted=None)  # synonyms protect their accepted names
        for model in (Determination, Photo, DnaExtraction, PlotSurvey, Plot, Specimen, Taxon, Person):
            model.objects.all().delete()
            model.history.all().delete() if hasattr(model, "history") else None

    def note(self, legacy_id, label, issue, review=True):
        """Record an issue against a specimen (applied in flag_specimens)."""
        self.spec_notes[legacy_id].append((issue, review))
        self.report.add("specimen", legacy_id, label, issue, review)

    def flag_specimens(self):
        to_update = []
        for spec in Specimen.objects.filter(openrefine_id__in=list(self.spec_notes)):
            notes = self.spec_notes[spec.openrefine_id]
            spec.review_notes = "\n".join(i for i, _ in notes)
            spec.needs_review = any(r for _, r in notes)
            to_update.append(spec)
        Specimen.objects.bulk_update(to_update, ["review_notes", "needs_review"], batch_size=500)

    # ------------------------------------------------------------------

    def import_taxonomy(self, rows):
        self.taxa = {}

        def key(genus, sp, rank, infra):
            return (c.clean_text(genus), c.clean_text(sp), c.normalize_rank(rank) if infra else "", c.clean_text(infra))

        accepted = []
        for r in rows:
            k = key(r["Genus"], r["Species"], r["Infrasp Rank"], r["Infrasp Name"])
            if not k[0]:
                continue
            if k in self.taxa:
                self.report.add("taxonomy", "", " ".join(k), "duplicate row in taxonomy list")
                continue
            t = Taxon(
                genus=k[0], specific_epithet=k[1], infraspecific_rank=k[2], infraspecific_epithet=k[3],
                authorship=c.clean_text(r["Author"]), infraspecific_authorship=c.clean_text(r["Var Author"]),
                entered_by=self.owner,
            )
            self.taxa[k] = t
            accepted.append((t, r))
        bulk_create_with_history([t for t, _ in accepted], Taxon, default_user=self.owner,
                                 default_change_reason=REASON)

        synonyms = []
        for t, r in accepted:
            if not r["Syn Genus"] and not r["Syn Species"]:
                continue
            k = key(r["Syn Genus"] or t.genus, r["Syn Species"], "", "")
            if k in self.taxa:
                self.report.add("taxonomy", "", " ".join(k), f"synonym of {t.name} is also listed as a name")
                continue
            s = Taxon(genus=k[0], specific_epithet=k[1], authorship=c.clean_text(r["Syn Aut"]),
                      accepted=t, entered_by=self.owner)
            self.taxa[k] = s
            synonyms.append(s)
        bulk_create_with_history(synonyms, Taxon, default_user=self.owner, default_change_reason=REASON)

    def taxon_for(self, genus, sp, rank, infra, legacy_id, label):
        genus, sp, infra = c.clean_text(genus), c.clean_text(sp), c.clean_text(infra)
        rank = c.normalize_rank(rank) if infra else ""
        if not genus.strip("-?"):
            return None
        k = (genus, sp, rank, infra)
        if k not in self.taxa:
            genus_only = not sp
            t = Taxon.objects.create(genus=genus, specific_epithet=sp, infraspecific_rank=rank,
                                     infraspecific_epithet=infra, needs_review=not genus_only,
                                     entered_by=self.owner,
                                     notes="Created by the OpenRefine import: name not in the taxonomy list.")
            self.taxa[k] = t
            self.report.add("taxon", "", t.name, "name used by specimens but missing from taxonomy list",
                            needs_review=not genus_only)
        return self.taxa[k]

    # ------------------------------------------------------------------

    def person_for(self, first, last, full, legacy_id, label):
        first, last, full = c.clean_text(first), c.clean_text(last), c.clean_text(full)
        extra = ""
        if full and any(sep in full for sep in ("&", ",", " and ")):
            extra, full = full, full.split("&")[0].split(",")[0].split(" and ")[0].strip()
        if last and not first and full.endswith(" " + last):
            first = full[: -len(last)].strip()
        if last:
            k = (first, last, "")
        elif full:
            k = ("", "", full)
        else:
            return None, extra
        if k not in self.people:
            self.people[k] = Person(first_name=k[0], last_name=k[1], full_name=k[2], entered_by=self.owner)
        return self.people[k], extra

    def import_specimens(self, rows):
        self.people = {}
        self.spec_notes = defaultdict(list)
        specs, dets, surveys = [], [], []
        plots = {}
        seen_keys = {}

        for r in rows:
            lid = c.parse_int(r["specimenID"])
            label = r["specimen"]
            person, extra_collectors = self.person_for(
                r["collector_firstname"], r["collector_lastname"], r["collector_fullname"], lid, label)
            other = c.clean_text(r["collectors_other"])
            if extra_collectors:
                other = "; ".join(x for x in [extra_collectors, other] if x)

            number = c.normalize_record_number(r["coll_no_as_text"] or r["collection_number"])
            if number in ("0",):
                number = "s.n."
            sub = c.clean_text(r["subcollection_number"])
            if sub and not sub.isalpha():
                self.note(lid, label, f"odd subcollection '{sub}' kept as is")

            country, island, cnote, creview = c.normalize_country(r["country"])
            if cnote:
                self.note(lid, label, cnote, creview)
            county = c.clean_text(r["county"])
            if island and not county:
                county = island

            coords = c.parse_coordinates(r["latitude"], r["longitude"], country)
            for n in coords.notes:
                self.note(lid, label, n, coords.needs_review)

            y, m, d, vdate, dnote = c.parse_partial_date(r["year"], r["month"], r["day"], r["date_verbatim"])
            if dnote:
                self.note(lid, label, dnote)

            elev_unc, enote = c.parse_elevation_uncertainty(r["elevation_error"])
            if enote:
                self.note(lid, label, enote)
            elev = c.parse_int(r["elevation_m"])
            if r["elevation_m"].strip() and elev is None:
                self.note(lid, label, f"elevation '{r['elevation_m']}' not a number")

            spec = Specimen(
                openrefine_id=lid,
                recorded_by=person,
                other_collectors=other,
                record_number=number,
                subcollection=sub,
                year=y, month=m, day=d, verbatim_event_date=vdate,
                country=country,
                state_province=c.clean_text(r["province"]),
                county=county,
                locality=r["locality"].strip(),
                site=c.clean_text(r["site"]),
                verbatim_locality=r["site_verbatim"].strip(),
                decimal_latitude=coords.latitude,
                decimal_longitude=coords.longitude,
                verbatim_coordinates=coords.verbatim,
                elevation_m=elev,
                elevation_uncertainty_m=elev_unc,
                life_stage="gametophyte" if c.parse_bool(r["is_gametophyte"]) else "sporophyte",
                habit=c.clean_text(r["Gameto Habit"]).lower(),
                field_notes=r["observations"].strip(),
                herbaria=c.clean_text(r["herbaria"]),
                number_of_duplicates=c.parse_int(r["number_of_duplicates"]),
                number_of_sheets=c.clean_text(r["number_of_sheets"]),
                preparations=c.clean_text(r["Preserve Type"]),
                spore_voucher=c.parse_bool(r["spore_voucher"]),
                chromosome_voucher=c.clean_text(r["chromosome_voucher"]),
                sent_to=c.clean_text(r["Sent To"]),
                missing=c.parse_bool(r["missing_sample"]),
                no_voucher_remaining=c.parse_bool(r["no_voucher_remaining"]),
                not_a_fern=c.parse_bool(r["not_a_fern"]),
                notes=r["notes"].strip(),
                internal_notes=r["notes2"].strip(),
                legacy_edits=r["edits"].strip(),
                entered_by=self.owner,
            )

            # The database refuses two specimens with the same collector + number.
            if person is not None and number not in ("", "s.n."):
                ukey = (id(person), number, sub)
                if ukey in seen_keys:
                    spec.record_number = f"{number} [duplicate of OpenRefine {seen_keys[ukey]}]"
                    self.note(lid, label, f"same collector and number as OpenRefine specimen {seen_keys[ukey]}")
                else:
                    seen_keys[ukey] = lid
            spec.record_number_sort = Specimen.number_sort_key(spec.record_number)
            specs.append(spec)

            # Determination
            genus = r["genus"]
            informal = c.clean_text(r["informal_taxon"])
            morpho = c.clean_text(r["morphospecies"])
            if genus.strip() or informal or morpho:
                # 'sp', 'sp1', 'spp.' are placeholders: genus-level name, code kept as morphospecies.
                epithet, placeholder = c.split_placeholder_epithet(r["specific_epithet"])
                if placeholder and placeholder not in morpho:
                    morpho = "; ".join(x for x in [morpho, placeholder] if x)
                taxon = self.taxon_for(genus, epithet, r["infraspecific_rank"],
                                       r["infraspecific_name"], lid, label)
                method = c.clean_text(r["id_method"])
                if method and method.startswith("("):
                    self.note(lid, label, f"identification method '{method}' looks like an author name")
                dets.append((spec, Determination(
                    taxon=taxon,
                    identification_qualifier=c.normalize_qualifier(r["certainty"]),
                    hybrid_formula=c.clean_text(r["hybrid_formula"]),
                    morphospecies=morpho,
                    informal_name=informal,
                    identified_by=c.clean_text(r["determined_by"]),
                    date_identified=c.clean_text(r["date_determined"]),
                    method=method,
                    is_current=True,
                    entered_by=self.owner,
                )))

            # Legacy plot survey
            plot_name = c.clean_text(r["plot"])
            in_plot = r["in_plot"].strip()
            has_survey = any(c.clean_text(r[k]) for k in ("plot", "Gameto Square", "Gameto DT", "Gameto Net Location")) \
                or c.parse_bool(in_plot)
            if has_survey:
                if plot_name and plot_name not in plots:
                    plots[plot_name] = Plot(name=plot_name, entered_by=self.owner)
                surveys.append((spec, PlotSurvey(
                    plot=plots.get(plot_name),
                    in_plot=c.parse_bool(in_plot) if in_plot else None,
                    square=c.clean_text(r["Gameto Square"]),
                    dt=c.clean_text(r["Gameto DT"]),
                    microhabitat=r["Gameto Net Location"].strip(),
                    entered_by=self.owner,
                )))

        people = list(self.people.values())
        bulk_create_with_history(people, Person, default_user=self.owner, default_change_reason=REASON)
        same_last = Counter(p.last_name for p in people if p.last_name)
        for last, n in same_last.items():
            if n > 1:
                names = ", ".join(p.display_name for p in people if p.last_name == last)
                self.report.add("person", "", last, f"possible duplicate people: {names}")

        Plot.objects.bulk_create(plots.values())
        for s in specs:
            s.recorded_by = s.recorded_by  # refresh FK id after people got pks
        bulk_create_with_history(specs, Specimen, batch_size=500, default_user=self.owner,
                                 default_change_reason=REASON)
        by_legacy = {s.openrefine_id: s for s in Specimen.objects.all()}

        for spec, det in dets:
            det.specimen = by_legacy[spec.openrefine_id]
        bulk_create_with_history([d for _, d in dets], Determination, batch_size=500,
                                 default_user=self.owner, default_change_reason=REASON)
        for spec, sv in surveys:
            sv.specimen = by_legacy[spec.openrefine_id]
            sv.plot = sv.plot  # refresh FK id
        bulk_create_with_history([s for _, s in surveys], PlotSurvey, batch_size=500,
                                 default_user=self.owner, default_change_reason=REASON)
        return by_legacy

    # ------------------------------------------------------------------

    def import_dna(self, rows, spec_by_legacy):
        objs, seen = [], set()
        for r in rows:
            gid = c.clean_text(r["genomicID"])
            spec = spec_by_legacy.get(c.parse_int(r["specimenID"]))
            if spec is None:
                self.report.add("dna", gid, r["specimen"], "no matching specimen; not imported")
                continue
            if gid in seen:
                self.report.add("dna", gid, r["specimen"], "duplicate genomic ID; second row not imported")
                continue
            seen.add(gid)
            if r["specimen"].strip() and spec.label and r["specimen"].strip() != spec.label:
                self.report.add("dna", gid, r["specimen"],
                                f"specimen label '{r['specimen']}' differs from linked specimen '{spec.label}'")
            well = f"{c.clean_text(r['well_letter'])}{c.clean_text(r['well_number'])}"
            objs.append(DnaExtraction(
                genomic_id=gid, specimen=spec,
                tissue_source=c.clean_text(r["source"]),
                extraction_event=c.clean_text(r["extraction_event"]),
                plate=c.clean_text(r["plate"]), well=well,
                tube_number=c.parse_int(r["tube_number"]),
                herbarium_barcode=c.clean_text(r["herbarium_barcode"]),
                notes=r["notes"].strip(),
                entered_by=self.owner,
            ))
        bulk_create_with_history(objs, DnaExtraction, batch_size=500, default_user=self.owner,
                                 default_change_reason=REASON)

    def import_photos(self, rows, spec_by_legacy):
        objs = []
        for r in rows:
            pid = c.parse_int(r["photoID"])
            spec = spec_by_legacy.get(c.parse_int(r["specimenID"]))
            if spec is None:
                self.report.add("photo", pid, r["file"],
                                f"no matching specimen (specimenID '{r['specimenID']}', "
                                f"collection number '{r['collection_number_lookup']}'); not imported")
                continue
            zoom = r["zoom"].strip()
            try:
                zoom_val = round(float(zoom), 2) if zoom else None
            except ValueError:
                zoom_val = None
                self.report.add("photo", pid, r["file"], f"zoom '{zoom}' not a number")
            objs.append(Photo(
                openrefine_id=pid, specimen=spec,
                original_filename=c.clean_text(r["file"]),
                zoom=zoom_val, comments=r["comments"].strip(),
                entered_by=self.owner,
            ))
        bulk_create_with_history(objs, Photo, batch_size=500, default_user=self.owner,
                                 default_change_reason=REASON)
