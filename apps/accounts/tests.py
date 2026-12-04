from io import StringIO

from django.core.cache import cache
from django.test import TestCase

from apps.accounts.models import GstSwitchLog, User
from core.auth import issue_tokens
from core.permissions import PRESET_PERMS, set_perms
from core.testing import PASSWORD, Base


class SignIn(Base):
    def setUp(self):
        cache.clear()       # login throttle counts

    def post_login(self, code='acme', username='counter', password=PASSWORD):
        return self.client.post('/api/auth/login/', {'company_code': code, 'username': username, 'password': password}, format='json')

    def test_login_returns_tokens_and_role(self):
        response = self.post_login(code=' ACME ', username='Counter')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['user']['role'], 'staff')
        self.assertIn('access', response.data)

    def test_wrong_details_get_one_message(self):
        for response in (self.post_login(password='nope'), self.post_login(code='nobody'), self.post_login(username='ghost')):
            self.assertEqual(response.status_code, 401)
            self.assertEqual(response.data['detail'], 'Company code, username or password is wrong.')

    def test_lock_after_five_wrong_passwords(self):
        for _ in range(5):
            self.post_login(password='wrong')
        response = self.post_login()            # right password, but locked
        self.assertEqual(response.status_code, 401)
        self.assertIn('Too many wrong passwords', response.data['detail'])
        self.login(self.owner)
        self.assertEqual(self.client.post(f'/api/users/{self.staff.id}/unlock/').status_code, 200)
        self.client.credentials()
        self.assertEqual(self.post_login().status_code, 200)

    def test_switched_off_user_is_cut_off_at_once(self):
        self.login(self.staff)
        self.assertEqual(self.client.get('/api/auth/me/').status_code, 200)
        User.objects.filter(pk=self.staff.pk).update(is_active=False)
        self.assertEqual(self.client.get('/api/auth/me/').status_code, 401)

    def test_password_change_signs_out_other_devices(self):
        set_perms(self.staff, PRESET_PERMS['standard'] + ['accounts.change_own_password'])   # the owner allowed it
        old = issue_tokens(self.staff)
        self.client.credentials(HTTP_AUTHORIZATION='Bearer ' + old['access'])
        response = self.client.post('/api/auth/password/', {'current_password': PASSWORD, 'new_password': 'An0ther#Secret'}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self.client.get('/api/auth/me/').status_code, 401)        # old token
        self.client.credentials(HTTP_AUTHORIZATION='Bearer ' + response.data['access'])
        self.assertEqual(self.client.get('/api/auth/me/').status_code, 200)        # new token

    def test_refresh_rotates(self):
        tokens = issue_tokens(self.staff)
        first = self.client.post('/api/auth/refresh/', {'refresh': tokens['refresh']}, format='json')
        self.assertEqual(first.status_code, 200)
        again = self.client.post('/api/auth/refresh/', {'refresh': tokens['refresh']}, format='json')
        self.assertEqual(again.status_code, 401)

    def test_other_company_records_are_invisible(self):
        self.login(self.staff)
        self.assertEqual(self.client.get(f'/api/customers/{self.other_customer.id}/').status_code, 404)
        names = [c['name'] for c in self.client.get('/api/customers/').data['results']]
        self.assertEqual(names, ['Sharma Cafe'])


class SettingsAndGst(Base):
    def test_only_owner_changes_settings(self):
        self.login(self.staff)
        self.assertEqual(self.client.get('/api/settings/').status_code, 200)
        self.assertEqual(self.client.patch('/api/settings/', {'name': 'X'}, format='json').status_code, 403)
        self.login(self.owner)
        response = self.client.patch('/api/settings/', {'invoice_title': 'Cash Memo', 'prefix_invoice': 'cm'}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual((response.data['invoice_title'], response.data['prefix_invoice']), ('Cash Memo', 'CM'))

    def test_prefix_rules(self):
        self.login(self.owner)
        self.assertEqual(self.client.patch('/api/settings/', {'prefix_invoice': 'TOOLONG'}, format='json').status_code, 400)
        self.assertEqual(self.client.patch('/api/settings/', {'prefix_invoice': 'TI'}, format='json').status_code, 400)

    def test_logo_must_be_a_real_picture(self):
        self.login(self.owner)
        svg = 'data:image/svg+xml;base64,PHN2Zz48L3N2Zz4='
        self.assertEqual(self.client.patch('/api/settings/', {'logo': svg}, format='json').status_code, 400)
        fake_png = 'data:image/png;base64,aGVsbG8='
        self.assertEqual(self.client.patch('/api/settings/', {'logo': fake_png}, format='json').status_code, 400)

    def test_gst_switch_needs_hsn_on_every_active_product(self):
        self.plain.hsn = ''
        self.plain.save()
        self.login(self.owner)
        response = self.client.post('/api/settings/gst/', {'enabled': True}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertTrue(any('Plain Mix' in p for p in response.data['problems']))
        self.plain.hsn = '2106'
        self.plain.save()
        self.assertEqual(self.client.post('/api/settings/gst/', {'enabled': True}, format='json').data['gst_enabled'], True)
        self.assertEqual(self.client.post('/api/settings/gst/', {'enabled': False}, format='json').data['gst_enabled'], False)
        self.assertEqual(list(GstSwitchLog.objects.filter(company=self.company).values_list('turned_on', flat=True)), [False, True])

    def test_staff_cannot_switch_gst(self):
        self.login(self.staff)
        self.assertEqual(self.client.post('/api/settings/gst/', {'enabled': True}, format='json').status_code, 403)

    def test_cannot_clear_gstin_while_gst_on(self):
        self.gst_on()
        self.assertEqual(self.client.patch('/api/settings/', {'gstin': ''}, format='json').status_code, 400)


class Users(Base):
    def test_owner_manages_users(self):
        self.login(self.owner)
        response = self.client.post('/api/users/', {'username': 'Priya', 'full_name': 'Priya', 'role': 'staff',
                                                    'password': 'Counter#2026'}, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['username'], 'priya')
        clash = self.client.post('/api/users/', {'username': 'priya', 'role': 'staff', 'password': 'Counter#2026'}, format='json')
        self.assertEqual(clash.status_code, 400)
        weak = self.client.post('/api/users/', {'username': 'weak', 'role': 'staff', 'password': '12345678'}, format='json')
        self.assertEqual(weak.status_code, 400)

    def test_owner_cannot_remove_own_access(self):
        self.login(self.owner)
        response = self.client.patch(f'/api/users/{self.owner.id}/', {'role': 'staff'}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_staff_cannot_see_users(self):
        self.login(self.staff)
        self.assertEqual(self.client.get('/api/users/').status_code, 403)


class SeedDemo(TestCase):
    """The demo company builds cleanly with the can and payment rules, and can be rebuilt."""

    def test_demo_builds_and_follows_the_rules(self):
        from django.core.management import call_command
        from apps.ledger.models import CanEntry, Payment
        from apps.ledger.services import customer_cans, order_balance
        from apps.sales.cans import order_cans
        from apps.sales.models import SalesOrder
        for _ in range(2):                                        # second run rebuilds it
            call_command('seed_demo', stdout=StringIO())
        orders = SalesOrder.objects.filter(company__code='ssdemo').prefetch_related('lines__product')
        self.assertGreater(orders.count(), 10)
        rate = orders.first().company.can_deposit
        for order in orders:
            self.assertEqual(order.cans_out, order_cans([(l.product, l.quantity) for l in order.lines.all()]), order.number)
            self.assertGreaterEqual(order_balance(order), 0, order.number)          # never paid more than due
        for customer in {o.customer for o in orders}:
            held = customer_cans(customer)
            self.assertGreaterEqual(held['cans'], 0)
            self.assertLessEqual(held['deposit'], held['cans'] * rate)              # deposit never above ₹50 × cans held
        self.assertTrue(any(order_balance(o) > 0 for o in orders if o.status == SalesOrder.DELIVERED))  # some still pending
        self.assertTrue(Payment.objects.filter(company__code='ssdemo').exists())
        self.assertTrue(CanEntry.objects.filter(company__code='ssdemo').exists())
        waiting = orders.filter(approval=SalesOrder.AWAITING)                     # the credit-limit demo order
        self.assertEqual(waiting.count(), 1)
        self.assertEqual(waiting[0].status, SalesOrder.CONFIRMED)
        self.assertIsNotNone(waiting[0].customer.credit_limit)
