# Credit limits (the client's answer to Rev 2, question 4): an order that takes the customer over their credit limit is
# saved with a warning, but waits for management's approval before it can be invoiced, dispatched or collected. What
# the customer owes or has on order = every order not cancelled (bill + can deposit), less every payment.
from decimal import Decimal as D

from django.core.cache import cache

from apps.masters.models import Customer
from apps.sales.models import Invoice, SalesOrder
from core.models import AuditLog
from core.permissions import PRESET_PERMS, set_perms
from core.testing import Base

# the Base order: Chocolate 3 L × ₹200 + Plain 5 L × ₹180 = ₹1,500, plus 2 cans × ₹50 deposit = ₹1,600 on the account


class CreditLimit(Base):
    def setUp(self):
        cache.clear()

    def set_limit(self, amount):
        Customer.objects.filter(pk=self.customer.pk).update(credit_limit=amount)

    def detail(self, order, user=None):
        self.login(user or self.staff)
        return self.client.get(f'/api/orders/{order["id"]}/').data

    def pay(self, order, amount):
        self.login(self.staff)
        response = self.client.post('/api/payments/', {'order': order['id'], 'amount': amount, 'mode': 'cash',
                                                       'received_by': f'user:{self.staff.id}'}, format='json')
        self.assertEqual(response.status_code, 201, response.data)

    def test_no_limit_means_no_check(self):
        order = self.new_order(issue_invoice=True)
        self.assertEqual((order['approval'], order['status']), ('', 'invoiced'))
        self.assertFalse(AuditLog.objects.filter(action__startswith='credit_').exists())

    def test_within_the_limit_goes_ahead(self):
        self.set_limit(D('1600'))                                               # exactly the order: still within
        order = self.new_order(issue_invoice=True)
        self.assertEqual((order['approval'], order['status']), ('', 'invoiced'))

    def test_over_the_limit_waits_for_approval(self):
        self.set_limit(D('2000'))
        first = self.new_order(issue_invoice=True)                              # ₹1,600 of ₹2,000
        second = self.new_order(issue_invoice=True)                             # ₹3,200 > ₹2,000: saved, not invoiced
        self.assertEqual((second['approval'], second['status']), ('awaiting', 'confirmed'))
        self.assertEqual((D(second['credit_limit_seen']), D(second['exposure_seen'])), (D('2000'), D('3200')))
        self.assertFalse(Invoice.objects.filter(order_id=second['id']).exists())
        can = second['can']
        self.assertFalse(can['invoice'] or can['dispatch'] or can['approve_credit'])   # the counter cannot approve
        self.assertTrue(can['edit'])
        self.assertTrue(AuditLog.objects.filter(action='credit_hold', target_id=str(second['id'])).exists())

        url = f'/api/orders/{second["id"]}/'
        blocked = self.client.post(url + 'invoice/')
        self.assertEqual(blocked.status_code, 400)
        self.assertIn('credit limit of ₹2,000', blocked.data['detail'])
        self.assertEqual(self.client.post(url + 'dispatch/', {'driver': self.driver.id}, format='json').status_code, 400)
        self.assertEqual(self.client.post(url + 'approve-credit/').status_code, 403)
        self.assertEqual(SalesOrder.objects.get(pk=second['id']).status, 'confirmed')

        listed = self.client.get('/api/orders/?status=awaiting_approval').data['results']
        self.assertEqual([o['number'] for o in listed], [second['number']])
        self.assertEqual(listed[0]['approval'], 'awaiting')
        self.assertNotIn('awaiting_approval', self.client.get('/api/home/').data['kpis'])   # only for those who approve
        board = self.client.get('/api/dispatch/board/').data['to_dispatch']
        self.assertEqual({r['number']: r['approval'] for r in board}, {first['number']: '', second['number']: 'awaiting'})

        self.login(self.owner)
        pending = self.client.get('/api/reports/pending-orders/').data['rows']
        self.assertEqual(next(r for r in pending if r['number'] == second['number'])['status'], 'Confirmed · waiting for approval')
        self.assertEqual(self.client.get('/api/home/').data['kpis']['awaiting_approval'], 1)
        self.assertTrue(self.detail(second, self.owner)['can']['approve_credit'])
        approved = self.client.post(url + 'approve-credit/')
        self.assertEqual(approved.status_code, 200, approved.data)
        self.assertEqual((approved.data['approval'], approved.data['approved_by_name']), ('approved', 'Asha'))
        self.assertEqual(D(approved.data['approved_value']), D('1600'))
        self.assertEqual(self.client.post(url + 'approve-credit/').status_code, 400)        # once is enough
        self.assertEqual(self.client.get('/api/home/').data['kpis']['awaiting_approval'], 0)

        self.login(self.staff)
        self.assertEqual(self.client.post(url + 'invoice/').status_code, 200)                # now it goes ahead
        self.assertEqual(SalesOrder.objects.get(pk=second['id']).status, 'invoiced')

    def test_a_bigger_order_after_approval_waits_again(self):
        self.set_limit(D('2000'))
        self.new_order()
        second = self.new_order()
        self.login(self.owner)
        self.client.post(f'/api/orders/{second["id"]}/approve-credit/')
        self.login(self.staff)
        url = f'/api/orders/{second["id"]}/'
        same = self.client.patch(url, {'remarks': 'Ring the bell'}, format='json')
        self.assertEqual(same.data['approval'], 'approved')                               # nothing more to approve
        smaller = self.client.patch(url, {'lines': [{'product': self.plain.id, 'quantity': '5', 'rate': '180'}]}, format='json')
        self.assertEqual(smaller.data['approval'], 'approved')                            # ₹950 is within what was approved
        bigger = self.client.patch(url, {'lines': [{'product': self.plain.id, 'quantity': '20', 'rate': '180'}]}, format='json')
        self.assertEqual(bigger.status_code, 200, bigger.data)
        self.assertEqual(bigger.data['approval'], 'awaiting')                             # ₹3,600 + ₹100: more than approved

    def test_owner_approves_while_saving(self):
        self.set_limit(D('1000'))
        order = self.new_order(user=self.owner, issue_invoice=True, approve_credit=True)
        self.assertEqual((order['approval'], order['status'], order['approved_by_name']), ('approved', 'invoiced', 'Asha'))
        self.assertTrue(AuditLog.objects.filter(action='credit_approved', target_id=str(order['id'])).exists())

        self.login(self.staff)                                                             # the counter may not
        refused = self.client.post('/api/orders/', {'customer': self.customer.id, 'approve_credit': True,
                                                    'lines': [{'product': self.plain.id, 'quantity': '1', 'rate': '180'}]},
                                   format='json')
        self.assertEqual(refused.status_code, 403)
        self.assertEqual(SalesOrder.objects.count(), 1)                                    # nothing saved

        set_perms(self.staff, PRESET_PERMS['standard'] + ['sales.approve_credit'])         # unless the owner allows it
        allowed = self.new_order(approve_credit=True, lines=[{'product': self.plain.id, 'quantity': '1', 'rate': '180'}])
        self.assertEqual((allowed['approval'], allowed['approved_by_name']), ('approved', 'Ravi'))

    def test_a_payment_releases_waiting_orders(self):
        self.set_limit(D('2000'))
        first = self.new_order(issue_invoice=True)
        second = self.new_order()
        self.assertEqual(second['approval'], 'awaiting')
        self.pay(first, '1000')                                                            # ₹2,200 owed: still over
        self.assertEqual(self.detail(second)['approval'], 'awaiting')
        self.pay(first, '600')                                                             # ₹1,600 owed: within
        released = self.detail(second)
        self.assertEqual((released['approval'], released['credit_limit_seen']), ('', None))
        self.assertTrue(released['can']['invoice'])
        self.assertTrue(AuditLog.objects.filter(action='credit_released', target_id=str(second['id'])).exists())

    def test_cancelling_an_order_releases_the_others(self):
        self.set_limit(D('2000'))
        first = self.new_order()
        second = self.new_order()
        self.login(self.owner)
        self.client.post(f'/api/orders/{first["id"]}/cancel/', {'reason': 'Customer changed the order'}, format='json')
        self.assertEqual(self.detail(second)['approval'], '')

    def test_a_new_limit_releases_or_the_invoice_rechecks(self):
        self.set_limit(D('2000'))
        self.new_order()
        second = self.new_order()
        self.login(self.owner)
        raised = self.client.patch(f'/api/customers/{self.customer.id}/', {'credit_limit': '5000'}, format='json')
        self.assertEqual(raised.status_code, 200, raised.data)
        self.assertEqual(self.detail(second)['approval'], '')
        self.assertTrue(AuditLog.objects.filter(action='credit_limit_changed').exists())

        third = self.new_order(lines=[{'product': self.plain.id, 'quantity': '20', 'rate': '180'}])   # ₹3,200 + ₹3,700
        self.assertEqual(third['approval'], 'awaiting')
        self.set_limit(None)                                                               # changed behind the screens
        self.login(self.staff)
        self.assertEqual(self.client.post(f'/api/orders/{third["id"]}/invoice/').status_code, 200)   # checked again first
        self.assertEqual(SalesOrder.objects.get(pk=third['id']).approval, '')

    def test_waiting_pickup_cannot_be_collected(self):
        self.set_limit(D('100'))
        order = self.new_order(delivery_type='pickup')
        self.assertEqual(order['approval'], 'awaiting')
        self.assertFalse(order['can']['collect'])
        response = self.client.post(f'/api/orders/{order["id"]}/collect/', {'received_by': 'Rohit'}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(SalesOrder.objects.get(pk=order['id']).status, 'confirmed')

    def test_changing_the_customer_checks_afresh(self):
        self.set_limit(D('1000'))
        order = self.new_order(user=self.owner, approve_credit=True)
        self.assertEqual(order['approval'], 'approved')
        other = Customer.objects.create(company=self.company, code='CUST-0002', name='Gupta Dairy', mobile='9820011002',
                                        billing_address='Borivali, Mumbai', credit_limit=D('500'))
        other.addresses.create(address='Borivali West', is_default=True)
        self.login(self.owner)
        moved = self.client.patch(f'/api/orders/{order["id"]}/', {'customer': other.id}, format='json')
        self.assertEqual(moved.status_code, 200, moved.data)
        self.assertEqual((moved.data['approval'], moved.data['approved_by_name']), ('awaiting', ''))   # approved for Sharma, not Gupta

    def test_a_delivered_order_being_corrected_is_not_held(self):
        from apps.logistics import services as logistics
        self.set_limit(D('5000'))
        order = self.new_order(issue_invoice=True)
        delivered = SalesOrder.objects.get(pk=order['id'])
        logistics.dispatch_order(self.owner, delivered, self.driver)
        logistics.record_delivery(self.owner, SalesOrder.objects.get(pk=order['id']), True, received_by='Rohit')
        self.login(self.owner)
        url = f'/api/orders/{order["id"]}/'
        self.assertEqual(self.client.post(url + 'cancel-invoice/', {'reason': 'Wrong rate entered'}, format='json').status_code, 200)
        bigger = self.client.patch(url, {'lines': [{'product': self.plain.id, 'quantity': '40', 'rate': '180'}]}, format='json')
        self.assertEqual(bigger.status_code, 200, bigger.data)                             # ₹7,200: over ₹5,000 …
        self.assertEqual((bigger.data['status'], bigger.data['approval']), ('delivered', ''))   # … but the goods are delivered
        self.assertEqual(self.client.post(url + 'invoice/').status_code, 200)

    def test_who_may_set_the_limit(self):
        url = f'/api/customers/{self.customer.id}/'
        self.login(self.staff)
        refused = self.client.patch(url, {'credit_limit': '5000'}, format='json')
        self.assertEqual(refused.status_code, 400)
        self.assertIn('credit limits', str(refused.data['errors']['credit_limit']))
        self.assertEqual(self.client.patch(url, {'contact_person': 'Mr Sharma'}, format='json').status_code, 200)   # the rest is fine
        self.login(self.owner)
        self.assertEqual(self.client.patch(url, {'credit_limit': '-5'}, format='json').status_code, 400)
        self.assertEqual(D(self.client.patch(url, {'credit_limit': '5000'}, format='json').data['credit_limit']), D('5000'))
        self.login(self.staff)
        unchanged = self.client.patch(url, {'credit_limit': '5000', 'contact_person': 'Mr Sharma'}, format='json')
        self.assertEqual(unchanged.status_code, 200, unchanged.data)                       # sending the same limit back is fine
        self.assertEqual(self.client.patch(url, {'credit_limit': None}, format='json').status_code, 400)
        set_perms(self.staff, PRESET_PERMS['standard'] + ['masters.change_credit_limit'])
        self.assertIsNone(self.client.patch(url, {'credit_limit': None}, format='json').data['credit_limit'])

    def test_what_the_order_screen_reads(self):
        self.set_limit(D('2000'))
        first = self.new_order(issue_invoice=True)
        second = self.new_order()
        account = self.client.get(f'/api/customers/{self.customer.id}/cans/').data
        self.assertEqual((D(account['credit_limit']), D(account['exposure']), D(account['due'])), (D('2000'), D('3200'), D('1600')))
        editing = self.client.get(f'/api/customers/{self.customer.id}/cans/?exclude_order={second["id"]}').data
        self.assertEqual(D(editing['exposure']), D('1600'))                                # this order's bill left out
        self.pay(first, '500')
        self.assertEqual(D(self.client.get(f'/api/customers/{self.customer.id}/cans/').data['exposure']), D('2700'))
