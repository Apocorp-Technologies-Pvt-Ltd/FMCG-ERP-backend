"""Import WaWa Foods customers from Customer_Master_List_Updated.xlsx into a company.

Usage (from backend/):
  python data_imports/WaWa_Foods/import_customers.py --company wawafoods --dry-run
  python data_imports/WaWa_Foods/import_customers.py --company wawafoods
"""
import argparse
import os
import re
import sys
from pathlib import Path

import openpyxl

BASE_DIR = Path(__file__).resolve().parents[2]
DEFAULT_XLSX = Path(__file__).with_name('Customer_Master_List_Updated.xlsx')
SHEET_NAME = 'Customer Master'
PLACEHOLDER_FALLBACK_AREA = 'Pune'


def setup_django():
    if str(BASE_DIR) not in sys.path:
        sys.path.insert(0, str(BASE_DIR))
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
    import django
    django.setup()


def clean_str(value):
    return ' '.join(str(value or '').split())


def normalise_phone(value):
    """Return a 10-digit Indian phone string or '' if not valid 10 digits."""
    digits = re.sub(r'\D', '', str(value or ''))
    if len(digits) == 12 and digits.startswith('91'):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith('0'):
        digits = digits[1:]
    return digits if len(digits) == 10 else ''


def pick_area(raw_area):
    """Fit DeliveryAddress.area (max 60 chars) cleanly; keep first route when multiple are listed."""
    if not raw_area:
        return ''
    if len(raw_area) <= 60:
        return raw_area
    first = raw_area.split(';', 1)[0].strip()
    return first[:60]


def next_placeholder_mobile(code, row_index, used_mobiles):
    """Generate a deterministic unique 10-digit placeholder (000000XXXX) for customers missing a unique phone."""
    m = re.search(r'(\d+)$', code or '')
    seed = int(m.group(1)) if m else row_index
    while True:
        candidate = f'{seed:010d}'
        if candidate not in used_mobiles:
            return candidate
        seed += 1


def load_rows(xlsx_path):
    wb = openpyxl.load_workbook(xlsx_path, data_only=True, read_only=True)
    if SHEET_NAME not in wb.sheetnames:
        raise RuntimeError(f'Sheet "{SHEET_NAME}" not found in {xlsx_path}. Found: {wb.sheetnames}')
    ws = wb[SHEET_NAME]
    rows = ws.iter_rows(values_only=True)
    header = [clean_str(h) for h in next(rows)]
    col = {name: i for i, name in enumerate(header) if name}

    required_cols = ['Customer ID', 'Customer / account name']
    missing = [c for c in required_cols if c not in col]
    if missing:
        raise RuntimeError(f'Missing expected columns in "{SHEET_NAME}": {missing}')

    def cell(row, name):
        idx = col.get(name)
        return row[idx] if idx is not None and idx < len(row) else None

    parsed = []
    for row_index, row in enumerate(rows, start=2):
        name = clean_str(cell(row, 'Customer / account name'))[:120]
        if not name:
            continue
        code = (clean_str(cell(row, 'Customer ID')) or f'CUST-{row_index - 1:04d}')[:20]
        contact_person = clean_str(cell(row, 'Contact person'))[:80]
        raw_area = clean_str(cell(row, 'Delivery area / route'))
        area = pick_area(raw_area)
        full_address = (cell(row, 'Full address') or '').strip()
        billing_address = full_address or raw_area or PLACEHOLDER_FALLBACK_AREA
        email = clean_str(cell(row, 'Email'))[:120]
        if email and '@' not in email:
            email = ''
        gstin = re.sub(r'\s+', '', str(cell(row, 'GST number') or '')).upper()[:15]

        phones = []
        for pcol in ('Phone 1', 'Phone 2', 'Phone 3', 'Phone 4'):
            p = normalise_phone(cell(row, pcol))
            if p and p not in phones:
                phones.append(p)

        parsed.append({
            'row_index': row_index,
            'code': code,
            'name': name,
            'contact_person': contact_person,
            'area': area,
            'billing_address': billing_address,
            'email': email,
            'gstin': gstin,
            'phones': phones,
        })
    wb.close()
    return parsed


def import_customers(company_code, xlsx_path=DEFAULT_XLSX, dry_run=False):
    from django.db import transaction
    from apps.accounts.models import Company
    from apps.masters.models import Customer, DeliveryAddress

    company = Company.objects.filter(code=company_code.strip().lower()).first()
    if company is None:
        raise SystemExit(
            f'Company "{company_code}" does not exist. Create it first:\n'
            f'  python manage.py create_company --code {company_code} --name "WaWa Foods" --username owner'
        )

    rows = load_rows(xlsx_path)
    existing_codes = set(Customer.objects.filter(company=company).values_list('code', flat=True))
    used_mobiles = set(Customer.objects.filter(company=company).values_list('mobile', flat=True))

    stats = {
        'total_rows': len(rows),
        'created': 0,
        'skipped_existing': 0,
        'with_real_mobile': 0,
        'with_placeholder_mobile': 0,
        'shared_phones': [],
    }

    with transaction.atomic():
        for item in rows:
            if item['code'] in existing_codes:
                stats['skipped_existing'] += 1
                continue

            phones = list(item['phones'])
            primary_mobile = None
            alt_mobile = ''
            receiver_mobile = ''

            for idx, p in enumerate(phones):
                if p not in used_mobiles:
                    primary_mobile = p
                    remaining = [x for i, x in enumerate(phones) if i != idx]
                    if remaining:
                        alt_mobile = remaining[0]
                    break

            if primary_mobile is None:
                if phones:
                    # Shared phone (e.g. C043 sharing C011's mobile): keep real phone in alt_mobile & receiver_mobile
                    alt_mobile = phones[0]
                    receiver_mobile = phones[0]
                    stats['shared_phones'].append((item['code'], item['name'], phones[0]))
                primary_mobile = next_placeholder_mobile(item['code'], item['row_index'], used_mobiles)
                stats['with_placeholder_mobile'] += 1
            else:
                stats['with_real_mobile'] += 1

            used_mobiles.add(primary_mobile)
            existing_codes.add(item['code'])

            if not dry_run:
                customer = Customer.objects.create(
                    company=company,
                    code=item['code'],
                    name=item['name'],
                    contact_person=item['contact_person'],
                    mobile=primary_mobile,
                    alt_mobile=alt_mobile,
                    email=item['email'],
                    billing_address=item['billing_address'],
                    gstin=item['gstin'],
                    is_active=True,
                )
                DeliveryAddress.objects.create(
                    customer=customer,
                    label='Main',
                    address=item['billing_address'],
                    area=item['area'],
                    receiver_name=item['contact_person'],
                    receiver_mobile=receiver_mobile,
                    is_default=True,
                    is_active=True,
                )
            stats['created'] += 1

        if dry_run:
            transaction.set_rollback(True)

    return stats


def main():
    parser = argparse.ArgumentParser(description='Import WaWa Foods customers from Excel.')
    parser.add_argument('--company', default='wawafoods', help='Target company code (default: wawafoods)')
    parser.add_argument('--file', default=str(DEFAULT_XLSX), help='Path to Customer_Master_List_Updated.xlsx')
    parser.add_argument('--dry-run', action='store_true', help='Validate and preview counts without saving')
    args = parser.parse_args()

    setup_django()
    stats = import_customers(args.company, Path(args.file), dry_run=args.dry_run)
    mode = 'DRY RUN (no database changes)' if args.dry_run else 'IMPORT COMPLETE'
    print(f'[{mode}] company={args.company}')
    print(f'  Excel rows read:          {stats["total_rows"]}')
    print(f'  Customers created:        {stats["created"]}')
    print(f'  Skipped (already exists): {stats["skipped_existing"]}')
    print(f'  With real mobile:         {stats["with_real_mobile"]}')
    print(f'  With placeholder mobile:  {stats["with_placeholder_mobile"]} (000000XXXX — update when phone is known)')
    if stats['shared_phones']:
        for code, name, phone in stats['shared_phones']:
            print(f'  Shared phone kept in alt_mobile/drop: {code} ({name}) -> {phone}')


if __name__ == '__main__':
    main()
