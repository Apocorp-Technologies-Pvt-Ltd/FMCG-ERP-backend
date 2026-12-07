# Subscriptions (core/plans.py): no subscription = everything; modules off the plan are refused (and hidden: the
# sign-in answer lists them) while orders, deliveries one by one, payments and cans always work; view only after the
# grace days or when suspended (open and print, change nothing); the logins a plan allows; set_subscription.
import os
from datetime import timedelta
from io import StringIO
from unittest import mock

from django.core.management import CommandError, call_command
from django.utils import timezone

from apps.accounts.models import Subscription, User
from apps.logistics.models import Dispatch
from apps.sales.models import Invoice
from core import plans
from core.permissions import PRESET_PERMS, set_perms
from core.testing import PASSWORD, Base


class Plans(Base):
    def subscribe(self, **fields):
        Subscription.objects.update_or_create(company=self.company, defaults=fields)

    def me(self, user=None):
        self.login(user or self.owner)
        return self.client.get('/api/auth/me/').data['company']['plan']

    def test_no_subscription_means_every_module_and_no_limits(self):
        plan = self.me()
        self.assertEqual((plan['state'], plan['plan'], plan['view_only'], plan['blocked_perms']), ('unlimited', None, False, []))
        self.assertEqual(plan['modules'], ['dispatch', 'payments', 'reports', 'expenses'])
        for url in ('/api/dispatch/board/', '/api/payments/', '/api/reports/daily-sales/', '/api/expenses/',
                    '/api/reports/expense-register/'):
            self.assertEqual(self.client.get(url).status_code, 200, url)

    def test_a_module_off_the_plan_is_refused_for_everyone(self):
        order = self.new_order()                                            # before: Starter has no Dispatch desk
        self.subscribe(plan=plans.STARTER)
        plan = self.me()
        self.assertEqual((plan['plan'], plan['state'], plan['modules']), ('Starter', 'active', []))
        self.assertIn('reports.view_daily_sales', plan['blocked_perms'])
        self.assertIn('ledger.view_payment', plan['blocked_perms'])
        me = self.client.get('/api/auth/me/').data['user']
        self.assertNotIn('reports.export_report', me['perms'])              # the owner too
        self.assertIn('ledger.add_payment', me['perms'])                    # recording payments: every plan

        refused = self.client.get('/api/reports/daily-sales/')
        self.assertEqual(refused.status_code, 403)
        self.assertIn('does not include the Reports & exports', refused.data['detail'])
        self.assertEqual(self.client.get('/api/reports/').data, [])          # the Reports page disappears
        self.assertIn('Payments desk', self.client.get('/api/payments/').data['detail'])
        self.assertEqual(self.client.get('/api/payments/with-staff/').status_code, 403)
        self.assertIn('Dispatch desk & trips', self.client.get('/api/dispatch/board/').data['detail'])
        self.assertEqual(self.client.post('/api/trips/', {'orders': [order['id']], 'driver': self.driver.id},
                                          format='json').status_code, 403)

        # in every plan: one order sent, its challan, its delivery with the money, a payment on the order
        self.login(self.staff)
        sent = self.client.post(f'/api/orders/{order["id"]}/dispatch/', {'driver': self.driver.id, 'vehicle': self.vehicle.id},
                                format='json')
        self.assertEqual(sent.status_code, 200, sent.data)
        self.assertEqual(self.client.get(f'/api/orders/{order["id"]}/challan/').status_code, 200)
        trip = Dispatch.objects.get(order_id=order['id']).trip_id
        self.assertEqual(self.client.get(f'/api/trips/{trip}/').status_code, 403)      # the trip page is the module's
        done = self.client.post(f'/api/orders/{order["id"]}/delivery/', {'delivered': True, 'received_by': 'Rohit',
                                                                         'payment': {'amount': '600', 'mode': 'cash'}}, format='json')
        self.assertEqual(done.status_code, 200, done.data)
        paid = self.client.post('/api/payments/', {'customer': self.customer.id, 'order': order['id'], 'amount': '100',
                                                   'mode': 'upi', 'received_by': f'user:{self.owner.id}'}, format='json')
        self.assertEqual(paid.status_code, 201, paid.data)

        # what the owner gave a login is kept while the module is off — and works again when it is back
        self.login(self.owner)
        staff = next(u for u in self.client.get('/api/users/').data if u['id'] == self.staff.id)
        self.assertIn('reports.view_daily_sales', staff['permissions'])
        self.subscribe(plan=plans.COMPLETE)
        self.login(self.staff)
        self.assertEqual(self.client.get('/api/reports/daily-sales/').status_code, 200)
        self.assertEqual(self.client.get(f'/api/trips/{trip}/').status_code, 200)

    def test_custom_plan_has_the_modules_ticked(self):
        self.subscribe(plan=plans.CUSTOM, modules=['payments', 'nonsense'])
        self.assertEqual(self.me()['modules'], ['payments'])
        self.assertEqual(self.client.get('/api/payments/').status_code, 200)
        self.assertEqual(self.client.get('/api/reports/dues/').status_code, 403)
        self.assertEqual(self.client.get('/api/dispatch/board/').status_code, 403)

    def test_view_only_after_the_grace_days(self):
        today = timezone.localdate()
        billed = self.new_order(issue_invoice=True)
        invoice = Invoice.objects.get(order_id=billed['id'])

        self.subscribe(status=plans.ACTIVE, ends_on=today - timedelta(days=15), grace_days=15)    # last grace day
        plan = self.me(self.staff)
        self.assertEqual((plan['state'], plan['view_only']), ('grace', False))
        self.new_order()                                                    # still works, with a warning

        self.subscribe(status=plans.ACTIVE, ends_on=today - timedelta(days=16), grace_days=15)
        plan = self.me(self.staff)
        self.assertEqual((plan['state'], plan['view_only']), ('view_only', True))
        self.assertIn(f'ended on {plans.day_text(today - timedelta(days=16))}', plan['message'])
        refused = self.client.post('/api/orders/', {'customer': self.customer.id, 'lines': [
            {'product': self.plain.id, 'quantity': '5', 'rate': '180'}]}, format='json')
        self.assertEqual(refused.status_code, 403)
        self.assertIn('view only', refused.data['detail'])
        self.assertIn('Everything entered is kept', refused.data['detail'])
        self.login(self.owner)
        cancel = self.client.post(f'/api/orders/{billed["id"]}/cancel/', {'reason': 'Typed twice'}, format='json')
        self.assertEqual(cancel.status_code, 403)
        self.assertIn('view only', cancel.data['detail'])                                # the owner too
        self.login(self.staff)
        self.assertEqual(self.client.get('/api/orders/').status_code, 200)                 # everything still opens …
        self.assertEqual(self.client.get(f'/api/invoices/{invoice.id}/').status_code, 200)
        printed = self.client.post(f'/api/invoices/{invoice.id}/print/', {}, format='json')  # … and prints
        self.assertEqual(printed.status_code, 200, printed.data)
        set_perms(self.staff, PRESET_PERMS['standard'] + ['accounts.change_own_password'])   # the owner allowed it
        changed = self.client.post('/api/auth/password/', {'current_password': PASSWORD, 'new_password': 'Another#Pass55'},
                                   format='json')
        self.assertEqual(changed.status_code, 200, changed.data)                         # and passwords can change
        login = self.client.post('/api/auth/login/', {'company_code': 'acme', 'username': 'owner', 'password': PASSWORD},
                                 format='json')
        self.assertEqual(login.status_code, 200)                                          # signing in still works
        self.assertTrue(login.data['company']['plan']['view_only'])

    def test_suspended_or_trial_over_is_view_only(self):
        self.subscribe(status=plans.SUSPENDED)
        self.assertIn('on hold', self.me()['message'])
        self.assertEqual(self.client.patch('/api/settings/', {'footer_note': 'x'}, format='json').status_code, 403)
        self.subscribe(status=plans.TRIAL, ends_on=timezone.localdate() - timedelta(days=1), grace_days=0)
        self.assertIn('the trial ended on', self.me()['message'])
        self.subscribe(status=plans.TRIAL, ends_on=timezone.localdate(), grace_days=0)
        plan = self.me()
        self.assertEqual((plan['state'], plan['view_only']), ('trial', False))
        self.assertEqual(self.client.patch('/api/settings/', {'footer_note': 'x'}, format='json').status_code, 200)

    def test_logins_the_plan_allows(self):
        self.subscribe(max_logins=2)                                       # the owner and the counter: all in use
        self.assertEqual(self.me()['logins'], {'used': 2, 'allowed': 2})
        new = {'username': 'counter2', 'full_name': 'Meena', 'role': 'staff', 'password': PASSWORD}
        full = self.client.post('/api/users/', new, format='json')
        self.assertEqual(full.status_code, 403)
        self.assertIn('allows 2 active logins and all are in use', full.data['detail'])
        self.assertEqual(self.client.patch(f'/api/users/{self.staff.id}/', {'is_active': False}, format='json').status_code, 200)
        self.assertEqual(self.client.post('/api/users/', new, format='json').status_code, 201)    # a free login again
        back = self.client.patch(f'/api/users/{self.staff.id}/', {'is_active': True}, format='json')
        self.assertEqual(back.status_code, 403)                            # switching back on needs a free login
        self.assertEqual(self.client.patch(f'/api/users/{self.staff.id}/', {'full_name': 'Ravi K'}, format='json').status_code, 200)
        self.assertEqual(User.objects.filter(company=self.company, is_active=True).count(), 2)
        with mock.patch.dict(os.environ, {'LOGIN_PASSWORD': PASSWORD}):     # the terminal command counts too
            with self.assertRaisesMessage(CommandError, 'allows 2 active logins'):
                call_command('create_login', company='acme', username='counter3', stdout=StringIO())

    def test_set_subscription_command(self):
        out = StringIO()
        call_command('set_subscription', company='acme', plan='custom', modules='reports, dispatch', logins=4,
                     until='2027-03-31', status='trial', stdout=out)
        sub = Subscription.objects.get(company=self.company)
        self.assertEqual((sub.plan, sub.modules, sub.max_logins, sub.status, str(sub.ends_on)),
                         ('custom', ['dispatch', 'reports'], 4, 'trial', '2027-03-31'))
        self.assertIn('2 in use of 4', out.getvalue())
        call_command('set_subscription', company='acme', until='none', stdout=StringIO())
        self.assertIsNone(Subscription.objects.get(company=self.company).ends_on)
        for bad in ({'modules': 'cans'}, {'until': '31-03-2027'}, {'logins': 0}):
            with self.assertRaises(CommandError):
                call_command('set_subscription', company='acme', stdout=StringIO(), **bad)
        with self.assertRaises(CommandError):
            call_command('set_subscription', company='apocorp', plan='starter', stdout=StringIO())
        call_command('set_subscription', company='acme', remove=True, stdout=StringIO())
        self.assertFalse(Subscription.objects.filter(company=self.company).exists())
