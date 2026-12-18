"""Merging duplicate people (collectors written several ways, e.g. 'Ebihara', 'A. Ebihara')."""

from django.db import transaction

from .models import Person, Specimen


def number_clashes(keep, others):
    """Collection numbers that two of these people both have: merging would give one
    collector the same number twice, so those must be sorted out by hand first."""
    seen = {}
    for spec in Specimen.objects.filter(recorded_by__in=[keep, *others]).select_related("recorded_by"):
        seen.setdefault((spec.record_number, spec.subcollection), []).append(spec)
    return {key: specs for key, specs in seen.items()
            if len({s.recorded_by_id for s in specs}) > 1}


@transaction.atomic
def merge_people(keep, others, user):
    """Move the specimens of ``others`` to ``keep``, keep their names under ``keep.other_names``
    and delete them. Every change is saved with history (who, and why)."""
    others = [p for p in others if p.pk != keep.pk]
    if number_clashes(keep, others):
        raise ValueError("Collection numbers clash; sort those out first.")
    names = keep.other_names_list
    moved = 0
    for person in others:
        old_name = person.display_name
        reason = f"Merged collector '{old_name}' into '{keep.display_name}'"
        for spec in Specimen.objects.filter(recorded_by=person):
            spec.recorded_by = keep
            spec._history_user = user
            spec._change_reason = reason
            spec.save()
            moved += 1
        for name in [old_name, *person.other_names_list]:
            if name.lower() != keep.display_name.lower() and name.lower() not in {n.lower() for n in names}:
                names.append(name)
        if person.notes:
            keep.notes = "\n".join(n for n in [keep.notes, f"From '{old_name}': {person.notes}"] if n)
        person._history_user = user
        person._change_reason = reason
        person.delete()
    keep.other_names = "\n".join(names)
    keep._history_user = user
    keep._change_reason = "Merged " + ", ".join(f"'{p.display_name}'" for p in others)
    keep.save()
    return moved


def find_person(value, people=None):
    """People whose name, or one of whose other names, is ``value`` (any case)."""
    value = value.strip().lower()
    people = Person.objects.all() if people is None else people
    return [p for p in people
            if value in {p.display_name.lower(), (p.full_name or "").lower(),
                         *(n.lower() for n in p.other_names_list)}]
