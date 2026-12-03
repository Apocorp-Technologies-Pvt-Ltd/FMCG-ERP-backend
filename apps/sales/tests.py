from datetime import timedelta
from decimal import Decimal as D

from django.utils import timezone

from apps.masters.models import Customer, CustomerRate, Product
from apps.sales.models import Invoice, SalesOrder
from core.testing import Base


class Orders(Base):
    def test_create_numbers_and_totals(self):
        order = self.new_order()
        self.assertEqual(order['number'], f'SO/{self.fy()}/0001')
        self.assertEqual(order['status'], 'confirmed')
        self.assertEqual(D(order['subtotal']), D('1500.00'))         # 3 × 200 + 5 × 180
        self.assertEqual(D(order['total']), D('1500.00'))
        self.assertEqual(order['delivery_address']['id'], self.address.id)
        self.assertEqual(order['required_date'], str(timezone.localdate()))
        self.assertEqual(self.new_order()['number'], f'SO/{self.fy()}/0002')

    def test_same_product_twice_adds_to_quantity(self):
        order = self.new_order(lines=[{'product': self.choco.id, 'quantity': '2', 'rate': '240'},
                                      {'product': self.choco.id, 'quantity': '3', 'rate': '240'}])
        self.assertEqual(len(order['lines']), 1)
        self.assertEqual(D(order['lines'][0]['quantity']), D('5'))

    def test_customer_rate_is_remembered_for_review(self):
        CustomerRate.objects.create(customer=self.customer, product=self.plain, rate=D('170'))
        order = self.new_order(lines=[{'product': self.plain.id, 'quantity': '1', 'rate': '150'}])
        self.assertEqual((order['lines'][0]['list_rate'], order['lines'][0]['rate']), ('170.00', '150.00'))

    def test_validations(self):
        self.login(self.staff)
        bad = [{'product': self.choco.id, 'quantity': '0', 'rate': '240'}]
        self.assertEqual(self.client.post('/api/orders/', {'customer': self.customer.id, 'lines': bad}, format='json').status_code, 400)
        self.assertEqual(self.client.post('/api/orders/', {'customer': self.customer.id, 'lines': []}, format='json').status_code, 400)
        theirs = [{'product': self.other_product.id, 'quantity': '1', 'rate': '1'}]
        self.assertEqual(self.client.post('/api/orders/', {'customer': self.customer.id, 'lines': theirs}, format='json').status_code, 400)
        self.choco.is_active = False
        self.choco.save()
        response = self.client.post('/api/orders/', {'customer': self.customer.id,
                                                     'lines': [{'product': self.choco.id, 'quantity': '1', 'rate': '1'}]}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('switched off', response.data['detail'])

    def test_inactive_customer_gets_no_orders(self):
        Customer.objects.filter(pk=self.customer.pk).update(is_active=False)
        self.login(self.staff)
        response = self.client.post('/api/orders/', {'customer': self.customer.id,
                                                     'lines': [{'product': self.plain.id, 'quantity': '1', 'rate': '180'}]}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_only_owner_back_dates(self):
        yesterday = str(timezone.localdate() - timedelta(days=1))
        self.login(self.staff)
        response = self.client.post('/api/orders/', {'customer': self.customer.id, 'order_date': yesterday,
                                                     'lines': [{'product': self.plain.id, 'quantity': '1', 'rate': '180'}]}, format='json')
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.new_order(user=self.owner, order_date=yesterday)['order_date'], yesterday)

    def test_stale_edit_is_refused(self):
        order = self.new_order()
        stale = order['updated_at']
        first = self.client.patch(f'/api/orders/{order["id"]}/', {'remarks': 'Before 11', 'updated_at': stale}, format='json')
        self.assertEqual(first.status_code, 200, first.data)
        second = self.client.patch(f'/api/orders/{order["id"]}/', {'remarks': 'After 2', 'updated_at': stale}, format='json')
        self.assertEqual(second.status_code, 409)


class Cans(Base):
    def test_each_flavour_in_its_own_cans(self):
        # the client's example: Chocolate 23 L → 3 cans (10, 10, 3); Plain 7 L → 1 can; 4 cans × ₹50 = ₹200
        order = self.new_order(lines=[{'product': self.choco.id, 'quantity': '23', 'rate': '200'},
                                      {'product': self.plain.id, 'quantity': '7', 'rate': '180'}])
        lines = {l['product_name']: l for l in order['lines']}
        self.assertEqual((lines['Chocolate']['cans'], lines['Chocolate']['packs']), (3, '2 × 10 L + 3 × 1 L'))
        self.assertEqual((lines['Plain Mix']['cans'], lines['Plain Mix']['packs']), (1, '1 × 5 L + 2 × 1 L'))
        self.assertEqual((order['cans_out'], D(order['deposit'])), (4, D('200')))
        self.assertEqual(D(order['due']), D(order['total']) + D('200'))

    def test_screen_cannot_set_the_deposit(self):
        # full cans may be typed (1 Dec, tests_cans_typed.py); the deposit always follows them, never typed
        order = self.new_order(cans_out=99, deposit='5')
        self.assertEqual((order['cans_out'], D(order['deposit'])), (99, D('4950')))

    def test_whole_litres_for_can_products(self):
        self.login(self.staff)
        response = self.client.post('/api/orders/', {'customer': self.customer.id,
                                                     'lines': [{'product': self.choco.id, 'quantity': '2.5', 'rate': '200'}]}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('whole litres', response.data['detail'])
        powder = Product.objects.create(company=self.company, code='P-009', name='Coffee Base', unit='Kg', default_rate=D('300'))
        ok = self.new_order(lines=[{'product': powder.id, 'quantity': '2.5', 'rate': '300'}])     # not in cans: any amount
        self.assertEqual((ok['cans_out'], D(ok['deposit'])), (0, D('0')))

    def test_cannot_bring_back_more_empties_than_held(self):
        self.login(self.staff)
        body = {'customer': self.customer.id, 'cans_returned': 1, 'lines': [{'product': self.plain.id, 'quantity': '10', 'rate': '180'}]}
        response = self.client.post('/api/orders/', body, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('has only 0 empty cans', response.data['detail'])


class Invoices(Base):
    def test_save_and_print_plain_invoice(self):
        order = self.new_order(issue_invoice=True)
        self.assertEqual(order['status'], 'invoiced')
        invoice = Invoice.objects.get(order_id=order['id'])
        self.assertEqual((invoice.number, invoice.kind, invoice.title), (f'INV/{self.fy()}/0001', 'plain', 'Invoice'))
        self.assertNotIn('gstin', invoice.seller)                    # no GST words anywhere on a plain invoice
        self.assertEqual(invoice.tax_total, 0)
        self.assertEqual(invoice.total_words, 'Rupees One Thousand Five Hundred Only')

    def test_round_off(self):
        order = self.new_order(lines=[{'product': self.plain.id, 'quantity': '3', 'rate': '33.33'}], issue_invoice=True)
        self.assertEqual((order['total'], order['round_off']), ('100.00', '0.01'))

    def test_gst_invoice_intra_and_inter_state(self):
        self.gst_on()
        order = self.new_order(lines=[{'product': self.plain.id, 'quantity': '5', 'rate': '200'}], issue_invoice=True)
        invoice = Invoice.objects.get(order_id=order['id'])
        self.assertEqual((invoice.kind, invoice.number), ('tax', f'TI/{self.fy()}/0001'))
        self.assertEqual((invoice.cgst, invoice.sgst, invoice.igst, invoice.total), (D('25'), D('25'), D('0'), D('1050')))
        self.assertEqual(invoice.lines.get().hsn, '2106')
        self.assertEqual(invoice.seller['gstin'], '27AAPFU0939F1ZV')

        Customer.objects.filter(pk=self.customer.pk).update(state_code='29')      # Karnataka buyer
        order = self.new_order(lines=[{'product': self.plain.id, 'quantity': '5', 'rate': '200'}], issue_invoice=True)
        invoice = Invoice.objects.get(order_id=order['id'])
        self.assertEqual((invoice.cgst, invoice.igst, invoice.intra_state), (D('0'), D('50'), False))
        self.assertEqual(invoice.buyer['state_name'], 'Karnataka')

    def test_gst_switch_changes_only_new_invoices_and_reprint_is_as_issued(self):
        first = self.new_order(issue_invoice=True)
        old = Invoice.objects.get(order_id=first['id'])
        self.gst_on()
        Customer.objects.filter(pk=self.customer.pk).update(name='Sharma Cafe & Bakes')
        self.login(self.staff)
        reprint = self.client.post(f'/api/invoices/{old.id}/print/').data
        self.assertEqual(reprint['invoice']['kind'], 'plain')
        self.assertEqual(reprint['invoice']['buyer']['name'], 'Sharma Cafe')
        self.assertEqual(reprint['print']['copies'], ['Customer Copy', 'Office Copy'])
        second = self.new_order(issue_invoice=True)
        self.assertEqual(Invoice.objects.get(order_id=second['id']).kind, 'tax')

    def test_print_counts_reprints(self):
        order = self.new_order(issue_invoice=True)
        invoice_id = order['invoices'][0]['id']
        self.assertFalse(self.client.post(f'/api/invoices/{invoice_id}/print/').data['print']['reprint'])
        self.assertTrue(self.client.post(f'/api/invoices/{invoice_id}/print/').data['print']['reprint'])

    def test_double_tap_makes_one_invoice(self):
        order = self.new_order()
        self.client.post(f'/api/orders/{order["id"]}/invoice/')
        self.client.post(f'/api/orders/{order["id"]}/invoice/')
        self.assertEqual(Invoice.objects.filter(order_id=order['id']).count(), 1)

    def test_change_after_printing_goes_through_owner(self):
        order = self.new_order(issue_invoice=True)
        url = f'/api/orders/{order["id"]}/'
        change = {'lines': [{'product': self.plain.id, 'quantity': '9', 'rate': '180'}]}
        response = self.client.patch(url, change, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('owner must cancel', response.data['detail'])
        # header-only change is fine
        self.assertEqual(self.client.patch(url, {'remarks': 'Ring the bell'}, format='json').status_code, 200)
        # staff cannot cancel the invoice; owner can, with a reason
        self.assertEqual(self.client.post(url + 'cancel-invoice/', {'reason': 'Order changed'}, format='json').status_code, 403)
        self.login(self.owner)
        self.assertEqual(self.client.post(url + 'cancel-invoice/', {'reason': ''}, format='json').status_code, 400)
        response = self.client.post(url + 'cancel-invoice/', {'reason': 'Order changed'}, format='json')
        self.assertEqual(response.data['status'], 'confirmed')
        response = self.client.patch(url, {**change, 'issue_invoice': True}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        numbers = {i.number: i.status for i in Invoice.objects.filter(order_id=order['id'])}
        self.assertEqual(numbers, {f'INV/{self.fy()}/0001': 'cancelled', f'INV/{self.fy()}/0002': 'active'})
        self.assertEqual(D(response.data['total']), D('1620'))

    def test_cancel_order(self):
        order = self.new_order(issue_invoice=True)
        url = f'/api/orders/{order["id"]}/cancel/'
        self.assertEqual(self.client.post(url, {'reason': 'Customer cancelled'}, format='json').status_code, 403)
        self.login(self.owner)
        response = self.client.post(url, {'reason': 'Customer cancelled'}, format='json')
        self.assertEqual(response.data['status'], 'cancelled')
        self.assertEqual(Invoice.objects.get(order_id=order['id']).status, 'cancelled')
        self.assertEqual(self.client.patch(f'/api/orders/{order["id"]}/', {'remarks': 'x'}, format='json').status_code, 400)

    def test_freight_on_order_and_invoice(self):
        order = self.new_order(freight='250')                           # ₹1,500 of mix + ₹250 transport
        self.assertEqual((D(order['freight']), D(order['total'])), (D('250'), D('1750')))
        url = f'/api/orders/{order["id"]}/'
        changed = self.client.patch(url, {'freight': '300', 'issue_invoice': True}, format='json')
        self.assertEqual(changed.status_code, 200, changed.data)
        self.assertEqual((D(changed.data['total']), D(changed.data['due'])), (D('1800'), D('1900')))   # + ₹100 can deposit
        invoice = Invoice.objects.get(order_id=order['id'])
        self.assertEqual((invoice.freight, invoice.taxable_value, invoice.total), (D('300'), D('1800'), D('1800')))
        self.assertEqual(sum(l.freight_share for l in invoice.lines.all()), D('300'))
        locked = self.client.patch(url, {'freight': '0'}, format='json')
        self.assertEqual(locked.status_code, 400)                        # billed: the owner cancels the invoice first
        self.assertIn('freight', locked.data['detail'])
        negative = self.client.post('/api/orders/', {'customer': self.customer.id, 'freight': '-5',
                                                     'lines': [{'product': self.plain.id, 'quantity': '1', 'rate': '180'}]},
                                    format='json')
        self.assertEqual(negative.status_code, 400)
        self.assertEqual(D(self.client.get('/api/reports/daily-sales/').data['totals']['freight']), D('300'))

    def test_freight_on_a_tax_invoice_carries_gst(self):
        self.gst_on()
        order = self.new_order(lines=[{'product': self.plain.id, 'quantity': '5', 'rate': '200'}], freight='100', issue_invoice=True)
        invoice = Invoice.objects.get(order_id=order['id'])
        self.assertEqual((invoice.taxable_value, invoice.cgst, invoice.sgst, invoice.total), (D('1100'), D('27.50'), D('27.50'), D('1155')))
        printed = self.client.post(f'/api/invoices/{invoice.id}/print/').data['invoice']
        self.assertEqual(D(printed['freight']), D('100'))

    def test_discount_hidden_by_settings_is_ignored(self):
        self.company.show_discount = False
        self.company.save()
        order = self.new_order(discount='100')
        self.assertEqual(D(order['discount']), 0)

    def test_order_actions_follow_status(self):
        order = self.new_order()
        self.assertTrue(order['can']['edit'])
        self.assertFalse(order['can']['cancel'])          # staff
        self.assertFalse(SalesOrder.objects.get(pk=order['id']).challan_number)
