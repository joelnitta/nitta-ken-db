"""Herbarium sheet labels as a PDF.

Labels are in English (the herbarium convention) whatever the reader's language, and show the
currently accepted name (``Determination.current_taxon``). Labels run down two columns of an A4
page, each in a dashed box to cut along; a label is never split across columns or pages.

Text the standard PDF fonts cannot show (Japanese or Chinese names, for example) is set in the
PDF viewer's built-in Japanese or Chinese font, so no font files are needed.
"""

import io
import re
from decimal import Decimal
from xml.sax.saxutils import escape

from django.conf import settings
from django.db.models import Prefetch
from django.http import HttpResponse
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.platypus import BaseDocTemplate, Frame, KeepInFrame, PageTemplate, Paragraph, Spacer, Table, TableStyle

from .models import Determination, Specimen

MAX_LABELS = 5000  # per request: about 5 s and 1 MB; roughly the whole collection in 2026

JAPANESE_FONT = "HeiseiMin-W3"
CHINESE_FONT = "STSong-Light"
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
# Words in a scientific name that are not italicised.
ROMAN_WORDS = {"cf.", "aff.", "vel.", "?", "sp.", "spp.", "var.", "subsp.", "ssp.", "f.", "forma", "×", "x",
               "nothosubsp.", "nothovar."}
# Characters with a close equivalent in the standard fonts.
SUBSTITUTES = str.maketrans({"ʻ": "‘", "ʼ": "’", " ": " "})

PAGE_MARGIN = 8 * mm
COLUMN_WIDTH = (A4[0] - 2 * PAGE_MARGIN) / 2
PADDING = 4 * mm

_fonts_registered = False


def _register_fonts():
    global _fonts_registered
    if not _fonts_registered:
        pdfmetrics.registerFont(UnicodeCIDFont(JAPANESE_FONT))
        pdfmetrics.registerFont(UnicodeCIDFont(CHINESE_FONT))
        _fonts_registered = True


def _encodes(text, encoding):
    try:
        text.encode(encoding)
        return True
    except UnicodeEncodeError:
        return False


def _cjk_font(run):
    """Japanese font for a run of text it can show, else Chinese, so a name keeps one style."""
    if _encodes(run, "cp932"):
        return JAPANESE_FONT
    return CHINESE_FONT if _encodes(run, "gbk") else JAPANESE_FONT


def markup(text):
    """Escape text for a Paragraph, setting runs the standard fonts lack in a CJK font."""
    text = (text or "").translate(SUBSTITUTES)
    out, run, latin = [], "", True

    def flush():
        if run:
            out.append(escape(run) if latin else f'<font name="{_cjk_font(run)}">{escape(run)}</font>')

    for char in text:
        char_latin = _encodes(char, "cp1252")
        if char_latin != latin:
            flush()
            run, latin = "", char_latin
        run += char
    flush()
    return "".join(out)


def italic_name(name):
    """Italicise a scientific name, leaving qualifiers and rank markers upright."""
    words = []
    for word in name.split():
        words.append(markup(word) if word in ROMAN_WORDS else f"<i>{markup(word)}</i>")
    return " ".join(words)


# Photo references in notes ("Images: 2464, 2466", "pic 2288", "no field pic"): not for labels.
_PHOTO_WORD = r"(?:images?|pics?|photos?|imgp?)"
_NUMBERS = r"\d+(?:\s*(?:,|-|–|&|and)\s*\d+)*"
PHOTO_REFERENCE = re.compile(rf"""(?ix)
    (?:^|(?<=[.;,]))\s*
    (?:
        (?:grid\s+|field\s+|specimen\s+)?{_PHOTO_WORD}\s*[:#]?\s*{_NUMBERS}
      | no\s+(?:field\s+)?{_PHOTO_WORD}
      | specimen\s+{_PHOTO_WORD}\s+(?:have\s+(?:the\s+)?wrong\s+labels?|(?:are\s+)?mislabell?ed)
    )
    \s*(?=[.;,]|$)
""")


def without_photo_references(text):
    """Drop photo numbers and photo remarks from a note, tidying the punctuation left behind."""
    text = PHOTO_REFERENCE.sub("", text or "")
    text = re.sub(r"[,;]\s*(?=[.;,]|$)", "", text)  # separator left dangling
    text = re.sub(r"^\s*[.;,]\s*", "", text)        # separator left at the start
    text = re.sub(r"\.\s*\.", ".", text)
    return text.strip()


def sentences(*parts):
    """Join non-empty parts into sentences: 'Tahiti', 'Mt. Aorai' -> 'Tahiti. Mt. Aorai.'"""
    out = []
    for part in parts:
        part = " ".join((part or "").split())
        if part:
            out.append(part if part[-1] in ".!?" else part + ".")
    return " ".join(out)


def format_date(specimen):
    """'22 Jul 2014', 'Jul 2014', '2014', or the date as written."""
    if not specimen.year:
        return specimen.verbatim_event_date
    month = MONTHS[specimen.month - 1] if specimen.month and 1 <= specimen.month <= 12 else ""
    day = str(specimen.day) if month and specimen.day else ""
    return " ".join(p for p in [day, month, str(specimen.year)] if p)


def _degrees(value):
    value = abs(Decimal(value)).normalize()
    return format(value, "f")


def format_coordinates(specimen):
    lat, lon = specimen.decimal_latitude, specimen.decimal_longitude
    if lat is not None and lon is not None:
        return f"{_degrees(lat)}° {'S' if lat < 0 else 'N'}, {_degrees(lon)}° {'W' if lon < 0 else 'E'}"
    return specimen.verbatim_coordinates


def format_elevation(specimen):
    if specimen.elevation_m is None:
        return ""
    out = f"{specimen.elevation_m} m"
    if specimen.elevation_uncertainty_m:
        out += f" (± {specimen.elevation_uncertainty_m} m)"
    return out


def label_parts(specimen):
    """The text of one label, as plain strings (no markup)."""
    det = specimen.current_determination
    taxon = det.current_taxon if det else None
    determiner = ""
    if det and det.identified_by:
        determiner = "Det. " + ", ".join(p for p in [det.identified_by, det.date_identified] if p)
        if det.method:
            determiner += f" ({det.method})"

    number = f"{specimen.record_number}{specimen.subcollection}" or "s.n."
    collector = " ".join(p for p in [specimen.recorded_by.display_name if specimen.recorded_by else "", number] if p)
    if specimen.other_collectors:
        collector += f", with {specimen.other_collectors}"

    place = ", ".join(p for p in [specimen.state_province, specimen.county] if p)
    position = "; ".join(p for p in [format_coordinates(specimen), f"elev. {format_elevation(specimen)}"
                                     if specimen.elevation_m is not None else ""] if p)
    extra = []
    genomic_ids = sorted(d.genomic_id for d in specimen.dna_extractions.all())
    if genomic_ids:
        extra.append("DNA: " + ", ".join(genomic_ids))
    if specimen.herbaria:
        extra.append("Herbaria: " + specimen.herbaria)

    return {
        "title": f"Plants of {specimen.country}".upper() if specimen.country else "PLANTS",
        "family": taxon.family if taxon else "",
        "name": det.display_name if det else "",
        "scientific": taxon is not None,
        "authorship": taxon.authorship if taxon and not det.hybrid_formula else "",
        "determiner": determiner,
        "locality": sentences(place, specimen.locality, specimen.site),
        "position": position[:1].upper() + position[1:],
        "description": sentences(specimen.habit, "Gametophyte" if specimen.life_stage == "gametophyte" else "",
                                 without_photo_references(specimen.field_notes)),
        "notes": sentences(without_photo_references(specimen.notes)),
        "collector": collector,
        "date": format_date(specimen),
        "extra": " · ".join(extra),
        "institution": getattr(settings, "LABEL_INSTITUTION", ""),
    }


def _styles():
    base = ParagraphStyle("label", fontName="Times-Roman", fontSize=9, leading=11)
    return {
        "title": ParagraphStyle("title", base, fontName="Times-Bold", fontSize=10, leading=12, alignment=TA_CENTER),
        "family": ParagraphStyle("family", base, alignment=TA_RIGHT, spaceBefore=2),
        "name": ParagraphStyle("name", base, fontSize=11, leading=13),
        "small": ParagraphStyle("small", base, fontSize=8, leading=10),
        "body": ParagraphStyle("body", base, spaceBefore=2),
        "collector": ParagraphStyle("collector", base, fontName="Times-Bold"),
        "date": ParagraphStyle("date", base, alignment=TA_RIGHT),
        "extra": ParagraphStyle("extra", base, fontSize=7.5, leading=9, textColor=colors.HexColor("#444444"),
                                spaceBefore=2),
        "institution": ParagraphStyle("institution", base, fontSize=7.5, leading=9, alignment=TA_CENTER,
                                      spaceBefore=3),
    }


def label_flowable(specimen, styles, max_height):
    p = label_parts(specimen)
    inner = COLUMN_WIDTH - 2 * PADDING
    content = [Paragraph(markup(p["title"]), styles["title"])]
    if p["family"]:
        content.append(Paragraph(markup(p["family"]), styles["family"]))
    if p["name"]:
        name = italic_name(p["name"]) if p["scientific"] else markup(p["name"])
        if p["authorship"]:
            name += " " + markup(p["authorship"])
        content.append(Paragraph(f"<b>{name}</b>", styles["name"]))
    if p["determiner"]:
        content.append(Paragraph(markup(p["determiner"]), styles["small"]))
    content.append(Spacer(1, 2 * mm))
    for key in ("locality", "position", "description", "notes"):
        if p[key]:
            content.append(Paragraph(markup(p[key]), styles["body"]))
    content.append(Spacer(1, 2 * mm))
    signature = Table([[Paragraph(markup(p["collector"]), styles["collector"]),
                        Paragraph(markup(p["date"]), styles["date"])]],
                      colWidths=[inner * 0.68, inner * 0.32])
    signature.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "BOTTOM"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                                   ("RIGHTPADDING", (0, 0), (-1, -1), 0), ("TOPPADDING", (0, 0), (-1, -1), 0),
                                   ("BOTTOMPADDING", (0, 0), (-1, -1), 0)]))
    content.append(signature)
    if p["extra"]:
        content.append(Paragraph(markup(p["extra"]), styles["extra"]))
    if p["institution"]:
        content.append(Paragraph(markup(p["institution"]), styles["institution"]))

    box = Table([[content]], colWidths=[COLUMN_WIDTH])
    box.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 0.3, colors.HexColor("#999999"), None, (2, 2)),
        ("LEFTPADDING", (0, 0), (-1, -1), PADDING), ("RIGHTPADDING", (0, 0), (-1, -1), PADDING),
        ("TOPPADDING", (0, 0), (-1, -1), PADDING), ("BOTTOMPADDING", (0, 0), (-1, -1), PADDING),
    ]))
    # A box cannot split, so a label that does not fit moves to the next column. One taller
    # than a whole column (very long notes) is scaled down to fit.
    if box.wrap(COLUMN_WIDTH, max_height)[1] > max_height:
        return KeepInFrame(COLUMN_WIDTH, max_height, [box], mode="shrink")
    return box


def label_queryset(queryset):
    """Specimens in field-book order, with what the labels need."""
    # Start afresh from the ids: the caller's queryset may carry its own prefetches and annotations.
    return (
        Specimen.objects.filter(pk__in=queryset.values("pk")).select_related("recorded_by")
        .prefetch_related(Prefetch("determinations", queryset=Determination.objects.select_related("taxon__accepted")),
                          "dna_extractions")
        .order_by("recorded_by__last_name", "recorded_by__full_name", "record_number_sort", "record_number",
                  "subcollection", "pk")
    )


def labels_pdf(specimens):
    """PDF bytes with one label per specimen."""
    _register_fonts()
    buffer = io.BytesIO()
    height = A4[1] - 2 * PAGE_MARGIN
    frames = [Frame(PAGE_MARGIN + i * COLUMN_WIDTH, PAGE_MARGIN, COLUMN_WIDTH, height, id=f"col{i}",
                    leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0) for i in range(2)]
    doc = BaseDocTemplate(buffer, pagesize=A4, title="Herbarium labels", creator="nitta-ken-db",
                          pageTemplates=[PageTemplate(id="labels", frames=frames)])
    styles = _styles()
    story = [label_flowable(s, styles, height) for s in specimens]
    if not story:
        story = [Paragraph("No specimens selected.", styles["body"])]
    doc.build(story)
    return buffer.getvalue()


def labels_filename(specimens):
    specimens = list(specimens)
    if len(specimens) == 1 and specimens[0].label:
        return f"label-{specimens[0].label.replace(' ', '_')}.pdf"
    return "labels.pdf"


def labels_response(queryset):
    """The labels for a queryset as an inline PDF (opens in the browser, ready to print)."""
    specimens = list(label_queryset(queryset))
    response = HttpResponse(labels_pdf(specimens), content_type="application/pdf")
    response["Content-Disposition"] = f'inline; filename="{labels_filename(specimens)}"'
    return response
