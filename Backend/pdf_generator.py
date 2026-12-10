"""Generate 100% selectable, ATS-parseable vector-text PDF resumes using ReportLab."""

import base64
from html import escape
import io
import re
from typing import Any

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import (
    HRFlowable,
    Image,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)


def _pick_fonts(font_family: str, template_name: str) -> tuple[str, str, str]:
    """Return (regular, bold, italic) standard PDF Type1 font names."""
    fam = (font_family or "").lower()
    if "georgia" in fam or "times" in fam or template_name == "executive_minimalist":
        return ("Times-Roman", "Times-Bold", "Times-Italic")
    return ("Helvetica", "Helvetica-Bold", "Helvetica-Oblique")


def _clean_text(val: Any) -> str:
    if val is None:
        return ""
    return re.sub(r"\s+", " ", str(val)).strip()


def _safe_html(val: Any) -> str:
    return escape(_clean_text(val))


def _decode_photo(photo_data_uri: str | None) -> io.BytesIO | None:
    if not photo_data_uri or not isinstance(photo_data_uri, str):
        return None
    if "," in photo_data_uri:
        photo_data_uri = photo_data_uri.split(",", 1)[1]
    try:
        raw = base64.b64decode(photo_data_uri)
        return io.BytesIO(raw)
    except Exception:
        return None


def _build_story(
    structured: dict[str, Any] | None,
    plain_text: str,
    *,
    template_name: str,
    font_family: str,
    base_pt: float,
    photo_data_uri: str | None,
    usable_width: float,
) -> list:
    regular, bold, italic = _pick_fonts(font_family, template_name)
    is_modern = template_name in ("modern_tech", "photo_modern")
    accent = colors.HexColor("#2563eb") if is_modern else colors.HexColor("#111827")
    muted = colors.HexColor("#4b5563")
    rule_color = colors.HexColor("#2563eb") if is_modern else colors.HexColor("#111827")

    name_align = TA_LEFT if (is_modern or template_name == "photo_professional") else TA_CENTER

    s_name = ParagraphStyle(
        "ResumeName",
        fontName=bold,
        fontSize=base_pt + 7.5,
        leading=base_pt + 10,
        alignment=name_align,
        textColor=colors.HexColor("#09090b"),
        spaceAfter=2,
    )
    s_contact = ParagraphStyle(
        "ResumeContact",
        fontName=regular,
        fontSize=max(base_pt - 1.0, 7.5),
        leading=max(base_pt + 1.5, 10),
        alignment=name_align,
        textColor=muted,
        spaceAfter=4,
    )
    s_sec_hdr = ParagraphStyle(
        "SectionHeader",
        fontName=bold,
        fontSize=base_pt + 0.5,
        leading=base_pt + 3,
        textColor=accent,
        spaceBefore=5,
        spaceAfter=2,
    )
    s_item_title = ParagraphStyle(
        "ItemTitle",
        fontName=bold,
        fontSize=base_pt,
        leading=base_pt + 2.5,
        textColor=colors.HexColor("#111827"),
    )
    s_item_right = ParagraphStyle(
        "ItemRight",
        fontName=regular,
        fontSize=max(base_pt - 0.5, 8.0),
        leading=base_pt + 2.5,
        alignment=TA_RIGHT,
        textColor=muted,
    )
    s_sub = ParagraphStyle(
        "ItemSub",
        fontName=italic,
        fontSize=max(base_pt - 0.5, 8.0),
        leading=base_pt + 2.0,
        textColor=muted,
        spaceAfter=1.5,
    )
    s_body = ParagraphStyle(
        "Body",
        fontName=regular,
        fontSize=max(base_pt - 0.3, 8.0),
        leading=base_pt + 2.6,
        textColor=colors.HexColor("#1f2937"),
        spaceAfter=1.5,
    )
    s_bullet = ParagraphStyle(
        "Bullet",
        fontName=regular,
        fontSize=max(base_pt - 0.3, 8.0),
        leading=base_pt + 2.5,
        leftIndent=11,
        firstLineIndent=-7,
        textColor=colors.HexColor("#1f2937"),
        spaceAfter=1.2,
    )

    story: list = []

    def add_section_header(title: str) -> None:
        story.append(Paragraph(_safe_html(title.upper()), s_sec_hdr))
        story.append(HRFlowable(width="100%", thickness=0.9, color=rule_color, spaceBefore=0, spaceAfter=3.5))

    def add_two_col_row(left_html: str, right_html: str) -> None:
        if right_html.strip():
            tbl = Table(
                [[Paragraph(left_html, s_item_title), Paragraph(right_html, s_item_right)]],
                colWidths=[usable_width * 0.68, usable_width * 0.32],
            )
            tbl.setStyle(
                TableStyle(
                    [
                        ("LEFTPADDING", (0, 0), (-1, -1), 0),
                        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                        ("TOPPADDING", (0, 0), (-1, -1), 1),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
                        ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ]
                )
            )
            story.append(tbl)
        else:
            story.append(Paragraph(left_html, s_item_title))

    if not structured or not isinstance(structured, dict) or not structured.get("personalInfo"):
        # Fallback: parse plain_text cleanly into real vector paragraphs & bullets
        lines = [ln.rstrip() for ln in (plain_text or "").splitlines() if ln.strip()]
        if lines:
            story.append(Paragraph(_safe_html(lines[0]), s_name))
        if len(lines) > 1 and ("@" in lines[1] or "|" in lines[1] or "+" in lines[1]):
            story.append(Paragraph(_safe_html(lines[1]), s_contact))
            body_lines = lines[2:]
        else:
            body_lines = lines[1:]

        for ln in body_lines:
            stripped = ln.strip()
            if stripped.isupper() and 3 <= len(stripped) <= 45:
                add_section_header(stripped)
            elif stripped.startswith(("-", "•", "*")):
                clean_b = stripped.lstrip("-•* ").strip()
                story.append(Paragraph(f"&bull;&nbsp; {_safe_html(clean_b)}", s_bullet))
            else:
                story.append(Paragraph(_safe_html(stripped), s_body))
        return story

    info = structured.get("personalInfo") or {}
    full_name = _clean_text(info.get("fullName")) or "Resume"
    contact_parts = [
        _clean_text(info.get(k))
        for k in ("phone", "email", "location", "linkedinUrl", "portfolioUrl")
        if _clean_text(info.get(k))
    ]
    contact_line = "  |  ".join(contact_parts)

    photo_stream = (
        _decode_photo(photo_data_uri)
        if template_name in ("photo_modern", "photo_professional")
        else None
    )

    if photo_stream:
        img = Image(photo_stream, width=0.82 * inch, height=0.82 * inch)
        header_tbl = Table(
            [[img, [Paragraph(_safe_html(full_name), s_name), Paragraph(_safe_html(contact_line), s_contact)]]],
            colWidths=[0.98 * inch, usable_width - 0.98 * inch],
        )
        header_tbl.setStyle(
            TableStyle(
                [
                    ("LEFTPADDING", (0, 0), (-1, -1), 0),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                    ("TOPPADDING", (0, 0), (-1, -1), 0),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ]
            )
        )
        story.append(header_tbl)
    else:
        story.append(Paragraph(_safe_html(full_name), s_name))
        if _clean_text(info.get("jobTitle")):
            story.append(Paragraph(_safe_html(info["jobTitle"]), s_contact))
        if contact_line:
            story.append(Paragraph(_safe_html(contact_line), s_contact))

    summary = _clean_text(info.get("summary"))
    if summary:
        add_section_header("Professional Summary")
        story.append(Paragraph(_safe_html(summary), s_body))

    education = structured.get("education") or []
    if education:
        add_section_header("Education")
        for ed in education:
            inst = _safe_html(ed.get("institution") or ed.get("school"))
            loc = _safe_html(ed.get("location"))
            add_two_col_row(inst, loc)
            deg_parts = [p for p in (_clean_text(ed.get("degree")), _clean_text(ed.get("gpa") or ed.get("grade"))) if p]
            dates = _clean_text(ed.get("dates") or ed.get("graduationDate"))
            if deg_parts or dates:
                sub_txt = " — ".join(deg_parts)
                if dates:
                    sub_txt = f"{sub_txt} ({dates})" if sub_txt else dates
                story.append(Paragraph(_safe_html(sub_txt), s_sub))

    skills = structured.get("skills") or []
    if skills:
        add_section_header("Technical Skills")
        if isinstance(skills, list):
            for sk in skills:
                if isinstance(sk, dict):
                    cat = _clean_text(sk.get("category"))
                    items = sk.get("items") or []
                    items_str = ", ".join(_clean_text(i) for i in items if _clean_text(i)) if isinstance(items, list) else _clean_text(items)
                    if cat and items_str:
                        story.append(Paragraph(f"<b>{_safe_html(cat)}:</b> {_safe_html(items_str)}", s_body))
                    elif items_str:
                        story.append(Paragraph(_safe_html(items_str), s_body))
                else:
                    story.append(Paragraph(_safe_html(sk), s_body))
        else:
            story.append(Paragraph(_safe_html(skills), s_body))

    work = structured.get("workExperience") or []
    if work:
        add_section_header("Professional Experience")
        for job in work:
            comp = _clean_text(job.get("company"))
            loc = _clean_text(job.get("location"))
            left_lbl = f"{_safe_html(comp)} &bull; <i>{_safe_html(loc)}</i>" if (comp and loc) else _safe_html(comp or loc)
            dates = " – ".join(p for p in (_clean_text(job.get("startDate")), _clean_text(job.get("endDate"))) if p)
            add_two_col_row(left_lbl, _safe_html(dates))
            role = _clean_text(job.get("role") or job.get("title"))
            if role:
                story.append(Paragraph(_safe_html(role), s_sub))
            for b in (job.get("bullets") or []):
                bt = _clean_text(b)
                if bt:
                    story.append(Paragraph(f"&bull;&nbsp; {_safe_html(bt)}", s_bullet))
            story.append(Spacer(1, 2))

    projects = structured.get("projects") or []
    if projects:
        add_section_header("Projects")
        for proj in projects:
            pname = _clean_text(proj.get("name") or proj.get("title"))
            tech = _clean_text(proj.get("technologies") or proj.get("techStack"))
            add_two_col_row(_safe_html(pname), _safe_html(tech))
            for b in (proj.get("bullets") or []):
                bt = _clean_text(b)
                if bt:
                    story.append(Paragraph(f"&bull;&nbsp; {_safe_html(bt)}", s_bullet))
            if not proj.get("bullets") and _clean_text(proj.get("description")):
                story.append(Paragraph(f"&bull;&nbsp; {_safe_html(proj['description'])}", s_bullet))
            story.append(Spacer(1, 2))

    certs = structured.get("certifications") or []
    if certs:
        add_section_header("Certifications")
        for cert in certs:
            if isinstance(cert, dict):
                line = " — ".join(p for p in (_clean_text(cert.get("name")), _clean_text(cert.get("issuer")), _clean_text(cert.get("date"))) if p)
            else:
                line = _clean_text(cert)
            if line:
                story.append(Paragraph(f"&bull;&nbsp; {_safe_html(line)}", s_bullet))

    for custom in (structured.get("customSections") or structured.get("additional") or []):
        title = _clean_text(custom.get("title"))
        entries = custom.get("entries") or custom.get("items") or []
        if title and entries:
            add_section_header(title)
            for item in entries:
                if isinstance(item, str):
                    txt = _clean_text(item)
                    if txt:
                        story.append(Paragraph(f"&bull;&nbsp; {_safe_html(txt)}", s_bullet))
                elif isinstance(item, dict):
                    head = _clean_text(item.get("title") or item.get("text"))
                    sub = _clean_text(item.get("subtitle"))
                    dt = _clean_text(item.get("dates"))
                    bullets = item.get("bullets") or []
                    if head or dt:
                        add_two_col_row(_safe_html(head or sub), _safe_html(dt))
                    if sub and head:
                        story.append(Paragraph(_safe_html(sub), s_sub))
                    for b in bullets:
                        b_txt = _clean_text(b)
                        if b_txt:
                            story.append(Paragraph(f"&bull;&nbsp; {_safe_html(b_txt)}", s_bullet))

    return story


def generate_ats_pdf_bytes(
    *,
    structured_resume: dict[str, Any] | None,
    plain_text: str,
    template_name: str = "classic_harvard",
    font_family: str = "Inter, sans-serif",
    font_size: str = "standard",
    margin_density: str = "standard",
    page_fit_mode: str = "auto",
    photo_data_uri: str | None = None,
) -> bytes:
    """Render a vector-text PDF and auto-scale font size when 1-page fit is requested."""
    margin_map = {
        "compact": (0.35 * inch, 0.45 * inch),
        "standard": (0.48 * inch, 0.56 * inch),
        "spacious": (0.65 * inch, 0.72 * inch),
    }
    v_margin, h_margin = margin_map.get(margin_density, margin_map["standard"])
    if template_name == "compact_one_page":
        v_margin, h_margin = 0.35 * inch, 0.45 * inch

    size_map = {"compact": 9.0, "standard": 9.8, "relaxed": 10.6}
    start_pt = size_map.get(font_size, 9.8)
    force_1page = (page_fit_mode == "force_1page") or (template_name == "compact_one_page")

    page_w, _ = letter
    usable_w = page_w - 2 * h_margin

    candidates = [start_pt, start_pt - 0.6, start_pt - 1.2, 7.6] if force_1page else [start_pt]

    last_bytes = b""
    for pt in candidates:
        buf = io.BytesIO()
        page_counter = {"count": 0}

        def _on_page(canvas_obj, _doc):
            page_counter["count"] += 1

        doc = SimpleDocTemplate(
            buf,
            pagesize=letter,
            leftMargin=h_margin,
            rightMargin=h_margin,
            topMargin=v_margin,
            bottomMargin=v_margin,
            title="ATS Resume",
            author="Beevolve Resume Architect",
        )
        story = _build_story(
            structured_resume,
            plain_text,
            template_name=template_name,
            font_family=font_family,
            base_pt=pt,
            photo_data_uri=photo_data_uri,
            usable_width=usable_w,
        )
        doc.build(story, onFirstPage=_on_page, onLaterPages=_on_page)
        last_bytes = buf.getvalue()
        if not force_1page or page_counter["count"] <= 1:
            return last_bytes

    return last_bytes
