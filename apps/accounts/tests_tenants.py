# Keeping companies apart (multi-tenant). Company A ("acme") gets a record of every kind through the API; then the
# owner of company B — who may do everything in B — tries EVERY API address on A's records: nothing is found, nothing
# changes, no list or report shows A's records, and A's records named inside B's requests are refused.
# A new API address with an id in it must be added to ID_OF below, or test_every_address_is_covered fails.
import re
from datetime import timedelta

from django.apps import apps
from django.urls import URLResolver, get_resolver
from django.utils import timezone

from apps.ledger.models import Expense, ExpenseCategory, HandOver, Payment
from apps.logistics.models import Dispatch
from apps.reports.reports import REPORTS
from apps.sales.models import Invoice, SalesOrder
from core.permissions import IsCompanyUser
from core.testing import Base

PK = re.compile(r'\(\?P<pk>[^)]*\)|<int:pk>')
PUBLIC = {'api/auth/login/', 'api/auth/refresh/', 'api/auth/logout/'}     # no sign-in: nothing of a company's
# the first part of the address → which of company A's records go in it
ID_OF = {'users': 'users', 'customers': 'customers', 'products': 'products', 'drivers': 'drivers', 'vehicles': 'vehicles',
         'orders': 'orders', 'invoices': 'invoices', 'trips': 'trips', 'payments': 'payments', 'expenses': 'expenses',
         'expense-categories': 'categories', 'hand-overs': 'hand-overs'}
# addresses that need a person (?holder=): asked with company A's driver, they must refuse as if the person were unknown
WITH_PERSON = {'api/payments/statement/'}


def api_routes():
    """Every address under api/ as written in the URL patterns (format-suffix copies left out)."""
    found = []

    def walk(patterns, prefix):
        for pattern in patterns:
            text = str(pattern.pattern).lstrip('^').rstrip('$')
            if isinstance(pattern, URLResolver):
                walk(pattern.url_patterns, prefix + text)
            else:
                found.append(prefix + text)
    walk(get_resolver().url_patterns, '')
    return sorted({r for r in found if r.startswith('api/') and '(?P<format>' not in r})


class KeepingCompaniesApart(Base):
    def setUp(self):
        # company A: an invoiced order sent, delivered and paid; an order out on a trip of many; a pickup; can corrections
        first = self.new_order(issue_invoice=True)
        self.client.post(f'/api/orders/{first["id"]}/dispatch/', {'driver': self.driver.id, 'vehicle': self.vehicle.id}, format='json')
        done = self.client.post(f'/api/orders/{first["id"]}/delivery/', {'delivered': True, 'received_by': 'Rohit',
                                                                         'payment': {'amount': '500', 'mode': 'cash'}}, format='json')
        self.assertEqual(done.status_code, 200, done.data)
        second = self.new_order()
        trip = self.client.post('/api/trips/', {'orders': [second['id']], 'driver': self.driver.id}, format='json')
        self.assertEqual(trip.status_code, 201, trip.data)
        pickup = self.new_order(delivery_type='pickup', issue_invoice=True)
        self.login(self.owner)
        cans = self.client.post('/api/cans/adjust/', {'customer': self.customer.id, 'cans_out': 2, 'note': 'Opening'}, format='json')
        self.assertEqual(cans.status_code, 201, cans.data)
        # the driver collected ₹500: ₹200 paid to a vendor on the owner's word, ₹100 handed over
        diesel = self.client.get('/api/expense-categories/').data[0]['id']
        spent = self.client.post('/api/expenses/', {'amount': '200', 'category': diesel, 'paid_to': 'Malad petrol pump',
                                                    'paid_from': 'staff', 'holder': f'driver:{self.driver.id}'}, format='json')
        self.assertEqual(spent.status_code, 201, spent.data)
        handed = self.client.post('/api/payments/hand-over/', {'receiver': f'driver:{self.driver.id}', 'amount': '100'},
                                  format='json')
        self.assertEqual(handed.status_code, 200, handed.data)
        self.ids = {
            'users': [self.staff.id, self.owner.id], 'customers': [self.customer.id], 'products': [self.plain.id, self.choco.id],
            'drivers': [self.driver.id], 'vehicles': [self.vehicle.id],
            'orders': [first['id'], second['id'], pickup['id']],
            'invoices': list(Invoice.objects.filter(company=self.company).values_list('id', flat=True)),
            'trips': list(Dispatch.objects.filter(company=self.company).values_list('trip_id', flat=True).distinct()),
            'payments': list(Payment.objects.filter(company=self.company).values_list('id', flat=True)),
            'expenses': list(Expense.objects.filter(company=self.company).values_list('id', flat=True)),
            'categories': list(ExpenseCategory.objects.filter(company=self.company).values_list('id', flat=True)[:2]),
            'hand-overs': list(HandOver.objects.filter(company=self.company).values_list('id', flat=True)),
        }
        # words that only company A's records contain
        self.marks = ['Sharma Cafe', 'Plain Mix', 'Chocolate', 'Santosh', 'MH02EX4412', 'Asha', 'Acme Mixes', 'Malad',
                      *SalesOrder.objects.filter(company=self.company).values_list('number', flat=True)]
        self.before = self.fingerprint()
        self.login(self.other_owner)                                       # company B's owner from here on

    def fingerprint(self):
        """Every row of company A, every field — anything B's requests changed would show here."""
        rows = {}
        for model in apps.get_models():
            names = {f.name for f in model._meta.get_fields()}
            for path in ('company', 'customer__company', 'order__company', 'invoice__company', 'trip__company'):
                if path.split('__')[0] in names:
                    rows[model._meta.label] = list(model.objects.filter(**{path: self.company}).order_by('pk').values())
                    break
        return rows

    def assert_nothing_of_a(self, response, url):
        text = response.content.decode('utf-8', 'replace')
        for mark in self.marks:
            self.assertNotIn(mark, text, f'{url} shows company A\'s "{mark}"')

    def test_every_address_is_covered(self):
        for route in api_routes():
            if PK.search(route):
                self.assertIn(route.split('/')[1], ID_OF, f'{route}: add its records to ID_OF in this test')

    def test_records_of_another_company_are_never_found_or_changed(self):
        tried = 0
        for route in api_routes():
            if not PK.search(route):
                continue
            for record_id in self.ids[ID_OF[route.split('/')[1]]]:
                url = '/' + PK.sub(str(record_id), route)
                for method in ('get', 'post', 'patch', 'put'):
                    response = getattr(self.client, method)(url, {}, format='json')
                    self.assertIn(response.status_code, (404, 405), f'{method.upper()} {url} → {response.status_code}')
                    if response.status_code == 404:
                        self.assert_nothing_of_a(response, url)
                    tried += 1
        self.assertGreater(tried, 150)
        self.assertEqual(self.fingerprint(), self.before)

    def test_lists_and_reports_show_only_the_own_company(self):
        today = timezone.localdate()
        period = {'date': today.isoformat(), 'date_from': (today - timedelta(days=390)).isoformat(), 'date_to': today.isoformat()}
        for route in api_routes():
            if PK.search(route) or route in PUBLIC:
                continue
            if route in WITH_PERSON:
                response = self.client.get('/' + route, {'holder': f'driver:{self.driver.id}'})
                self.assertEqual(response.status_code, 400, f'GET {route} with A\'s driver → {response.status_code}')
                self.assert_nothing_of_a(response, route)
                continue
            urls = ([f'/api/reports/{name}/' for name in REPORTS] if '<slug:name>' in route else ['/' + route])
            for url in urls:
                response = self.client.get(url, period if 'reports/' in url else {})
                self.assertIn(response.status_code, (200, 405), f'GET {url} → {response.status_code}')
                self.assert_nothing_of_a(response, url)
        self.assertEqual(self.fingerprint(), self.before)

    def test_records_of_another_company_cannot_be_used_in_a_request(self):
        mine = self.client.post('/api/customers/', {'name': 'B Cafe', 'mobile': '9000000099', 'billing_address': 'Pune',
                                                     'addresses': [{'address': 'Pune', 'is_default': True}]}, format='json')
        self.assertEqual(mine.status_code, 201, mine.data)
        mine_category = self.client.get('/api/expense-categories/').data[0]['id']
        a = self.ids
        attempts = [
            ('/api/orders/', {'customer': a['customers'][0], 'lines': [{'product': self.other_product.id, 'quantity': '1', 'rate': '1'}]}),
            ('/api/orders/', {'customer': mine.data['id'], 'lines': [{'product': a['products'][0], 'quantity': '1', 'rate': '1'}]}),
            ('/api/trips/', {'orders': [a['orders'][1]], 'driver': self.driver.id}),
            ('/api/payments/', {'customer': a['customers'][0], 'amount': '1', 'mode': 'cash', 'received_by': f'user:{self.other_owner.id}'}),
            ('/api/payments/', {'customer': mine.data['id'], 'order': a['orders'][0], 'amount': '1', 'mode': 'cash',
                                'received_by': f'user:{self.other_owner.id}'}),
            ('/api/payments/', {'customer': mine.data['id'], 'amount': '1', 'mode': 'cash', 'received_by': f'user:{self.owner.id}'}),
            ('/api/payments/hand-over/', {'receiver': f'driver:{self.driver.id}'}),
            ('/api/expenses/', {'amount': '1', 'category': a['categories'][0], 'paid_to': 'Someone', 'paid_from': 'office'}),
            ('/api/expenses/', {'amount': '1', 'category': mine_category, 'paid_to': 'Someone', 'paid_from': 'staff',
                                'holder': f'driver:{self.driver.id}'}),
            ('/api/cans/adjust/', {'customer': a['customers'][0], 'cans_in': 1}),
            (f'/api/customers/{mine.data["id"]}/rates/', [{'product': a['products'][0], 'rate': '1'}]),
        ]
        for url, body in attempts:
            response = self.client.post(url, body, format='json')
            self.assertIn(response.status_code, (400, 404), f'POST {url} {body} → {response.status_code} {response.data}')
        self.assertEqual(self.fingerprint(), self.before)

    def test_the_request_must_be_for_the_users_own_company(self):
        class Request:                                                     # what core/auth.py fills in, gone wrong
            user, method, tenant = self.owner, 'GET', self.other
        self.assertFalse(IsCompanyUser().has_permission(Request(), view=None))
        Request.tenant = None
        self.assertFalse(IsCompanyUser().has_permission(Request(), view=None))
        Request.tenant = self.company
        self.assertTrue(IsCompanyUser().has_permission(Request(), view=None))
