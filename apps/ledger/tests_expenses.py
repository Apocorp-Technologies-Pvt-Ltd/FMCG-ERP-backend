# The expense book and money with staff as a running balance (7 Dec 2026): a driver collects ₹50,000, the owner tells
# him to pay a vendor ₹10,000 from it, he hands over part of the rest — every figure must follow, nobody hands over more
# than they hold, a bill paid from their own pocket puts them below zero (the business owes them) until they are paid
# back, and cancelling an entry gives the money back.
import base64
from datetime import timedelta
from decimal import Decimal as D

from django.apps import apps as live_apps
from django.utils import timezone

from apps.accounts.models import Subscription
from apps.ledger.models import Expense, ExpenseCategory, HandOver, Payment
from core import plans
from core.permissions import PRESET_PERMS, set_perms
from core.testing import Base

PNG = 'data:image/png;base64,' + base64.b64encode(b'\x89PNG\r\n\x1a\n' + b'\x00' * 40).decode()


class StaffCashAndExpenses(Base):
    def setUp(self):
        self.login(self.owner)
        self.categories = {c['name']: c['id'] for c in self.client.get('/api/expense-categories/').data}

    def collect(self, amount, receiver):
        """An invoiced order of ₹50,000 (+ ₹1,250 can deposit) and a payment on it received by `receiver`."""
        order = self.new_order(lines=[{'product': self.choco.id, 'quantity': '250', 'rate': '200'}], issue_invoice=True)
        paid = self.client.post('/api/payments/', {'order': order['id'], 'amount': amount, 'mode': 'cash',
                                                   'received_by': receiver}, format='json')
        self.assertEqual(paid.status_code, 201, paid.data)
        self.login(self.owner)
        return paid.data

    def spend(self, amount, paid_from='staff', holder='', **extra):
        body = {'amount': amount, 'category': self.categories['Vendor / supplies'], 'paid_to': 'Gupta Packaging',
                'paid_from': paid_from, 'holder': holder, **extra}
        return self.client.post('/api/expenses/', body, format='json')

    def held(self, key):
        return {r['receiver']: D(r['amount']) for r in self.client.get('/api/payments/with-staff/').data}.get(key, D('0'))

    def test_driver_pays_a_vendor_from_his_collection_and_hands_over_the_rest_in_parts(self):
        driver = f'driver:{self.driver.id}'
        payment = self.collect('50000', driver)
        self.assertEqual(self.held(driver), D('50000'))
        spent = self.spend('10000', holder=driver, note='Owner said on the phone')
        self.assertEqual(spent.status_code, 201, spent.data)
        self.assertEqual((spent.data['number'], spent.data['holder_name']), (f'EXP/{self.fy()}/0001', 'Santosh (driver)'))
        self.assertEqual(self.held(driver), D('40000'))
        # he cannot hand over more than he holds
        over = self.client.post('/api/payments/hand-over/', {'receiver': driver, 'amount': '40001'}, format='json')
        self.assertEqual(over.status_code, 400)
        self.assertEqual(self.client.post('/api/payments/pay-back/', {'receiver': driver}, format='json').status_code, 400)
        # ₹30,000 today …
        part = self.client.post('/api/payments/hand-over/', {'receiver': driver, 'amount': '30000', 'note': 'At the shop'},
                                format='json')
        self.assertEqual((D(part.data['amount']), D(part.data['still_held'])), (D('30000'), D('10000')))
        self.assertEqual(self.held(driver), D('10000'))
        row = Payment.objects.get(pk=payment['id'])
        self.assertEqual((row.settled, row.handed_over), (D('40000'), False))        # ₹10,000 of it still out
        statement = self.client.get('/api/payments/statement/', {'holder': driver}).data
        self.assertEqual([(r['kind'], D(r['in']), D(r['out']), D(r['balance'])) for r in statement['rows']],
                         [('received', D('50000'), D('0'), D('50000')), ('expense', D('0'), D('10000'), D('40000')),
                          ('handed_over', D('0'), D('30000'), D('10000'))])
        self.assertEqual((D(statement['opening']), D(statement['closing'])), (D('0'), D('10000')))
        # … the rest tomorrow: no amount = all he holds
        rest = self.client.post('/api/payments/hand-over/', {'receiver': driver}, format='json')
        self.assertEqual((D(rest.data['amount']), rest.data['count']), (D('10000'), 1))
        self.assertEqual(self.client.get('/api/payments/with-staff/').data, [])
        self.assertTrue(Payment.objects.get(pk=payment['id']).handed_over)
        self.assertEqual(self.client.post('/api/payments/hand-over/', {'receiver': driver}, format='json').status_code, 400)
        kpis = self.client.get('/api/home/').data['kpis']
        self.assertEqual((D(kpis['with_staff']), D(kpis['expenses_month'])), (D('0'), D('10000')))

    def test_cancelling_an_entry_gives_the_money_back(self):
        driver = f'driver:{self.driver.id}'
        self.collect('5000', driver)
        expense = self.spend('2000', holder=driver).data
        handed = self.client.post('/api/payments/hand-over/', {'receiver': driver, 'amount': '1000'}, format='json').data
        self.assertEqual(self.held(driver), D('2000'))
        self.assertEqual(self.client.post(f'/api/expenses/{expense["id"]}/void/', {'reason': 'x'}, format='json').status_code, 400)
        voided = self.client.post(f'/api/expenses/{expense["id"]}/void/', {'reason': 'Typed twice'}, format='json')
        self.assertTrue(voided.data['voided'])
        self.assertEqual(self.held(driver), D('4000'))
        self.assertEqual(self.client.post(f'/api/expenses/{expense["id"]}/void/', {'reason': 'Again'}, format='json').status_code, 400)
        self.client.post(f'/api/hand-overs/{handed["id"]}/void/', {'reason': 'Wrong person'}, format='json')
        self.assertEqual(self.held(driver), D('5000'))
        self.assertEqual(Payment.objects.get(received_by_driver=self.driver).settled, D('0'))
        # all handed over, then the payment itself was a mistake: the books show he gave ₹5,000 more than he collected
        self.client.post('/api/payments/hand-over/', {'receiver': driver}, format='json')
        payment = Payment.objects.get(received_by_driver=self.driver)
        self.client.post(f'/api/payments/{payment.id}/void/', {'reason': 'Entered on the wrong customer'}, format='json')
        self.assertEqual(self.held(driver), D('-5000'))
        self.assertEqual(D(self.client.get('/api/home/').data['kpis']['with_staff']), D('0'))   # nothing is out there

    def test_a_bill_paid_from_their_own_pocket_and_paying_them_back(self):
        driver = f'driver:{self.driver.id}'
        spent = self.spend('5000', holder=driver)                     # Akbar Khan holds ₹0 and pays Sharma ₹5,000
        self.assertEqual(spent.status_code, 201, spent.data)
        self.assertEqual(self.held(driver), D('-5000'))                 # the business owes him ₹5,000
        kpis = self.client.get('/api/home/').data['kpis']
        self.assertEqual((D(kpis['with_staff']), D(kpis['owed_to_staff'])), (D('0'), D('5000')))
        self.assertIn(D('-5000'), [D(h['balance']) for h in self.client.get('/api/expenses/holders/').data])
        self.assertEqual(self.client.post('/api/payments/hand-over/', {'receiver': driver}, format='json').status_code, 400)
        # his next collection clears it first: ₹3,000 collected → he is owed ₹2,000, and that payment is settled
        payment = self.collect('3000', driver)
        self.assertEqual(self.held(driver), D('-2000'))
        self.assertEqual((Payment.objects.get(pk=payment['id']).settled, Payment.objects.get(pk=payment['id']).handed_over),
                         (D('3000'), True))
        # the owner pays back: never more than owed; part, then the rest
        self.assertEqual(self.client.post('/api/payments/pay-back/', {'receiver': driver, 'amount': '2000.01'}, format='json').status_code, 400)
        part = self.client.post('/api/payments/pay-back/', {'receiver': driver, 'amount': '500', 'note': 'GPay'}, format='json')
        self.assertEqual((part.status_code, D(part.data['still_owed'])), (200, D('1500')))
        rest = self.client.post('/api/payments/pay-back/', {'receiver': driver}, format='json')
        self.assertEqual(D(rest.data['amount']), D('1500'))
        self.assertEqual(self.client.get('/api/payments/with-staff/').data, [])
        statement = self.client.get('/api/payments/statement/', {'holder': driver}).data
        self.assertEqual([(r['kind'], D(r['balance'])) for r in statement['rows']],
                         [('expense', D('-5000')), ('received', D('-2000')), ('paid_back', D('-1500')), ('paid_back', D('0'))])
        # a pay-back cancelled: he is owed it again, and his ₹3,000 receipt stays settled
        self.client.post(f'/api/hand-overs/{part.data["id"]}/void/', {'reason': 'Typed twice'}, format='json')
        self.assertEqual(self.held(driver), D('-500'))
        self.assertTrue(Payment.objects.get(pk=payment['id']).handed_over)
        kinds = {h['kind'] for h in self.client.get('/api/hand-overs/', {'holder': driver}).data['results']}
        self.assertEqual(kinds, {'paid_back'})
        # the expense cancelled too: now he holds his ₹3,000 collection less the ₹1,500 paid back
        self.client.post(f'/api/expenses/{spent.data["id"]}/void/', {'reason': 'Wrong vendor'}, format='json')
        self.assertEqual(self.held(driver), D('4500'))

    def test_office_cash_bank_and_upi_expenses_touch_no_one(self):
        self.collect('3000', f'user:{self.staff.id}')
        for way in ('office', 'bank', 'upi'):
            self.assertEqual(self.spend('500', paid_from=way).status_code, 201)
        self.assertEqual(self.held(f'user:{self.staff.id}'), D('3000'))
        self.assertEqual(self.spend('500', paid_from='staff').status_code, 400)          # whose collection?
        self.assertIn('office cash', self.spend('500', holder=f'user:{self.owner.id}').data['detail'])
        summary = self.client.get('/api/expenses/summary/').data
        self.assertEqual((D(summary['total']), summary['count']), (D('1500'), 3))
        self.assertEqual({r['paid_from'] for r in summary['by_source']}, {'office', 'bank', 'upi'})

    def test_expense_rules(self):
        today = timezone.localdate()
        self.assertEqual(self.spend('100', paid_from='office', spent_on=str(today + timedelta(days=1))).status_code, 400)
        self.assertEqual(self.spend('100', paid_from='office', spent_on=str(today - timedelta(days=400))).status_code, 400)
        self.assertEqual(self.spend('0', paid_from='office').status_code, 400)
        self.assertEqual(self.spend('100', paid_from='office', paid_to=' ').status_code, 400)
        other = ExpenseCategory.objects.create(company=self.other, name='Theirs')
        self.assertEqual(self.spend('100', paid_from='office', category=other.id).status_code, 400)
        rent = ExpenseCategory.objects.get(company=self.company, name='Rent')
        self.assertEqual(self.client.patch(f'/api/expense-categories/{rent.id}/', {'is_active': False}, format='json').status_code, 200)
        self.assertEqual(self.spend('100', paid_from='office', category=rent.id).status_code, 400)   # switched off
        yesterday = self.spend('100', paid_from='office', spent_on=str(today - timedelta(days=1)))
        self.assertEqual((yesterday.status_code, yesterday.data['spent_on']), (201, str(today - timedelta(days=1))))
        # categories: the owner adds and renames; no two alike
        added = self.client.post('/api/expense-categories/', {'name': 'Freezer service'}, format='json')
        self.assertEqual(added.status_code, 201)
        self.assertEqual(self.client.post('/api/expense-categories/', {'name': 'freezer SERVICE'}, format='json').status_code, 400)
        self.assertEqual(self.client.patch(f'/api/expense-categories/{added.data["id"]}/', {'name': 'Rent'}, format='json').status_code, 400)

    def test_bill_photo(self):
        made = self.spend('250', paid_from='office', bill=PNG)
        self.assertEqual(made.status_code, 201, made.data)
        self.assertTrue(made.data['has_bill'])
        listed = self.client.get('/api/expenses/').data['results'][0]
        self.assertNotIn('bill', listed)                                              # kept out of the list
        self.assertEqual(self.client.get(f'/api/expenses/{made.data["id"]}/bill/').data['bill'], PNG)
        fake = 'data:image/png;base64,' + base64.b64encode(b'MZ not a picture').decode()
        self.assertIn('not a real picture', str(self.spend('250', paid_from='office', bill=fake).data))
        huge = 'data:image/jpeg;base64,' + base64.b64encode(b'\xff\xd8\xff' + b'\x00' * (401 * 1024)).decode()
        self.assertIn('400 KB', str(self.spend('250', paid_from='office', bill=huge).data))

    def test_counter_staff_get_only_what_the_owner_gives(self):
        self.collect('3000', f'user:{self.staff.id}')
        self.login(self.staff)
        self.assertEqual(self.client.get('/api/expenses/').status_code, 403)          # not in any counter preset
        self.assertEqual(self.spend('100', paid_from='office').status_code, 403)
        set_perms(self.staff, PRESET_PERMS['standard'] + ['ledger.add_expense'])
        mine = self.spend('100', holder=f'user:{self.staff.id}')                       # tea from his own collection
        self.assertEqual(mine.status_code, 201, mine.data)
        self.assertEqual(self.spend('100', holder=f'driver:{self.driver.id}').status_code, 403)
        self.assertEqual([h['value'] for h in self.client.get('/api/expenses/holders/').data], [f'user:{self.staff.id}'])
        self.assertEqual(self.client.post('/api/expense-categories/', {'name': 'Mine'}, format='json').status_code, 403)
        self.assertEqual(self.client.post(f'/api/expenses/{mine.data["id"]}/void/', {'reason': 'Oops'}, format='json').status_code, 403)
        self.login(self.owner)
        self.spend('700', paid_from='office')
        self.login(self.staff)
        self.assertEqual(self.client.get('/api/expenses/').data['count'], 1)           # only the ones he entered
        self.assertNotIn('expenses_month', self.client.get('/api/home/').data['kpis'])
        self.assertEqual(self.client.get('/api/reports/expense-register/').status_code, 403)
        set_perms(self.staff, PRESET_PERMS['standard'] + ['ledger.pay_from_others', 'ledger.view_expense'])
        self.assertEqual(self.client.get('/api/expenses/').data['count'], 2)
        self.collect('900', f'driver:{self.driver.id}')
        self.login(self.staff)
        self.assertEqual(self.spend('900', holder=f'driver:{self.driver.id}').status_code, 201)

    def test_expense_reports(self):
        self.spend('1200', paid_from='office')
        self.spend('300', paid_from='upi', category=self.categories['Diesel / fuel'])
        cancelled = self.spend('999', paid_from='bank').data
        self.client.post(f'/api/expenses/{cancelled["id"]}/void/', {'reason': 'Duplicate'}, format='json')
        register = self.client.get('/api/reports/expense-register/').data
        self.assertEqual((len(register['rows']), D(register['totals']['amount'])), (2, D('1500')))
        by_category = self.client.get('/api/reports/expenses-by-category/').data
        self.assertEqual([(r['category'], D(r['total'])) for r in by_category['rows']],
                         [('Vendor / supplies', D('1200')), ('Diesel / fuel', D('300'))])
        self.assertTrue(self.client.get('/api/reports/expenses-by-category/?export=xlsx').content.startswith(b'PK'))
        self.assertTrue(self.client.get('/api/reports/expense-register/?export=pdf').content.startswith(b'%PDF'))
        today = timezone.localdate()
        long = self.client.get('/api/reports/expenses-by-category/',
                               {'date_from': str(today - timedelta(days=95)), 'date_to': str(today)}).data
        self.assertGreaterEqual(len(long['columns']), 6)                              # category, 4 months, total

    def test_the_plan_decides(self):
        Subscription.objects.create(company=self.company, plan=plans.STARTER, max_logins=5, status=plans.ACTIVE)
        self.assertEqual(self.client.get('/api/expenses/').status_code, 403)
        self.assertNotIn('expenses_month', self.client.get('/api/home/').data['kpis'])
        Subscription.objects.filter(company=self.company).update(plan=plans.CUSTOM, modules=[plans.EXPENSES])
        self.assertEqual(self.client.get('/api/expenses/').status_code, 200)
        self.assertEqual(self.client.get('/api/reports/expense-register/').status_code, 403)   # needs Reports too
        plan = self.client.get('/api/auth/me/').data['company']['plan']
        self.assertIn('reports.view_expenses', plan['blocked_perms'])
        self.assertNotIn('ledger.add_expense', plan['blocked_perms'])

    def test_hand_overs_made_before_7_dec_carry_over(self):
        """The data migration: the owner's own receipts, old all-or-nothing hand-overs, money still with staff."""
        migration = __import__('apps.ledger.migrations.0005_staff_cash_from_old_hand_overs', fromlist=['forward'])
        own = self.collect('1000', f'user:{self.owner.id}')
        old = self.collect('2000', f'driver:{self.driver.id}')
        still = self.collect('700', f'driver:{self.driver.id}')
        then = timezone.now() - timedelta(days=3)
        Payment.objects.filter(pk=old['id']).update(handed_over=True, handed_over_at=then, handed_over_by=self.owner)
        Payment.objects.all().update(to_owner=False, settled=0)              # as the rows were before the migration
        HandOver.objects.all().delete()
        migration.forward(live_apps, None)
        self.assertTrue(Payment.objects.get(pk=own['id']).to_owner)
        self.assertEqual(Payment.objects.get(pk=old['id']).settled, D('2000'))
        self.assertEqual(list(HandOver.objects.values_list('amount', 'holder_driver')), [(D('2000'), self.driver.id)])
        self.assertEqual(self.held(f'driver:{self.driver.id}'), D('700'))   # exactly what was with him before
        self.assertEqual(Payment.objects.get(pk=still['id']).settled, D('0'))
        self.assertFalse(Expense.objects.exists())
