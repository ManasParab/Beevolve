"""Render Beevolve's approved purchase receipt using a verified payment snapshot."""

from datetime import date
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Paragraph

ARTWORK = Path(__file__).resolve().parent / "assets"
GOLD = "#FFBF00"
INK = "#0B0B0B"
ACCENT = "#785600"
SMALL = ("zero one two three four five six seven eight nine ten eleven twelve thirteen "
         "fourteen fifteen sixteen seventeen eighteen nineteen").split()
TENS = "zero ten twenty thirty forty fifty sixty seventy eighty ninety".split()


def number_words(number):
    if number < 20:
        return SMALL[number]
    if number < 100:
        tens, rest = divmod(number, 10)
        return TENS[tens] + (f" {number_words(rest)}" if rest else "")
    for value, name in ((10_000_000, "crore"), (100_000, "lakh"), (1_000, "thousand"), (100, "hundred")):
        if number >= value:
            units, rest = divmod(number, value)
            return f"{number_words(units)} {name}" + (f" {number_words(rest)}" if rest else "")


def amount_in_words(paise):
    rupees, remainder = divmod(paise, 100)
    words = f"Rupees {number_words(rupees).title()}"
    if remainder:
        words += f" and {number_words(remainder).title()} Paise"
    return words + " Only"


def display_date(value):
    return date.fromisoformat(str(value)[:10]).strftime("%d %b %Y") if value else "—"


def render_invoice(job):
    if job["currency"] != "INR" or job["amount"] <= 0:
        raise ValueError("The approved purchase receipt requires an INR capture")
    details = job["purchase_details"]
    buffer = BytesIO()
    page = Canvas(buffer, pagesize=A4)
    page.setTitle(f'Beevolve invoice {job["invoice_number"]}')
    page.setAuthor("Beevolve")
    width, height = A4
    page.scale(width / 602, height / 850)

    def block(x, top, w, h, fill, stroke=None, radius=0):
        page.setFillColor(colors.HexColor(fill))
        page.setStrokeColor(colors.HexColor(stroke or fill))
        page.setLineWidth(.55)
        page.roundRect(x, 850 - top - h, w, h, radius, fill=1, stroke=bool(stroke))

    def label(value, x, top, w, h, *, size=10, color=INK, bold=False, align=0):
        # Wrap long customer and transaction data within their allocated rows.
        safe = escape(str(value or "—"))
        font = "Helvetica-Bold" if bold else "Helvetica"
        for point in range(size, 5, -1):
            paragraph = Paragraph(safe, ParagraphStyle(
                "invoice", fontName=font, fontSize=point, leading=point + 2,
                alignment=align, textColor=colors.HexColor(color),
            ))
            _, used = paragraph.wrap(w, h)
            if used <= h:
                paragraph.drawOn(page, x, 850 - top - (h + used) / 2)
                return
        raise ValueError("Invoice field does not fit the receipt layout")

    def artwork(name, x, top, w, h):
        page.drawImage(str(ARTWORK / f"invoice-{name}.png"), x, 850-top-h, w, h)

    artwork("header", 0, 0, 602, 130)
    artwork("footer", 0, 721, 602, 129)
    artwork("signature", 375, 602, 184, 101)
    label("INVOICE", 42, 134, 230, 33, size=29, bold=True)
    block(43, 168, 67, 3, GOLD)
    label("Purchase Receipt", 42, 173, 180, 18)
    block(343, 132, 216, 48, "#FCF6E5", GOLD, 6)
    label("Invoice No.", 355, 140, 70, 16, size=9)
    label(job["invoice_number"], 424, 140, 123, 16, size=9, bold=True, align=TA_RIGHT)
    label("Issue Date", 355, 158, 70, 16, size=9)
    label(display_date(job["paid_date"]), 424, 158, 123, 16, size=9, bold=True, align=TA_RIGHT)

    block(42, 205, 517, 59, "#FFFFFF", "#D5CBB2", 6)
    block(42, 205, 4, 59, GOLD)
    label("ISSUED TO", 59, 209, 480, 17, size=8, bold=True)
    label(job["customer_name"], 59, 225, 480, 21, size=13, bold=True, color=ACCENT)
    contact = " / ".join(filter(None, (details.get("phone"), job["customer_email"])))
    label(contact, 59, 245, 480, 15, size=9, color=ACCENT)

    block(42, 288, 517, 209, "#FFFFFF", "#D5CBB2", 6)
    block(42, 288, 517, 25, INK, radius=5)
    block(42, 313, 517, 2, GOLD)
    label("PURCHASE DETAILS", 62, 290, 200, 23, size=8, color=GOLD, bold=True)
    validity = (f'{display_date(details["start"])}  to  {display_date(details["end"])}'
                if details.get("start") or details.get("end") else "—")
    fields = (
        ("Product", job["service_name"]),
        ("Package Taken", details.get("package")),
        ("Validity", "Not specified" if details.get("credit_purchase") else validity),
        ("Renewal Date", "Not Applicable" if details.get("credit_purchase") else display_date(details.get("renewal"))),
        ("Payment Mode", f'{details.get("method") or "—"}   ·   Transaction ID: {job["provider_payment_id"]}'),
    )
    for i, (key, value) in enumerate(fields):
        top = 315 + i * 36
        if i % 2:
            block(43, top, 515, 36, "#F8F6EF")
        label(key, 62, top + 2, 147, 32)
        label(value, 219, top + 2, 323, 32, size=11, bold=True, color=ACCENT)

    block(42, 514, 517, 48, INK, radius=6)
    block(42, 514, 4, 48, GOLD)
    label("Amount Paid", 62, 514, 150, 48, size=14, bold=True, color="#FFFFFF")
    # The built-in PDF fonts lack the rupee sign. Draw it with vector strokes.
    amount = f'{Decimal(job["amount"]) / 100:,.2f}'
    page.setFont("Helvetica-Bold", 19)
    page.setFillColor(colors.HexColor(GOLD))
    page.drawRightString(538, 306, amount)
    x = 538 - page.stringWidth(amount, "Helvetica-Bold", 19) - 18
    page.setStrokeColor(colors.HexColor(GOLD))
    page.setLineWidth(1.6)
    path = page.beginPath()
    path.moveTo(x, 318)
    path.lineTo(x + 11, 318)
    path.moveTo(x, 314)
    path.lineTo(x + 11, 314)
    path.moveTo(x + 4, 318)
    path.curveTo(x + 10, 317, x + 9, 311, x + 1, 311)
    path.lineTo(x + 9, 304)
    page.drawPath(path)
    block(42, 562, 517, 28, "#FCF6E5", radius=5)
    label("Amount in Words:", 62, 563, 85, 25, size=9)
    label(amount_in_words(job["amount"]), 150, 563, 390, 25, size=10, bold=True, color=ACCENT)
    label("NOTES", 42, 601, 140, 15, size=8, bold=True)
    if details.get("start") and details.get("end"):
        label("Valid from the start date through the end date stated above.", 53, 615, 320, 14, size=8)
    label("Computer-generated invoice issued upon confirmation of payment.", 53, 628, 320, 14, size=8)
    page.showPage()
    page.save()
    return buffer.getvalue()

