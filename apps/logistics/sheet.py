# apps/logistics/sheet.py — the driver's delivery sheet for one trip, laid out like the client's paper sheet: a line per
# order with the litres of each flavour in its own column (VAN, CHO, MAN, BSC … PLAIN), the cans, the bill (AMT), the
# customer's other dues (P. BAL) and TOTAL, then blank PAID / N. BAL / CANS BACK columns the driver fills in.
from collections import defaultdict
from decimal import Decimal

from core.money import ZERO

MAX_COLUMNS = 6             # flavour columns that fit an A4 page; the rest go in "Other"


def short_label(product):
    """The column heading: the product's short name, or the first word of its name (PLAIN, CHOCO, MANGO …)."""
    if product.short_name:
        return product.short_name.upper()
    words = product.name.split()
    return (words[0] if words else product.code)[:5].upper()


def qty_text(value):
    text = f'{Decimal(value):f}'
    return text.rstrip('0').rstrip('.') if '.' in text else text


def _columns(stops):
    """The products that get a column: the ones with the most on this trip (flavours first, plain mix last, like the
    paper sheet), at most MAX_COLUMNS; each with a heading that is unique on this sheet."""
    totals, products = defaultdict(Decimal), {}
    for stop in stops:
        for line in stop.order.lines.all():
            totals[line.product_id] += line.quantity
            products[line.product_id] = line.product
    chosen = sorted(totals, key=lambda pid: (-totals[pid], products[pid].name))[:MAX_COLUMNS]
    chosen.sort(key=lambda pid: (products[pid].kind == 'plain', -totals[pid], products[pid].name))
    columns, used = [], set()
    for pid in chosen:
        label, n = short_label(products[pid]), 2
        while label in used:                       # two products with the same heading: number the second one
            label = f'{short_label(products[pid])[:4]}{n}'
            n += 1
        used.add(label)
        unit = products[pid].unit
        columns.append({'product': pid, 'label': label, 'unit': '' if unit == 'L' else unit, 'name': products[pid].name})
    return columns


def delivery_sheet(trip, company):
    stops = list(trip.stops.select_related('order__customer').prefetch_related('order__lines__product')
                 .order_by('stop_no', 'id'))
    columns = _columns(stops)
    in_column = {c['product'] for c in columns}
    rows, total_qty = [], defaultdict(Decimal)
    sums = {'cans_out': 0, 'amount': ZERO, 'paid_before': ZERO, 'previous_balance': ZERO, 'total': ZERO}
    for stop in stops:
        order = stop.order
        quantities, other = {}, []
        for line in order.lines.all():
            if line.product_id in in_column:
                quantities[str(line.product_id)] = qty_text(line.quantity)
                total_qty[line.product_id] += line.quantity
            else:
                other.append(f'{short_label(line.product)} {qty_text(line.quantity)}'
                             + ('' if line.unit == 'L' else f' {line.unit}'))
        # money as it was when the trip went out (stops sent before trips existed: the bill only)
        amount = stop.bill_amount if stop.bill_amount is not None else order.total + order.deposit
        paid = stop.paid_before or ZERO
        previous = stop.previous_balance
        total = amount - paid + (previous or ZERO)
        rows.append({
            'sr': stop.stop_no, 'customer': order.customer.name, 'area': stop.area,
            'receiver_mobile': stop.drop.get('receiver_mobile', ''), 'order_number': order.number,
            'challan_number': order.challan_number, 'attempt': stop.trip_no, 'qty': quantities, 'other': ', '.join(other),
            'cans_out': order.cans_out, 'cans_back': order.cans_returned, 'amount': amount, 'paid_before': paid,
            'previous_balance': previous, 'total': total,
        })
        sums['cans_out'] += order.cans_out
        sums['amount'] += amount
        sums['paid_before'] += paid
        sums['previous_balance'] += previous or ZERO
        sums['total'] += total
    return {
        'number': trip.number,
        'date': trip.trip_date,
        'dispatched_at': trip.dispatched_at,
        'driver': {'name': trip.driver.name, 'mobile': trip.driver.mobile},
        'vehicle_number': trip.vehicle_number,
        'instructions': trip.instructions,
        'temperature': trip.temperature,
        'columns': columns,
        'has_other': any(r['other'] for r in rows),
        'rows': rows,
        'totals': {**sums, 'qty': {str(pid): qty_text(q) for pid, q in total_qty.items()}},
        'seller': {'name': company.name, 'mobile': company.mobile, 'address': company.address},
        'print': {'paper_size': 'A4', 'logo': company.logo, 'logo_has_name': company.logo_has_name, 'color': company.doc_color},
    }
