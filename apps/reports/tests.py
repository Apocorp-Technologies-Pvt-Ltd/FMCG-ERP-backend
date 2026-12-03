from decimal import Decimal as D

from core.permissions import set_perms
from core.testing import Base


class Reports(Base):
    def setUp(self):
        self.a = self.new_order(issue_invoice=True)                                                # 1500
        self.b = self.new_order(lines=[{'product': self.plain.id, 'quantity': '2', 'rate': '180'}], issue_invoice=True)  # 360
        cancelled = self.new_order(issue_invoice=True)
        self.login(self.owner)
        self.client.post(f'/api/orders/{cancelled["id"]}/cancel/', {'reason': 'Duplicate'}, format='json')
        self.login(self.staff)

    def test_daily_sales_counts_live_invoices_only(self):
        report = self.client.get('/api/reports/daily-sales/').data
        self.assertEqual(len(report['rows']), 2)
        self.assertEqual(D(report['totals']['total']), D('1860'))
        self.assertEqual(report['summary'][2]['value'], 1)       # one cancelled that day

    def test_sales_by_product(self):
        rows = {r['product']: r for r in self.client.get('/api/reports/sales-by-product/').data['rows']}
        self.assertEqual(D(rows['Plain Mix']['quantity']), D('7'))
        self.assertEqual(D(rows['Plain Mix']['amount']), D('1260'))
        self.assertEqual(D(rows['Chocolate']['amount']), D('600'))

    def test_sales_by_customer(self):
        rows = self.client.get('/api/reports/sales-by-customer/').data['rows']
        self.assertEqual((rows[0]['customer'], rows[0]['invoices'], D(rows[0]['total'])), ('Sharma Cafe', 2, D('1860')))

    def test_delivery_status(self):
        self.client.post(f'/api/orders/{self.a["id"]}/dispatch/', {'driver': self.driver.id}, format='json')
        self.client.post(f'/api/orders/{self.b["id"]}/dispatch/', {'driver': self.driver.id}, format='json')
        self.client.post(f'/api/orders/{self.a["id"]}/delivery/', {'delivered': True, 'received_by': 'Rohit'}, format='json')
        summary = {s['label']: s['value'] for s in self.client.get('/api/reports/delivery-status/').data['summary']}
        self.assertEqual((summary['Delivered'], summary['Pending'], summary['Failed']), (1, 1, 0))

    def test_exports(self):
        xlsx = self.client.get('/api/reports/daily-sales/?export=xlsx')
        self.assertEqual(xlsx.status_code, 200)
        self.assertTrue(xlsx.content.startswith(b'PK'))
        pdf = self.client.get('/api/reports/sales-by-product/?export=pdf')
        self.assertTrue(pdf.content.startswith(b'%PDF'))
        self.assertIn('attachment', pdf['Content-Disposition'])

    def test_owner_only_reports(self):
        self.assertEqual(self.client.get('/api/reports/cancelled-invoices/').status_code, 403)
        self.login(self.owner)
        rows = self.client.get('/api/reports/cancelled-invoices/').data['rows']
        self.assertEqual(rows[0]['reason'], 'Duplicate')

    def test_pending_payments(self):
        # a: ₹1,500 + ₹100 deposit; b: ₹360 + ₹50 deposit (2 L plain = 1 can); the cancelled one is left out
        self.client.post('/api/payments/', {'order': self.b['id'], 'amount': '110', 'mode': 'upi',
                         'received_by': f'user:{self.staff.id}'}, format='json')
        report = self.client.get('/api/reports/pending-payments/').data
        balances = {r['order']: D(r['balance']) for r in report['rows']}
        self.assertEqual(balances, {self.a['number']: D('1600'), self.b['number']: D('300')})
        self.assertEqual(D(report['totals']['balance']), D('1900'))
        self.assertEqual(self.client.get('/api/reports/rate-changes/').status_code, 404)        # replaced
        self.assertTrue(self.client.get('/api/reports/pending-payments/?export=xlsx').content.startswith(b'PK'))

    def test_home(self):
        kpis = self.client.get('/api/home/').data['kpis']
        self.assertEqual(D(kpis['sales_today']), D('1860'))
        self.assertEqual((kpis['orders_today'], kpis['to_dispatch']), (2, 2))

    def test_home_customer_dues_is_the_dues_report_total(self):
        # a: ₹1,500 + ₹100 deposit; b: ₹360 + ₹50 deposit, ₹110 paid → Sharma Cafe owes ₹1,900 (the cancelled one is out)
        self.client.post('/api/payments/', {'order': self.b['id'], 'amount': '110', 'mode': 'upi',
                         'received_by': f'user:{self.staff.id}'}, format='json')
        kpis = self.client.get('/api/home/').data['kpis']
        report = self.client.get('/api/reports/dues/').data
        self.assertEqual((D(kpis['customer_dues']), kpis['customers_owing']), (D('1900'), 1))
        self.assertEqual(D(kpis['customer_dues']), D(report['totals']['due']))            # the card = the report
        set_perms(self.staff, ['sales.view_salesorder'])                                   # no money figures on Home
        self.login(self.staff)
        kpis = self.client.get('/api/home/').data['kpis']
        self.assertNotIn('customer_dues', kpis)
        self.assertNotIn('customers_owing', kpis)

    def test_bad_dates(self):
        self.assertEqual(self.client.get('/api/reports/sales-by-product/?date_from=2026-12-01&date_to=2026-01-01').status_code, 400)
        self.assertEqual(self.client.get('/api/reports/daily-sales/?date=yesterday').status_code, 400)
        self.assertEqual(self.client.get('/api/reports/nope/').status_code, 404)
