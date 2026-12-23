"""PDF output: student certificates and proctor exam reports (reportlab, no other dependencies).

The built-in PDF fonts only cover Latin text, so other scripts are replaced with '?'.
"""
from __future__ import annotations

import io
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

TEAL, NAVY, GREY = colors.HexColor("#0f766e"), colors.HexColor("#172033"), colors.HexColor("#5b6577")


def _t(s) -> str:
    """Latin-1 safe text (built-in PDF fonts cannot draw other scripts)."""
    return str(s if s is not None else "").encode("latin-1", "replace").decode("latin-1")


def band(score: int) -> str:
    return "with Distinction" if score >= 85 else "with Merit" if score >= 70 else ""


def certificate_pdf(*, name, reg_no, section, exam_title, score, issued, code, verify_url, issuer="Interview Answer Evaluator") -> bytes:
    buf = io.BytesIO()
    w, h = landscape(A4)
    c = canvas.Canvas(buf, pagesize=(w, h))
    c.setTitle(_t(f"Certificate - {name}"))
    c.setStrokeColor(TEAL); c.setLineWidth(6); c.rect(12 * mm, 12 * mm, w - 24 * mm, h - 24 * mm)
    c.setStrokeColor(NAVY); c.setLineWidth(1.2); c.rect(18 * mm, 18 * mm, w - 36 * mm, h - 36 * mm)
    c.setFillColor(TEAL); c.setFont("Helvetica-Bold", 14); c.drawCentredString(w / 2, h - 42 * mm, _t(issuer.upper()))
    c.setFillColor(NAVY); c.setFont("Times-Bold", 40); c.drawCentredString(w / 2, h - 62 * mm, "Certificate of Achievement")
    c.setFillColor(GREY); c.setFont("Helvetica", 14); c.drawCentredString(w / 2, h - 80 * mm, "This certifies that")
    c.setFillColor(NAVY); c.setFont("Times-BoldItalic", 34); c.drawCentredString(w / 2, h - 98 * mm, _t(name))
    detail = " | ".join(x for x in (f"Reg. no. {reg_no}" if reg_no else "", f"Section {section}" if section else "") if x)
    if detail:
        c.setFillColor(GREY); c.setFont("Helvetica", 12); c.drawCentredString(w / 2, h - 108 * mm, _t(detail))
    c.setFillColor(NAVY); c.setFont("Helvetica", 15)
    c.drawCentredString(w / 2, h - 124 * mm, "has successfully completed the live interview assessment")
    c.setFont("Helvetica-Bold", 18); c.drawCentredString(w / 2, h - 136 * mm, _t(exam_title))
    c.setFillColor(TEAL); c.setFont("Helvetica-Bold", 22)
    c.drawCentredString(w / 2, h - 152 * mm, _t(f"Score {score}/100 {band(score)}".strip()))
    c.setFillColor(GREY); c.setFont("Helvetica", 10)
    c.drawString(26 * mm, 28 * mm, _t(f"Issued {issued}"))
    c.drawRightString(w - 26 * mm, 33 * mm, _t(f"Verification code: {code}"))
    c.drawRightString(w - 26 * mm, 28 * mm, _t(f"Verify at {verify_url}"))
    c.showPage(); c.save()
    return buf.getvalue()


def exam_report_pdf(*, exam, stats, leaderboard, questions, sections, alerts, generated) -> bytes:
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=16 * mm, rightMargin=16 * mm, topMargin=16 * mm, bottomMargin=16 * mm,
                            title=_t(f"Exam report - {exam['title']}"))
    ss = getSampleStyleSheet()
    h1 = ParagraphStyle("h1", parent=ss["Title"], textColor=NAVY, fontSize=22, alignment=0, spaceAfter=8)
    h2 = ParagraphStyle("h2", parent=ss["Heading2"], textColor=TEAL, fontSize=13, spaceBefore=14, spaceAfter=6)
    small = ParagraphStyle("small", parent=ss["Normal"], textColor=GREY, fontSize=9)
    cell = ParagraphStyle("cell", parent=ss["Normal"], fontSize=9, leading=11)
    P = lambda s, st=cell: Paragraph(escape(_t(s)), st)  # noqa: E731

    def table(rows, widths, head=True):
        t = Table(rows, colWidths=widths, repeatRows=1 if head else 0)
        style = [("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#d9dfe8")), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                 ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f5f7fb")])]
        if head:
            style += [("BACKGROUND", (0, 0), (-1, 0), TEAL), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white)]
        t.setStyle(TableStyle(style))
        return t

    hd = lambda *cols: [Paragraph(f'<font color="white"><b>{escape(c)}</b></font>', cell) for c in cols]  # noqa: E731
    story = [P(exam["title"], h1), P(f"Exam code {exam['code']} | {exam['duration_min']} minutes | {exam['total']} questions | generated {generated}", small),
             Spacer(1, 8)]
    story.append(table([hd("Joined", "Submitted", "Class average", "Flagged for review"),
                        [P(stats["joined"]), P(stats["submitted"]), P(stats["average"] if stats["average"] is not None else "-"), P(stats["flagged"])]],
                       [40 * mm] * 4))
    story.append(P("Leaderboard", h2))
    rows = [hd("#", "Student", "Reg. no.", "Section", "Average", "Answered", "Integrity")]
    for i, p in enumerate(leaderboard, 1):
        rows.append([P(i), P(p["name"]), P(p["reg_no"] or "-"), P(p["section"] or "-"), P(p["average"]),
                     P(f"{p['answered']}/{p['total']}"), P({"low": "Clean", "medium": "Review", "high": "High risk"}[p["risk"]["level"]])])
    story.append(table(rows, [10 * mm, 52 * mm, 28 * mm, 22 * mm, 20 * mm, 22 * mm, 24 * mm]) if len(rows) > 1 else P("No answers were submitted."))
    if questions:
        story.append(P("Questions, hardest first", h2))
        story.append(table([hd("Question", "Average", "Answers")] + [[P(q["question"]), P(q["average"]), P(q["answered"])] for q in questions],
                           [120 * mm, 25 * mm, 25 * mm]))
    if sections:
        story.append(P("By section", h2))
        story.append(table([hd("Section", "Students", "Average")] + [[P(s["section"]), P(s["students"]), P(s["average"])] for s in sections],
                           [60 * mm, 40 * mm, 40 * mm]))
    story.append(P("Answer similarity alerts", h2))
    if alerts:
        story.append(table([hd("Students", "Match", "Questions")] + [[P(f"{a['a']} and {a['b']}"), P(f"{round(a['similarity'] * 100)}%"), P(a["count"])] for a in alerts],
                           [100 * mm, 30 * mm, 40 * mm]))
    else:
        story.append(P("No suspicious matches."))
    story.append(Spacer(1, 10))
    story.append(P("Integrity flags and similarity alerts are hints for a human reviewer, not proof of misconduct.", small))
    doc.build(story)
    return buf.getvalue()
