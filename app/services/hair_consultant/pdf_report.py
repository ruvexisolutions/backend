"""Editorial Cream & Espresso PDF generator for Barber-Ready Haircut Specification Reports."""

from __future__ import annotations

from io import BytesIO
from typing import Any, Dict, List, Optional

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Image as RLImage, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

ESPRESSO = colors.HexColor("#241710")
ROAST = colors.HexColor("#36251D")
CREAM = colors.HexColor("#F2E7D5")
SOFT_IVORY = colors.HexColor("#FBF8F2")
SAND = colors.HexColor("#E8D8C4")
BORDER = colors.HexColor("#D9C8B3")
BRONZE = colors.HexColor("#A97843")
MUTED = colors.HexColor("#756257")


def _safe_para(text: str, style: ParagraphStyle) -> Paragraph:
    escaped = (
        str(text or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )
    return Paragraph(escaped, style)


def build_barber_report_pdf(
    *,
    report: Dict[str, Any],
    front_preview_bytes: Optional[bytes] = None,
    side_preview_bytes: Optional[bytes] = None,
) -> bytes:
    """Generates a print-ready A4 PDF showing full haircut specifications & reference previews."""
    buf = BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=16 * mm,
        rightMargin=16 * mm,
        topMargin=14 * mm,
        bottomMargin=14 * mm,
        title=f"Barber Report — {report.get('hairstyleName', 'Selected Hairstyle')}",
    )

    styles = getSampleStyleSheet()
    s_badge = ParagraphStyle("Badge", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=10, textColor=CREAM, leading=13, alignment=1)
    s_title = ParagraphStyle("Title", parent=styles["Title"], fontName="Times-Bold", fontSize=22, textColor=ESPRESSO, leading=26, alignment=0, spaceAfter=4)
    s_sub = ParagraphStyle("Sub", parent=styles["Normal"], fontName="Helvetica", fontSize=9.5, textColor=MUTED, leading=13)
    s_h = ParagraphStyle("H", parent=styles["Heading3"], fontName="Times-Bold", fontSize=12.5, textColor=ESPRESSO, spaceBefore=10, spaceAfter=4)
    s_body = ParagraphStyle("Body", parent=styles["Normal"], fontName="Helvetica", fontSize=9.5, textColor=ROAST, leading=13.5)
    s_note = ParagraphStyle("Note", parent=styles["Normal"], fontName="Helvetica-Oblique", fontSize=8.5, textColor=MUTED, leading=12)

    story: List[Any] = []

    # Prominent "SHOW THIS TO YOUR BARBER" banner
    banner = Table([[Paragraph("SHOW THIS TO YOUR BARBER  ·  HAIRCUT SPECIFICATION REPORT", s_badge)]], colWidths=[178 * mm])
    banner.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), ESPRESSO),
                ("TOPPADDING", (0, 0), (-1, -1), 9),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 9),
                ("LINEBELOW", (0, 0), (-1, -1), 2.5, BRONZE),
            ]
        )
    )
    story.append(banner)
    story.append(Spacer(1, 10))

    story.append(_safe_para(str(report.get("hairstyleName") or "Selected Hairstyle"), s_title))
    meta_parts = []
    if report.get("suitabilityScore"):
        meta_parts.append(f"Suitability Score: {report['suitabilityScore']}/100")
    if report.get("generatedAtLabel"):
        meta_parts.append(f"Prepared: {report['generatedAtLabel']}")
    meta_parts.append("RUVEXI AI Personal Hairstyle Consultant")
    story.append(_safe_para("  ·  ".join(meta_parts), s_sub))
    story.append(Spacer(1, 10))

    # Optional Reference Preview Images
    imgs = []
    for label, img_bytes in (("FRONT-VIEW AI REFERENCE", front_preview_bytes), ("SIDE-VIEW AI REFERENCE", side_preview_bytes)):
        if img_bytes:
            try:
                rl_img = RLImage(BytesIO(img_bytes), width=76 * mm, height=76 * mm, kind="proportional")
                imgs.append([Paragraph(label, ParagraphStyle("Lbl", fontName="Helvetica-Bold", fontSize=8, textColor=BRONZE, alignment=1)), rl_img])
            except Exception:
                pass
    if imgs:
        cols = len(imgs)
        tbl_data = [
            [i[0] for i in imgs],
            [i[1] for i in imgs],
        ]
        img_tbl = Table(tbl_data, colWidths=[88 * mm] * cols)
        img_tbl.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, -1), SOFT_IVORY),
                    ("BOX", (0, 0), (-1, -1), 0.75, BORDER),
                    ("INNERGRID", (0, 0), (-1, -1), 0.5, BORDER),
                    ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("TOPPADDING", (0, 0), (-1, -1), 6),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                ]
            )
        )
        story.append(img_tbl)
        story.append(Spacer(1, 8))

    # Haircut Specification Grid
    story.append(_safe_para("Recommended Cut Specifications", s_h))
    specs = [
        ("Fade Type", str(report.get("fadeType") or "As recommended")),
        ("Recommended Top Length", str(report.get("recommendedTopLength") or "Confirm in chair")),
        ("Recommended Side Length", str(report.get("recommendedSideLength") or "Confirm in chair")),
        ("Texture & Direction", str(report.get("textureAndDirection") or "Follow natural growth")),
        ("Fringe Instructions", str(report.get("fringeInstructions") or "Natural finish")),
        ("Beard Compatibility", str(report.get("beardCompatibility") or "Keep current")),
    ]
    spec_rows = [
        [
            _safe_para(k, ParagraphStyle("SK", fontName="Helvetica-Bold", fontSize=9, textColor=MUTED)),
            _safe_para(v, s_body),
        ]
        for k, v in specs
    ]
    spec_tbl = Table(spec_rows, colWidths=[56 * mm, 122 * mm])
    spec_tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (0, -1), SAND),
                ("BACKGROUND", (1, 0), (1, -1), SOFT_IVORY),
                ("BOX", (0, 0), (-1, -1), 0.75, BORDER),
                ("INNERGRID", (0, 0), (-1, -1), 0.5, BORDER),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ("LEFTPADDING", (0, 0), (-1, -1), 8),
                ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ]
        )
    )
    story.append(spec_tbl)

    # Barber Cutting Instructions
    cutting = report.get("barberCuttingInstructions") or []
    if cutting:
        story.append(_safe_para("Barber Cutting Instructions", s_h))
        for idx, step in enumerate(cutting, 1):
            story.append(_safe_para(f"{idx}. {step}", s_body))

    # Daily Styling & Products
    styling = report.get("dailyStylingInstructions") or []
    if styling:
        story.append(_safe_para("Daily Styling Instructions", s_h))
        for idx, step in enumerate(styling, 1):
            story.append(_safe_para(f"{idx}. {step}", s_body))

    products = report.get("suggestedProducts") or []
    if products:
        story.append(_safe_para("Suggested Styling Products", s_h))
        story.append(_safe_para("  •  ".join(str(p) for p in products), s_body))

    if report.get("maintenanceNotes"):
        story.append(_safe_para("Maintenance Schedule", s_h))
        story.append(_safe_para(str(report["maintenanceNotes"]), s_body))

    story.append(Spacer(1, 10))
    disclaimer = str(
        report.get("measurementsDisclaimer")
        or "Recommended lengths and fade notes are styling guidance only — not exact measured dimensions. "
           "Your barber should adjust lengths to suit your natural crown, hair density, and growth pattern. "
           "AI-generated reference images are illustrative previews only."
    )
    story.append(_safe_para(disclaimer, s_note))

    doc.build(story)
    return buf.getvalue()
