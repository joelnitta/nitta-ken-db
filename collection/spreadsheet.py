"""Blank spreadsheet templates for bulk data entry (see resources.py for the checks on import)."""

import csv
import io

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from django.utils.translation import gettext as _
from openpyxl.worksheet.datavalidation import DataValidation

from .models import Person, Specimen

HEADER_FILL = PatternFill("solid", fgColor="E8F3ED")
REQUIRED_FILL = PatternFill("solid", fgColor="B7DCC6")


def template_csv(columns):
    out = io.StringIO()
    csv.writer(out).writerow([c for c, _ in columns])
    return out.getvalue().encode("utf-8-sig")  # BOM: Excel then opens UTF-8 (e.g. Japanese) correctly


def template_xlsx(columns, kind, required=()):
    """Workbook: a data sheet with the headers, a Help sheet, and lists to choose from.

    Column names stay in English in every language; the help texts are translated.
    """
    wb = Workbook()
    data = wb.active
    data.title = kind
    data.append([c for c, _ in columns])
    for i, (name, _help) in enumerate(columns, start=1):
        cell = data.cell(row=1, column=i)
        cell.font = Font(bold=True)
        cell.fill = REQUIRED_FILL if name in required else HEADER_FILL
        data.column_dimensions[cell.column_letter].width = max(12, len(name) + 4)
    data.freeze_panes = "A2"

    help_sheet = wb.create_sheet(_("Help")[:31])
    help_sheet.append([_("column"), _("what to enter")])
    for cell in help_sheet[1]:
        cell.font = Font(bold=True)
    help_sheet.append(["", _("Fill in one row per record on the first sheet, then use Import in data entry. Nothing "
                             "is saved until you have seen a preview and confirmed it. Dark green columns are required.")])
    for name, help_text in columns:
        help_sheet.append([name, str(help_text)])
    help_sheet.column_dimensions["A"].width = 24
    help_sheet.column_dimensions["B"].width = 110
    for row in help_sheet.iter_rows(min_row=2):
        row[1].alignment = Alignment(wrap_text=True, vertical="top")

    names = [c for c, _ in columns]
    if "collector" in names:
        lists = wb.create_sheet(_("People")[:31])
        lists.append([_("People (use one of these names as collector)")])
        lists["A1"].font = Font(bold=True)
        people = sorted({p.display_name for p in Person.objects.all()})
        for person in people:
            lists.append([person])
        lists.column_dimensions["A"].width = 40
        _list_validation(data, names.index("collector") + 1, f"='{lists.title}'!$A$2:$A${len(people) + 1}",
                         strict=False)
    if "life_stage" in names:
        _list_validation(data, names.index("life_stage") + 1,
                         '"' + ",".join(v for v, _ in Specimen.LIFE_STAGES) + '"')
    if "keep_name" in names:
        _list_validation(data, names.index("keep_name") + 1, '"yes"')
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def _list_validation(sheet, column, formula, strict=True):
    letter = sheet.cell(row=1, column=column).column_letter
    dv = DataValidation(type="list", formula1=formula, allow_blank=True, showErrorMessage=strict)
    dv.add(f"{letter}2:{letter}5000")
    sheet.add_data_validation(dv)
