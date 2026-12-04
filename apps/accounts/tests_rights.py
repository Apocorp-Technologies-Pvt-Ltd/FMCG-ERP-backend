# The owner's permission list for each counter-staff login (core/permissions.py PERMISSIONS): every permission is
# refused by the server when the login does not have it, what it has still works, owners are never limited, only the
# owner sets the list, and the Django admin's permission list is the very same thing.
from decimal import Decimal as D

from django.core.cache import cache

from apps.accounts.models import User
from apps.masters.models import CustomerRate
from core.permissions import ALL_PERMS, PRESET_PERMS, perms_of, set_perms
from core.testing import PASSWORD, Base

STANDARD = PRESET_PERMS['standard']


class Permissions(Base):
    def setUp(self):
        cache.clear()

    def give(self, perms):
        """The owner sets the counter login's permissions (Settings & users), then the counter signs in."""
        self.login(self.owner)
        response = self.client.patch(f'/api/users/{self.staff.id}/', {'permissions': perms}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.login(self.staff)
        return response.data

    def without(self, *perms):
        return self.give([p for p in STANDARD if p not in perms])

    def refused(self, response, words):
        self.assertEqual(response.status_code, 403, getattr(response, 'data', response))
        self.assertIn(words, str(response.data['detail']))

    def test_owner_has_everything_and_staff_has_their_list(self):
        self.login(self.owner)
        self.assertEqual(self.client.get('/api/auth/me/').data['user']['perms'], ALL_PERMS)
        self.login(self.staff)
        self.assertEqual(sorted(self.client.get('/api/auth/me/').data['user']['perms']), sorted(STANDARD))

    def test_the_list_and_presets_come_from_the_server(self):
        self.login(self.staff)
        access = self.client.get('/api/meta/').data['access']
        self.assertEqual([p['perm'] for p in access['permissions']], ALL_PERMS)
        self.assertEqual({p['key'] for p in access['presets']}, set(PRESET_PERMS))
        self.assertEqual(access['default_preset'], 'recommended')

    def test_only_the_owner_sets_the_list_and_needs_come_along(self):
        data = self.give(['sales.add_salesorder'])
        self.assertEqual(data['permissions'], ['masters.view_customer', 'sales.view_salesorder', 'sales.add_salesorder'])
        mine = self.client.patch(f'/api/users/{self.staff.id}/', {'permissions': STANDARD}, format='json')
        self.assertEqual(mine.status_code, 403)                                      # staff cannot widen their own list
        self.login(self.owner)
        bad = self.client.patch(f'/api/users/{self.staff.id}/', {'permissions': ['auth.add_user']}, format='json')
        self.assertEqual(bad.status_code, 400)                                       # only the app's own permissions

    def test_new_counter_login_starts_with_the_recommended_set(self):
        self.login(self.owner)
        made = self.client.post('/api/users/', {'username': 'ravi2', 'password': 'Counter#Strong26', 'role': 'staff'}, format='json')
        self.assertEqual(made.status_code, 201, made.data)
        self.assertEqual(sorted(made.data['permissions']), PRESET_PERMS['recommended'])
        boss = self.client.post('/api/users/', {'username': 'boss2', 'password': 'Owner#Strong26', 'role': 'owner'}, format='json')
        self.assertEqual(boss.data['permissions'], ALL_PERMS)

    def test_changing_own_password_needs_the_permission(self):
        """The client's wish (4 Dec 2026): counter staff change their own password only when the owner allows it."""
        url, own = '/api/auth/password/', 'accounts.change_own_password'
        self.login(self.staff)                                               # all the usual counter work, but not this
        self.assertNotIn(own, self.client.get('/api/auth/me/').data['user']['perms'])      # the app hides both buttons
        refused = self.client.post(url, {'current_password': PASSWORD, 'new_password': 'An0ther#Secret'}, format='json')
        self.assertEqual(refused.status_code, 403)
        self.assertIn('change your own password', refused.data['detail'])
        self.assertTrue(User.objects.get(pk=self.staff.pk).check_password(PASSWORD))      # nothing changed

        self.give(STANDARD + [own])                                         # the owner ticks it in Settings & users
        self.assertIn(own, self.client.get('/api/auth/me/').data['user']['perms'])
        allowed = self.client.post(url, {'current_password': PASSWORD, 'new_password': 'An0ther#Secret'}, format='json')
        self.assertEqual(allowed.status_code, 200, allowed.data)
        self.assertTrue(User.objects.get(pk=self.staff.pk).check_password('An0ther#Secret'))

        self.login(self.owner)                                              # owners always can
        mine = self.client.post(url, {'current_password': PASSWORD, 'new_password': 'Owner#New2026'}, format='json')
        self.assertEqual(mine.status_code, 200, mine.data)

    def test_own_password_is_in_no_counter_preset(self):
        own = 'accounts.change_own_password'
        for key in ('recommended', 'counter', 'dispatch', 'lookup', 'standard'):
            self.assertNotIn(own, PRESET_PERMS[key], key)
        self.assertIn(own, PRESET_PERMS['everything'])
        self.assertIn(own, perms_of(self.owner))

    def test_django_admin_permissions_are_the_same_list(self):
        set_perms(self.staff, ['ledger.add_payment'])
        staff = User.objects.get(pk=self.staff.pk)
        self.assertEqual(perms_of(staff), ['masters.view_customer', 'sales.view_salesorder', 'ledger.add_payment'])
        self.assertTrue(staff.has_perm('ledger.add_payment'))                       # Django's own check agrees

    def test_seeing_orders_and_customers(self):
        order = self.new_order()
        self.give([])
        self.refused(self.client.get('/api/orders/'), 'see orders')
        self.refused(self.client.get(f'/api/orders/{order["id"]}/'), 'see orders')
        self.refused(self.client.get('/api/customers/'), 'see customers')
        self.refused(self.client.get(f'/api/customers/{self.customer.id}/cans/'), 'see customers')
        self.assertEqual(self.client.get('/api/home/').status_code, 200)            # Home always opens

    def test_taking_and_changing_orders(self):
        order = self.new_order()
        self.without('sales.add_salesorder', 'sales.change_salesorder', 'sales.add_invoice')
        body = {'customer': self.customer.id, 'lines': [{'product': self.plain.id, 'quantity': '10', 'rate': '180'}]}
        self.refused(self.client.post('/api/orders/', body, format='json'), 'take new orders')
        self.refused(self.client.patch(f'/api/orders/{order["id"]}/', {'remarks': 'x'}, format='json'), 'change orders')
        self.refused(self.client.post(f'/api/orders/{order["id"]}/invoice/'), 'make invoices')
        can = self.client.get(f'/api/orders/{order["id"]}/').data['can']
        self.assertEqual((can['edit'], can['edit_details'], can['invoice'], can['dispatch']), (False, False, False, True))

    def test_orders_without_invoices(self):
        self.without('sales.add_invoice')
        body = {'customer': self.customer.id, 'lines': [{'product': self.plain.id, 'quantity': '10', 'rate': '180'}]}
        self.refused(self.client.post('/api/orders/', {**body, 'issue_invoice': True}, format='json'), 'make invoices')
        self.assertEqual(self.client.post('/api/orders/', body, format='json').status_code, 201)

    def test_rates(self):
        CustomerRate.objects.create(customer=self.customer, product=self.choco, rate=D('230'))
        owners = self.new_order(user=self.owner, lines=[{'product': self.plain.id, 'quantity': '10', 'rate': '150'}])
        self.without('sales.change_rate')
        usual = [{'product': self.choco.id, 'quantity': '10', 'rate': '230'}]
        self.assertEqual(self.client.post('/api/orders/', {'customer': self.customer.id, 'lines': usual}, format='json').status_code, 201)
        other = [{'product': self.choco.id, 'quantity': '10', 'rate': '200'}]
        self.refused(self.client.post('/api/orders/', {'customer': self.customer.id, 'lines': other}, format='json'), 'change rates')
        keep = self.client.patch(f'/api/orders/{owners["id"]}/', {'lines': [{'product': self.plain.id, 'quantity': '20', 'rate': '150'}]},
                                 format='json')
        self.assertEqual(keep.status_code, 200, keep.data)                           # the owner's rate stays

    def test_discount(self):
        owners = self.new_order(user=self.owner, discount='100')
        self.without('sales.give_discount')
        lines = [{'product': self.plain.id, 'quantity': '10', 'rate': '180'}]
        self.refused(self.client.post('/api/orders/', {'customer': self.customer.id, 'lines': lines, 'discount': '50'}, format='json'),
                     'give a discount')
        same = self.client.patch(f'/api/orders/{owners["id"]}/', {'remarks': 'Ring', 'discount': '100'}, format='json')
        self.assertEqual(same.status_code, 200, same.data)

    def test_owner_only_actions_can_be_given(self):
        order = self.new_order(issue_invoice=True)
        self.refused(self.client.post(f'/api/orders/{order["id"]}/cancel-invoice/', {'reason': 'Order changed'}, format='json'),
                     'cancel invoices')
        self.give(STANDARD + ['sales.cancel_invoice', 'sales.cancel_salesorder', 'sales.backdate_salesorder'])
        response = self.client.post(f'/api/orders/{order["id"]}/cancel-invoice/', {'reason': 'Order changed'}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self.client.post(f'/api/orders/{order["id"]}/cancel/', {'reason': 'Customer cancelled'},
                                          format='json').data['status'], 'cancelled')
        back = self.client.post('/api/orders/', {'customer': self.customer.id, 'order_date': '2026-01-05',
                                                 'required_date': '2026-01-05',
                                                 'lines': [{'product': self.plain.id, 'quantity': '1', 'rate': '180'}]}, format='json')
        self.assertEqual(back.status_code, 201, back.data)

    def test_payments(self):
        order = self.new_order()
        pickup = self.new_order(delivery_type='pickup')
        self.without('ledger.add_payment')
        pay = {'amount': '100', 'mode': 'cash', 'received_by': f'user:{self.staff.id}'}
        self.refused(self.client.post('/api/payments/', {**pay, 'order': order['id']}, format='json'), 'record payments')
        self.assertFalse(self.client.get(f'/api/orders/{order["id"]}/').data['can']['record_payment'])
        self.client.post(f'/api/orders/{order["id"]}/dispatch/', {'driver': self.driver.id}, format='json')
        url = f'/api/orders/{order["id"]}/delivery/'
        self.refused(self.client.post(url, {'delivered': True, 'received_by': 'Rohit', 'payment': {'amount': '100', 'mode': 'cash'}},
                                      format='json'), 'record payments')
        self.assertEqual(self.client.post(url, {'delivered': True, 'received_by': 'Rohit'}, format='json').status_code, 200)
        self.refused(self.client.post(f'/api/orders/{pickup["id"]}/collect/', {'received_by': 'Rohit', 'payment': pay},
                                      format='json'), 'record payments')
        self.refused(self.client.get('/api/payments/with-staff/'), 'money hand-overs')

    def test_dispatch_desk(self):
        order = self.new_order()
        self.without('logistics.view_dispatch', 'logistics.add_dispatch', 'logistics.change_dispatch')
        self.refused(self.client.post(f'/api/orders/{order["id"]}/dispatch/', {'driver': self.driver.id}, format='json'), 'dispatch')
        self.refused(self.client.get('/api/dispatch/board/'), 'dispatch desk')
        self.refused(self.client.post('/api/trips/', {'orders': [order['id']], 'driver': self.driver.id}, format='json'), 'dispatch')
        self.refused(self.client.get('/api/trips/1/'), 'dispatch desk')                    # checked before the trip is looked up
        self.refused(self.client.get('/api/trips/1/sheet/'), 'dispatch desk')
        self.refused(self.client.post('/api/trips/1/results/', {'stops': []}, format='json'), 'record deliveries')
        self.refused(self.client.get(f'/api/orders/{order["id"]}/challan/'), 'dispatch desk')
        self.assertFalse(self.client.get(f'/api/orders/{order["id"]}/').data['can']['dispatch'])

    def test_customers(self):
        self.without('masters.add_customer', 'masters.change_customer')
        new = {'name': 'New Cafe', 'mobile': '9820099999', 'billing_address': 'Thane',
               'addresses': [{'address': 'Shop 1, Thane', 'is_default': True}]}
        self.refused(self.client.post('/api/customers/', new, format='json'), 'add customers')
        self.refused(self.client.patch(f'/api/customers/{self.customer.id}/', {'name': 'Renamed'}, format='json'), 'change customers')
        self.assertEqual(self.client.get(f'/api/customers/{self.customer.id}/').status_code, 200)
        self.refused(self.client.post(f'/api/customers/{self.customer.id}/rates/', [], format='json'), 'special rates')

    def test_products_drivers_and_vehicles_can_be_given(self):
        self.login(self.staff)
        self.refused(self.client.post('/api/products/', {'name': 'Rose', 'unit': 'L', 'default_rate': '200'}, format='json'), 'add products')
        self.assertEqual(self.client.get('/api/products/').status_code, 200)        # the order screen needs the list
        self.give(STANDARD + ['masters.add_product', 'masters.change_driver'])
        made = self.client.post('/api/products/', {'name': 'Rose', 'kind': 'flavour', 'unit': 'L', 'default_rate': '200'}, format='json')
        self.assertEqual(made.status_code, 201, made.data)
        self.refused(self.client.patch(f'/api/products/{made.data["id"]}/', {'default_rate': '210'}, format='json'), 'change products')
        self.assertEqual(self.client.patch(f'/api/drivers/{self.driver.id}/', {'mobile': '9930033009'}, format='json').status_code, 200)

    def test_reports_one_by_one(self):
        self.new_order(issue_invoice=True)
        self.give(['reports.view_pending_payments'])
        self.assertEqual([r['name'] for r in self.client.get('/api/reports/').data], ['pending-payments'])
        self.assertEqual(self.client.get('/api/reports/pending-payments/').status_code, 200)
        self.refused(self.client.get('/api/reports/daily-sales/'), 'see this report')
        self.refused(self.client.get('/api/reports/pending-payments/?export=xlsx'), 'export reports')
        self.refused(self.client.get('/api/payments/'), 'payments list')
        kpis = self.client.get('/api/home/').data['kpis']
        self.assertNotIn('sales_today', kpis)
        self.assertNotIn('with_staff', kpis)
        self.assertEqual(kpis['orders_today'], 1)
