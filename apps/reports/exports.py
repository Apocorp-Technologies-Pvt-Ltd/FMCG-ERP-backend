# apps/reports/exports.py — any report as an Excel workbook or a PDF (spec 7.2: all reports export to both).
import datetime
import io
from decimal import Decimal

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

NAVY = '122C41'
NUMERIC = ('money', 'qty', 'number')


def _cell(value, kind):
    if value is None:
        return ''
    if kind == 'date' and isinstance(value, (datetime.date, datetime.datetime)):
        return value
    if kind in NUMERIC and isinstance(value, Decimal):
        return float(value)
    return value


def _text(value, kind):
    if value is None or value == '':
        return ''
    if kind == 'money':
        return f'{Decimal(value):,.2f}'
    if kind == 'qty':
        text = f'{Decimal(value):f}'
        return text.rstrip('0').rstrip('.') if '.' in text else text
    if kind == 'date' and isinstance(value, (datetime.date, datetime.datetime)):
        return value.strftime('%d %b %Y')
    return str(value)


def to_excel(report, company_name):
    wb = Workbook()
    ws = wb.active
    ws.title = report['title'][:31]
    columns = report['columns']
    ws.append([company_name])
    ws.append([f"{report['title']} — {report['subtitle']}"])
    ws['A1'].font = Font(bold=True, size=13, color=NAVY)
    ws['A2'].font = Font(bold=True, size=11)
    ws.append([])
    ws.append([c['label'] for c in columns])
    header_row = ws.max_row
    for i in range(1, len(columns) + 1):
        cell = ws.cell(row=header_row, column=i)
        cell.font = Font(bold=True, color='FFFFFF')
        cell.fill = PatternFill('solid', fgColor=NAVY)
        cell.alignment = Alignment(vertical='center')
    for row in report['rows']:
        ws.append([_cell(row.get(c['key']), c['type']) for c in columns])
    if report.get('totals'):
        ws.append([('Total' if i == 0 else _cell(report['totals'].get(c['key']), c['type']) if c['key'] in report['totals'] else '')
                   for i, c in enumerate(columns)])
        for i in range(1, len(columns) + 1):
            ws.cell(row=ws.max_row, column=i).font = Font(bold=True)
    for i, c in enumerate(columns, start=1):
        letter = get_column_letter(i)
        fmt = {'money': '#,##0.00', 'qty': '#,##0.###', 'date': 'dd-mmm-yyyy'}.get(c['type'])
        for r in range(header_row + 1, ws.max_row + 1):
            if fmt:
                ws[f'{letter}{r}'].number_format = fmt
        width = max([len(str(c['label']))] + [len(_text(row.get(c['key']), c['type'])) for row in report['rows']] + [8])
        ws.column_dimensions[letter].width = min(width + 2, 50)
    ws.freeze_panes = ws.cell(row=header_row + 1, column=1)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def to_pdf(report, company_name):
    out = io.BytesIO()
    columns = report['columns']
    wide = len(columns) > 6
    doc = SimpleDocTemplate(out, pagesize=landscape(A4) if wide else A4, leftMargin=12 * mm, rightMargin=12 * mm,
                            topMargin=12 * mm, bottomMargin=12 * mm, title=report['title'])
    styles = getSampleStyleSheet()
    small = styles['BodyText'].clone('small', fontSize=8.5, leading=10.5)
    story = [Paragraph(f'<b>{_esc(company_name)}</b>', styles['Title'].clone('t', fontSize=15, alignment=0, spaceAfter=2)),
             Paragraph(f"{_esc(report['title'])} — {_esc(report['subtitle'])}", styles['Heading3']),
             Paragraph('  ·  '.join(f"{_esc(s['label'])}: <b>{_esc(_text(s['value'], s['type']))}</b>"
                                    for s in report.get('summary', [])), small),
             Spacer(1, 4 * mm)]
    data = [[Paragraph(f'<b>{_esc(c["label"])}</b>', small.clone('h', textColor=colors.white)) for c in columns]]
    for row in report['rows']:
        data.append([Paragraph(_esc(_text(row.get(c['key']), c['type'])), small) for c in columns])
    if report.get('totals'):
        data.append([Paragraph('<b>Total</b>' if i == 0 else f"<b>{_esc(_text(report['totals'].get(c['key']), c['type']))}</b>"
                               if c['key'] in report['totals'] else '', small) for i, c in enumerate(columns)])
    if len(data) == 1:
        data.append([Paragraph('Nothing to show for this period.', small)] + [''] * (len(columns) - 1))
    table = Table(data, repeatRows=1, hAlign='LEFT')
    style = [('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#' + NAVY)),
             ('VALIGN', (0, 0), (-1, -1), 'TOP'),
             ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#CBD5E1')),
             ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#F8FAFC')])]
    for i, c in enumerate(columns):
        if c['type'] in NUMERIC:
            style.append(('ALIGN', (i, 0), (i, -1), 'RIGHT'))
    table.setStyle(TableStyle(style))
    story.append(table)
    story.append(Spacer(1, 3 * mm))
    story.append(Paragraph('Amounts in Indian Rupees.', small))
    doc.build(story)
    return out.getvalue()


def _esc(text):
    return str(text).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
