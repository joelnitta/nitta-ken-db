"""Table sorting that puts missing values last in both directions.

Postgres sorts NULL as larger than any value, so a descending sort (e.g. newest first) would start
with every specimen that has no date; empty strings sort before 'A'. Here each ORDER BY term becomes
"value ASC/DESC NULLS LAST", with empty text treated as NULL.
"""

from django.core.exceptions import FieldDoesNotExist
from django.db.models import CharField, F, TextField, Value
from django.db.models.functions import NullIf
from django_tables2.data import TableQuerysetData


def _output_field(queryset, path):
    if path in queryset.query.annotations:
        return queryset.query.annotations[path].output_field
    model, field = queryset.model, None
    for part in path.split("__"):
        try:
            field = model._meta.get_field(part)
        except FieldDoesNotExist:
            return None
        if field.is_relation and field.related_model:
            model = field.related_model
    if field is not None and field.is_relation:
        return field.target_field
    return field


def blanks_last(queryset):
    terms = []
    for term in queryset.query.order_by:
        if not isinstance(term, str) or term == "?":
            terms.append(term)
            continue
        descending, path = term.startswith("-"), term.lstrip("-")
        path = "id" if path == "pk" else path
        expr = F(path)
        if isinstance(_output_field(queryset, path), (CharField, TextField)):
            expr = NullIf(expr, Value(""))
        terms.append(expr.desc(nulls_last=True) if descending else expr.asc(nulls_last=True))
    # Ties (e.g. many specimens from one country) in a fixed order, so pages never overlap
    # and previous / next on a record follows the list exactly.
    if terms and not any(isinstance(t, str) and t.lstrip("-") in ("pk", "id") for t in queryset.query.order_by):
        terms.append(F("pk").asc())
    return queryset.order_by(*terms) if terms else queryset


class BlanksLastData(TableQuerysetData):
    def order_by(self, aliases):
        super().order_by(aliases)
        self.data = blanks_last(self.data)
