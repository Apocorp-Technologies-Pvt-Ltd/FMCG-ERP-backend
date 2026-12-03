# The customer's balance, worked out order by order (30 Nov, after the Brew & Bean confusion): money paid in advance
# for an order that is not billed yet is kept for that order and must not hide an unpaid bill. The customer page, the
# order page, the order screen, the customer list and the dues report all show the same "amount due".
from decimal import Decimal as D

from django.utils import timezone

from apps.ledger.models import Payment
from apps.ledger.services import customer_balance, customer_exposure
from apps.masters.models import Customer
from apps.masters.views import with_balances
from apps.sales.models import SalesOrder
from core.testing import Base

# the Base order: Chocolate 3 L × ₹200 + Plain 5 L × ₹180 = ₹1,500, plus 2 cans × ₹50 deposit = ₹1,600


class CustomerBalance(Base):
    def pay(self, amount, order=None, expect=201):
        self.login(self.staff)
        body = {'customer': self.customer.id, 'amount': amount, 'mode': 'cash', 'received_by': f'user:{self.staff.id}'}
        if order is not None:
            body['order'] = order['id']
        response = self.client.post('/api/payments/', body, format='json')
        self.assertEqual(response.status_code, expect, response.data)
        return response

    def account(self):
        self.login(self.staff)
        return self.client.get(f'/api/customers/{self.customer.id}/').data['account']

    def list_due(self):
        self.login(self.staff)
        rows = self.client.get('/api/customers/').data['results']
        return D(str([r for r in rows if r['id'] == self.customer.id][0]['due']))

    def test_advance_on_an_order_not_billed_yet_does_not_hide_an_unpaid_bill(self):
        billed = self.new_order(issue_invoice=True)                 # like Brew & Bean's ₹9,000 bill, not paid
        advance = self.new_order()                                  # like their ₹11,000 order, paid in full, not billed yet
        self.pay('1600', advance)

        account = self.account()
        self.assertEqual({k: D(str(account[k])) for k in ('due', 'unpaid_bills', 'paid_extra', 'advance', 'on_order')},
                         {'due': D('1600'), 'unpaid_bills': D('1600'), 'paid_extra': D('0'), 'advance': D('1600'),
                          'on_order': D('0')})
        self.assertEqual(self.list_due(), D('1600'))               # the customer list says the same
        self.login(self.owner)
        dues = self.client.get('/api/reports/dues/').data
        self.assertEqual(([r['customer'] for r in dues['rows']], D(str(dues['totals']['due']))), (['Sharma Cafe'], D('1600')))
        self.login(self.staff)
        detail = self.client.get(f'/api/orders/{billed["id"]}/').data
        self.assertEqual((D(str(detail['due'])), D(str(detail['customer_account']['due']))), (D('1600'), D('1600')))
        cans = self.client.get(f'/api/customers/{self.customer.id}/cans/').data
        self.assertEqual((D(str(cans['due'])), D(str(cans['exposure']))), (D('1600'), D('1600')))   # credit in use = due here

        # money on account (no order) can now be taken against the unpaid bill — never more than is due
        self.pay('1601', expect=400)
        self.pay('600')
        self.assertEqual(D(str(self.account()['due'])), D('1000'))

        # billing the paid order changes nothing: its advance simply meets its bill
        self.login(self.staff)
        self.assertEqual(self.client.post(f'/api/orders/{advance["id"]}/invoice/').status_code, 200)
        account = self.account()
        self.assertEqual((D(str(account['due'])), D(str(account['advance']))), (D('1000'), D('0')))
        self.assertEqual(self.list_due(), D('1000'))

    def test_paid_extra_and_orders_not_billed_yet(self):
        self.new_order(issue_invoice=True)                          # ₹1,600 billed, not paid
        self.new_order()                                            # ₹1,600 on order, nothing paid yet
        account = self.account()
        self.assertEqual((D(str(account['due'])), D(str(account['on_order']))), (D('1600'), D('1600')))
        self.assertEqual(D(str(self.client.get(f'/api/customers/{self.customer.id}/cans/').data['exposure'])), D('3200'))

    def test_sql_and_python_give_the_same_due(self):
        """The customer list / dues report (SQL) and the customer, order and payment screens (Python) must agree, also on
        awkward data: a bill paid over, an order made smaller after its advance, money on a cancelled order, money on
        no order, a cancelled payment entry, an order that only gives deposit back, and another customer's money."""
        now = timezone.now()
        company, customer = self.company, self.customer

        def order(status, total, deposit='0', who=customer):
            return SalesOrder.objects.create(company=company, customer=who, number=f'T-{SalesOrder.objects.count() + 1}',
                                             order_date=timezone.localdate(), required_date=timezone.localdate(),
                                             status=status, total=D(total), deposit=D(deposit), created_by=self.owner)

        def paid(amount, on=None, voided=False, who=customer):
            Payment.objects.create(company=company, customer=who, order=on, received_at=now, amount=D(amount), mode='cash',
                                   received_by_user=self.owner, voided=voided, created_by=self.owner)

        unpaid = order('delivered', '9000')                         # Brew & Bean's figures
        over = order('delivered', '24050', '400')
        paid('24500', over)                                          # ₹50 paid extra
        advance = order('confirmed', '10800', '200')
        paid('11000', advance)
        cancelled = order('cancelled', '39050', '550')
        paid('500', cancelled)                                       # money on a cancelled order: the customer's credit
        smaller = order('confirmed', '360', '50')
        paid('1000', smaller)                                        # made smaller after a ₹1,000 advance: ₹590 over
        order('confirmed', '0', '-100')                              # only empties back: ₹100 deposit to give back
        paid('300')                                                  # on no order
        paid('999', unpaid, voided=True)                             # cancelled entry: never counts
        elsewhere = Customer.objects.create(company=company, code='CUST-0002', name='Elsewhere', mobile='9820011002')
        order('invoiced', '700', who=elsewhere)
        paid('200', who=elsewhere)

        b = customer_balance(customer)
        self.assertEqual(b, {'unpaid_bills': D('9000'), 'paid_extra': D('50') + D('500') + D('590') + D('300'),
                             'advance': D('11000') + D('410'), 'on_order': D('-100'),
                             'due': D('9000') - D('1440')})
        self.assertEqual(customer_exposure(customer), b['due'] + b['on_order'])
        rows = {c.pk: c.due for c in with_balances(Customer.objects.filter(company=company))}
        self.assertEqual(rows[customer.pk], b['due'])
        self.assertEqual(rows[elsewhere.pk], customer_balance(elsewhere)['due'])
        self.assertEqual(rows[elsewhere.pk], D('500'))
