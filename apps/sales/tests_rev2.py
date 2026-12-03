# The client's SOP Rev 2 (sales and logistics, no finance or production): customer email, customer PO number, discount
# per line, product temperature on the delivery challan, the challan as a PDF, the customer's total outstanding,
# and the four new reports with their permissions.
from decimal import Decimal as D

from django.core.cache import cache

from apps.masters.models import CustomerRate, DeliveryAddress
from apps.sales.calc import LineIn, compute
from apps.sales.models import Invoice
from core.permissions import PRESET_PERMS, set_perms
from core.testing import Base


class LineDiscountMaths(Base):
    def test_line_discount_comes_before_the_order_discount_and_freight(self):
        result = compute([LineIn(D('10'), D('200'), D('5'), D('10')), LineIn(D('5'), D('180'), D('5'))],
                         discount=D('100'), with_gst=True, freight=D('50'))
        first, second = result['lines']
        self.assertEqual((first['line_discount'], first['amount']), (D('200.00'), D('1800.00')))   # 10 % of ₹2,000
        self.assertEqual(result['subtotal'], D('2700.00'))                                          # 1,800 + 900
        self.assertEqual(result['taxable_value'], D('2650.00'))                                     # − 100 + 50
        self.assertEqual(sum(l['discount_share'] for l in result['lines']), D('100.00'))
        self.assertEqual(second['discount_pct'], D('0'))


class Rev2(Base):
    def setUp(self):
        cache.clear()

    def line(self, product, quantity, rate, pct='0'):
        return {'product': product.id, 'quantity': quantity, 'rate': rate, 'discount_pct': pct}

    def test_customer_email(self):
        self.login(self.staff)
        url = f'/api/customers/{self.customer.id}/'
        self.assertEqual(self.client.patch(url, {'email': 'not-an-email'}, format='json').status_code, 400)
        self.assertEqual(self.client.patch(url, {'email': 'accounts@sharmacafe.in'}, format='json').data['email'], 'accounts@sharmacafe.in')
        order = self.new_order(issue_invoice=True)
        invoice = Invoice.objects.get(order_id=order['id'])
        self.assertEqual(invoice.buyer['email'], 'accounts@sharmacafe.in')               # printed on the invoice

    def test_po_number_on_order_invoice_challan_and_search(self):
        order = self.new_order(po_number=' PO/778 ')
        self.assertEqual(order['po_number'], 'PO/778')
        self.assertEqual(self.client.get('/api/orders/?search=778').data['results'][0]['po_number'], 'PO/778')
        url = f'/api/orders/{order["id"]}/'
        self.assertEqual(self.client.patch(url, {'po_number': 'PO/779'}, format='json').status_code, 200)   # before the invoice
        self.client.post(url + 'invoice/')
        self.assertEqual(Invoice.objects.get(order_id=order['id']).po_number, 'PO/779')
        locked = self.client.patch(url, {'po_number': 'PO/780'}, format='json')
        self.assertEqual(locked.status_code, 400)                                        # printed on the invoice: locked
        self.assertIn('PO number', locked.data['detail'])
        self.client.post(url + 'dispatch/', {'driver': self.driver.id}, format='json')
        self.assertEqual(self.client.get(url + 'challan/').data['po_number'], 'PO/779')

    def test_discount_per_line(self):
        order = self.new_order(lines=[self.line(self.choco, '10', '200', '12.5'), self.line(self.plain, '5', '180')], issue_invoice=True)
        lines = {l['product']: l for l in order['lines']}
        self.assertEqual((D(lines[self.choco.id]['line_discount']), D(lines[self.choco.id]['amount'])), (D('250'), D('1750')))
        self.assertEqual(D(order['total']), D('2650'))
        invoice = Invoice.objects.get(order_id=order['id'])
        printed = self.client.post(f'/api/invoices/{invoice.id}/print/').data['invoice']['lines']
        self.assertEqual([D(l['discount_pct']) for l in printed], [D('12.5'), D('0')])
        too_much = self.client.post('/api/orders/', {'customer': self.customer.id, 'lines': [self.line(self.plain, '1', '180', '101')]},
                                    format='json')
        self.assertEqual(too_much.status_code, 400)

    def test_line_discount_needs_the_discount_permission(self):
        owners = self.new_order(user=self.owner, lines=[self.line(self.plain, '10', '180', '5')])
        set_perms(self.staff, [p for p in PRESET_PERMS['standard'] if p != 'sales.give_discount'])
        self.login(self.staff)
        new = self.client.post('/api/orders/', {'customer': self.customer.id, 'lines': [self.line(self.plain, '1', '180', '5')]}, format='json')
        self.assertEqual(new.status_code, 403)
        keep = self.client.patch(f'/api/orders/{owners["id"]}/', {'lines': [self.line(self.plain, '20', '180', '5')]}, format='json')
        self.assertEqual(keep.status_code, 200, keep.data)                                # the owner's discount may stay

    def test_temperature_and_challan_pdf(self):
        DeliveryAddress.objects.filter(pk=self.address.pk).update(map_link='https://maps.app.goo.gl/abc123')
        order = self.new_order(issue_invoice=True)
        url = f'/api/orders/{order["id"]}/'
        self.assertEqual(self.client.get(url + 'challan/pdf/').status_code, 400)          # not dispatched yet
        bad = self.client.post(url + 'dispatch/', {'driver': self.driver.id, 'temperature': '55'}, format='json')
        self.assertEqual(bad.status_code, 400)
        ok = self.client.post(url + 'dispatch/', {'driver': self.driver.id, 'temperature': '-4.5'}, format='json')
        self.assertEqual(ok.status_code, 200, ok.data)
        self.assertEqual(D(ok.data['dispatches'][0]['temperature']), D('-4.5'))
        self.assertNotIn('pallets', ok.data['dispatches'][0])                      # not used by the client
        data = self.client.get(url + 'challan/').data
        self.assertEqual(D(data['temperature']), D('-4.5'))
        pdf = self.client.get(url + 'challan/pdf/')
        self.assertEqual(pdf.status_code, 200)
        self.assertTrue(pdf.content.startswith(b'%PDF'))
        self.assertIn('attachment', pdf['Content-Disposition'])
        self.assertIn('.pdf', pdf['Content-Disposition'])
        set_perms(self.staff, ['sales.view_salesorder'])                                  # no dispatch desk: no challan
        self.login(self.staff)
        self.assertEqual(self.client.get(url + 'challan/pdf/').status_code, 403)

    def test_whole_customer_outstanding_on_the_order(self):
        first = self.new_order(issue_invoice=True)                                        # ₹1,500 + ₹100 deposit
        second = self.new_order()
        account = self.client.get(f'/api/orders/{second["id"]}/').data['customer_account']
        self.assertEqual(D(account['due']), D('1600'))                                   # billed orders only
        self.client.post('/api/payments/', {'order': first['id'], 'amount': '600', 'mode': 'cash',
                                            'received_by': f'user:{self.staff.id}'}, format='json')
        self.assertEqual(D(self.client.get(f'/api/customers/{self.customer.id}/cans/').data['due']), D('1000'))

    def test_new_reports(self):
        live = self.new_order(issue_invoice=True, po_number='PO-1')
        gone = self.new_order(issue_invoice=True)
        waiting = self.new_order(required_date='2026-01-02', order_date='2026-01-02', user=self.owner)
        CustomerRate.objects.create(customer=self.customer, product=self.choco, rate=D('216'))
        self.login(self.owner)
        self.client.post(f'/api/orders/{gone["id"]}/cancel/', {'reason': 'Duplicate'}, format='json')
        self.client.post(f'/api/orders/{live["id"]}/dispatch/', {'driver': self.driver.id, 'temperature': '3'}, format='json')

        register = self.client.get('/api/reports/invoice-register/').data
        self.assertEqual(sorted(r['status'] for r in register['rows']), ['Cancelled', 'Live'])
        self.assertEqual(D(register['totals']['total']), D('1500'))                       # live invoices only
        self.assertEqual(next(r for r in register['rows'] if r['status'] == 'Live')['po'], 'PO-1')

        challans = self.client.get('/api/reports/challan-register/').data['rows']
        self.assertEqual((D(challans[0]['temperature']), challans[0]['result']), (D('3'), 'Out for delivery'))

        pending = self.client.get('/api/reports/pending-orders/').data
        numbers = [r['number'] for r in pending['rows']]
        self.assertEqual(numbers[0], waiting['number'])                                 # oldest delivery date first
        self.assertNotIn(gone['number'], numbers)                                        # cancelled: not pending
        self.assertEqual(pending['rows'][0]['late'], 'Late')

        prices = self.client.get('/api/reports/price-lists/').data['rows']
        self.assertEqual((prices[0]['product'], D(prices[0]['difference'])), ('Chocolate', D('-10.00')))   # 216 vs 240
        for name in ('invoice-register', 'challan-register', 'pending-orders', 'price-lists'):
            self.assertTrue(self.client.get(f'/api/reports/{name}/?export=pdf').content.startswith(b'%PDF'), name)

        self.login(self.staff)                                                           # "all counter work as before" does not include them
        listed = {r['name'] for r in self.client.get('/api/reports/').data}
        self.assertFalse(listed & {'invoice-register', 'challan-register', 'pending-orders', 'price-lists'})
        self.assertEqual(self.client.get('/api/reports/price-lists/').status_code, 403)
