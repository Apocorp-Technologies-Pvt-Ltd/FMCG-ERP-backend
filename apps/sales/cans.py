# apps/sales/cans.py — how many returnable cans an order needs.
#
# The mix of each flavour goes in its OWN 10-litre cans (flavours never share a can). Inside a can the mix is packed
# in packs of 10, 5 and 1 litre, so a flavour is ordered in whole litres:
#   Chocolate 23 L → 3 cans (10 + 10 + 3) — packs 10, 10, 1, 1, 1
#   Mango      7 L → 1 can  (7)           — packs 5, 1, 1
#   order total    → 4 cans → deposit 4 × ₹50 = ₹200
import math
from decimal import Decimal

PACK_SIZES = (10, 5, 1)
CAN_LITRES = 10


def in_cans(product):
    """Litre products marked "goes out in returnable cans"."""
    return product.unit == 'L' and product.returnable_can


def is_whole(quantity):
    quantity = Decimal(quantity)
    return quantity == quantity.to_integral_value()


def cans_for(litres):
    litres = Decimal(litres)
    return math.ceil(litres / CAN_LITRES) if litres > 0 else 0


def packs_for(litres):
    """[(10, 2), (1, 3)] for 23 litres — the fewest packs."""
    left = int(Decimal(litres))
    packs = []
    for size in PACK_SIZES:
        count, left = divmod(left, size)
        if count:
            packs.append((size, count))
    return packs


def packs_text(litres):
    return ' + '.join(f'{count} × {size} L' for size, count in packs_for(litres))


def order_cans(lines):
    """Total cans for order lines given as (product, quantity) pairs."""
    return sum(cans_for(quantity) for product, quantity in lines if in_cans(product))
