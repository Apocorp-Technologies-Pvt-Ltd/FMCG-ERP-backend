import re
from decimal import Decimal as D

from apps.logistics.models import Dispatch
from apps.masters.models import DeliveryAddress
from apps.sales.models import Invoice
from core.testing import Base


class Dispatching(Base):
    def dispatch(self, order_id, **body):
        return self.client.post(f'/api/orders/{order_id}/dispatch/',
                                {'driver': self.driver.id, 'vehicle': self.vehicle.id, **body}, format='json')

    def test_dispatch_issues_invoice_and_numbers_challan(self):
        order = self.new_order()
        response = self.dispatch(order['id'], instructions='Call before reaching', cash_to_collect='1500')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['status'], 'out_for_delivery')
        self.assertEqual(response.data['challan_number'], f'DC/{self.fy()}/0001')
        self.assertEqual(Invoice.objects.filter(order_id=order['id'], status='active').count(), 1)
        challan = self.client.get(f'/api/orders/{order["id"]}/challan/').data
        self.assertEqual(challan['drop']['landmark'], 'Opp. station')
        self.assertEqual(challan['drop']['receiver_mobile'], '9820011009')
        self.assertEqual(challan['items'][0], {'name': 'Chocolate', 'quantity': '3', 'unit': 'L', 'cans': 1, 'packs': '3 × 1 L'})
        self.assertNotIn('rate', challan['items'][0])                        # no rates on a challan
        self.assertEqual(challan['print']['copies'], ['Customer Copy', 'Office Copy'])

    def test_challan_is_half_a_sheet_per_copy(self):
        # both copies of a challan on ONE A4 page (Customer on top, Office below, cut in the middle); on A5 paper each
        # copy is its own A5 page turned sideways — the same half-sheet. The challan names its trip and its line.
        order = self.new_order()
        self.dispatch(order['id'])
        challan = self.client.get(f'/api/orders/{order["id"]}/challan/').data
        self.assertEqual((challan['trip_number'], challan['stop_no']), (f'DS/{self.fy()}/0001', 1))
        self.assertEqual(challan['seller']['gstin'], '')                             # GST billing is off

        def pages(paper):
            self.company.paper_size = paper
            self.company.save(update_fields=['paper_size'])
            pdf = self.client.get(f'/api/orders/{order["id"]}/challan/pdf/').content
            return re.findall(rb'/MediaBox \[\s*0 0 ([\d.]+) ([\d.]+)\s*\]', pdf)
        self.assertEqual([(round(float(w)), round(float(h))) for w, h in pages('A4')], [(595, 842)])             # 1 A4 page
        self.assertEqual([(round(float(w)), round(float(h))) for w, h in pages('A5')], [(595, 420), (595, 420)])  # 2 × A5 sideways
        self.gst_on()
        self.login(self.staff)
        self.assertEqual(self.client.get(f'/api/orders/{order["id"]}/challan/').data['seller']['gstin'], '27AAPFU0939F1ZV')

    def test_cannot_cancel_while_out(self):
        order = self.new_order()
        self.dispatch(order['id'])
        self.login(self.owner)
        response = self.client.post(f'/api/orders/{order["id"]}/cancel/', {'reason': 'Changed mind'}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_failed_delivery_then_trip_two_on_same_challan(self):
        order = self.new_order()
        self.dispatch(order['id'])
        url = f'/api/orders/{order["id"]}/delivery/'
        self.assertEqual(self.client.post(url, {'delivered': False}, format='json').status_code, 400)
        self.assertEqual(self.client.post(url, {'delivered': False, 'fail_reason': 'other'}, format='json').status_code, 400)
        response = self.client.post(url, {'delivered': False, 'fail_reason': 'shop_closed'}, format='json')
        self.assertEqual(response.data['status'], 'not_delivered')
        response = self.dispatch(order['id'])
        self.assertEqual(response.data['status'], 'out_for_delivery')
        self.assertEqual(response.data['challan_number'], f'DC/{self.fy()}/0001')
        self.assertEqual([d['trip_no'] for d in response.data['dispatches']], [2, 1])
        self.assertEqual(self.client.get(f'/api/orders/{order["id"]}/challan/').data['trip_no'], 2)

    def test_delivered_needs_receiver(self):
        order = self.new_order()
        self.dispatch(order['id'])
        url = f'/api/orders/{order["id"]}/delivery/'
        self.assertEqual(self.client.post(url, {'delivered': True}, format='json').status_code, 400)
        too_much = self.client.post(url, {'delivered': True, 'received_by': 'Rohit', 'payment': {'amount': '1700', 'mode': 'cash'}}, format='json')
        self.assertEqual(too_much.status_code, 400)                              # only ₹1,600 is due
        self.assertEqual(self.client.get(f'/api/orders/{order["id"]}/').data['status'], 'out_for_delivery')   # nothing saved
        response = self.client.post(url, {'delivered': True, 'received_by': 'Rohit', 'signed_challan_received': True,
                                          'payment': {'amount': '1600', 'mode': 'cash'}}, format='json')
        self.assertEqual(response.data['status'], 'delivered')
        self.assertEqual(response.data['received_by'], 'Rohit')
        self.assertEqual((D(response.data['paid']), D(response.data['due'])), (D('1600'), D('0')))
        self.assertEqual(response.data['payments'][0]['receiver_name'], 'Santosh (driver)')   # cash stays with the driver
        self.assertEqual(self.client.post(url, {'delivered': True, 'received_by': 'X'}, format='json').status_code, 400)

    def test_delivery_in_the_same_minute_as_the_dispatch(self):
        # the screens send the time to the minute (16:45); the dispatch was at 16:45:30 — that is not "before" it
        from datetime import timedelta
        order = self.new_order()
        self.dispatch(order['id'])
        out = Dispatch.objects.get(order_id=order['id']).dispatched_at
        minute = out.replace(second=0, microsecond=0)
        url = f'/api/orders/{order["id"]}/delivery/'
        earlier = self.client.post(url, {'delivered': True, 'received_by': 'Rohit',
                                         'delivered_at': (minute - timedelta(minutes=1)).isoformat()}, format='json')
        self.assertEqual(earlier.status_code, 400)
        self.assertIn('before the dispatch time', earlier.data['detail'])
        response = self.client.post(url, {'delivered': True, 'received_by': 'Rohit', 'delivered_at': minute.isoformat()},
                                    format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['status'], 'delivered')
        self.assertEqual(Dispatch.objects.get(order_id=order['id']).delivered_at, out)       # kept as the dispatch time

    def test_driver_never_collects_more_than_due(self):
        order = self.new_order()
        response = self.dispatch(order['id'], cash_to_collect='2000')
        self.assertEqual(response.status_code, 400)
        self.assertIn('₹1,600.00', response.data['detail'])

    def test_switched_off_driver_cannot_be_used(self):
        self.driver.is_active = False
        self.driver.save()
        order = self.new_order()
        self.assertEqual(self.dispatch(order['id']).status_code, 400)

    def test_drop_change_is_for_this_trip_only(self):
        order = self.new_order()
        self.dispatch(order['id'], drop={'address': 'Back gate, Malad West', 'receiver_mobile': '9820099999'})
        challan = self.client.get(f'/api/orders/{order["id"]}/challan/').data
        self.assertEqual((challan['drop']['address'], challan['drop']['receiver_mobile']), ('Back gate, Malad West', '9820099999'))
        self.assertEqual(DeliveryAddress.objects.get(pk=self.address.pk).address, 'Shop 4, Malad West')

    def test_pickup_collected_at_counter(self):
        order = self.new_order(delivery_type='pickup', issue_invoice=True)
        url = f'/api/orders/{order["id"]}/collect/'
        self.assertEqual(self.client.post(url, {}, format='json').status_code, 400)
        response = self.client.post(url, {'received_by': 'Rohit', 'payment': {'amount': '1500', 'mode': 'upi',
                                                                              'received_by': f'user:{self.owner.id}'}}, format='json')
        self.assertEqual(response.data['status'], 'delivered')
        self.assertEqual(D(response.data['paid']), D('1500'))
        self.assertTrue(response.data['payments'][0]['handed_over'])          # paid straight to the owner

    def test_one_order_goes_out_on_a_trip_of_its_own(self):
        far = DeliveryAddress.objects.create(customer=self.customer, label='Outlet 2', address='Colaba', area='A South',
                                             receiver_mobile='9820000002')
        first = self.new_order()
        second = self.new_order(delivery_address=far.id)
        board = self.client.get('/api/dispatch/board/').data
        self.assertEqual([o['area'] for o in board['to_dispatch']], ['A South', 'North zone'])     # sorted by area
        self.dispatch(first['id'])
        self.dispatch(second['id'], cash_to_collect='100')
        board = self.client.get('/api/dispatch/board/').data
        self.assertEqual((len(board['to_dispatch']), len(board['out_for_delivery'])), (0, 2))
        self.assertEqual([t['number'] for t in board['trips']], [f'DS/{self.fy()}/0002', f'DS/{self.fy()}/0001'])
        self.assertEqual([(t['stops'], t['open']) for t in board['trips']], [(1, 1), (1, 1)])
        self.assertEqual(D(str(board['trips'][0]['to_collect'])), D('100'))
        self.assertEqual(board['out_for_delivery'][0]['trip']['number'], f'DS/{self.fy()}/0001')
        self.assertEqual(Dispatch.objects.filter(outcome='pending').count(), 2)
        order = self.client.get(f'/api/orders/{first["id"]}/').data
        self.assertEqual(order['dispatches'][0]['trip_number'], f'DS/{self.fy()}/0001')
