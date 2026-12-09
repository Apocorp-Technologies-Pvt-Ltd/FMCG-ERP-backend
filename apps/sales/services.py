# apps/sales/services.py — the order and invoice rules. Every change locks the order row first, so a laptop and a
# tablet acting on the same order at the same moment cannot both succeed.
#
#   Confirmed ──invoice──▶ Invoiced ──dispatch──▶ Out for delivery ──▶ Delivered
#        │                    │  └──customer pickup──────────────────────▲      ▲
#        │                    │                      └─failed─▶ Not delivered ─┘ (re-dispatch)
#        └──── owner cancels (with a reason) from any state except Out for delivery ───▶ Cancelled
from django.db import transaction
from django.utils import timezone

from apps.masters.models import Customer, CustomerRate
from core.exceptions import Conflict, RuleError
from core.gst import state_name
from core.models import audit
from core.money import amount_in_words, inr
from core.numbering import next_document_number
from core.permissions import can, need

from .calc import BadFreight, DiscountTooBig, LineIn, compute
from .cans import in_cans, is_whole, order_cans
from .models import Invoice, InvoiceLine, OrderLine, SalesOrder

O = SalesOrder
BILL_FIELDS = ('customer', 'order_date', 'discount', 'lines')


def is_intra_state(company, customer_state):
    """A blank customer state means the business's own state."""
    buyer = customer_state or company.state_code
    return not company.state_code or buyer == company.state_code


def active_invoice(order):
    return order.invoices.filter(status=Invoice.ACTIVE).first()


def lock(order):
    return SalesOrder.objects.select_for_update().select_related('customer', 'company').get(pk=order.pk)


def need_reason(reason):
    reason = ' '.join(str(reason or '').split())
    if len(reason) < 3:
        raise RuleError('Please write the reason.')
    return reason[:300]


# ── order ────────────────────────────────────────────────────────────────────────────────────────────────────────────

def _merge_lines(lines):
    """The same product once per order: adding it again adds to the quantity (the last rate typed wins)."""
    merged = {}
    for line in lines:
        product = line['product']
        if product.id in merged:
            merged[product.id]['quantity'] += line['quantity']
            merged[product.id]['rate'] = line['rate']
            merged[product.id]['discount_pct'] = line.get('discount_pct', 0)
        else:
            merged[product.id] = dict(line)
    return list(merged.values())


def _bill_changed(order, data, lines):
    if 'customer' in data and data['customer'].id != order.customer_id:
        return True
    if 'order_date' in data and data['order_date'] != order.order_date:
        return True
    if 'discount' in data and data['discount'] != order.discount:
        return True
    if 'freight' in data and data['freight'] != order.freight:
        return True
    if 'po_number' in data and data['po_number'] != order.po_number:
        return True
    if lines is not None:
        old = {(l.product_id, l.quantity, l.rate, l.discount_pct) for l in order.lines.all()}
        new = {(l['product'].id, l['quantity'], l['rate'], l.get('discount_pct', 0)) for l in lines}
        return old != new
    return False


def save_order(user, data, order=None):
    """Create (order=None) or change an order. `data` is OrderWriteSerializer.validated_data."""
    company = user.company
    today = timezone.localdate()
    issue = data.pop('issue_invoice', False)
    approve = data.pop('approve_credit', False)
    typed_out = data.pop('cans_out', None)            # full cans typed by the counter (None = worked out from the items)
    lines = _merge_lines(data['lines']) if 'lines' in data else None

    with transaction.atomic():
        if order is None:
            order = SalesOrder(company=company, created_by=user, status=O.CONFIRMED)
            order_date = data.get('order_date') or today
            if order_date != today:
                need(user, 'sales.backdate_salesorder')
            existing_lines = {}
        else:
            order = lock(order)
            expected = data.pop('updated_at', None)
            if expected and expected != order.updated_at:
                raise Conflict()
            if order.status == O.CANCELLED:
                raise RuleError('This order is cancelled and cannot be changed.')
            if order.status == O.OUT:
                raise RuleError('The order is out for delivery. Record the delivery outcome first.')
            order_date = data.get('order_date', order.order_date)
            if order_date != order.order_date:
                need(user, 'sales.backdate_salesorder')
            if lines is None and ('customer' in data or 'discount' in data or 'freight' in data):
                # a new customer (rates, state), discount or freight changes the totals: work them out from the items
                lines = [{'product': l.product, 'quantity': l.quantity, 'rate': l.rate, 'discount_pct': l.discount_pct}
                         for l in order.lines.select_related('product')]
            if _bill_changed(order, data, lines):
                invoice = active_invoice(order)
                if invoice:
                    raise RuleError(f'Invoice {invoice.number} is already issued. The owner must cancel it first '
                                    'to change the customer, date, items, discount, freight or PO number.')
                if order.status in (O.DELIVERED, O.NOT_DELIVERED):
                    need(user, 'sales.change_dispatched_salesorder')
            elif order.status == O.DELIVERED:
                raise RuleError('This order is already delivered.')
            existing_lines = {l.product_id: l for l in order.lines.all()}

        if order_date > today:
            raise RuleError('The order date cannot be in the future.')

        customer = data.get('customer', order.customer if order.pk else None)
        if not customer.is_active and (order.pk is None or customer.id != order.customer_id):
            raise RuleError(f'{customer.name} is switched off and cannot get new orders.')

        address = data.get('delivery_address', order.delivery_address if order.pk else None)
        if address is not None and address.customer_id != customer.id:
            if 'delivery_address' in data:
                raise RuleError('That drop location belongs to another customer.')
            address = None                       # the customer was changed: use the new customer's default
        if address is not None and not address.is_active and address.pk != order.delivery_address_id:
            raise RuleError('That drop location is switched off. Choose another one.')
        if address is None:
            address = customer.default_address
            if address is None:
                raise RuleError(f'{customer.name} has no active drop location. Add one on the customer page.')

        previous_customer_id = order.customer_id
        old_discount = order.discount if order.pk else None
        order.customer = customer
        order.delivery_address = address
        order.order_date = order_date
        order.required_date = data.get('required_date') or (order.required_date if order.pk else today)
        if order.required_date < order_date:
            raise RuleError('The delivery date cannot be before the order date.')
        for field in ('delivery_type', 'remarks', 'po_number'):
            if field in data:
                setattr(order, field, data[field])
        from apps.ledger.services import cans_counted
        counted = bool(order.pk) and cans_counted(order)
        old_returned = order.cans_returned if order.pk else None
        old_previous = order.previous_cans if order.pk else None
        old_out = order.cans_out if order.pk else None
        if counted and ((typed_out is not None and typed_out != order.cans_out)
                        or ('cans_returned' in data and data['cans_returned'] != order.cans_returned)
                        or ('previous_cans' in data and data['previous_cans'] != order.previous_cans)):
            raise RuleError('The cans of this order are already counted. Correct them with "Cans & deposit" on the customer page.')
        if 'cans_returned' in data:
            order.cans_returned = data['cans_returned']
        if 'previous_cans' in data:
            order.previous_cans = data['previous_cans']
        elif 'cans_returned' in data and order.previous_cans > order.cans_returned:
            order.previous_cans = order.cans_returned
        if 'discount' in data:
            order.discount = data['discount'] if company.show_discount else 0
        if 'freight' in data:
            order.freight = data['freight']
        if order.discount != (old_discount or 0) and order.discount:
            need(user, 'sales.give_discount')

        if lines is not None:
            customer_rates = dict(CustomerRate.objects.filter(customer=customer).values_list('product_id', 'rate'))
            for line in lines:
                product = line['product']
                if not product.is_active and product.id not in existing_lines:
                    raise RuleError(f'{product.name} is switched off and cannot be added to an order.')
                if in_cans(product) and not is_whole(line['quantity']):
                    raise RuleError(f'{product.name}: enter whole litres. The mix is packed in 10, 5 and 1 litre packs.')
                previous = existing_lines.get(product.id)
                line['list_rate'] = previous.list_rate if previous else customer_rates.get(product.id, product.default_rate)
                # without "change rates" only the usual rate (or the rate the line already had) is accepted
                if line['rate'] != line['list_rate'] and not (previous and line['rate'] == previous.rate):
                    need(user, 'sales.change_rate')
                # a new or changed line discount needs "give a discount" (an unchanged one may stay)
                pct = line.get('discount_pct') or 0
                if pct and not (previous and pct == previous.discount_pct):
                    need(user, 'sales.give_discount')
            _apply_totals(order, lines)
        worked_out = None
        if not (counted):
            worked_out = _apply_cans(order, lines, customer_changed=bool(order.pk) and customer.id != previous_customer_id,
                                     returned_changed=old_returned != order.cans_returned or old_previous != order.previous_cans,
                                     typed_out=typed_out)
        if order.pk and customer.id != previous_customer_id and order.approval:
            # a credit hold or approval was for the other customer: check this one afresh
            order.approval, order.approved_value, order.approved_by, order.approved_at = '', None, None, None
            order.credit_limit_seen = order.exposure_seen = None
        if order.number == '':
            order.number = next_document_number(company, 'order', company.prefix_order, order_date)
        order.save()

        if typed_out is not None and typed_out != worked_out and typed_out != old_out:
            # fewer (or more) full cans than the items need changes the deposit: keep a record of who typed it
            audit(user, 'cans_set_by_hand', 'order', order.pk, order.number, worked_out=worked_out, typed=typed_out)

        if lines is not None:
            order.lines.all().delete()
            OrderLine.objects.bulk_create([
                OrderLine(order=order, position=i, product=l['product'], quantity=l['quantity'], unit=l['product'].unit,
                          rate=l['rate'], list_rate=l['list_rate'], discount_pct=l.get('discount_pct') or 0,
                          line_discount=l['line_discount'], amount=l['amount'])
                for i, l in enumerate(lines)
            ])
        # not for an invoiced order, nor a delivered one being corrected (the goods are already with the customer)
        if order.status not in (O.CANCELLED, O.DELIVERED) and active_invoice(order) is None:
            check_credit(user, order, approve=approve)
        release_waiting(user, customer)                 # a smaller order may bring the customer's others within the limit
        if previous_customer_id and previous_customer_id != customer.id:
            release_waiting(user, Customer.objects.get(pk=previous_customer_id))
        if issue and order.approval != O.AWAITING:      # over the credit limit: saved, but not invoiced until approved
            issue_invoice(user, order)
    return order


def check_credit(user, order, approve=False):
    """The client's SOP: an order that takes the customer over their credit limit is saved, but waits for management's
    approval before it can be invoiced, dispatched or collected. Checked whenever an order without an invoice is saved,
    and again for a waiting order before invoicing and after a payment, a cancelled order or a new limit (any of these
    may bring the customer back within it). With `approve`, a login allowed to approve approves it at once."""
    from apps.ledger.services import customer_exposure
    limit = order.customer.credit_limit
    if limit is None and order.approval != O.AWAITING:
        return order                                     # no limit: nothing to check
    exposure = customer_exposure(order.customer) if limit is not None else None
    value = order.total + order.deposit
    before = order.approval
    if limit is None or exposure <= limit:
        if order.approval == O.AWAITING:                 # back within the limit, or the limit was taken off
            order.approval, order.credit_limit_seen, order.exposure_seen = '', None, None
    else:
        order.credit_limit_seen, order.exposure_seen = limit, exposure
        if order.approval == O.APPROVED and value <= (order.approved_value or 0):
            pass                                         # already approved for this much
        elif approve:
            need(user, 'sales.approve_credit')
            order.approval, order.approved_value = O.APPROVED, value
            order.approved_by, order.approved_at = user, timezone.now()
        else:
            order.approval, order.approved_value, order.approved_by, order.approved_at = O.AWAITING, None, None, None
    order.save(update_fields=['approval', 'credit_limit_seen', 'exposure_seen', 'approved_value', 'approved_by', 'approved_at'])
    if order.approval != before:
        action = {O.APPROVED: 'credit_approved', O.AWAITING: 'credit_hold', '': 'credit_released'}[order.approval]
        audit(user, action, 'order', order.pk, order.number, customer=order.customer.name,
              limit='' if limit is None else str(limit), owes='' if exposure is None else str(exposure),
              order_value=str(value))
    return order


def release_waiting(user, customer):
    """Re-checks the customer's orders waiting over the credit limit and releases them if the customer is back within it
    (after a payment, a cancelled or smaller order, or a new limit). Returns how many were released.
    An order another device is changing at this moment is skipped, never waited for (so two devices can never lock each
    other): that change checks its own order anyway."""
    released = 0
    with transaction.atomic():
        waiting = (SalesOrder.objects.select_for_update(of=('self',), skip_locked=True).select_related('customer')
                   .filter(customer=customer, approval=O.AWAITING).exclude(status=O.CANCELLED))
        for order in waiting:
            check_credit(user, order)
            released += order.approval != O.AWAITING
    return released


def approve_credit(user, order):
    """Management approves an order waiting over the customer's credit limit."""
    need(user, 'sales.approve_credit')
    with transaction.atomic():
        order = lock(order)
        if order.status == O.CANCELLED:
            raise RuleError('This order is cancelled.')
        if order.approval != O.AWAITING:
            raise RuleError('This order is not waiting for approval.')
        check_credit(user, order, approve=True)
    return order


def _apply_cans(order, lines, customer_changed, returned_changed, typed_out=None):
    """Full cans out = each flavour in its own 10-litre cans, unless the counter typed the number (`typed_out`). Empties
    back may not exceed the cans the customer holds (minus empties already promised on their other open orders).
    Deposit = ₹ per can × cans out, minus ₹ per can × empties back (never more back than the deposit they paid).
    Returns the number of cans the items need."""
    from apps.ledger.services import customer_cans, order_deposit
    if lines is not None:
        pairs = [(l['product'], l['quantity']) for l in lines]
    else:
        pairs = [(l.product, l.quantity) for l in order.lines.select_related('product')] if order.pk else []
    worked_out = order_cans(pairs)
    if typed_out is not None:
        cans_out = typed_out
    elif lines is None and order.pk:
        cans_out = order.cans_out                  # items unchanged: keep the count (it may have been typed)
    else:
        cans_out = worked_out
    is_new = order.pk is None
    if not (is_new or customer_changed or returned_changed or cans_out != order.cans_out):
        return worked_out
    if order.previous_cans > order.cans_returned:
        raise RuleError('Previous untracked cans cannot be more than empty cans brought back.')
    free = customer_cans(order.customer, exclude_order=order)
    tracked_returned = order.cans_returned - order.previous_cans
    if tracked_returned > free['available_cans']:
        n = free['available_cans']
        raise RuleError(f'{order.customer.name} has only {n} empty can{"" if n == 1 else "s"} to give back '
                        f'(holds {free["cans"]}). Lower the empty cans brought back.')
    order.cans_out = cans_out
    order.deposit = order_deposit(cans_out, order.cans_returned, order.company.can_deposit, free['available_deposit'])
    return worked_out


def _apply_totals(order, lines):
    company = order.company
    try:
        result = compute([LineIn(l['quantity'], l['rate'], l['product'].gst_rate, l.get('discount_pct') or 0) for l in lines],
                         order.discount,
                         with_gst=company.gst_enabled, intra_state=is_intra_state(company, order.customer.state_code),
                         freight=order.freight)
    except (DiscountTooBig, BadFreight) as exc:
        raise RuleError(str(exc)) from exc
    for line, computed in zip(lines, result['lines']):
        line['amount'] = computed['amount']
        line['line_discount'] = computed['line_discount']
    for field in BILL_FIELDS:
        setattr(order, field, result[field])


BILL_FIELDS = ('subtotal', 'discount', 'freight', 'tax_total', 'round_off', 'total')


# ── invoice ──────────────────────────────────────────────────────────────────────────────────────────────────────────

def issue_invoice(user, order):
    """Issue the invoice for an order (or return the one already issued — a double tap never makes two)."""
    with transaction.atomic():
        order = lock(order)
        existing = active_invoice(order)
        if existing:
            return existing
        if order.status == O.CANCELLED:
            raise RuleError('This order is cancelled.')
        if order.status == O.OUT:
            raise RuleError('The order is out for delivery. Record the delivery outcome first.')
        if order.approval == O.AWAITING:
            check_credit(user, order)                   # a payment since may have brought them back under the limit
            if order.approval == O.AWAITING:
                raise RuleError(f'Order {order.number} takes {order.customer.name} over the credit limit of '
                                f'{inr(order.credit_limit_seen)}. It waits for the owner\'s approval before it can be '
                                'invoiced, dispatched or collected.')
        lines = list(order.lines.select_related('product'))
        if not lines:
            raise RuleError('The order has no items.')

        company = order.company
        customer = order.customer
        with_gst = company.gst_enabled
        if with_gst:
            missing = [l.product.name for l in lines if not l.product.hsn or l.product.gst_rate is None]
            if missing:
                raise RuleError('GST billing is ON, but these products have no HSN code or GST %: ' + ', '.join(missing))
        intra = is_intra_state(company, customer.state_code)
        result = compute([LineIn(l.quantity, l.rate, l.product.gst_rate, l.discount_pct) for l in lines], order.discount,
                         with_gst=with_gst, intra_state=intra, freight=order.freight)

        today = timezone.localdate()
        kind = Invoice.TAX if with_gst else Invoice.PLAIN
        series, prefix = ('tax_invoice', company.prefix_tax_invoice) if with_gst else ('invoice', company.prefix_invoice)
        buyer_state = customer.state_code or company.state_code
        # the letterhead as it is today (frozen: a reprint shows it as issued); GST details only on tax invoices
        seller = {'name': company.name, 'address': company.address, 'mobile': company.mobile, 'email': company.email,
                  'brand_name': company.brand_name, 'fssai_no': company.fssai_no,
                  'fssai_expiry': company.fssai_expiry.isoformat() if company.fssai_expiry else '', 'pan': company.pan}
        buyer = {'id': customer.id, 'code': customer.code, 'name': customer.name, 'contact_person': customer.contact_person,
                 'mobile': customer.mobile, 'email': customer.email, 'address': customer.billing_address,
                 'fssai_no': customer.fssai_no, 'fssai_expiry': customer.fssai_expiry.isoformat() if customer.fssai_expiry else ''}
        if with_gst:
            seller.update(gstin=company.gstin, state_code=company.state_code, state_name=state_name(company.state_code))
            buyer.update(gstin=customer.gstin, state_code=buyer_state, state_name=state_name(buyer_state))

        invoice = Invoice.objects.create(
            company=company, order=order, customer=customer, kind=kind, invoice_date=today, created_by=user,
            number=next_document_number(company, series, prefix, today),
            title='Tax Invoice' if with_gst else company.invoice_title,
            seller=seller, buyer=buyer, intra_state=intra, po_number=order.po_number,
            footer={'bank_details': company.bank_details, 'footer_note': company.footer_note,
                    'declaration': company.declaration},
            subtotal=result['subtotal'], discount=result['discount'], freight=result['freight'],
            taxable_value=result['taxable_value'],
            cgst=result['cgst'], sgst=result['sgst'], igst=result['igst'], tax_total=result['tax_total'],
            round_off=result['round_off'], total=result['total'], total_words=amount_in_words(result['total']),
            tax_words=amount_in_words(result['tax_total']) if with_gst else '',
        )
        InvoiceLine.objects.bulk_create([
            InvoiceLine(invoice=invoice, position=i + 1, product=l.product, name=l.product.name,
                        hsn=l.product.hsn if with_gst else '', quantity=l.quantity, unit=l.unit, rate=l.rate,
                        **computed)
            for i, (l, computed) in enumerate(zip(lines, result['lines']))
        ])
        # the order shows exactly what the customer was billed
        for field in BILL_FIELDS:
            setattr(order, field, result[field])
        if order.status == O.CONFIRMED:
            order.status = O.INVOICED
        order.save()
    return invoice


def cancel_invoice(user, invoice, reason):
    """Owner only. The number stays in the series (shown as cancelled); the order can then be changed and re-billed."""
    need(user, 'sales.cancel_invoice')
    reason = need_reason(reason)
    with transaction.atomic():
        order = lock(invoice.order)
        invoice = Invoice.objects.select_for_update().get(pk=invoice.pk)
        if invoice.status != Invoice.ACTIVE:
            raise RuleError('This invoice is already cancelled.')
        if order.status == O.OUT:
            raise RuleError('The order is out for delivery. Record the delivery outcome first.')
        invoice.status = Invoice.CANCELLED
        invoice.cancel_reason = reason
        invoice.cancelled_at = timezone.now()
        invoice.cancelled_by = user
        invoice.save()
        if order.status == O.INVOICED:
            order.status = O.CONFIRMED
            order.save()
        audit(user, 'invoice_cancelled', 'invoice', invoice.pk, invoice.number, reason=reason, order=order.number,
              total=str(invoice.total))
    return invoice


def cancel_order(user, order, reason):
    need(user, 'sales.cancel_salesorder')
    reason = need_reason(reason)
    with transaction.atomic():
        order = lock(order)
        if order.status == O.CANCELLED:
            raise RuleError('This order is already cancelled.')
        if order.status == O.OUT:
            raise RuleError('The order is out for delivery. Recall the driver or record "Not delivered – refused" first.')
        invoice = active_invoice(order)
        if invoice:
            invoice.status = Invoice.CANCELLED
            invoice.cancel_reason = reason
            invoice.cancelled_at = timezone.now()
            invoice.cancelled_by = user
            invoice.save()
        order.status = O.CANCELLED
        order.cancel_reason = reason
        order.cancelled_at = timezone.now()
        order.cancelled_by = user
        order.save()
        if order.cans_returned:
            # the customer already handed over empty cans with this order: they stay counted as returned
            from apps.ledger.services import post_order_cans
            post_order_cans(user, order, returns_only=True)
        audit(user, 'order_cancelled', 'order', order.pk, order.number, reason=reason,
              invoice=invoice.number if invoice else '')
        release_waiting(user, order.customer)          # the customer's other orders may now be within the limit
    return order


def collect_pickup(user, order, received_by, cans_returned=None, previous_cans=None, payment=None, at=None):
    """A customer-pickup order handed over at the counter: Invoiced → Delivered. Counts its cans, and records the
    payment if one was taken."""
    from apps.ledger import services as ledger
    if payment:
        need(user, 'ledger.add_payment')
    with transaction.atomic():
        order = lock(order)
        if order.status not in (O.CONFIRMED, O.INVOICED, O.NOT_DELIVERED):
            raise RuleError(f'This order is {order.get_status_display().lower()} and cannot be marked as collected.')
        issue_invoice(user, order)
        order.refresh_from_db()
        if cans_returned is not None:
            order.cans_returned = cans_returned
        if previous_cans is not None:
            order.previous_cans = previous_cans
        elif cans_returned is not None and order.previous_cans > order.cans_returned:
            order.previous_cans = order.cans_returned
        ledger.settle_order_cans(order)
        order.delivery_type = O.PICKUP
        order.status = O.DELIVERED
        order.delivered_at = at or timezone.now()
        order.received_by = received_by
        order.save()
        ledger.post_order_cans(user, order, at=order.delivered_at)
        if payment:
            ledger.record_payment(user, order.customer, payment['amount'], payment['mode'], payment['received_by'],
                                  order=order, reference=payment.get('reference', ''), at=order.delivered_at)
    return order


def mark_printed(invoice):
    """Counts prints; every print after the first is marked REPRINT."""
    with transaction.atomic():
        invoice = Invoice.objects.select_for_update().get(pk=invoice.pk)
        reprint = invoice.print_count > 0
        invoice.print_count += 1
        invoice.save(update_fields=['print_count', 'updated_at'])
    return invoice, reprint


def order_actions(order, user):
    """What the screen may offer for this order right now (the server checks again when it is pressed)."""
    may = lambda perm: can(user, perm)  # noqa: E731
    status = order.status
    invoice = order.active_invoice
    live = status not in (O.CANCELLED, O.OUT)
    change = may('sales.change_salesorder')
    return {
        'edit': change and live and invoice is None and (
            status == O.CONFIRMED or (may('sales.change_dispatched_salesorder') and status != O.CONFIRMED)),
        'edit_details': change and live and status != O.DELIVERED,
        'invoice': may('sales.add_invoice') and live and invoice is None and order.approval != O.AWAITING,
        'print_invoice': may('sales.print_invoice') and invoice is not None,
        'dispatch': may('logistics.add_dispatch') and status in (O.CONFIRMED, O.INVOICED, O.NOT_DELIVERED)
        and order.approval != O.AWAITING,
        'print_challan': may('logistics.view_dispatch') and bool(order.challan_number),
        'record_delivery': may('logistics.change_dispatch') and status == O.OUT,
        'collect': may('logistics.change_dispatch') and status in (O.CONFIRMED, O.INVOICED, O.NOT_DELIVERED)
        and order.delivery_type == O.PICKUP and order.approval != O.AWAITING,
        'approve_credit': may('sales.approve_credit') and order.approval == O.AWAITING and status != O.CANCELLED,
        'cancel': may('sales.cancel_salesorder') and live,
        'cancel_invoice': may('sales.cancel_invoice') and invoice is not None and status != O.OUT,
        'record_payment': may('ledger.add_payment') and status != O.CANCELLED,
        'void_payment': may('ledger.void_payment'),
    }
