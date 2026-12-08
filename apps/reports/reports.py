# apps/reports/reports.py — the reports. Each returns the same shape, so the screen, Excel and PDF share one layout:
#   {title, subtitle, columns: [{key, label, type}], rows: [...], totals: {...}, summary: [{label, value, type}]}
# Sales figures come from live (not cancelled) invoices, so they always match what customers were billed.
from collections import OrderedDict
from datetime import timedelta
from decimal import Decimal

from django.db.models import Count, Max, Q, Sum
from django.utils import timezone

from apps.ledger.models import CanEntry, Expense, Payment
from apps.ledger.services import staff_money_totals
from apps.logistics.models import Dispatch
from apps.sales.models import Invoice, InvoiceLine, SalesOrder
from core.money import ZERO, q2

MONEY, QTY, TEXT, DATE, NUMBER = 'money', 'qty', 'text', 'date', 'number'


def col(key, label, kind=TEXT):
    return {'key': key, 'label': label, 'type': kind}


def _range_text(date_from, date_to):
    return f'{date_from:%d %b %Y}' if date_from == date_to else f'{date_from:%d %b %Y} to {date_to:%d %b %Y}'


def daily_sales(company, day, **_):
    invoices = (Invoice.objects.filter(company=company, invoice_date=day, status=Invoice.ACTIVE)
                .select_related('order').order_by('number'))
    rows = [{'number': i.number, 'kind': 'Tax invoice' if i.kind == Invoice.TAX else 'Invoice', 'customer': i.buyer['name'],
             'order': i.order.number, 'freight': i.freight, 'taxable_value': i.taxable_value, 'tax_total': i.tax_total,
             'total': i.total}
            for i in invoices]
    cancelled = Invoice.objects.filter(company=company, invoice_date=day, status=Invoice.CANCELLED).count()
    totals = {k: sum((r[k] for r in rows), ZERO) for k in ('freight', 'taxable_value', 'tax_total', 'total')}
    return {
        'title': 'Daily sales', 'subtitle': f'{day:%A, %d %b %Y}',
        'columns': [col('number', 'Invoice no.'), col('kind', 'Type'), col('customer', 'Customer'), col('order', 'Order no.'),
                    col('freight', 'Freight', MONEY), col('taxable_value', 'Before tax', MONEY), col('tax_total', 'GST', MONEY),
                    col('total', 'Total', MONEY)],
        'rows': rows, 'totals': totals,
        'summary': [{'label': 'Invoices', 'value': len(rows), 'type': NUMBER},
                    {'label': 'Day total', 'value': totals['total'], 'type': MONEY},
                    {'label': 'Cancelled that day', 'value': cancelled, 'type': NUMBER}],
    }


def sales_by_customer(company, date_from, date_to, customer=None, **_):
    invoices = Invoice.objects.filter(company=company, invoice_date__range=(date_from, date_to), status=Invoice.ACTIVE)
    if customer:
        invoices = invoices.filter(customer_id=customer)
    grouped = (invoices.values('customer_id', 'customer__code', 'customer__name')
               .annotate(invoices=Count('id'), taxable_value=Sum('taxable_value'), tax_total=Sum('tax_total'),
                         total=Sum('total'))
               .order_by('-total'))
    rows = [{'code': g['customer__code'], 'customer': g['customer__name'], 'invoices': g['invoices'],
             'taxable_value': g['taxable_value'], 'tax_total': g['tax_total'], 'total': g['total']} for g in grouped]
    totals = {k: sum((r[k] for r in rows), ZERO) for k in ('taxable_value', 'tax_total', 'total')}
    totals['invoices'] = sum(r['invoices'] for r in rows)
    return {
        'title': 'Sales by customer', 'subtitle': _range_text(date_from, date_to),
        'columns': [col('code', 'Code'), col('customer', 'Customer'), col('invoices', 'Invoices', NUMBER),
                    col('taxable_value', 'Before tax', MONEY), col('tax_total', 'GST', MONEY), col('total', 'Total', MONEY)],
        'rows': rows, 'totals': totals,
        'summary': [{'label': 'Customers', 'value': len(rows), 'type': NUMBER},
                    {'label': 'Total sales', 'value': totals['total'], 'type': MONEY}],
    }


def sales_by_product(company, date_from, date_to, **_):
    lines = (InvoiceLine.objects.filter(invoice__company=company, invoice__invoice_date__range=(date_from, date_to),
                                        invoice__status=Invoice.ACTIVE)
             .values('product_id', 'product__code', 'product__name', 'unit')
             .annotate(quantity=Sum('quantity'), amount=Sum('taxable_value'), invoices=Count('invoice', distinct=True))
             .order_by('-amount'))
    rows = [{'code': l['product__code'], 'product': l['product__name'], 'unit': l['unit'], 'quantity': l['quantity'],
             'invoices': l['invoices'], 'amount': l['amount']} for l in lines]
    total = sum((r['amount'] for r in rows), ZERO)
    for r in rows:
        r['share'] = q2(r['amount'] * 100 / total) if total else ZERO
    return {
        'title': 'Sales by product / flavour', 'subtitle': _range_text(date_from, date_to),
        'columns': [col('code', 'Code'), col('product', 'Product / flavour'), col('quantity', 'Quantity', QTY),
                    col('unit', 'Unit'), col('invoices', 'Invoices', NUMBER), col('amount', 'Amount (before tax)', MONEY),
                    col('share', 'Share %', NUMBER)],
        'rows': rows, 'totals': {'amount': total},
        'summary': [{'label': 'Products sold', 'value': len(rows), 'type': NUMBER},
                    {'label': 'Amount (before tax)', 'value': total, 'type': MONEY}],
    }


def delivery_status(company, date_from, date_to, driver=None, **_):
    trips = (Dispatch.objects.filter(company=company, trip_date__range=(date_from, date_to))
             .select_related('order', 'driver').annotate(collected=Sum('payments__amount', filter=Q(payments__voided=False)))
             .order_by('trip_date', 'driver__name', 'area', 'dispatched_at'))
    if driver:
        trips = trips.filter(driver_id=driver)
    trips = list(trips)
    rows = []
    for t in trips:
        if t.outcome == Dispatch.DELIVERED:
            note = f'Received by {t.received_by}' + ('' if t.signed_challan_received else ' (signed challan not back)')
        elif t.outcome == Dispatch.NOT_DELIVERED:
            note = t.get_fail_reason_display() + (f': {t.fail_note}' if t.fail_note else '')
        else:
            note = ''
        rows.append({'date': t.trip_date, 'driver': t.driver.name, 'order': t.order.number, 'trip': t.trip_no,
                     'customer': t.drop.get('shop', ''), 'area': t.area, 'status': t.get_outcome_display(), 'note': note,
                     'cash_to_collect': t.cash_to_collect or ZERO, 'collected': t.collected or ZERO})
    count = lambda outcome: sum(1 for t in trips if t.outcome == outcome)  # noqa: E731
    totals = {'cash_to_collect': sum((r['cash_to_collect'] for r in rows), ZERO),
              'collected': sum((r['collected'] for r in rows), ZERO)}
    return {
        'title': 'Delivery status', 'subtitle': _range_text(date_from, date_to),
        'columns': [col('date', 'Date', DATE), col('driver', 'Driver'), col('order', 'Order no.'), col('trip', 'Trip', NUMBER),
                    col('customer', 'Customer'), col('area', 'Area'), col('status', 'Status'), col('note', 'Received by / reason'),
                    col('cash_to_collect', 'To collect', MONEY), col('collected', 'Collected', MONEY)],
        'rows': rows, 'totals': totals,
        'summary': [{'label': 'Delivered', 'value': count(Dispatch.DELIVERED), 'type': NUMBER},
                    {'label': 'Pending', 'value': count(Dispatch.PENDING), 'type': NUMBER},
                    {'label': 'Failed', 'value': count(Dispatch.NOT_DELIVERED), 'type': NUMBER},
                    {'label': 'Collected on delivery', 'value': totals['collected'], 'type': MONEY}],
    }


def _settled_text(p):
    if p.handed_over:
        return 'Yes'
    return f'Part (₹{p.settled:,.2f})' if p.settled else 'Not yet'


def payments(company, date_from, date_to, receiver='', **_):
    """Money received, by whom, and whether it is accounted for (handed over to the owner, or paid out on the owner's
    word from the person's collection)."""
    rows_qs = (Payment.objects.filter(company=company, voided=False, received_at__date__range=(date_from, date_to))
               .select_related('customer', 'order', 'received_by_user', 'received_by_driver').order_by('received_at', 'id'))
    kind, _, raw = str(receiver or '').partition(':')
    if raw.isdigit() and kind in ('user', 'driver'):
        rows_qs = rows_qs.filter(**{f'received_by_{kind}_id': int(raw)})
    tz = timezone.get_current_timezone()
    rows = [{'date': timezone.localtime(p.received_at, tz).strftime('%d %b %Y %H:%M'), 'customer': p.customer.name,
             'order': p.order.number if p.order else '', 'mode': p.get_mode_display(), 'receiver': p.receiver_name,
             'reference': p.reference, 'handed_over': _settled_text(p), 'amount': p.amount}
            for p in rows_qs]
    total = sum((r['amount'] for r in rows), ZERO)
    by_mode = {}
    for p in rows_qs:
        by_mode[p.get_mode_display()] = by_mode.get(p.get_mode_display(), ZERO) + p.amount
    pending = sum((p.amount - p.settled for p in rows_qs), ZERO)
    return {
        'title': 'Payments received', 'subtitle': _range_text(date_from, date_to),
        'columns': [col('date', 'Received on'), col('customer', 'Customer'), col('order', 'Order no.'), col('mode', 'Paid by'),
                    col('receiver', 'Received by'), col('reference', 'UPI ref / note'), col('handed_over', 'Settled'),
                    col('amount', 'Amount', MONEY)],
        'rows': rows, 'totals': {'amount': total},
        'summary': [{'label': 'Total received', 'value': total, 'type': MONEY}]
        + [{'label': mode, 'value': value, 'type': MONEY} for mode, value in by_mode.items()]
        + [{'label': 'Still with staff', 'value': pending, 'type': MONEY}],
    }


def cans(company, **_):
    """Every customer who has cans or deposit with them, as on today."""
    entries = (CanEntry.objects.filter(company=company).values('customer', 'customer__code', 'customer__name', 'customer__mobile')
               .annotate(out=Sum('cans_out'), inn=Sum('cans_in'), deposit=Sum('deposit'), last=Max('at'))
               .order_by('customer__name'))
    rows = []
    for e in entries:
        held = (e['out'] or 0) - (e['inn'] or 0)
        if held or e['deposit']:
            rows.append({'code': e['customer__code'], 'customer': e['customer__name'], 'mobile': e['customer__mobile'],
                         'cans': held, 'deposit': e['deposit'] or ZERO,
                         'last': timezone.localtime(e['last']).date() if e['last'] else None})
    rows.sort(key=lambda r: -r['cans'])
    total_cans = sum(r['cans'] for r in rows)
    total_deposit = sum((r['deposit'] for r in rows), ZERO)
    return {
        'title': 'Cans with customers', 'subtitle': f'As on {timezone.localdate():%d %b %Y} · 1 can = {Decimal(company.can_size_litres):g} L',
        'columns': [col('code', 'Code'), col('customer', 'Customer'), col('mobile', 'Mobile'), col('cans', 'Cans with them', NUMBER),
                    col('deposit', 'Deposit held', MONEY), col('last', 'Last movement', DATE)],
        'rows': rows, 'totals': {'cans': total_cans, 'deposit': total_deposit},
        'summary': [{'label': 'Cans out with customers', 'value': total_cans, 'type': NUMBER},
                    {'label': 'Deposit held', 'value': total_deposit, 'type': MONEY},
                    {'label': 'Customers', 'value': len(rows), 'type': NUMBER}],
    }


def owing_customers(company):
    """Customers who still owe money (billed orders + can deposit − payments), as on today — the Customer dues report
    and the Customer dues card on Home use this, so the two always show the same total."""
    from apps.masters.models import Customer
    from apps.masters.views import with_balances
    return with_balances(Customer.objects.filter(company=company)).filter(due__gt=0)


def dues(company, **_):
    """Customers who still owe money (billed orders + can deposit − payments), as on today."""
    customers = owing_customers(company).order_by('-due')
    rows = [{'code': c.code, 'customer': c.name, 'mobile': c.mobile, 'cans': c.cans, 'due': c.due} for c in customers]
    total = sum((r['due'] for r in rows), ZERO)
    return {
        'title': 'Customer dues', 'subtitle': f'As on {timezone.localdate():%d %b %Y}',
        'columns': [col('code', 'Code'), col('customer', 'Customer'), col('mobile', 'Mobile'), col('cans', 'Cans with them', NUMBER),
                    col('due', 'Amount due', MONEY)],
        'rows': rows, 'totals': {'due': total},
        'summary': [{'label': 'Customers who owe', 'value': len(rows), 'type': NUMBER},
                    {'label': 'Total due', 'value': total, 'type': MONEY}],
    }


def cancelled_invoices(company, date_from, date_to, **_):
    tz = timezone.get_current_timezone()
    invoices = (Invoice.objects.filter(company=company, status=Invoice.CANCELLED,
                                       cancelled_at__date__range=(date_from, date_to))
                .select_related('order', 'cancelled_by').order_by('-cancelled_at'))
    rows = [{'number': i.number, 'invoice_date': i.invoice_date, 'customer': i.buyer['name'], 'order': i.order.number,
             'total': i.total, 'reason': i.cancel_reason, 'by': i.cancelled_by.display_name if i.cancelled_by else '',
             'cancelled_at': timezone.localtime(i.cancelled_at, tz).strftime('%d %b %Y %H:%M')} for i in invoices]
    return {
        'title': 'Cancelled invoices', 'subtitle': _range_text(date_from, date_to),
        'columns': [col('number', 'Invoice no.'), col('invoice_date', 'Invoice date', DATE), col('customer', 'Customer'),
                    col('order', 'Order no.'), col('total', 'Total', MONEY), col('reason', 'Reason'), col('by', 'Cancelled by'),
                    col('cancelled_at', 'Cancelled on')],
        'rows': rows, 'totals': {'total': sum((r['total'] for r in rows), ZERO)},
        'summary': [{'label': 'Cancelled invoices', 'value': len(rows), 'type': NUMBER}],
    }


def pending_payments(company, customer=None, **_):
    """Every billed order that still has money to come, oldest first (bill + can deposit − payments)."""
    from django.db.models import DecimalField, OuterRef, Subquery, Value
    from django.db.models.functions import Coalesce
    money = DecimalField(max_digits=14, decimal_places=2)
    paid = (Payment.objects.filter(order=OuterRef('pk'), voided=False).order_by().values('order')
            .annotate(s=Sum('amount')).values('s')[:1])
    orders = (SalesOrder.objects.filter(company=company).exclude(status__in=[SalesOrder.CONFIRMED, SalesOrder.CANCELLED])
              .annotate(paid=Coalesce(Subquery(paid, output_field=money), Value(0), output_field=money))
              .select_related('customer').prefetch_related('invoices').order_by('order_date', 'id'))
    if customer:
        orders = orders.filter(customer_id=customer)
    today = timezone.localdate()
    rows = []
    for o in orders:
        balance = o.total + o.deposit - o.paid
        if balance <= 0:
            continue
        invoice = next((i for i in o.invoices.all() if i.status == Invoice.ACTIVE), None)
        rows.append({'order_date': o.order_date, 'order': o.number, 'invoice': invoice.number if invoice else '',
                     'customer': o.customer.name, 'mobile': o.customer.mobile, 'status': o.get_status_display(),
                     'bill': o.total, 'deposit': o.deposit, 'paid': o.paid, 'balance': balance,
                     'days': (today - o.order_date).days})
    total = sum((r['balance'] for r in rows), ZERO)
    customers = len({r['customer'] for r in rows})
    return {
        'title': 'Pending payments', 'subtitle': f'As on {today:%d %b %Y} · oldest first',
        'columns': [col('order_date', 'Order date', DATE), col('order', 'Order no.'), col('invoice', 'Invoice no.'),
                    col('customer', 'Customer'), col('mobile', 'Mobile'), col('status', 'Status'),
                    col('bill', 'Bill', MONEY), col('deposit', 'Can deposit', MONEY), col('paid', 'Paid', MONEY),
                    col('balance', 'Balance', MONEY), col('days', 'Days pending', NUMBER)],
        'rows': rows,
        'totals': {'bill': sum((r['bill'] for r in rows), ZERO), 'deposit': sum((r['deposit'] for r in rows), ZERO),
                   'paid': sum((r['paid'] for r in rows), ZERO), 'balance': total},
        'summary': [{'label': 'Orders with money to come', 'value': len(rows), 'type': NUMBER},
                    {'label': 'Customers', 'value': customers, 'type': NUMBER},
                    {'label': 'Total pending', 'value': total, 'type': MONEY},
                    {'label': 'Oldest (days)', 'value': max((r['days'] for r in rows), default=0), 'type': NUMBER}],
    }


# name → (function, needs: 'day' or 'range', owner only?)
# ── Rev 2 of the client's SOP (section 11): registers, pending orders, price lists ────────────────────────────────────

def invoice_register(company, date_from, date_to, customer=None, **_):
    """Every invoice of the period, live and cancelled (totals count live ones only)."""
    invoices = (Invoice.objects.filter(company=company, invoice_date__range=(date_from, date_to))
                .select_related('order').order_by('invoice_date', 'number'))
    if customer:
        invoices = invoices.filter(customer_id=customer)
    rows = [{'date': i.invoice_date, 'number': i.number, 'kind': 'Tax invoice' if i.kind == Invoice.TAX else 'Invoice',
             'status': 'Live' if i.status == Invoice.ACTIVE else 'Cancelled', 'customer': i.buyer.get('name', ''),
             'order': i.order.number, 'po': i.po_number, 'taxable_value': i.taxable_value, 'tax_total': i.tax_total,
             'total': i.total} for i in invoices]
    live = [r for r in rows if r['status'] == 'Live']
    totals = {k: sum((r[k] for r in live), ZERO) for k in ('taxable_value', 'tax_total', 'total')}
    return {
        'title': 'Invoice register', 'subtitle': f'{_range_text(date_from, date_to)} · totals count live invoices only',
        'columns': [col('date', 'Date', DATE), col('number', 'Invoice no.'), col('kind', 'Type'), col('status', 'Status'),
                    col('customer', 'Customer'), col('order', 'Order no.'), col('po', 'Customer PO'),
                    col('taxable_value', 'Before tax', MONEY), col('tax_total', 'GST', MONEY), col('total', 'Total', MONEY)],
        'rows': rows, 'totals': totals,
        'summary': [{'label': 'Live invoices', 'value': len(live), 'type': NUMBER},
                    {'label': 'Cancelled', 'value': len(rows) - len(live), 'type': NUMBER},
                    {'label': 'Billed', 'value': totals['total'], 'type': MONEY}],
    }


def challan_register(company, date_from, date_to, driver=None, **_):
    """Every delivery challan trip of the period, with the product temperature and what came back."""
    trips = (Dispatch.objects.filter(company=company, trip_date__range=(date_from, date_to))
             .select_related('order', 'driver').prefetch_related('order__invoices')
             .order_by('trip_date', 'order__challan_number', 'trip_no'))
    if driver:
        trips = trips.filter(driver_id=driver)
    trips = list(trips)
    rows = []
    for t in trips:
        invoice = t.order.active_invoice
        delivered = t.outcome == Dispatch.DELIVERED
        rows.append({'date': t.trip_date, 'challan': t.order.challan_number, 'trip': t.trip_no, 'order': t.order.number,
                     'invoice': invoice.number if invoice else '', 'customer': t.drop.get('shop', ''), 'driver': t.driver.name,
                     'vehicle': t.vehicle_number, 'temperature': t.temperature,
                     'result': t.get_outcome_display(), 'received_by': t.received_by if delivered else '',
                     'signed': ('Yes' if t.signed_challan_received else 'Not yet') if delivered else ''})
    count = lambda outcome: sum(1 for t in trips if t.outcome == outcome)  # noqa: E731
    missing = sum(1 for t in trips if t.outcome == Dispatch.DELIVERED and not t.signed_challan_received)
    return {
        'title': 'Delivery challan register', 'subtitle': _range_text(date_from, date_to),
        'columns': [col('date', 'Date', DATE), col('challan', 'Challan no.'), col('trip', 'Trip', NUMBER), col('order', 'Order no.'),
                    col('invoice', 'Invoice no.'), col('customer', 'Customer'), col('driver', 'Driver'), col('vehicle', 'Vehicle'),
                    col('temperature', 'Temp °C', NUMBER), col('result', 'Result'),
                    col('received_by', 'Received by'), col('signed', 'Signed copy back')],
        'rows': rows, 'totals': {},
        'summary': [{'label': 'Trips', 'value': len(trips), 'type': NUMBER},
                    {'label': 'Delivered', 'value': count(Dispatch.DELIVERED), 'type': NUMBER},
                    {'label': 'Not delivered', 'value': count(Dispatch.NOT_DELIVERED), 'type': NUMBER},
                    {'label': 'Signed copies not back', 'value': missing, 'type': NUMBER}],
    }


def pending_orders(company, customer=None, **_):
    """Orders not yet delivered or collected (and not cancelled), the oldest delivery date first."""
    O = SalesOrder
    today = timezone.localdate()
    orders = (SalesOrder.objects.filter(company=company).exclude(status__in=[O.DELIVERED, O.CANCELLED])
              .select_related('customer').prefetch_related('invoices').order_by('required_date', 'id'))
    if customer:
        orders = orders.filter(customer_id=customer)
    rows = []
    for o in orders:
        invoice = o.active_invoice
        rows.append({'order_date': o.order_date, 'number': o.number, 'po': o.po_number, 'customer': o.customer.name,
                     'type': o.get_delivery_type_display(), 'required_date': o.required_date,
                     'status': o.get_status_display() + (' · waiting for approval' if o.approval == O.AWAITING else ''),
                     'invoice': invoice.number if invoice else '', 'total': o.total,
                     'waiting': (today - o.order_date).days, 'late': 'Late' if o.required_date < today else ''})
    late = sum(1 for r in rows if r['late'])
    total = sum((r['total'] for r in rows), ZERO)
    return {
        'title': 'Pending orders', 'subtitle': f'As on {today:%d %b %Y} · not yet delivered or collected',
        'columns': [col('order_date', 'Order date', DATE), col('number', 'Order no.'), col('po', 'Customer PO'),
                    col('customer', 'Customer'), col('type', 'Type'), col('required_date', 'Delivery date', DATE),
                    col('status', 'Status'), col('invoice', 'Invoice no.'), col('total', 'Bill', MONEY),
                    col('waiting', 'Days waiting', NUMBER), col('late', 'Late')],
        'rows': rows, 'totals': {'total': total},
        'summary': [{'label': 'Pending orders', 'value': len(rows), 'type': NUMBER},
                    {'label': 'Past the delivery date', 'value': late, 'type': NUMBER},
                    {'label': 'Value', 'value': total, 'type': MONEY}],
    }


def price_lists(company, customer=None, **_):
    """Every customer's special rates next to the usual rate."""
    from apps.masters.models import CustomerRate
    rates = (CustomerRate.objects.filter(customer__company=company).select_related('customer', 'product')
             .order_by('customer__name', 'product__name'))
    if customer:
        rates = rates.filter(customer_id=customer)
    rows = []
    for r in rates:
        usual = r.product.default_rate
        rows.append({'customer': r.customer.name, 'code': r.customer.code, 'product': r.product.name, 'unit': r.product.unit,
                     'usual': usual, 'rate': r.rate, 'difference': q2((r.rate - usual) * 100 / usual) if usual else ZERO,
                     'changed': timezone.localtime(r.updated_at).date() if r.updated_at else None,
                     'status': '' if r.customer.is_active else 'Customer off'})
    return {
        'title': 'Customer price lists', 'subtitle': f'As on {timezone.localdate():%d %b %Y} · special rates only (others pay the usual rate)',
        'columns': [col('customer', 'Customer'), col('code', 'Code'), col('product', 'Product / flavour'), col('unit', 'Unit'),
                    col('usual', 'Usual rate', MONEY), col('rate', 'Customer rate', MONEY), col('difference', 'Difference %', NUMBER),
                    col('changed', 'Last changed', DATE), col('status', 'Note')],
        'rows': rows, 'totals': {},
        'summary': [{'label': 'Customers with special rates', 'value': len({r['code'] for r in rows}), 'type': NUMBER},
                    {'label': 'Special rates', 'value': len(rows), 'type': NUMBER},
                    {'label': 'Below the usual rate', 'value': sum(1 for r in rows if r['difference'] < 0), 'type': NUMBER}],
    }


def _expenses(company, date_from, date_to):
    return Expense.objects.filter(company=company, voided=False, spent_on__range=(date_from, date_to))


def expense_register(company, date_from, date_to, **_):
    """Every expense of the period (cancelled ones left out), with where the money came from."""
    rows = [{'date': e.spent_on, 'number': e.number, 'category': e.category.name, 'paid_to': e.paid_to,
             'paid_from': e.get_paid_from_display() + (f' — {e.holder_name}' if e.holder_key else ''),
             'reference': ' / '.join(x for x in (e.reference, e.note) if x), 'amount': e.amount}
            for e in (_expenses(company, date_from, date_to).defer('bill')
                      .select_related('category', 'holder_user', 'holder_driver').order_by('spent_on', 'id'))]
    total = sum((r['amount'] for r in rows), ZERO)
    by_source = {}
    for r in rows:
        source = r['paid_from'].split(' — ')[0]
        by_source[source] = by_source.get(source, ZERO) + r['amount']
    return {
        'title': 'Expense register', 'subtitle': _range_text(date_from, date_to),
        'columns': [col('date', 'Date', DATE), col('number', 'Expense no.'), col('category', 'Category'),
                    col('paid_to', 'Paid to'), col('paid_from', 'Paid from'), col('reference', 'Bill no. / note'),
                    col('amount', 'Amount', MONEY)],
        'rows': rows, 'totals': {'amount': total},
        'summary': [{'label': 'Total spent', 'value': total, 'type': MONEY},
                    {'label': 'Expenses', 'value': len(rows), 'type': NUMBER}]
        + [{'label': label, 'value': value, 'type': MONEY} for label, value in by_source.items()],
    }


def expenses_by_category(company, date_from, date_to, **_):
    """What the money went on, month by month."""
    months, day = [], date_from.replace(day=1)
    while day <= date_to:
        months.append(day)
        day = (day.replace(day=28) + timedelta(days=4)).replace(day=1)
    keys = {m: f'm{m:%Y%m}' for m in months}
    table = {}
    for name, spent_on, amount in (_expenses(company, date_from, date_to).order_by()
                                   .values_list('category__name', 'spent_on', 'amount')):
        line = table.setdefault(name, {'category': name, **{k: ZERO for k in keys.values()}, 'total': ZERO})
        line[keys[spent_on.replace(day=1)]] += amount
        line['total'] += amount
    rows = sorted(table.values(), key=lambda r: -r['total'])
    money_keys = list(keys.values()) + ['total']
    totals = {k: sum((r[k] for r in rows), ZERO) for k in money_keys}
    return {
        'title': 'Expenses by category', 'subtitle': _range_text(date_from, date_to),
        'columns': [col('category', 'Category')] + [col(keys[m], f'{m:%b %Y}', MONEY) for m in months]
        + [col('total', 'Total', MONEY)],
        'rows': rows, 'totals': totals,
        'summary': [{'label': 'Total spent', 'value': totals['total'], 'type': MONEY}]
        + [{'label': r['category'], 'value': r['total'], 'type': MONEY} for r in rows[:3]],
    }


REPORTS = OrderedDict([
    ('daily-sales', (daily_sales, 'day')),
    ('invoice-register', (invoice_register, 'range')),
    ('sales-by-customer', (sales_by_customer, 'range')),
    ('sales-by-product', (sales_by_product, 'range')),
    ('price-lists', (price_lists, 'none')),
    ('pending-orders', (pending_orders, 'none')),
    ('delivery-status', (delivery_status, 'range')),
    ('challan-register', (challan_register, 'range')),
    ('payments', (payments, 'range')),
    ('cans', (cans, 'none')),
    ('pending-payments', (pending_payments, 'none')),
    ('dues', (dues, 'none')),
    ('cancelled-invoices', (cancelled_invoices, 'range')),
    ('expense-register', (expense_register, 'range')),
    ('expenses-by-category', (expenses_by_category, 'range')),
])


def home(company):
    """The home screen: today's numbers and the work waiting."""
    today = timezone.localdate()
    O = SalesOrder
    orders = SalesOrder.objects.filter(company=company)
    sales_today = (Invoice.objects.filter(company=company, invoice_date=today, status=Invoice.ACTIVE)
                   .aggregate(total=Sum('total'), count=Count('id')))
    received_today = (Payment.objects.filter(company=company, voided=False, received_at__date=today)
                      .aggregate(total=Sum('amount')))['total'] or ZERO
    month_spent = (Expense.objects.filter(company=company, voided=False, spent_on__range=(today.replace(day=1), today))
                   .aggregate(total=Sum('amount')))['total'] or ZERO
    held = CanEntry.objects.filter(company=company).aggregate(out=Sum('cans_out'), inn=Sum('cans_in'))
    owed = list(owing_customers(company).values_list('due', flat=True))
    return {
        'date': today,
        'kpis': {
            'sales_today': sales_today['total'] or ZERO,
            'invoices_today': sales_today['count'],
            'orders_today': orders.filter(order_date=today).exclude(status=O.CANCELLED).count(),
            'to_dispatch': orders.filter(status__in=[O.CONFIRMED, O.INVOICED, O.NOT_DELIVERED], delivery_type=O.DELIVERY,
                                         required_date__lte=today).count(),
            'to_collect': orders.filter(status__in=[O.CONFIRMED, O.INVOICED], delivery_type=O.PICKUP,
                                        required_date__lte=today).count(),
            'out_for_delivery': orders.filter(status=O.OUT).count(),
            'not_delivered': orders.filter(status=O.NOT_DELIVERED).count(),
            'awaiting_approval': orders.filter(approval=O.AWAITING).exclude(status=O.CANCELLED).count(),
            'received_today': received_today,
            **staff_money_totals(company),                     # with_staff, owed_to_staff
            'expenses_month': month_spent,
            'cans_out': (held['out'] or 0) - (held['inn'] or 0),
            'customer_dues': sum(owed, ZERO),           # = the Customer dues report's total
            'customers_owing': len(owed),
        },
    }
