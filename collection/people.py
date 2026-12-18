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


ET_AL = "等"  # Chinese "and others"


def split_names(full_name, known_pairs=None):
    """The people named in a Chinese collector entry such as '吴磊 欧阳海波' or '张代贵等':
    (first person, [others]). '等' at the end becomes its own item in the others.
    ``known_pairs`` maps a run-together entry to its people ('金方张华' -> ['金方', '张华'])."""
    names = full_name.split()
    et_al = bool(names) and names[-1].endswith(ET_AL) and names[-1] != ET_AL
    if et_al:
        names[-1] = names[-1][:-1]
    expanded = []
    for name in names:
        expanded.extend((known_pairs or {}).get(name, [name]))
    others = expanded[1:] + ([ET_AL] if et_al else [])
    return expanded[0], others


@transaction.atomic
def split_person(person, user, known_pairs=None):
    """Make the first name of a multi-person entry the collector (an existing person with that
    exact name, or a new one) and add the rest to each specimen's other collectors; then delete
    the entry. Specimens are saved with history."""
    first, others = split_names(person.full_name, known_pairs)
    if not others:
        return None
    target = Person.objects.filter(full_name=first).exclude(pk=person.pk).first()
    if target is None:
        target = Person(full_name=first, entered_by=user)
        target._history_user = user
        target._change_reason = f"Split from collector '{person.full_name}'"
        target.save()
    if number_clashes(target, [person]):
        raise ValueError(f"Collection numbers clash between '{person.full_name}' and '{first}'.")
    reason = f"Split collector '{person.full_name}' into '{first}' and other collectors"
    for spec in Specimen.objects.filter(recorded_by=person):
        spec.recorded_by = target
        spec.other_collectors = ", ".join(x for x in [", ".join(others), spec.other_collectors] if x)
        spec._history_user = user
        spec._change_reason = reason
        spec.save()
    person._history_user = user
    person._change_reason = reason
    person.delete()
    return target
