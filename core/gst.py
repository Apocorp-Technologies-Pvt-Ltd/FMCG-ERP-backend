# core/gst.py — Indian states with their GST codes, and GSTIN checking (format + check character).
import re

STATES = {
    '01': 'Jammu and Kashmir', '02': 'Himachal Pradesh', '03': 'Punjab', '04': 'Chandigarh', '05': 'Uttarakhand',
    '06': 'Haryana', '07': 'Delhi', '08': 'Rajasthan', '09': 'Uttar Pradesh', '10': 'Bihar', '11': 'Sikkim',
    '12': 'Arunachal Pradesh', '13': 'Nagaland', '14': 'Manipur', '15': 'Mizoram', '16': 'Tripura', '17': 'Meghalaya',
    '18': 'Assam', '19': 'West Bengal', '20': 'Jharkhand', '21': 'Odisha', '22': 'Chhattisgarh', '23': 'Madhya Pradesh',
    '24': 'Gujarat', '26': 'Dadra and Nagar Haveli and Daman and Diu', '27': 'Maharashtra', '29': 'Karnataka',
    '30': 'Goa', '31': 'Lakshadweep', '32': 'Kerala', '33': 'Tamil Nadu', '34': 'Puducherry',
    '35': 'Andaman and Nicobar Islands', '36': 'Telangana', '37': 'Andhra Pradesh', '38': 'Ladakh',
    '97': 'Other Territory',
}
STATE_CHOICES = sorted(STATES.items(), key=lambda kv: kv[1])

_GSTIN_RE = re.compile(r'^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$')
_CHARS = '0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ'


def gstin_check_char(first14):
    total = 0
    for i, ch in enumerate(first14):
        product = _CHARS.index(ch) * (2 if i % 2 else 1)
        total += product // 36 + product % 36
    return _CHARS[(36 - total % 36) % 36]


def gstin_problem(value):
    """None when the GSTIN is valid, otherwise a plain-language reason."""
    if len(value) != 15:
        return 'A GSTIN has exactly 15 characters.'
    if not _GSTIN_RE.match(value):
        return 'This is not in the GSTIN format (e.g. 27ABCDE1234F1Z5).'
    if value[:2] not in STATES:
        return f'The first two digits ({value[:2]}) are not a GST state code.'
    if gstin_check_char(value[:14]) != value[14]:
        return 'The last character does not match — please re-check the GSTIN for a typing mistake.'
    return None


def state_name(code):
    return STATES.get(code or '', '')


_PAN_RE = re.compile(r'^[A-Z]{5}[0-9]{4}[A-Z]$')


def pan_problem(pan, gstin=''):
    """None when the PAN is valid (and is the one inside the business GSTIN, if there is one)."""
    if not _PAN_RE.match(pan):
        return 'A PAN has 10 characters: 5 letters, 4 digits and a letter (e.g. ABCDE1234F).'
    if gstin and len(gstin) == 15 and gstin[2:12] != pan:
        return f'This PAN does not match the GSTIN — the PAN inside the GSTIN is {gstin[2:12]}.'
    return None


def fssai_problem(number):
    """None when it looks like an FSSAI licence / registration number: 14 digits."""
    return None if re.fullmatch(r'[0-9]{14}', number) else 'An FSSAI licence number has 14 digits.'
