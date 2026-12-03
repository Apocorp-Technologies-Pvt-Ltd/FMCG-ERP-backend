# apps/logistics/challan_pdf.py — the delivery challan as a downloadable PDF, laid out like the printed one
# (app/docs.jsx ChallanDoc): each copy takes HALF an A4 sheet. On A4 the Customer copy is the top half and the Office
# copy the bottom half, with a dashed line to cut along; on A5 paper each copy is one A5 sheet turned sideways (which
# is the same size). Built from the challan's print data (views.challan_data), so the print and the PDF never disagree.
import io

from django.utils import timezone
from reportlab.graphics.barcode.qr import QrCodeWidget
from reportlab.graphics.shapes import Drawing
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, A5, landscape
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import BaseDocTemplate, Frame, FrameBreak, PageBreak, PageTemplate, Paragraph, Spacer, Table, TableStyle

LINE = colors.HexColor('#CBD5E1')
SOFT = colors.HexColor('#F1F5F9')
MUTED = colors.HexColor('#64748B')
RED = colors.HexColor('#B91C1C')
MARGIN = 6 * mm                 # the printers' edge; the cut line falls exactly in the middle of the A4 sheet
PAD = 2 * mm
CUT_GAP = 4 * mm                # room on each side of the cut line


def _esc(text):
    return str(text if text is not None else '').replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')


def _qty(value):
    text = f'{value}'
    return text.rstrip('0').rstrip('.') if '.' in text else text


def _qr(link, size):
    widget = QrCodeWidget(link)
    x0, y0, x1, y1 = widget.getBounds()
    drawing = Drawing(size, size, transform=[size / (x1 - x0), 0, 0, size / (y1 - y0), 0, 0])
    drawing.add(widget)
    return drawing


def _when(value):
    if hasattr(value, 'astimezone'):
        return timezone.localtime(value).strftime('%d %b %Y, %I:%M %p')
    return str(value or '')


class _Styles:
    def __init__(self, accent):
        self.accent = accent                             # the company's colour (Settings → Printing)
        base = getSampleStyleSheet()['BodyText']
        self.p = base.clone('p', fontSize=8, leading=10, spaceBefore=0, spaceAfter=0)
        self.b = self.p.clone('b', fontName='Helvetica-Bold')
        self.small = self.p.clone('small', fontSize=7, leading=8.6, textColor=MUTED)
        self.label = self.p.clone('label', fontSize=6.5, leading=8, textColor=MUTED, fontName='Helvetica-Bold')
        self.seller = self.b.clone('seller', fontSize=11.5, leading=13.5, textColor=accent)
        self.title = self.b.clone('title', fontSize=10.5, leading=12.5, textColor=accent, alignment=2)
        self.right = self.p.clone('right', alignment=2)
        self.shop = self.b.clone('shop', fontSize=11.5, leading=13.5)
        self.white = self.b.clone('white', textColor=colors.white, fontSize=7.5, leading=9)
        self.white_r = self.white.clone('white_r', alignment=2)
        self.white_c = self.white.clone('white_c', alignment=1)


def _copy(d, copy, width, height, s):
    """One copy (Customer / Office) filling one half: the content, then the signatures at the foot."""
    seller = d['seller']
    drop = d.get('drop') or {}
    cans = d.get('cans') or {}
    parts = []

    # seller | title, copy, challan number and date
    seller_line = '  ·  '.join(_esc(x) for x in (seller.get('address', '').replace('\n', ', '),
                                                 seller.get('mobile') and f'Mobile {seller["mobile"]}',
                                                 seller.get('gstin') and f'GSTIN {seller["gstin"]}') if x)
    stamps = [x for x in ('CANCELLED' if d.get('cancelled') else '', f'TRIP {d["trip_no"]}' if d.get('trip_no', 1) > 1 else '') if x]
    title = (f'DELIVERY CHALLAN  <font size="7.5" color="#475569">{_esc(copy.upper())}</font>'
             + ''.join(f'  <font color="#B91C1C">{s}</font>' for s in stamps))
    head = Table([[[Paragraph(_esc(seller['name']), s.seller), Paragraph(seller_line, s.small)],
                   [Paragraph(title, s.title), Paragraph(f'<b>{_esc(d["challan_number"])}</b>  ·  {_esc(_when(d["date"]))}', s.right)]]],
                 colWidths=[width * 0.56, width * 0.44])
    head.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'TOP'), ('LINEBELOW', (0, 0), (-1, -1), 1, s.accent),
                              ('LEFTPADDING', (0, 0), (-1, -1), 0), ('RIGHTPADDING', (0, 0), (-1, -1), 0),
                              ('TOPPADDING', (0, 0), (-1, -1), 0), ('BOTTOMPADDING', (0, 0), (-1, -1), 3)]))
    parts += [head, Spacer(1, 2 * mm)]

    # deliver to | the numbers | map QR
    label = f' — {_esc(drop["label"])}' if drop.get('label') and drop.get('label') != 'Main' else ''
    where = [x for x in (drop.get('landmark') and f'<b>Landmark:</b> {_esc(drop["landmark"])}',
                         drop.get('area') and f'<b>Area:</b> {_esc(drop["area"])}') if x]
    receiver = '  ·  '.join(_esc(x) for x in (drop.get('receiver_name'), drop.get('receiver_mobile')) if x) or '—'
    deliver = [Paragraph('DELIVER TO', s.label), Paragraph(f'{_esc(drop.get("shop", ""))}{label}', s.shop),
               Paragraph(_esc(drop.get('address', '')), s.p)]
    if where:
        deliver.append(Paragraph('   '.join(where), s.p))
    deliver.append(Paragraph(f'<b>Receiver:</b> {receiver}', s.p))
    driver = d.get('driver') or {}
    trip = d.get('trip_number') or ''
    refs = [('Order', d['order_number']), ('Invoice', d.get('invoice_number') or '—')]
    if d.get('po_number'):
        refs.append(('PO', d['po_number']))
    if trip:
        refs.append(('Trip', f'{trip}  ·  line {d.get("stop_no") or 1}'))
    refs += [('Driver', '  ·  '.join(x for x in (driver.get('name'), driver.get('mobile')) if x)),
             ('Vehicle', d.get('vehicle_number') or '—')]
    qr = drop.get('map_link')
    cols = [width * 0.53, width * 0.47 - (22 * mm if qr else 0)] + ([22 * mm] if qr else [])
    numbers = Table([[Paragraph(k, s.small), Paragraph(f'<b>{_esc(v)}</b>', s.p)] for k, v in refs],
                    colWidths=[13 * mm, cols[1] - 13 * mm - 10])
    numbers.setStyle(TableStyle([('LEFTPADDING', (0, 0), (-1, -1), 0), ('RIGHTPADDING', (0, 0), (-1, -1), 0),
                                 ('TOPPADDING', (0, 0), (-1, -1), 0.3), ('BOTTOMPADDING', (0, 0), (-1, -1), 0.3),
                                 ('VALIGN', (0, 0), (-1, -1), 'TOP')]))
    row = [deliver, numbers] + ([[_qr(qr, 18 * mm), Paragraph('Map', s.small.clone('c', alignment=1))]] if qr else [])
    mid = Table([row], colWidths=cols)
    mid.setStyle(TableStyle([('BOX', (0, 0), (0, 0), 1.2, s.accent), ('VALIGN', (0, 0), (-1, -1), 'TOP'),
                             ('LEFTPADDING', (0, 0), (0, 0), 5), ('TOPPADDING', (0, 0), (0, 0), 3), ('BOTTOMPADDING', (0, 0), (0, 0), 4),
                             ('LEFTPADDING', (1, 0), (-1, 0), 8)]))
    parts += [mid, Spacer(1, 2 * mm)]

    # the goods
    rows = [[Paragraph('#', s.white), Paragraph('Product / flavour', s.white), Paragraph('Qty', s.white_r),
             Paragraph('Cans', s.white_c), Paragraph('Packs inside', s.white)]]
    for i, item in enumerate(d.get('items') or [], 1):
        rows.append([Paragraph(str(i), s.p), Paragraph(_esc(item.get('name', '')), s.b),
                     Paragraph(_esc(f'{_qty(item.get("quantity", ""))} {item.get("unit", "")}'.strip()), s.right),
                     Paragraph(str(item.get('cans') or '—'), s.p.clone('cc', alignment=1)), Paragraph(_esc(item.get('packs') or '—'), s.p)])
    goods = Table(rows, colWidths=[width * w for w in (0.05, 0.37, 0.12, 0.08, 0.38)], repeatRows=1)
    goods.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, 0), s.accent), ('LINEBELOW', (0, 1), (-1, -1), 0.4, LINE),
                               ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'), ('TOPPADDING', (0, 0), (-1, -1), 1.5),
                               ('BOTTOMPADDING', (0, 0), (-1, -1), 1.5)]))
    parts += [goods, Spacer(1, 2 * mm)]

    # cans, temperature, money to collect and instructions — one short block
    temp = d.get('temperature')
    lines = []
    if cans.get('out') or cans.get('returned'):
        lines.append(f'<b>Cans:</b> {cans.get("out", 0)} full out  ·  collect {cans.get("returned", 0)} empty  ·  '
                     f'customer holds {cans.get("with_customer", 0)}  ·  empties collected: ______')
    lines.append(f'<b>Temperature at loading:</b> {_qty(temp) + " °C" if temp is not None else "______ °C"}')
    todo = [x for x in (f'Collect cash Rs. {d["cash_to_collect"]:,.2f}' if d.get('cash_to_collect') else '',
                        d.get('instructions'), d.get('order_remarks')) if x]
    if todo:
        lines.append('<b>' + '  ·  '.join(_esc(x) for x in todo) + '</b>')
    notes = Table([[Paragraph('<br/>'.join(lines), s.p)]], colWidths=[width])
    notes.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, -1), SOFT), ('BOX', (0, 0), (-1, -1), 0.5, LINE),
                               ('TOPPADDING', (0, 0), (-1, -1), 2.5), ('BOTTOMPADDING', (0, 0), (-1, -1), 3)]))
    parts.append(notes)

    # the receiver signs (the office keeps this copy)
    foot = [Paragraph('<b>Received the above goods in good condition.</b>', s.p), Spacer(1, 8 * mm)]
    sign = Table([[Paragraph(x, s.small) for x in ('Receiver\'s name', 'Signature &amp; stamp', 'Date &amp; time', 'Driver\'s signature')]],
                 colWidths=[width * 0.25] * 4)
    sign.setStyle(TableStyle([('LINEABOVE', (0, 0), (-1, 0), 0.6, colors.HexColor('#0F172A')),
                              ('LEFTPADDING', (0, 0), (-1, -1), 0), ('RIGHTPADDING', (0, 0), (-1, -1), 6 * mm)]))
    foot.append(sign)

    used = sum(f.wrap(width, height)[1] + f.getSpaceBefore() + f.getSpaceAfter() for f in parts + foot)
    return parts + [Spacer(1, max(3 * mm, height - used - 3 * mm))] + foot


def challan_pdf(d):
    out = io.BytesIO()
    on_a4 = d['print']['paper_size'] != 'A5'
    page = A4 if on_a4 else landscape(A5)
    width = page[0] - 2 * MARGIN
    if on_a4:
        half = (page[1] - 2 * MARGIN) / 2
        frames = [Frame(MARGIN, MARGIN + half, width, half, id='top', leftPadding=PAD, rightPadding=PAD, topPadding=PAD,
                        bottomPadding=CUT_GAP),
                  Frame(MARGIN, MARGIN, width, half, id='bottom', leftPadding=PAD, rightPadding=PAD, topPadding=CUT_GAP,
                        bottomPadding=PAD)]
        inner = half - PAD - CUT_GAP
    else:
        frames = [Frame(MARGIN, MARGIN, width, page[1] - 2 * MARGIN, id='page', leftPadding=PAD, rightPadding=PAD,
                        topPadding=PAD, bottomPadding=PAD)]
        inner = page[1] - 2 * MARGIN - 2 * PAD

    def cut_line(canvas, _doc):
        if not on_a4:
            return
        y = page[1] / 2
        canvas.saveState()
        canvas.setStrokeColor(colors.HexColor('#94A3B8'))
        canvas.setLineWidth(0.5)
        canvas.setDash(3, 2)
        canvas.line(MARGIN, y, page[0] - MARGIN, y)
        canvas.setFillColor(colors.white)
        canvas.rect(page[0] / 2 - 9 * mm, y - 1.6 * mm, 18 * mm, 3.2 * mm, stroke=0, fill=1)
        canvas.setFillColor(MUTED)
        canvas.setFont('Helvetica', 6.5)
        canvas.drawCentredString(page[0] / 2, y - 0.8 * mm, 'cut here')
        canvas.restoreState()

    doc = BaseDocTemplate(out, pagesize=page, title=f'Delivery challan {d["challan_number"]}', author=d['seller']['name'])
    doc.addPageTemplates([PageTemplate(id='challan', frames=frames, onPage=cut_line)])
    styles = _Styles(colors.HexColor(d['print'].get('color') or '#122C41'))
    inner_width = width - 2 * PAD
    story = []
    for i, copy in enumerate(d['print']['copies']):
        if i:
            story.append(FrameBreak() if on_a4 else PageBreak())
        story += _copy(d, copy, inner_width, inner, styles)
    doc.build(story)
    return out.getvalue()
