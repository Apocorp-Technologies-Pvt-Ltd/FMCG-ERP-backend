# The client's letterhead on the invoice (Wawa Foods, 1 Dec): brand name, FSSAI licence and its expiry, PAN, the food
# warranty, the terms, the colour, a logo that already shows the name, and the customer's FSSAI number. GST details are
# printed only while GST billing is on. Each invoice keeps the letterhead as it was when it was made.
from apps.masters.models import Customer
from apps.sales.models import Invoice
from core.testing import Base

WARRANTY = ('I/we hereby certify that food/foods mentioned in this invoice is/are warranted to be of the nature and quality '
            'which it/these purports/purported to be.')


class Letterhead(Base):
    def setUp(self):
        self.login(self.owner)

    def settings(self, **changes):
        return self.client.patch('/api/settings/', changes, format='json')

    def print_invoice(self, **order):
        made = self.new_order(issue_invoice=True, **order)
        self.login(self.staff)
        invoice = Invoice.objects.get(order_id=made['id'])
        return self.client.post(f'/api/invoices/{invoice.id}/print/', {}, format='json').data

    def test_the_letterhead_settings_are_checked(self):
        good = self.settings(brand_name='  GOLLAGUL ', fssai_no='1152 3080 0001 34', fssai_expiry='2029-04-06',
                             pan='aapfu0939f', declaration=WARRANTY, doc_color='#e0318d', logo_has_name=True,
                             footer_note='Goods once sold will not be taken back or exchanged.\n\n  Subject to Pune jurisdiction only.  ')
        self.assertEqual(good.status_code, 200, good.data)
        self.assertEqual((good.data['brand_name'], good.data['fssai_no'], good.data['pan'], good.data['doc_color']),
                         ('GOLLAGUL', '11523080000134', 'AAPFU0939F', '#E0318D'))
        self.assertEqual(good.data['footer_note'], 'Goods once sold will not be taken back or exchanged.\nSubject to Pune jurisdiction only.')
        for field, value, problem in (
                ('fssai_no', '12345', '14 digits'),
                ('pan', 'AABFW85105', '10 characters'),               # the PAN printed on the client's old letterhead
                ('pan', 'AABFW8510G', 'the PAN inside the GSTIN is AAPFU0939F'),
                ('doc_color', '#FFE4F1', 'too light'), ('doc_color', 'pink', 'Choose a colour'),
                ('footer_note', '\n'.join(['a', 'b', 'c', 'd', 'e', 'f']), 'At most 5 lines')):
            refused = self.settings(**{field: value})
            self.assertEqual(refused.status_code, 400, (field, value))
            self.assertIn(problem, str(refused.data), (field, value))
        self.assertEqual(self.settings(pan='').status_code, 200)              # PAN is optional

    def test_plain_bill_has_the_letterhead_and_no_gst(self):
        self.settings(brand_name='GOLLAGUL', fssai_no='11523080000134', fssai_expiry='2029-04-06', pan='AAPFU0939F',
                      declaration=WARRANTY, footer_note='Goods once sold will not be taken back or exchanged.',
                      doc_color='#E0318D', logo_has_name=True, invoice_title='Bill')
        Customer.objects.filter(pk=self.customer.pk).update(fssai_no='21519012000345')
        data = self.print_invoice()
        inv = data['invoice']
        self.assertEqual((inv['kind'], inv['title']), ('plain', 'Bill'))
        self.assertEqual((inv['seller']['brand_name'], inv['seller']['fssai_no'], inv['seller']['fssai_expiry'], inv['seller']['pan']),
                         ('GOLLAGUL', '11523080000134', '2029-04-06', 'AAPFU0939F'))
        self.assertNotIn('gstin', inv['seller'])                              # GST off: no GST details on the bill
        self.assertNotIn('gstin', inv['buyer'])
        self.assertEqual(inv['buyer']['fssai_no'], '21519012000345')
        self.assertEqual((inv['footer']['declaration'], inv['footer']['footer_note']),
                         (WARRANTY, 'Goods once sold will not be taken back or exchanged.'))
        self.assertEqual((data['print']['color'], data['print']['logo_has_name']), ('#E0318D', True))

    def test_tax_invoice_adds_the_gst_details(self):
        self.settings(fssai_no='11523080000134', pan='AAPFU0939F')
        self.gst_on()
        inv = self.print_invoice()['invoice']
        self.assertEqual((inv['kind'], inv['title']), ('tax', 'Tax Invoice'))
        self.assertEqual((inv['seller']['gstin'], inv['seller']['fssai_no'], inv['seller']['pan']),
                         ('27AAPFU0939F1ZV', '11523080000134', 'AAPFU0939F'))
        self.assertTrue(all(line['hsn'] for line in inv['lines']))

    def test_an_invoice_keeps_the_letterhead_it_was_made_with(self):
        self.settings(brand_name='OLD BRAND')
        first = self.print_invoice()['invoice']
        self.login(self.owner)
        self.settings(brand_name='NEW BRAND')
        self.login(self.staff)
        again = self.client.post(f'/api/invoices/{first["id"]}/print/', {}, format='json').data['invoice']
        self.assertEqual(again['seller']['brand_name'], 'OLD BRAND')        # a reprint shows it as issued

    def test_customer_fssai_number_is_checked(self):
        url = f'/api/customers/{self.customer.id}/'
        self.assertEqual(self.client.patch(url, {'fssai_no': '123'}, format='json').status_code, 400)
        saved = self.client.patch(url, {'fssai_no': '215 1901 2000 345', 'fssai_expiry': '2027-03-31'}, format='json')
        self.assertEqual(saved.status_code, 200, saved.data)
        self.assertEqual((saved.data['fssai_no'], saved.data['fssai_expiry']), ('21519012000345', '2027-03-31'))
