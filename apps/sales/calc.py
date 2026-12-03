# apps/sales/calc.py — the one place totals are worked out (order screen, invoice, reports all agree).
#
#   amount      = quantity × rate, less the line's own discount % (both to the paisa)
#   sub-total   = sum of amounts
#   discount    = flat ₹, shared across lines in proportion to their amounts (so each line's taxable value is right)
#   freight     = transport charged on the bill, flat ₹. Under GST it is part of the value of the goods (charged by the
#                 seller with the supply), so it is shared across lines in proportion to their value after discount and
#                 taxed at each line's rate — the same as Tally's "additional cost, apportioned by value".
#   GST         = per line on its taxable value: CGST + SGST (half each) inside the business's state, IGST outside
#   grand total = taxable value + GST, rounded to the nearest rupee; the difference is the round-off
from dataclasses import dataclass
from decimal import Decimal

from core.money import ZERO, q2, to_rupee


@dataclass
class LineIn:
    quantity: Decimal
    rate: Decimal
    gst_rate: Decimal = ZERO
    discount_pct: Decimal = ZERO       # this line's discount, 0–100 %


class DiscountTooBig(ValueError):
    pass


class BadFreight(ValueError):
    pass


def share_out(value, weights):
    """Split a flat ₹ value across lines by weight; rounding paise go to the biggest line."""
    total = sum(weights, ZERO)
    if not value or not total:
        return [ZERO for _ in weights]
    shares = [q2(value * w / total) for w in weights]
    leftover = value - sum(shares, ZERO)
    if leftover:
        biggest = max(range(len(weights)), key=lambda i: weights[i])
        shares[biggest] += leftover
    return shares


def compute(lines, discount=ZERO, with_gst=False, intra_state=True, freight=ZERO):
    gross = [q2(Decimal(line.quantity) * Decimal(line.rate)) for line in lines]
    pcts = [Decimal(line.discount_pct or 0) for line in lines]
    if any(p < 0 or p > 100 for p in pcts):
        raise DiscountTooBig('A line discount must be between 0 and 100 %.')
    line_discounts = [q2(g * p / 100) for g, p in zip(gross, pcts)]
    amounts = [g - d for g, d in zip(gross, line_discounts)]
    subtotal = sum(amounts, ZERO)
    discount = q2(discount or 0)
    if discount < 0 or discount > subtotal:
        raise DiscountTooBig('The discount cannot be more than the sub-total.')
    freight = q2(freight or 0)
    if freight < 0:
        raise BadFreight('Freight / transport cannot be less than 0.')
    shares = share_out(discount, amounts)
    after_discount = [a - s for a, s in zip(amounts, shares)]
    # a 100 % discount leaves no value to share freight by: share it by the line amounts instead
    freight_shares = share_out(freight, after_discount if sum(after_discount, ZERO) else amounts)

    out = []
    cgst_total = sgst_total = igst_total = ZERO
    for line, amount, share, carried, pct, line_discount in zip(lines, amounts, shares, freight_shares, pcts, line_discounts):
        taxable = amount - share + carried
        cgst = sgst = igst = ZERO
        rate = Decimal(line.gst_rate or 0) if with_gst else ZERO
        if with_gst and rate:
            if intra_state:
                cgst = sgst = q2(taxable * rate / 200)
            else:
                igst = q2(taxable * rate / 100)
        cgst_total += cgst
        sgst_total += sgst
        igst_total += igst
        out.append({'discount_pct': pct, 'line_discount': line_discount,
                    'amount': amount, 'discount_share': share, 'freight_share': carried, 'taxable_value': taxable,
                    'gst_rate': rate, 'cgst': cgst, 'sgst': sgst, 'igst': igst})

    taxable_value = subtotal - discount + freight
    tax_total = cgst_total + sgst_total + igst_total
    before_rounding = taxable_value + tax_total
    total = q2(to_rupee(before_rounding))
    return {
        'lines': out,
        'subtotal': subtotal,
        'discount': discount,
        'freight': freight,
        'taxable_value': taxable_value,
        'cgst': cgst_total,
        'sgst': sgst_total,
        'igst': igst_total,
        'tax_total': tax_total,
        'round_off': total - before_rounding,
        'total': total,
    }
