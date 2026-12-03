# core/money.py — rupee rounding and amounts in words (Indian system: thousand, lakh, crore).
from decimal import ROUND_HALF_UP, Decimal

PAISA = Decimal('0.01')
RUPEE = Decimal('1')
ZERO = Decimal('0.00')


def q2(value):
    return Decimal(value).quantize(PAISA, ROUND_HALF_UP)


def to_rupee(value):
    return Decimal(value).quantize(RUPEE, ROUND_HALF_UP)


_ONES = ['', 'One', 'Two', 'Three', 'Four', 'Five', 'Six', 'Seven', 'Eight', 'Nine', 'Ten', 'Eleven', 'Twelve',
         'Thirteen', 'Fourteen', 'Fifteen', 'Sixteen', 'Seventeen', 'Eighteen', 'Nineteen']
_TENS = ['', '', 'Twenty', 'Thirty', 'Forty', 'Fifty', 'Sixty', 'Seventy', 'Eighty', 'Ninety']


def _below_100(n):
    if n < 20:
        return _ONES[n]
    return _TENS[n // 10] + (f' {_ONES[n % 10]}' if n % 10 else '')


def _below_1000(n):
    hundreds, rest = divmod(n, 100)
    parts = [f'{_ONES[hundreds]} Hundred'] if hundreds else []
    if rest:
        parts.append(_below_100(rest))
    return ' '.join(parts)


def number_in_words(n):
    """12,34,56,789 → 'Twelve Crore Thirty Four Lakh Fifty Six Thousand Seven Hundred Eighty Nine'."""
    n = int(n)
    if n == 0:
        return 'Zero'
    crore, n = divmod(n, 10 ** 7)
    lakh, n = divmod(n, 10 ** 5)
    thousand, n = divmod(n, 1000)
    parts = []
    if crore:
        parts.append(f'{number_in_words(crore)} Crore')
    if lakh:
        parts.append(f'{_below_100(lakh)} Lakh')
    if thousand:
        parts.append(f'{_below_100(thousand)} Thousand')
    if n:
        parts.append(_below_1000(n))
    return ' '.join(parts)


def inr(value):
    """Decimal('116820.5') → '₹1,16,820.50' (Indian grouping) for messages."""
    value = q2(value)
    sign = '-' if value < 0 else ''
    whole, _, paise = f'{abs(value):.2f}'.partition('.')
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        whole = ','.join(groups + [tail])
    return f'{sign}₹{whole}.{paise}'


def amount_in_words(amount):
    """Decimal('1250.50') → 'Rupees One Thousand Two Hundred Fifty and Fifty Paise Only'."""
    amount = q2(amount)
    negative = amount < 0
    amount = abs(amount)
    rupees = int(amount)
    paise = int((amount - rupees) * 100)
    text = f'Rupees {number_in_words(rupees)}'
    if paise:
        text += f' and {_below_100(paise)} Paise'
    return ('Minus ' if negative else '') + text + ' Only'
