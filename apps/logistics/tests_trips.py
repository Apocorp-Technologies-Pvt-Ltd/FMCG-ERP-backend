# Trips (client meeting, 1 Dec): the client sends about 20 orders at a time, by area. The dispatch desk picks the orders,
# they all go out on one trip (one driver, one vehicle, one driver's delivery sheet like the client's paper one), and
# when the driver is back the whole sheet is recorded in one go — money collected also clears the customer's old bills.
from decimal import Decimal as D

from apps.ledger.models import Payment
from apps.ledger.services import customer_due
from apps.logistics.models import Trip
from apps.masters.models import Customer, DeliveryAddress
from apps.sales.models import Invoice, SalesOrder
from core.testing import Base

# Sharma Cafe (North zone): the Base order — Chocolate 3 L + Plain 5 L = ₹1,500 + 2 cans × ₹50 = ₹1,600.
# Brew & Bean (A South): an old bill of ₹1,600 (a pickup, invoiced, not paid) and today's Plain 20 L = ₹3,600 + 2 cans
# = ₹3,700, ₹600 of it paid in advance → the sheet shows AMT 3,700, paid 600, P. BAL 1,600, TOTAL 4,700.


class Trips(Base):
    def setUp(self):
        self.brew = Customer.objects.create(company=self.company, code='CUST-0002', name='Brew & Bean', mobile='9820011002',
                                            billing_address='Colaba, Mumbai')
        DeliveryAddress.objects.create(customer=self.brew, address='Shop 9, Colaba', area='A South', receiver_name='Imran',
                                       receiver_mobile='9820011012', is_default=True)
        self.sharma_order = self.new_order()
        self.old_bill = self.new_order(customer=self.brew.id, delivery_type='pickup', issue_invoice=True)
        self.brew_order = self.new_order(customer=self.brew.id, lines=[{'product': self.plain.id, 'quantity': '20', 'rate': '180'}])
        paid = self.client.post('/api/payments/', {'order': self.brew_order['id'], 'amount': '600', 'mode': 'upi',
                                                   'received_by': f'user:{self.staff.id}'}, format='json')
        self.assertEqual(paid.status_code, 201, paid.data)

    def send(self, orders, **extra):
        self.login(self.staff)
        return self.client.post('/api/trips/', {'orders': [o['id'] for o in orders], 'driver': self.driver.id,
                                                'vehicle': self.vehicle.id, 'temperature': '4', **extra}, format='json')

    def make_trip(self):
        response = self.send([self.sharma_order, self.brew_order])
        self.assertEqual(response.status_code, 201, response.data)
        return response.data

    def test_many_orders_go_out_on_one_trip_with_one_sheet(self):
        board = self.client.get('/api/dispatch/board/').data
        self.assertEqual([o['customer_name'] for o in board['to_dispatch']], ['Brew & Bean', 'Sharma Cafe'])  # by area
        self.plain.short_name = 'pln'
        self.plain.save()

        trip = self.make_trip()
        self.assertEqual((trip['number'], trip['stops'], trip['open'], trip['status']), (f'DS/{self.fy()}/0001', 2, 2, 'out'))
        stops = trip['stop_list']
        self.assertEqual([s['customer']['name'] for s in stops], ['Brew & Bean', 'Sharma Cafe'])     # sorted by area
        self.assertEqual([s['order']['challan_number'] for s in stops], [f'DC/{self.fy()}/0001', f'DC/{self.fy()}/0002'])
        self.assertEqual([D(str(s['cash_to_collect'])) for s in stops], [D('3100'), D('1600')])     # what is due on each
        for order in (self.sharma_order, self.brew_order):
            self.assertEqual(SalesOrder.objects.get(pk=order['id']).status, 'out_for_delivery')
            self.assertEqual(Invoice.objects.filter(order_id=order['id'], status='active').count(), 1)   # billed on the way out

        sheet = self.client.get(f'/api/trips/{trip["id"]}/sheet/').data
        self.assertEqual([c['label'] for c in sheet['columns']], ['CHOCO', 'PLN'])        # flavours first, plain last
        plain, choco = str(self.plain.id), str(self.choco.id)
        brew, sharma = sheet['rows']
        self.assertEqual((brew['customer'], brew['qty'], brew['cans_out']), ('Brew & Bean', {plain: '20'}, 2))
        self.assertEqual((brew['amount'], brew['paid_before'], brew['previous_balance'], brew['total']),
                         (D('3700'), D('600'), D('1600'), D('4700')))
        self.assertEqual((sharma['qty'], sharma['amount'], sharma['previous_balance'], sharma['total']),
                         ({choco: '3', plain: '5'}, D('1600'), D('0'), D('1600')))
        self.assertEqual((sheet['totals']['qty'], sheet['totals']['amount'], sheet['totals']['total']),
                         ({plain: '25', choco: '3'}, D('5300'), D('6300')))
        self.assertEqual((sheet['driver']['name'], sheet['vehicle_number'], sheet['temperature']), ('Santosh', 'MH02EX4412', D('4.0')))

        board = self.client.get('/api/dispatch/board/').data
        self.assertEqual((board['to_dispatch'], [t['number'] for t in board['trips']]), ([], [trip['number']]))

    def test_one_order_that_cannot_go_stops_the_whole_trip(self):
        self.login(self.owner)
        self.client.post(f'/api/orders/{self.brew_order["id"]}/cancel/', {'reason': 'Typed twice'}, format='json')
        refused = self.send([self.sharma_order, self.brew_order])
        self.assertEqual(refused.status_code, 400)
        self.assertIn(f'{self.brew_order["number"]} (Brew & Bean)', refused.data['detail'])
        self.assertFalse(Trip.objects.exists())                                           # nothing went out …
        self.assertEqual(SalesOrder.objects.get(pk=self.sharma_order['id']).status, 'confirmed')
        self.assertFalse(Invoice.objects.filter(order_id=self.sharma_order['id']).exists())   # … nothing was billed

        self.assertEqual(self.send([self.sharma_order, self.sharma_order]).status_code, 400)  # chosen twice
        self.assertEqual(self.send([]).status_code, 400)
        self.login(self.other_owner)                                                      # another company's order
        self.assertEqual(self.client.post('/api/trips/', {'orders': [self.sharma_order['id']], 'driver': self.driver.id},
                                          format='json').status_code, 400)
        self.login(self.staff)
        sent = self.send([self.sharma_order])
        self.assertEqual((sent.status_code, sent.data['number']), (201, f'DS/{self.fy()}/0001'))   # no number lost

    def test_the_whole_sheet_is_recorded_in_one_go(self):
        trip = self.make_trip()
        brew_stop, sharma_stop = trip['stop_list']
        self.assertEqual(D(str(brew_stop['now']['customer_due'])), D('4700'))
        url = f'/api/trips/{trip["id"]}/results/'
        over = self.client.post(url, {'stops': [
            {'stop': brew_stop['id'], 'delivered': True, 'payment': {'amount': '4701', 'mode': 'cash'}},
            {'stop': sharma_stop['id'], 'delivered': False, 'fail_reason': 'shop_closed'}]}, format='json')
        self.assertEqual(over.status_code, 400)
        self.assertIn('Brew & Bean (', over.data['detail'])
        self.assertIn('₹4,700.00', over.data['detail'])
        self.assertEqual(SalesOrder.objects.get(pk=self.sharma_order['id']).status, 'out_for_delivery')   # nothing saved

        done = self.client.post(url, {'stops': [
            {'stop': brew_stop['id'], 'delivered': True, 'payment': {'amount': '4700', 'mode': 'cash'}},
            {'stop': sharma_stop['id'], 'delivered': False, 'fail_reason': 'shop_closed'}]}, format='json')
        self.assertEqual(done.status_code, 200, done.data)
        self.assertEqual((done.data['status'], done.data['open']), ('back', 0))
        self.assertEqual([s['outcome'] for s in done.data['stop_list']], ['delivered', 'not_delivered'])
        self.assertEqual(done.data['stop_list'][0]['received_by'], 'Imran')                 # the drop's receiver
        self.assertEqual(D(str(done.data['stop_list'][0]['collected'])), D('4700'))

        # ₹3,100 pays today's order, ₹1,600 the old bill; the money is with the driver until handed over
        payments = Payment.objects.filter(dispatch_id=brew_stop['id']).order_by('id')
        self.assertEqual([(p.order_id, p.amount, p.note) for p in payments],
                         [(self.brew_order['id'], D('3100'), ''), (self.old_bill['id'], D('1600'),
                                                                   f'Collected with {self.brew_order["number"]}')])
        self.assertTrue(all(p.received_by_driver_id == self.driver.id and not p.handed_over for p in payments))
        self.assertEqual(customer_due(self.brew), D('0'))
        self.assertEqual(SalesOrder.objects.get(pk=self.sharma_order['id']).status, 'not_delivered')

        again = self.client.post(url, {'stops': [{'stop': brew_stop['id'], 'delivered': True}]}, format='json')
        self.assertEqual(again.status_code, 400)
        self.assertIn('already recorded', again.data['detail'])

    def test_two_orders_of_one_customer_on_one_trip(self):
        # the second line starts from what the first leaves: the cans then held, the deposit, the bills already paid —
        # the trip page sends the customer's bills in paying order so the screen works it out the same way
        second = self.new_order(customer=self.brew.id, lines=[{'product': self.plain.id, 'quantity': '10', 'rate': '180'}])
        trip = self.send([self.sharma_order, second, self.brew_order]).data         # ₹1,800 + 1 can = ₹1,850
        first_stop, second_stop, sharma_stop = trip['stop_list']
        self.assertEqual([s['order']['id'] for s in trip['stop_list']], [self.brew_order['id'], second['id'], self.sharma_order['id']])
        self.assertEqual([s['previous_balance'] for s in trip['stop_list']], [D('1600'), D('0'), D('0')])   # old bill once
        for stop in (first_stop, second_stop):
            self.assertEqual((stop['now']['customer_due'], stop['now']['held_cans']), (D('6550'), 0))
        self.assertEqual(trip['customer_bills'][str(self.brew.id)], [                 # oldest first
            {'order': self.old_bill['id'], 'balance': D('1600')}, {'order': self.brew_order['id'], 'balance': D('3100')},
            {'order': second['id'], 'balance': D('1850')}])
        self.assertEqual(set(trip['customer_bills']), {str(self.brew.id), str(self.customer.id)})

        url = f'/api/trips/{trip["id"]}/results/'
        line_one = {'stop': first_stop['id'], 'delivered': True, 'cans_returned': 0, 'payment': {'amount': '6000', 'mode': 'cash'}}

        def line_two(back, amount):
            return {'stop': second_stop['id'], 'delivered': True, 'cans_returned': back, 'payment': {'amount': amount, 'mode': 'cash'}}
        # line 1: 2 full cans go out, so Brew & Bean holds 2 — not the 0 they held when the page opened
        refused = self.client.post(url, {'stops': [line_one, line_two(3, '100')]}, format='json')
        self.assertEqual(refused.status_code, 400)
        self.assertIn(f'Brew & Bean ({second["number"]}): Brew & Bean holds only 2 cans', refused.data['detail'])
        # ₹6,000 on line 1 paid its order (₹3,100), the old bill (₹1,600) and ₹1,300 of the second order; 2 empties
        # back on line 2 give ₹100 deposit back (1 can out, 2 in) → ₹450 is all that is left
        refused = self.client.post(url, {'stops': [line_one, line_two(2, '450.01')]}, format='json')
        self.assertEqual(refused.status_code, 400)
        self.assertIn('Brew & Bean owes ₹450.00 in all', refused.data['detail'])
        self.assertFalse(Payment.objects.filter(customer=self.brew, dispatch__isnull=False).exists())     # nothing saved

        done = self.client.post(url, {'stops': [line_one, line_two(2, '450')]}, format='json')
        self.assertEqual(done.status_code, 200, done.data)
        self.assertEqual(customer_due(self.brew), D('0'))
        self.assertEqual([(p.order_id, p.amount) for p in Payment.objects.filter(dispatch_id=first_stop['id']).order_by('id')],
                         [(self.brew_order['id'], D('3100')), (self.old_bill['id'], D('1600')), (second['id'], D('1300'))])
        self.assertEqual([(p.order_id, p.amount) for p in Payment.objects.filter(dispatch_id=second_stop['id'])],
                         [(second['id'], D('450'))])
        from apps.ledger.services import customer_cans
        self.assertEqual(customer_cans(self.brew)['cans'], 1)                         # 2 out, then 1 out and 2 back
        self.assertEqual(set(done.data['customer_bills']), {str(self.customer.id)})   # only Sharma Cafe is still out

    def test_stops_left_out_stay_out_and_other_trips_stops_are_refused(self):
        trip = self.make_trip()
        brew_stop, sharma_stop = trip['stop_list']
        url = f'/api/trips/{trip["id"]}/results/'
        partly = self.client.post(url, {'stops': [{'stop': sharma_stop['id'], 'delivered': True, 'cans_returned': 0}]},
                                  format='json')
        self.assertEqual((partly.status_code, partly.data['status'], partly.data['open']), (200, 'out', 1))
        self.assertEqual(self.client.post(url, {'stops': [{'stop': 999999, 'delivered': True}]}, format='json').status_code, 400)
        self.assertEqual(self.client.post(url, {'stops': [{'stop': brew_stop['id'], 'delivered': False}]},
                                          format='json').status_code, 400)                # no reason given
