# assessments/pptx_export.py
"""
PowerPoint summary of one assessment. Deliberately Django-free: the view
assembles plain dicts and this module only draws slides, so it can be
tested without a database.
"""
from __future__ import annotations

import io

from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE, XL_LABEL_POSITION
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.util import Emu, Inches, Pt

RED = RGBColor(0xC8, 0x10, 0x2E)
DARK = RGBColor(0x8E, 0x0B, 0x21)
INK = RGBColor(0x22, 0x22, 0x22)
MUTED = RGBColor(0x66, 0x66, 0x66)
LIGHT = RGBColor(0xF7, 0xF7, 0xF8)
WHITE = RGBColor(0xFF, 0xFF, 0xFF)

RATINGS = ["Very High", "High", "Medium", "Minor", "Low"]
RATING_RGB = {
    "Very High": RGBColor(0xC8, 0x10, 0x2E),
    "High": RGBColor(0xE5, 0x73, 0x73),
    "Medium": RGBColor(0xFF, 0xD5, 0x4F),
    "Minor": RGBColor(0x81, 0xD4, 0xFA),
    "Low": RGBColor(0xA5, 0xD6, 0xA7),
}
RATING_TEXT = {"Very High": WHITE}  # everything else uses dark text


def _trunc(text, n):
    text = (text or "").strip()
    if len(text) <= n:
        return text
    return text[:n].rsplit(" ", 1)[0].rstrip(",;:- ") + "…"


def _text(slide, x, y, w, h, text, size=14, bold=False, color=INK, align=PP_ALIGN.LEFT, anchor=MSO_ANCHOR.TOP):
    box = slide.shapes.add_textbox(x, y, w, h)
    tf = box.text_frame
    tf.word_wrap = True
    tf.vertical_anchor = anchor
    tf.margin_left = tf.margin_right = Inches(0.05)
    p = tf.paragraphs[0]
    p.alignment = align
    run = p.add_run()
    run.text = text
    run.font.size = Pt(size)
    run.font.bold = bold
    run.font.color.rgb = color
    run.font.name = "Calibri"
    return box


def _rect(slide, x, y, w, h, fill, line=None):
    shp = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, x, y, w, h)
    shp.fill.solid()
    shp.fill.fore_color.rgb = fill
    if line is None:
        shp.line.fill.background()
    else:
        shp.line.color.rgb = line
    shp.shadow.inherit = False
    return shp


def _content_slide(prs, title):
    """Blank slide with the CipherSix header band and a title."""
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    _rect(slide, 0, 0, prs.slide_width, Inches(0.12), RED)
    _text(slide, Inches(0.6), Inches(0.35), Inches(12), Inches(0.8), title, size=30, bold=True, color=DARK)
    _text(slide, Inches(0.6), Inches(7.05), Inches(8), Inches(0.3), "CipherSix | HECVAT vendor security assessment", size=10, color=MUTED)
    return slide


def _bullets(slide, x, y, w, h, items, size=16):
    box = slide.shapes.add_textbox(x, y, w, h)
    tf = box.text_frame
    tf.word_wrap = True
    for i, item in enumerate(items):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.space_after = Pt(10)
        run = p.add_run()
        run.text = "•  " + item
        run.font.size = Pt(size)
        run.font.color.rgb = INK
        run.font.name = "Calibri"


def _kpi(slide, x, y, w, h, value, label):
    _rect(slide, x, y, w, h, LIGHT, line=RGBColor(0xDD, 0xDD, 0xDD))
    _rect(slide, x, y, w, Inches(0.07), RED)
    _text(slide, x, y + Inches(0.25), w, Inches(0.9), str(value), size=40, bold=True, color=DARK, align=PP_ALIGN.CENTER)
    _text(slide, x, y + Inches(1.2), w, Inches(0.5), label, size=13, color=MUTED, align=PP_ALIGN.CENTER)


def _style_cell(cell, text, size=11, bold=False, color=INK, fill=None, align=PP_ALIGN.LEFT):
    cell.text = ""
    tf = cell.text_frame
    tf.word_wrap = True
    p = tf.paragraphs[0]
    p.alignment = align
    run = p.add_run()
    run.text = text
    run.font.size = Pt(size)
    run.font.bold = bold
    run.font.color.rgb = color
    run.font.name = "Calibri"
    cell.vertical_anchor = MSO_ANCHOR.MIDDLE
    cell.margin_left = cell.margin_right = Inches(0.06)
    cell.margin_top = cell.margin_bottom = Inches(0.03)
    if fill is not None:
        cell.fill.solid()
        cell.fill.fore_color.rgb = fill


def _bar_chart(slide, x, y, w, h, categories, values, colors=None, horizontal=False):
    data = CategoryChartData()
    data.categories = categories
    data.add_series("Count", values)
    kind = XL_CHART_TYPE.BAR_CLUSTERED if horizontal else XL_CHART_TYPE.COLUMN_CLUSTERED
    gf = slide.shapes.add_chart(kind, x, y, w, h, data)
    chart = gf.chart
    chart.has_legend = False
    chart.has_title = False
    plot = chart.plots[0]
    plot.gap_width = 60
    plot.has_data_labels = True
    plot.data_labels.font.size = Pt(14)
    plot.data_labels.font.bold = True
    plot.data_labels.position = XL_LABEL_POSITION.OUTSIDE_END
    plot.data_labels.number_format = "0"
    plot.data_labels.number_format_is_linked = False
    chart.value_axis.visible = False
    chart.value_axis.has_major_gridlines = False
    chart.value_axis.minimum_scale = 0
    chart.value_axis.maximum_scale = max(values + [1]) * 1.25
    chart.category_axis.tick_labels.font.size = Pt(13)
    chart.category_axis.format.line.color.rgb = RGBColor(0xBB, 0xBB, 0xBB)
    if horizontal:
        chart.category_axis.reverse_order = True
    series = plot.series[0]
    for i in range(len(categories)):
        pt = series.points[i]
        pt.format.fill.solid()
        pt.format.fill.fore_color.rgb = (colors[i] if colors else RED)
    return chart


def build_assessment_pptx(vendor_name, date_str, stats, risks, open_cqs, answered_cqs) -> bytes:
    """
    stats: dict with questions, compliant, gaps
    risks: list of dicts (already sorted most severe first) with keys
           ref, question_ids, description, rating, category, confidence_level,
           confidence_score, treatment
    """
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    W, H = prs.slide_width, prs.slide_height

    counts = {r: 0 for r in RATINGS}
    for r in risks:
        if r["rating"] in counts:
            counts[r["rating"]] += 1
    urgent = counts["Very High"] + counts["High"]
    highest = next((r for r in RATINGS if counts[r]), "None")

    # ---- 1. title ----
    s = prs.slides.add_slide(prs.slide_layouts[6])
    _rect(s, 0, 0, W, H, DARK)
    _rect(s, 0, Inches(5.2), W, Inches(0.06), RED)
    _text(s, Inches(0.8), Inches(0.6), Inches(6), Inches(0.5), "CipherSix", size=22, bold=True, color=WHITE)
    _text(s, Inches(0.8), Inches(2.2), Inches(11.5), Inches(1.2), "Vendor Security Risk Assessment", size=44, bold=True, color=WHITE)
    _text(s, Inches(0.8), Inches(3.4), Inches(11.5), Inches(0.8), vendor_name, size=30, color=RGBColor(0xF4, 0xC7, 0xCF))
    _text(s, Inches(0.8), Inches(5.5), Inches(11.5), Inches(0.5), f"Prepared by CipherSix for Murdoch University  |  {date_str}", size=16, color=WHITE)
    _text(s, Inches(0.8), Inches(6.0), Inches(11.5), Inches(0.5), "Based on HECVAT v4.16 and Murdoch University's ICT security policies. DRAFT: requires analyst review.", size=13, color=RGBColor(0xF4, 0xC7, 0xCF))

    # ---- 2. executive summary ----
    s = _content_slide(prs, "Executive summary")
    kw, kh, gap = Inches(2.8), Inches(1.9), Inches(0.3)
    x0 = Inches(0.6)
    tiles = [
        (stats["questions"], "Questions assessed"),
        (stats["compliant"], "Compliant"),
        (stats["gaps"], "Gaps found"),
        (len(risks), "Risks drafted"),
    ]
    for i, (v, lbl) in enumerate(tiles):
        _kpi(s, x0 + i * (kw + gap), Inches(1.5), kw, kh, v, lbl)
    headline = (
        f"{urgent} risk{'s' if urgent != 1 else ''} rated High or Very High need priority review."
        if urgent else "No risks rated High or Very High."
    )
    _bullets(s, Inches(0.6), Inches(3.9), Inches(12), Inches(3), [
        headline,
        f"Highest rating in this assessment: {highest}.",
        f"{open_cqs} clarifying question{'s' if open_cqs != 1 else ''} still open with the vendor; {answered_cqs} answered.",
        "Ratings use Murdoch's Impact × Likelihood matrix; all risks are AI-drafted and need analyst sign-off.",
    ], size=18)

    # ---- 3. risk profile ----
    s = _content_slide(prs, "Risk profile")
    _bar_chart(s, Inches(0.6), Inches(1.4), Inches(7.4), Inches(5.3), RATINGS, [counts[r] for r in RATINGS], [RATING_RGB[r] for r in RATINGS])
    total = max(len(risks), 1)
    _bullets(s, Inches(8.4), Inches(1.7), Inches(4.4), Inches(4.5), [
        f"{len(risks)} risks drafted in total.",
        f"{round(100 * urgent / total)}% are High or Very High.",
        f"{round(100 * (counts['Medium']) / total)}% are Medium.",
        f"{round(100 * (counts['Minor'] + counts['Low']) / total)}% are Minor or Low.",
    ], size=18)

    # ---- 4. top risks table ----
    s = _content_slide(prs, "Highest-priority risks")
    top = risks[:7]
    if not top:
        _text(s, Inches(0.6), Inches(1.6), Inches(12), Inches(1), "No risks have been drafted for this assessment yet.", size=18, color=MUTED)
    else:
        cols = ["Ref", "Question", "Risk", "Rating", "Confidence", "Treatment"]
        widths = [0.7, 1.4, 5.4, 1.4, 2.0, 1.3]
        rows = len(top) + 1
        tbl = s.shapes.add_table(rows, len(cols), Inches(0.6), Inches(1.35), Inches(sum(widths)), Inches(0.62 * rows)).table
        for i, wd in enumerate(widths):
            tbl.columns[i].width = Inches(wd)
        for c, name in enumerate(cols):
            _style_cell(tbl.cell(0, c), name, size=14, bold=True, color=WHITE, fill=DARK)
        for r_i, r in enumerate(top, 1):
            band = WHITE if r_i % 2 else LIGHT
            _style_cell(tbl.cell(r_i, 0), r["ref"], size=13, fill=band)
            _style_cell(tbl.cell(r_i, 1), ", ".join(r["question_ids"]) or "—", size=13, fill=band)
            _style_cell(tbl.cell(r_i, 2), _trunc(r["description"], 95), size=13, fill=band)
            _style_cell(tbl.cell(r_i, 3), r["rating"], size=13, bold=True, color=RATING_TEXT.get(r["rating"], INK),
                        fill=RATING_RGB.get(r["rating"], band), align=PP_ALIGN.CENTER)
            _style_cell(tbl.cell(r_i, 4), f"{r['confidence_level']} ({r['confidence_score']:.2f})", size=13, fill=band)
            _style_cell(tbl.cell(r_i, 5), r["treatment"] or "—", size=13, fill=band)
        if len(risks) > len(top):
            _text(s, Inches(0.6), Inches(6.7), Inches(12), Inches(0.3),
                  f"Showing the {len(top)} most severe of {len(risks)} risks. The full register is in the Word report.", size=12, color=MUTED)

    # ---- 5. where the risk sits ----
    s = _content_slide(prs, "Where the risk sits")
    cat_counts = {}
    for r in risks:
        cat_counts[r["category"]] = cat_counts.get(r["category"], 0) + 1
    cats = sorted(cat_counts, key=lambda k: -cat_counts[k])
    _text(s, Inches(0.6), Inches(1.3), Inches(6), Inches(0.4), "Risks by category", size=16, bold=True, color=INK)
    if cats:
        _bar_chart(s, Inches(0.6), Inches(1.7), Inches(6.4), Inches(5.0), cats, [cat_counts[c] for c in cats], horizontal=True)
    conf = {"High": 0, "Medium": 0, "Low": 0}
    for r in risks:
        if r["confidence_level"] in conf:
            conf[r["confidence_level"]] += 1
    _text(s, Inches(7.4), Inches(1.3), Inches(5.4), Inches(0.4), "Confidence in the drafted risks", size=16, bold=True, color=INK)
    _bar_chart(s, Inches(7.4), Inches(1.7), Inches(5.4), Inches(3.4), list(conf), list(conf.values()),
               [RGBColor(0x2E, 0x7D, 0x32), RGBColor(0xFF, 0xB3, 0x00), RGBColor(0x9E, 0x9E, 0x9E)])
    _text(s, Inches(7.4), Inches(5.3), Inches(5.4), Inches(1.4),
          "Confidence is a rule-based indicator of how sure we are the gap is real (High ≥ 0.70, Medium ≥ 0.40). It is not a statistical probability.",
          size=12, color=MUTED)

    # ---- 6. next steps ----
    s = _content_slide(prs, "Recommended next steps")
    steps = []
    if urgent:
        steps.append(f"Review the {urgent} High / Very High risk{'s' if urgent != 1 else ''} first and confirm treatment decisions.")
    if open_cqs:
        steps.append(f"Send the {open_cqs} open clarifying question{'s' if open_cqs != 1 else ''} to the vendor (Word export) and record answers.")
    steps += [
        "Re-run drafting for any risk whose clarifying answer changes the picture.",
        "Have an analyst approve, adjust or reject each drafted risk before the report is relied on.",
        "File the final Word report with the vendor's assessment record.",
    ]
    _bullets(s, Inches(0.6), Inches(1.5), Inches(12), Inches(5), steps, size=20)

    # ---- 7. method ----
    s = _content_slide(prs, "How this assessment was produced")
    _bullets(s, Inches(0.6), Inches(1.5), Inches(12), Inches(5), [
        "The vendor's completed HECVAT is parsed and searched locally; no vendor data leaves the machine.",
        "A locally hosted AI model judges each question against the vendor's evidence and Murdoch's ICT policies.",
        "Gaps become draft risks, scored by Murdoch's Impact × Likelihood matrix.",
        "Ambiguous answers trigger clarifying questions; answers are fed back into risk drafting.",
        "Drafts are decision support, not decisions: an analyst reviews every risk.",
    ], size=19)

    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()