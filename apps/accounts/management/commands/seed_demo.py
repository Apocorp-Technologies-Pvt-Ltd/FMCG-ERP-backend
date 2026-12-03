"""python manage.py seed_demo — a demo company "ssdemo" with products, customers, drivers and a few days of orders.

Logins: owner / Demo@12345 (Owner) and counter / Demo@12345 (Counter staff). Run again to rebuild it from scratch.
"""
import random
from datetime import datetime, time, timedelta
from decimal import ROUND_UP, Decimal

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from apps.accounts.models import Company, User
from apps.ledger import services as ledger
from apps.logistics import services as logistics
from apps.masters.models import Customer, CustomerRate, DeliveryAddress, Driver, Product, Vehicle
from apps.sales import services as sales
from apps.sales.cans import order_cans
from apps.sales.models import Invoice, SalesOrder
from core.models import AuditLog, Sequence
from core.numbering import next_counter
from core.permissions import OWNER, PRESET_PERMS, STAFF, set_perms

CODE = 'ssdemo'
PASSWORD = 'Demo@12345'

PRODUCTS = [  # name, kind, unit, pack, rate, returnable can
    ('Plain Mix', 'plain', 'L', '10 L can', '180', True),
    ('Vanilla', 'flavour', 'L', '10 L can', '210', True),
    ('Chocolate', 'flavour', 'L', '10 L can', '240', True),
    ('Strawberry', 'flavour', 'L', '10 L can', '230', True),
    ('Mango', 'flavour', 'L', '10 L can', '235', True),
    ('Butterscotch', 'flavour', 'L', '10 L can', '225', True),
    ('Pista', 'flavour', 'L', '10 L can', '260', True),
    ('Kesar Badam', 'flavour', 'L', '10 L can', '275', True),
    ('Coffee Frappe Base', 'flavour', 'L', '10 L can', '320', True),
    ('Black Currant', 'flavour', 'L', '10 L can', '250', True),
]
SHORT_NAMES = {'Plain Mix': 'PLAIN', 'Vanilla': 'VAN', 'Chocolate': 'CHO', 'Strawberry': 'STR', 'Mango': 'MAN',
               'Butterscotch': 'BSC', 'Pista': 'PIS', 'Kesar Badam': 'KB', 'Coffee Frappe Base': 'CFB', 'Black Currant': 'BC'}
CUSTOMERS = [  # name, contact, mobile, area, address, landmark
    ('Sharma Cafe', 'Rohit Sharma', '9820011001', 'North zone', 'Shop 4, Gokul Arcade, SV Road, Malad West, Mumbai 400064', 'Opp. Malad station'),
    ('Brew & Bean', 'Anita Desai', '9820011002', 'West zone', '12 Hill Road, Bandra West, Mumbai 400050', 'Near Mehboob Studio'),
    ('Frosty Bites', 'Imran Shaikh', '9820011003', 'Central', 'Ground floor, Lalbaug Market, Parel, Mumbai 400012', 'Behind Lalbaug flyover'),
    ('Café Mocha Corner', 'Kavya Iyer', '9820011004', 'South zone', '7 Colaba Causeway, Colaba, Mumbai 400005', 'Next to Regal cinema'),
    ('Sweet Swirl Parlour', 'Suresh Patil', '9820011005', 'East zone', 'B-2 Neelkanth Complex, Ghatkopar East, Mumbai 400077', 'Near R City Mall gate 2'),
    ('Juice Junction', 'Pooja Mehta', '9820011006', 'North zone', '22 Borivali West Market, Mumbai 400092', 'Opp. Gokhale school'),
    ('Daily Dose Coffee', 'Daniel Fernandes', '9820011007', 'West zone', 'Shop 9, Juhu Tara Road, Juhu, Mumbai 400049', 'Near Juhu beach entrance'),
    ('Kulfi King', 'Manoj Gupta', '9820011008', 'Central', '45 Dadar TT Circle, Dadar East, Mumbai 400014', 'Above Kohinoor sweets'),
]


class Command(BaseCommand):
    help = 'Creates (or rebuilds) the demo company "ssdemo".'

    @transaction.atomic
    def handle(self, *args, **opts):
        rng = random.Random(44)
        old = Company.objects.filter(code=CODE).first()
        if old:
            self._delete(old)
        company = Company.objects.create(
            code=CODE, name='Creamline Soft-Serve Mixes', mobile='9876500000', email='orders@creamline.example',
            address='Unit 12, Sai Industrial Estate, Andheri East, Mumbai 400093',
            bank_details='UPI: creamline@okbank  ·  HDFC Bank A/c 50200012345678, IFSC HDFC0001234',
            footer_note='Goods once sold will not be taken back. Keep frozen at −18 °C.',
            gstin='27AAPFU0939F1ZV', state_code='27', rate_warning_pct=Decimal('15'))
        owner = User.objects.create_user(company=company, username='owner', password=PASSWORD, role=OWNER, full_name='Asha Kulkarni')
        counter = User.objects.create_user(company=company, username='counter', password=PASSWORD, role=STAFF, full_name='Ravi (Counter)')
        set_perms(counter, PRESET_PERMS['recommended'])      # the demo shows the restricted counter manager

        products = []
        for name, kind, unit, pack, rate, returnable in PRODUCTS:
            products.append(Product.objects.create(
                company=company, code=f'P-{next_counter(company, "product"):03d}', name=name,
                short_name=SHORT_NAMES.get(name, ''), kind=kind, unit=unit,
                pack_size=pack, default_rate=Decimal(rate), hsn='2106', gst_rate=Decimal('5'), returnable_can=returnable))

        customers = []
        for name, contact, mobile, area, address, landmark in CUSTOMERS:
            customer = Customer.objects.create(
                company=company, code=f'CUST-{next_counter(company, "customer"):04d}', name=name, contact_person=contact,
                mobile=mobile, billing_address=address, state_code='27')
            DeliveryAddress.objects.create(customer=customer, label='Main', address=address, landmark=landmark, area=area,
                                           receiver_name=contact, receiver_mobile=mobile, is_default=True,
                                           map_link='https://maps.google.com/?q=' + address.replace(' ', '+')[:200])
            customers.append(customer)
        DeliveryAddress.objects.create(customer=customers[1], label='Powai outlet', area='East zone',
                                       address='Shop 3, Galleria, Hiranandani Gardens, Powai, Mumbai 400076',
                                       landmark='Opp. Powai lake gate', receiver_name='Nikhil', receiver_mobile='9820022002')
        CustomerRate.objects.create(customer=customers[1], product=products[0], rate=Decimal('170'))
        CustomerRate.objects.create(customer=customers[1], product=products[2], rate=Decimal('230'))

        drivers = [Driver.objects.create(company=company, name='Santosh Jadhav', mobile='9930033001'),
                   Driver.objects.create(company=company, name='Akbar Khan', mobile='9930033002')]
        vehicles = [Vehicle.objects.create(company=company, number='MH02EX4412', description='Tata Ace (freezer box)'),
                    Vehicle.objects.create(company=company, number='MH47AB1290', description='Bajaj RE three-wheeler')]

        today = timezone.localdate()
        now = timezone.now()
        for days_ago in (3, 2, 1, 0):
            day = today - timedelta(days=days_ago)
            sends = []                                          # the day's deliveries, sent together below
            for n in range(rng.randint(3, 5)):
                customer = rng.choice(customers)
                picks = rng.sample(products, rng.randint(1, 3))
                # whole litres in packs of 10 / 5 / 1 — odd amounts too (23 L = 3 cans: 2 × 10 L + 3 × 1 L)
                lines = [{'product': p, 'quantity': Decimal(rng.choice(['10', '20', '23', '15', '7', '30']) if p.unit == 'L' else '2'),
                          'rate': CustomerRate.objects.filter(customer=customer, product=p).values_list('rate', flat=True).first()
                          or p.default_rate} for p in picks]
                cans_out = order_cans([(l['product'], l['quantity']) for l in lines])
                held = ledger.customer_cans(customer)
                cans_back = min(held['available_cans'], cans_out)    # the usual swap: empties back, full cans out
                pickup = rng.random() < 0.2
                order = sales.save_order(owner, {
                    'customer': customer, 'order_date': day, 'required_date': day, 'lines': lines,
                    'delivery_type': SalesOrder.PICKUP if pickup else SalesOrder.DELIVERY,
                    'remarks': rng.choice(['', '', 'Deliver before 11 am', 'Call before reaching']),
                    'cans_returned': cans_back,                # full cans and the deposit are worked out by save_order
                })
                if days_ago == 0 and n >= 2:
                    continue                                    # today: a few orders still waiting
                invoice = sales.issue_invoice(counter, order)
                Invoice.objects.filter(pk=invoice.pk).update(invoice_date=day)     # demo: billed on the order day
                order.refresh_from_db()
                at = timezone.make_aware(datetime.combine(day, time(10, 0))) + timedelta(minutes=n * 7)
                at = min(at, now - timedelta(minutes=30))
                if pickup:
                    sales.collect_pickup(counter, order, customer.contact_person, at=at)
                    order.refresh_from_db()
                    if n % 2 == 0:                               # paid at the counter; the rest is left pending
                        ledger.record_payment(owner, customer, ledger.order_balance(order), 'upi', f'user:{owner.id}',
                                              order=order, at=at)
                    continue
                sends.append((n, order, customer, at))
            # the client sends many orders at a time, by area: the day's deliveries go out on two trips, one per driver
            sends.sort(key=lambda s: (s[1].delivery_address.area.lower(), s[1].pk))
            half = (len(sends) + 1) // 2
            for d, group in enumerate((sends[:half], sends[half:])):
                if not group:
                    continue
                logistics.dispatch_orders(counter, [s[1] for s in group], drivers[d], vehicles[d],
                                          dispatched_at=min(s[3] for s in group), collect=True)
                for n, order, customer, at in group:
                    if days_ago == 0 and n == 1:
                        continue                                # today: one still out
                    if rng.random() < 0.15:
                        logistics.record_delivery(counter, order, False, fail_reason='shop_closed')
                        continue
                    done = min(at + timedelta(hours=2), now)
                    logistics.record_delivery(counter, order, True, received_by=customer.contact_person, delivered_at=done,
                                              signed_challan_received=True)
                    order.refresh_from_db()
                    balance = ledger.order_balance(order)        # the deposit is settled again at delivery
                    if n % 3 == 0 and balance > 0:               # driver collected cash
                        ledger.record_payment(counter, customer, balance, 'cash', f'driver:{drivers[d].id}', order=order, at=done)
                    elif n % 3 == 1 and balance > 0:             # customer paid part by GPay into the counter boy's phone
                        ledger.record_payment(owner, customer, (balance / 2).quantize(Decimal('1')), 'upi', f'user:{counter.id}',
                                              order=order, reference=f'UPI{rng.randint(10 ** 9, 10 ** 10 - 1)}', at=done)
        # credit limit (the client's Rev 2 answer): the first customer is near the limit, so one new order waits for approval
        near = customers[0]
        owed = ledger.customer_exposure(near)
        near.credit_limit = max(Decimal('5000'), (owed / 1000).quantize(Decimal('1'), rounding=ROUND_UP) * 1000)
        near.save(update_fields=['credit_limit'])
        sales.save_order(counter, {'customer': near, 'order_date': today, 'required_date': today + timedelta(days=1),
                                   'lines': [{'product': products[0], 'quantity': Decimal('40'), 'rate': products[0].default_rate}],
                                   'remarks': 'Over the credit limit: waits for the owner'})
        self.stdout.write(self.style.SUCCESS(
            f'Demo company "{CODE}" ready - logins: owner / {PASSWORD} (Owner), counter / {PASSWORD} (Counter staff).'))

    def _delete(self, company):
        from apps.accounts.models import GstSwitchLog
        from apps.logistics.models import Dispatch, Trip
        from apps.ledger.models import CanEntry, Payment
        Payment.objects.filter(company=company).delete()
        CanEntry.objects.filter(company=company).delete()
        Dispatch.objects.filter(company=company).delete()
        Trip.objects.filter(company=company).delete()
        Invoice.objects.filter(company=company).delete()
        SalesOrder.objects.filter(company=company).delete()
        Customer.objects.filter(company=company).delete()
        Product.objects.filter(company=company).delete()
        Driver.objects.filter(company=company).delete()
        Vehicle.objects.filter(company=company).delete()
        AuditLog.objects.filter(company=company).delete()
        Sequence.objects.filter(company=company).delete()
        GstSwitchLog.objects.filter(company=company).delete()
        from rest_framework_simplejwt.token_blacklist.models import OutstandingToken
        OutstandingToken.objects.filter(user__company=company).delete()
        User.objects.filter(company=company).delete()
        company.delete()
