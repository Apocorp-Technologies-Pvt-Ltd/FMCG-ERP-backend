from decimal import Decimal as D

from apps.masters.models import Driver
from core.testing import Base


class Cans(Base):
    def cans(self):
        return self.client.get(f'/api/customers/{self.customer.id}/cans/').data

    def collect(self, order, **payment):
        body = {'received_by': 'Rohit'}
        if payment:
            body['payment'] = payment
        response = self.client.post(f'/api/orders/{order["id"]}/collect/', body, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        return response.data

    def test_sharma_cafe_example(self):
        # first visit: 70 litres = 7 cans of 10 L, deposit ₹50 a can
        first = self.new_order(lines=[{'product': self.plain.id, 'quantity': '70', 'rate': '180'}], delivery_type='pickup')
        self.assertEqual((first['cans_out'], D(first['deposit'])), (7, D('350')))       # worked out by the server
        self.assertEqual(self.cans()['cans'], 0)                 # not counted until the cans leave the shop
        self.assertEqual(self.cans()['open_cans_out'], 7)
        self.collect(first)
        self.assertEqual((self.cans()['cans'], D(self.cans()['deposit'])), (7, D('350')))
        # next visit: 50 litres — he brings back 5 of his 7 empties and takes 5 full cans
        second = self.new_order(lines=[{'product': self.plain.id, 'quantity': '50', 'rate': '180'}],
                                delivery_type='pickup', cans_returned=5)
        self.assertEqual((second['cans_out'], D(second['deposit'])), (5, D('0')))       # 5 out, 5 back: no deposit change
        self.collect(second)
        account = self.cans()
        self.assertEqual(account['cans'], 7)                     # 2 old cans still with him + 5 new = 7
        self.assertEqual(D(account['deposit']), D('350'))        # deposit covers all 7
        self.assertEqual([(e['cans_out'], e['cans_in']) for e in account['entries']], [(5, 5), (7, 0)])

    def test_delivery_brings_back_empties(self):
        self.login(self.owner)
        self.client.post('/api/cans/adjust/', {'customer': self.customer.id, 'cans_out': 4, 'deposit': '200',
                                               'note': 'Opening balance'}, format='json')
        order = self.new_order(lines=[{'product': self.plain.id, 'quantity': '10', 'rate': '180'}], cans_returned=1)
        self.client.post(f'/api/orders/{order["id"]}/dispatch/', {'driver': self.driver.id}, format='json')
        challan = self.client.get(f'/api/orders/{order["id"]}/challan/').data
        self.assertEqual({**challan['cans'], 'deposit': D(challan['cans']['deposit'])}, {'out': 1, 'returned': 1, 'with_customer': 4, 'deposit': D('0')})
        response = self.client.post(f'/api/orders/{order["id"]}/delivery/',
                                    {'delivered': True, 'received_by': 'Rohit', 'cans_returned': 3}, format='json')
        self.assertEqual(response.data['cans_returned'], 3)      # the driver brought back more empties than planned
        self.assertEqual(D(response.data['deposit']), D('-100'))  # 1 × ₹50 taken − 3 × ₹50 given back
        self.assertEqual(D(response.data['due']), D('1700'))     # ₹1,800 bill − ₹100 deposit back
        self.assertEqual((self.cans()['cans'], D(self.cans()['deposit'])), (2, D('100')))   # 4 + 1 − 3 cans; ₹200 − ₹100
        refused = self.new_order(lines=[{'product': self.plain.id, 'quantity': '10', 'rate': '180'}], cans_returned=2)
        self.client.post(f'/api/orders/{refused["id"]}/dispatch/', {'driver': self.driver.id}, format='json')
        response = self.client.post(f'/api/orders/{refused["id"]}/delivery/',
                                    {'delivered': True, 'received_by': 'Rohit', 'cans_returned': 5}, format='json')
        self.assertEqual(response.status_code, 400)                # holds only 2

    def test_deposit_never_refunds_more_than_paid(self):
        self.login(self.owner)
        self.client.post('/api/cans/adjust/', {'customer': self.customer.id, 'cans_out': 4, 'note': 'Old cans, no deposit'}, format='json')
        order = self.new_order(lines=[{'product': self.plain.id, 'quantity': '10', 'rate': '180'}], cans_returned=3)
        self.assertEqual(D(order['deposit']), D('50'))           # ₹50 for the new can; nothing back for cans never paid for

    def test_cancelled_order_keeps_empties_already_handed_over(self):
        self.login(self.owner)
        self.client.post('/api/cans/adjust/', {'customer': self.customer.id, 'cans_out': 2, 'note': 'Opening'}, format='json')
        order = self.new_order(user=self.owner, cans_out=3, cans_returned=2)
        self.client.post(f'/api/orders/{order["id"]}/cancel/', {'reason': 'Customer changed mind'}, format='json')
        self.assertEqual(self.cans()['cans'], 0)

    def test_adjustment_rules(self):
        self.login(self.staff)
        url = '/api/cans/adjust/'
        self.assertEqual(self.client.post(url, {'customer': self.customer.id, 'cans_out': 1}, format='json').status_code, 403)  # not given
        self.login(self.owner)
        self.assertEqual(self.client.post(url, {'customer': self.customer.id, 'cans_in': 1}, format='json').status_code, 400)  # has none
        self.client.post(url, {'customer': self.customer.id, 'cans_out': 3, 'deposit': '150'}, format='json')
        self.assertEqual(self.client.post(url, {'customer': self.customer.id, 'cans_in': 3, 'deposit': '-200'}, format='json').status_code, 400)
        ok = self.client.post(url, {'customer': self.customer.id, 'cans_in': 3, 'deposit': '-150', 'note': 'Closed account'}, format='json')
        self.assertEqual(ok.status_code, 201, ok.data)
        self.assertEqual((self.cans()['cans'], D(self.cans()['deposit'])), (0, D('0')))

    def test_adjustment_respects_empties_promised_on_open_orders(self):
        self.login(self.owner)
        url = '/api/cans/adjust/'
        self.client.post(url, {'customer': self.customer.id, 'cans_out': 3, 'deposit': '150'}, format='json')
        order = self.new_order(lines=[{'product': self.plain.id, 'quantity': '10', 'rate': '180'}], cans_returned=2)
        self.assertEqual(D(order['deposit']), D('-50'))          # 1 out, 2 back: ₹50 given back
        self.login(self.owner)
        too_many = self.client.post(url, {'customer': self.customer.id, 'cans_in': 2}, format='json')
        self.assertEqual(too_many.status_code, 400)               # 2 of the 3 are promised back on the open order
        self.assertIn('promised', str(too_many.data))
        too_much = self.client.post(url, {'customer': self.customer.id, 'cans_in': 1, 'deposit': '-150'}, format='json')
        self.assertEqual(too_much.status_code, 400)               # ₹50 of the ₹150 is promised back on that order too
        ok = self.client.post(url, {'customer': self.customer.id, 'cans_in': 1, 'deposit': '-50'}, format='json')
        self.assertEqual(ok.status_code, 201, ok.data)

    def test_cans_endpoint_can_leave_out_the_order_being_changed(self):
        self.login(self.owner)
        self.client.post('/api/cans/adjust/', {'customer': self.customer.id, 'cans_out': 3, 'deposit': '150'}, format='json')
        order = self.new_order(lines=[{'product': self.plain.id, 'quantity': '10', 'rate': '180'}], cans_returned=2)
        url = f'/api/customers/{self.customer.id}/cans/'
        everything = self.client.get(url).data
        self.assertEqual((everything['available_cans'], D(everything['available_deposit'])), (1, D('50')))   # ₹100 promised back
        without = self.client.get(f'{url}?exclude_order={order["id"]}').data
        self.assertEqual((without['available_cans'], D(without['available_deposit'])), (3, D('150')))
        self.assertEqual(self.client.get(f'{url}?exclude_order=abc').status_code, 400)
        self.login(self.other_owner)                              # another company's order or customer: not found
        self.assertEqual(self.client.get(f'{url}?exclude_order={order["id"]}').status_code, 404)

    def test_counted_cans_cannot_be_changed_on_the_order(self):
        order = self.new_order(delivery_type='pickup')
        self.collect(order)
        self.login(self.owner)
        response = self.client.patch(f'/api/orders/{order["id"]}/', {'cans_returned': 1}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_previous_untracked_cans_beyond_held(self):
        self.login(self.owner)
        self.client.post('/api/cans/adjust/', {'customer': self.customer.id, 'cans_out': 8, 'deposit': '400',
                                               'note': 'Tracked cans'}, format='json')
        # counter staff returns 10 empties (8 tracked + 2 previous untracked) while giving 3 full cans
        self.login(self.staff)
        bad = self.client.post('/api/orders/', {
            'customer': self.customer.id, 'cans_returned': 10, 'previous_cans': 11,
            'lines': [{'product': self.plain.id, 'quantity': '30', 'rate': '180'}],
        }, format='json')
        self.assertEqual(bad.status_code, 400)

        order = self.new_order(lines=[{'product': self.plain.id, 'quantity': '30', 'rate': '180'}],
                               delivery_type='pickup', cans_returned=10, previous_cans=2)
        self.assertEqual((order['cans_out'], order['cans_returned'], order['previous_cans'], D(order['deposit'])),
                         (3, 10, 2, D('-250')))
        # all 8 tracked cans are promised on this open order, so a second order sees 0 available tracked cans
        self.assertEqual(self.cans()['available_cans'], 0)
        self.collect(order)
        account = self.cans()
        self.assertEqual((account['cans'], D(account['deposit'])), (3, D('150')))
        self.assertEqual([(e['cans_out'], e['cans_in']) for e in account['entries']], [(3, 10), (2, 0), (8, 0)])

    def test_previous_untracked_cans_at_delivery_and_on_cancel(self):
        self.login(self.owner)
        self.client.post('/api/cans/adjust/', {'customer': self.customer.id, 'cans_out': 2, 'deposit': '100'}, format='json')
        order = self.new_order(lines=[{'product': self.plain.id, 'quantity': '10', 'rate': '180'}], cans_returned=0)
        self.client.post(f'/api/orders/{order["id"]}/dispatch/', {'driver': self.driver.id}, format='json')
        delivered = self.client.post(f'/api/orders/{order["id"]}/delivery/',
                                     {'delivered': True, 'received_by': 'Rohit', 'cans_returned': 5, 'previous_cans': 3},
                                     format='json')
        self.assertEqual(delivered.status_code, 200, delivered.data)
        self.assertEqual((delivered.data['cans_returned'], delivered.data['previous_cans'], D(delivered.data['deposit'])),
                         (5, 3, D('-50')))                        # 1 × 50 out − 100 deposit held
        self.assertEqual((self.cans()['cans'], D(self.cans()['deposit'])), (1, D('50')))

        # cancelling an order with previous untracked cans keeps the handed-over empties without going negative
        cancelled = self.new_order(user=self.owner, cans_out=2, cans_returned=4, previous_cans=3)
        self.client.post(f'/api/orders/{cancelled["id"]}/cancel/', {'reason': 'Customer cancelled'}, format='json')
        self.assertEqual((self.cans()['cans'], D(self.cans()['deposit'])), (0, D('0')))


class Payments(Base):
    def pay(self, order, amount, receiver, mode='upi'):
        return self.client.post('/api/payments/', {'order': order['id'], 'amount': amount, 'mode': mode, 'received_by': receiver,
                                                   'reference': 'UPI123456'}, format='json')

    def test_payment_to_staff_gpay_is_tracked_until_handed_over(self):
        order = self.new_order(issue_invoice=True)                        # ₹1,500
        self.assertEqual(self.pay(order, '1000', f'user:{self.staff.id}').status_code, 201)
        detail = self.client.get(f'/api/orders/{order["id"]}/').data
        self.assertEqual((D(detail['paid']), D(detail['due'])), (D('1000'), D('600')))    # ₹1,500 + ₹100 deposit − ₹1,000
        over = self.pay(order, '601', f'user:{self.staff.id}')
        self.assertEqual(over.status_code, 400)
        self.assertIn('₹600.00', over.data['detail'])
        self.assertEqual(self.pay(order, '600', f'user:{self.staff.id}').status_code, 201)
        self.assertEqual(self.pay(order, '1', f'user:{self.staff.id}').status_code, 400)  # fully paid
        self.login(self.owner)
        staff = self.client.get('/api/payments/with-staff/').data
        self.assertEqual((staff[0]['name'], D(staff[0]['amount'])), ('Ravi', D('1600')))
        handed = self.client.post('/api/payments/hand-over/', {'receiver': f'user:{self.staff.id}'}, format='json')
        self.assertEqual(D(handed.data['amount']), D('1600'))
        self.assertEqual(self.client.get('/api/payments/with-staff/').data, [])

    def test_owner_receipts_are_already_with_the_owner(self):
        order = self.new_order(issue_invoice=True)
        self.pay(order, '1500', f'user:{self.owner.id}')
        self.login(self.owner)
        self.assertEqual(self.client.get('/api/payments/with-staff/').data, [])

    def test_only_owner_cancels_a_payment_entry(self):
        order = self.new_order(issue_invoice=True)
        payment = self.pay(order, '1500', f'driver:{self.driver.id}', mode='cash').data
        self.assertEqual(self.client.post(f'/api/payments/{payment["id"]}/void/', {'reason': 'Typed twice'}, format='json').status_code, 403)
        self.login(self.owner)
        self.assertTrue(self.client.post(f'/api/payments/{payment["id"]}/void/', {'reason': 'Typed twice'}, format='json').data['voided'])
        self.assertEqual(D(self.client.get(f'/api/orders/{order["id"]}/').data['due']), D('1600'))

    def test_bad_payments_refused(self):
        order = self.new_order(issue_invoice=True)
        other_driver = Driver.objects.create(company=self.other, name='Theirs', mobile='9000000009')
        self.assertEqual(self.pay(order, '100', f'driver:{other_driver.id}').status_code, 400)   # another company's driver
        self.assertEqual(self.pay(order, '0', f'user:{self.staff.id}').status_code, 400)
        self.assertEqual(self.pay(order, '100', 'nobody').status_code, 400)

    def test_customer_list_and_reports_show_dues_and_cans(self):
        order = self.new_order(issue_invoice=True, delivery_type='pickup')          # 2 cans → ₹100 deposit
        self.client.post(f'/api/orders/{order["id"]}/collect/', {'received_by': 'Rohit'}, format='json')
        self.pay(order, '600', f'user:{self.staff.id}')
        row = self.client.get('/api/customers/').data['results'][0]
        self.assertEqual((row['cans'], D(row['due'])), (2, D('1000')))          # 1,500 + 100 deposit − 600
        dues = self.client.get('/api/reports/dues/').data
        self.assertEqual(D(dues['totals']['due']), D('1000'))
        cans = self.client.get('/api/reports/cans/').data
        self.assertEqual(cans['totals']['cans'], 2)
        paid = self.client.get('/api/reports/payments/').data
        self.assertEqual(D(paid['totals']['amount']), D('600'))
        self.assertTrue(self.client.get('/api/reports/payments/?export=pdf').content.startswith(b'%PDF'))
        kpis = self.client.get('/api/home/').data['kpis']
        self.assertEqual((D(kpis['received_today']), kpis['cans_out']), (D('600'), 2))
        self.assertNotIn('with_staff', kpis)                                    # money with staff: owner (or given)
        self.login(self.owner)
        self.assertEqual(D(self.client.get('/api/home/').data['kpis']['with_staff']), D('600'))
