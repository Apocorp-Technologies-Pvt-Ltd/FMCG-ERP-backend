# e2e/e2e_browser.py — the whole system checked in a real browser (Microsoft Edge, hidden window), the way the counter
# staff and the owner use it: sign in, take an order (23 L + 7 L = 4 cans, ₹200 deposit), print, record part payments,
# the limits on money and empty cans, full cans typed by hand, dispatch and delivery, a trip of many orders with its
# delivery sheet and results, special rates, the credit limit and its approval, reports, the expense book with a bill
# photo and part hand-overs of a driver's money, and every page on laptop and tablet screens with no errors. Uses a throw-away test database and its own test
# server; nothing real is touched.
#
# Run (from the backend folder):   venv\Scripts\python manage.py test e2e -p "e2e_*.py"
# Needs: Microsoft Edge (or `playwright install chromium`) and Node.js (the web app is built once for the test).
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import unittest
import zlib
from decimal import Decimal
from pathlib import Path

from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.cache import cache
from django.test import override_settings
from django.utils import timezone

os.environ.setdefault('DJANGO_ALLOW_ASYNC_UNSAFE', 'true')      # Playwright's own event loop runs in the test thread

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:                                                # pragma: no cover
    sync_playwright = None

FRONTEND = Path(__file__).resolve().parents[2] / 'frontend'
PASSWORD = 'Strong#Pass44'
LAPTOP, TABLET_LANDSCAPE, TABLET_PORTRAIT = (1366, 800), (1024, 768), (800, 1280)


def build_web_app(out_dir):
    npm = 'npm.cmd' if sys.platform == 'win32' else 'npm'
    result = subprocess.run([npm, 'run', 'build', '--', '--mode', 'e2e', '--outDir', out_dir, '--emptyOutDir'],
                            cwd=FRONTEND, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=300)
    if result.returncode != 0:
        raise RuntimeError(f'Building the web app failed:\n{result.stdout[-3000:]}\n{result.stderr[-3000:]}')


def write_png(path, width=320, height=200):
    """A real (tiny) picture for the bill-photo upload."""
    rows = b''.join(b'\x00' + bytes([235, 225, 200]) * width for _ in range(height))

    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data) & 0xffffffff)
    Path(path).write_bytes(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0))
                           + chunk(b'IDAT', zlib.compress(rows)) + chunk(b'IEND', b''))


def make_world():
    """One company with an owner, a counter login, products, a customer with a drop location, a driver and a vehicle."""
    from apps.accounts.models import Company, User
    from apps.masters.models import Customer, DeliveryAddress, Driver, Product, Vehicle
    from core.permissions import OWNER, PRESET_PERMS, STAFF, set_perms
    company = Company.objects.create(code='e2e', name='Creamline Mixes', address='Andheri East, Mumbai', mobile='9876500000',
                                     state_code='27', brand_name='GOLLAGUL', fssai_no='11523080000134', pan='AAPFU0939F',
                                     footer_note='Goods once sold will not be taken back or exchanged.')
    world = {'company': company}
    world['owner'] = User.objects.create_user(company=company, username='owner', password=PASSWORD, role=OWNER, full_name='Asha')
    world['staff'] = User.objects.create_user(company=company, username='counter', password=PASSWORD, role=STAFF, full_name='Ravi')
    set_perms(world['staff'], PRESET_PERMS['standard'])
    for key, code, name, unit, rate in [('plain', 'P-001', 'Plain Mix', 'L', '180'), ('choco', 'P-002', 'Chocolate', 'L', '240'),
                                        ('mango', 'P-003', 'Mango', 'L', '235'), ('coffee', 'P-004', 'Coffee Base', 'Kg', '320')]:
        world[key] = Product.objects.create(company=company, code=code, name=name, unit=unit, default_rate=Decimal(rate),
                                            hsn='2106', gst_rate=Decimal('5'), returnable_can=unit == 'L')
    world['customer'] = Customer.objects.create(company=company, code='CUST-0001', name='Sharma Cafe', mobile='9820011001',
                                                contact_person='Rohit', billing_address='Malad West, Mumbai', state_code='27')
    DeliveryAddress.objects.create(customer=world['customer'], address='Shop 4, Malad West', landmark='Opp. station',
                                   area='North zone', receiver_name='Rohit', receiver_mobile='9820011009', is_default=True)
    world['driver'] = Driver.objects.create(company=company, name='Santosh', mobile='9930033001')
    Vehicle.objects.create(company=company, number='MH02EX4412')
    return world


@unittest.skipIf(sync_playwright is None, 'Playwright is not installed (pip install -r requirements-dev.txt)')
@override_settings(ROOT_URLCONF='e2e.urls')
class BrowserTest(StaticLiveServerTestCase):
    host = '127.0.0.1'

    @classmethod
    def setUpClass(cls):
        cls.dist = tempfile.mkdtemp(prefix='softserve-e2e-')
        build_web_app(cls.dist)
        os.environ['E2E_DIST'] = cls.dist
        super().setUpClass()
        cls.pw = sync_playwright().start()
        try:
            cls.browser = cls.pw.chromium.launch(channel='msedge', headless=True)
        except Exception:                                          # no Edge: Playwright's own Chromium, if installed
            try:
                cls.browser = cls.pw.chromium.launch(headless=True)
            except Exception as exc:
                cls.pw.stop()
                super().tearDownClass()
                raise unittest.SkipTest(f'No browser for the test: {exc}') from exc

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        super().tearDownClass()
        shutil.rmtree(cls.dist, ignore_errors=True)

    def setUp(self):
        cache.clear()                                              # sign-in throttle
        self.w = make_world()
        self.problems = []
        self.context = None

    def tearDown(self):
        if self.context:
            self.context.close()

    # ── helpers ────────────────────────────────────────────────────────────────────────────────────────────────────
    def open(self, size=LAPTOP, touch=False):
        if self.context:
            self.context.close()
        self.context = self.browser.new_context(viewport={'width': size[0], 'height': size[1]}, has_touch=touch, locale='en-IN')
        self.context.add_init_script('window.__prints = 0; window.print = () => { window.__prints += 1 };')
        page = self.context.new_page()
        page.set_default_timeout(15000)
        page.on('pageerror', lambda exc: self.problems.append(f'page error: {exc}'))
        page.on('console', lambda m: m.type == 'error' and self.problems.append(f'console: {m.text} ({page.url})'))
        page.on('response', lambda r: r.status >= 500 and self.problems.append(f'server error {r.status}: {r.url}'))
        return page

    def sign_in(self, page, username='counter'):
        page.goto(f'{self.live_server_url}/login')
        page.get_by_placeholder('e.g. creamline').fill('e2e')
        page.get_by_placeholder('e.g. counter').fill(username)
        page.locator('input[autocomplete="current-password"]').fill(PASSWORD)
        page.get_by_role('button', name='Sign in').click()
        page.wait_for_url(f'{self.live_server_url}/')
        expect(page.locator('.banner-title').first).to_be_visible()

    def go(self, page, path):
        page.goto(f'{self.live_server_url}{path}')

    def wait_for_print(self, page, count=1, seconds=15):
        """Waits until the page has called window.print() `count` times. (Not page.wait_for_function: it runs its text
        through eval(), which the web app's security policy rightly blocks — no 'unsafe-eval'.)"""
        end = time.monotonic() + seconds
        while page.evaluate('window.__prints') < count:
            if time.monotonic() > end:
                raise AssertionError(f'the page did not print {count} time(s) within {seconds} s')
            page.wait_for_timeout(50)

    def no_problems(self):
        self.assertEqual(self.problems, [], 'the browser reported errors')

    def amount_row(self, page, label):
        return page.locator('.amount-row', has=page.locator('span', has_text=re.compile(f'^{re.escape(label)}')))

    # ── the counter: new order → print → part payments → limits → pending payments report ─────────────────────────
    def test_order_cans_print_and_payments(self):
        page = self.open()
        self.sign_in(page)
        self.go(page, '/orders/new')
        page.locator('#cust-search').fill('9820011001')
        page.get_by_role('option', name=re.compile('Sharma Cafe')).click()
        expect(page.locator('.cust-card')).to_contain_text('Sharma Cafe')

        page.locator('button.tile', has_text='Chocolate').click()                       # one tap = one full 10 L can
        expect(page.get_by_label('Quantity of Chocolate')).to_have_value('10')
        page.get_by_label('Quantity of Chocolate').fill('23')
        page.locator('button.tile', has_text='Mango').click()
        page.get_by_label('Quantity of Mango').fill('7')
        expect(page.get_by_text('3 cans · packs 2 × 10 L + 3 × 1 L')).to_be_visible()  # each flavour in its own cans
        expect(page.get_by_text('1 can · packs 1 × 5 L + 2 × 1 L')).to_be_visible()
        full = page.get_by_role('textbox', name='full cans out')
        expect(full).to_have_value('4')                                                  # worked out from the items
        page.get_by_role('button', name='More full cans out').click()                    # the counter may change it
        expect(full).to_have_value('5')
        expect(page.locator('.can-row', has_text='Can deposit')).to_contain_text('Take ₹250.00')
        expect(page.get_by_text('set by hand · the items need 4')).to_be_visible()
        page.get_by_role('button', name='Use 4').click()
        expect(full).to_have_value('4')
        expect(page.locator('.can-row', has_text='Can deposit')).to_contain_text('Take ₹200.00')   # 4 × ₹50
        expect(page.get_by_role('button', name='More empty cans back')).to_be_disabled()           # holds no cans yet
        expect(page.locator('.grand-figure')).to_have_text('₹7,365.00')              # 23 × 240 + 7 × 235 + ₹200
        page.get_by_label('Freight / transport').fill('300')                             # transport on the bill
        expect(page.locator('.grand-figure')).to_have_text('₹7,665.00')
        page.get_by_label('Customer PO number').fill('PO-778')                            # the customer's purchase order

        page.get_by_label('Quantity of Mango').fill('7.5')                              # packs are whole litres
        expect(page.get_by_text('Whole litres only')).to_be_visible()
        page.get_by_role('button', name='Save & print invoice').click()
        expect(page.locator('.alert-error')).to_contain_text('Mango: enter whole litres')
        page.get_by_label('Quantity of Mango').fill('7')

        page.get_by_role('button', name='Save & print invoice').click()
        page.wait_for_url(re.compile(r'/orders/\d+$'))
        self.wait_for_print(page)                                                       # the invoice went to the printer
        expect(page.locator('.alert-ok')).to_contain_text('still to be received')       # printed is not paid
        bill = page.locator('#print-root .doc-page').first                              # the letterhead; GST is off:
        for text in ('Brand name: GOLLAGUL', 'FSSAI: 11523080000134', 'PAN: AAPFU0939F', 'E. & O.E.', 'Receiver’s signature'):
            expect(bill).to_contain_text(text)
        expect(bill).not_to_contain_text('GSTIN')                                       # no GST details on the bill
        expect(bill.locator('.lh-title-box')).to_have_text('Invoice')

        from apps.sales.models import SalesOrder
        order = SalesOrder.objects.get(company=self.w['company'])
        self.assertEqual((order.cans_out, order.deposit, order.freight, order.total),
                         (4, Decimal('200.00'), Decimal('300.00'), Decimal('7465.00')))

        expect(page.locator('#main').get_by_text('PO-778')).to_be_visible()             # (the printed invoice has it too)
        expect(self.amount_row(page, 'Sub total (excl. tax)')).to_contain_text('7,165.00')
        expect(self.amount_row(page, 'Can deposit taken')).to_contain_text('200.00')
        expect(self.amount_row(page, 'Can deposit taken')).to_contain_text('4 cans out')
        expect(self.amount_row(page, 'Freight / transport')).to_contain_text('300.00')
        expect(self.amount_row(page, 'Total (incl. tax)')).to_contain_text('₹7,465.00')
        expect(self.amount_row(page, 'Total receivable')).to_contain_text('₹7,665.00')
        expect(self.amount_row(page, 'Balance receivable')).to_contain_text('₹7,665.00')
        expect(page.locator('.amount-words')).to_contain_text('Rupees Seven Thousand Six Hundred Sixty Five Only')

        amount = page.get_by_label('Amount received')
        amount.fill('8000')                                                              # more than due: refused
        expect(page.get_by_text('Only ₹7,665.00 is still due')).to_be_visible()
        expect(page.get_by_role('button', name='Save payment')).to_be_disabled()
        amount.fill('3000')
        page.get_by_role('button', name='UPI / GPay').click()
        page.get_by_role('button', name='Save payment').click()
        expect(self.amount_row(page, 'Balance receivable')).to_contain_text('₹4,665.00')
        expect(self.amount_row(page, 'Received')).to_contain_text('3,000.00')
        page.get_by_role('button', name=re.compile('^Full balance')).click()
        expect(page.get_by_label('Amount received')).to_have_value('4665.00')

        self.go(page, '/reports?r=pending-payments')
        expect(page.get_by_role('button', name=re.compile('Pending payments'))).to_be_visible()
        expect(page.get_by_role('button', name=re.compile('Rate changes'))).to_have_count(0)
        row = page.locator('tr', has_text=order.number)
        expect(row).to_contain_text('4,665.00')
        self.no_problems()

    # ── dispatch and delivery: the driver can never take more than is due, nor more empties than the customer holds ──
    def test_dispatch_and_delivery_limits(self):
        from apps.ledger import services as ledger
        from apps.sales import services as sales
        from apps.sales.models import SalesOrder
        w = self.w
        ledger.adjust_cans(w['owner'], w['customer'], cans_out=2, deposit=Decimal('100'), note='Opening balance')
        today = timezone.localdate()
        order = sales.save_order(w['staff'], {'customer': w['customer'], 'required_date': today, 'delivery_type': SalesOrder.DELIVERY,
                                              'lines': [{'product': w['choco'], 'quantity': Decimal('10'), 'rate': Decimal('240')}],
                                              'cans_returned': 1, 'remarks': ''})
        sales.issue_invoice(w['staff'], order)
        ledger.record_payment(w['owner'], w['customer'], Decimal('1000'), 'cash', f'user:{w["owner"].id}', order=order)

        page = self.open()
        self.sign_in(page)
        self.go(page, f'/orders/{order.id}')
        expect(self.amount_row(page, 'Balance receivable')).to_contain_text('₹1,400.00')   # ₹2,400 − ₹1,000; deposit 0 (1 out, 1 back)
        page.get_by_role('button', name='Dispatch', exact=True).click()
        form = page.get_by_role('dialog', name='Dispatch order')       # (the order page behind it has its own payment box)
        form.locator('.choice', has_text='Santosh').click()
        cash = form.get_by_label('Amount to collect')
        expect(cash).to_have_value('1400.00')
        cash.fill('1500')
        expect(form.get_by_text('Only ₹1,400.00 is still due')).to_be_visible()
        dispatch = form.get_by_role('button', name=re.compile('^Dispatch & print challan'))
        expect(dispatch).to_be_disabled()
        cash.fill('1400')
        dispatch.click()
        self.wait_for_print(page)
        expect(page.locator('#print-root')).to_contain_text('Packs inside')
        expect(page.locator('#print-root')).to_contain_text('1 × 10 L')

        page.get_by_role('button', name='Record delivery').click()
        result = page.get_by_role('dialog', name='Delivery result')
        result.get_by_role('button', name=re.compile('^Delivered')).click()
        expect(result.get_by_text('Customer holds 2 cans · at most 2 back')).to_be_visible()
        more = result.get_by_role('button', name='More empty cans back')
        more.click()                                                                     # 1 → 2 empties
        expect(more).to_be_disabled()                                                    # holds only 2
        expect(result.get_by_text(re.compile('deposit give back ₹50.00'))).to_be_visible()  # 1 × ₹50 − 2 × ₹50
        pay = result.get_by_label('Amount received')
        expect(pay).to_have_value('1400.00')                                             # what the driver was to collect …
        expect(result.get_by_text('Only ₹1,350.00 is still due')).to_be_visible()        # … but ₹50 deposit comes back
        save = result.get_by_role('button', name='Save result')
        expect(save).to_be_disabled()
        pay.fill('1350')
        save.click()
        expect(page.locator('.trail-step.done', has_text='Delivered')).to_be_visible()
        expect(self.amount_row(page, 'Balance receivable')).to_contain_text('₹0.00')

        account = ledger.customer_cans(w['customer'])
        self.assertEqual((account['cans'], account['deposit']), (1, Decimal('50.00')))     # 2 + 1 − 2 cans; ₹100 − ₹50
        order.refresh_from_db()
        self.assertEqual((order.cans_returned, order.deposit, ledger.order_balance(order)), (2, Decimal('-50.00'), Decimal('0.00')))
        self.no_problems()

    # ── the owner's special rate is saved with the one Save button and used on the next order ─────────────────────
    def test_special_rate_saved_and_used(self):
        page = self.open()
        self.sign_in(page, 'owner')
        self.go(page, f'/customers/{self.w["customer"].id}')
        page.get_by_label('Rate for Chocolate').fill('225')
        page.get_by_role('button', name='Save changes').click()
        expect(page.locator('.toast').first).to_be_visible()
        from apps.masters.models import CustomerRate
        self.assertEqual(CustomerRate.objects.get(customer=self.w['customer'], product=self.w['choco']).rate, Decimal('225.00'))
        self.go(page, '/orders/new')
        page.locator('#cust-search').fill('Sharma')
        page.get_by_role('option', name=re.compile('Sharma Cafe')).click()
        expect(page.locator('button.tile', has_text='Chocolate')).to_contain_text('₹225')
        page.locator('button.tile', has_text='Chocolate').click()
        expect(page.get_by_label('Rate of Chocolate')).to_have_value(re.compile(r'^225(\.00)?$'))
        self.no_problems()

    # ── the owner's permission lists: a restricted employee does not see (and cannot use) what was not given ──────
    def test_restricted_employee_and_the_owners_permission_lists(self):
        from apps.accounts.models import User
        from core.permissions import PRESET_PERMS, perms_of, set_perms
        set_perms(self.w['staff'], PRESET_PERMS['counter'])                 # counter desk only
        page = self.open()
        self.sign_in(page)
        menu = page.locator('.sb-nav')
        expect(menu.get_by_text('New order')).to_be_visible()
        for hidden in ('Reports', 'Payments', 'Dispatch & delivery', 'Products & rates'):
            expect(menu.get_by_text(hidden, exact=True)).to_have_count(0)
        self.go(page, '/reports')
        expect(page.get_by_text('The owner has not allowed you to see reports')).to_be_visible()

        self.go(page, '/orders/new')
        page.locator('#cust-search').fill('9820011001')
        page.get_by_role('option', name=re.compile('Sharma Cafe')).click()
        page.locator('button.tile', has_text='Chocolate').click()
        expect(page.get_by_label('Rate of Chocolate')).to_have_attribute('readonly', '')    # the usual rate only
        expect(page.get_by_text('Discount (₹ flat)')).to_have_count(0)
        page.get_by_role('button', name='Save', exact=True).click()
        page.wait_for_url(re.compile(r'/orders/\d+$'))
        expect(page.get_by_role('button', name='Dispatch', exact=True)).to_have_count(0)
        expect(page.get_by_role('button', name='Cancel order')).to_have_count(0)
        expect(page.get_by_label('Amount received')).to_be_visible()                       # may record payments

        owner = self.open()                                               # the owner widens the list
        self.sign_in(owner, 'owner')
        self.go(owner, '/settings')
        owner.get_by_role('tab', name='Users').click()
        owner.locator('tr', has_text='counter').first.click()
        expect(owner.get_by_text('Available permissions')).to_be_visible()
        owner.get_by_role('button', name='Counter manager (recommended)').click()
        owner.get_by_label('Filter available permissions').fill('pending')
        owner.get_by_role('option', name=re.compile('Pending payments report')).click()
        owner.get_by_role('button', name='Choose the selected permissions').click()
        expect(owner.get_by_role('listbox', name='Chosen permissions')).to_contain_text('Pending payments report')
        owner.get_by_role('button', name='Save user').click()
        expect(owner.locator('.toast').first).to_be_visible()
        staff = User.objects.get(pk=self.w['staff'].pk)
        self.assertEqual(sorted(perms_of(staff)), sorted(PRESET_PERMS['recommended'] + ['reports.view_pending_payments']))
        self.no_problems()

    # ── credit limit (the client's Rev 2 answer): the counter is warned, the order waits, the owner approves ──────────
    def test_credit_limit_warning_and_owner_approval(self):
        from apps.masters.models import Customer
        from apps.sales.models import SalesOrder
        Customer.objects.filter(pk=self.w['customer'].pk).update(credit_limit=Decimal('5000'))
        page = self.open()
        self.sign_in(page)
        self.go(page, '/orders/new')
        page.locator('#cust-search').fill('9820011001')
        page.get_by_role('option', name=re.compile('Sharma Cafe')).click()
        expect(page.get_by_text(re.compile(r'^Credit limit ₹5,000\.00'))).to_be_visible()
        page.locator('button.tile', has_text='Chocolate').click()                       # ₹2,400 + ₹50 deposit: within
        expect(page.locator('.alert-warn')).to_have_count(0)
        page.get_by_label('Quantity of Chocolate').fill('30')                            # ₹7,200 + ₹150: over by ₹2,350
        expect(page.locator('.alert-warn')).to_contain_text('Over the credit limit')
        expect(page.locator('.alert-warn')).to_contain_text('₹2,350.00 more than the limit of ₹5,000.00')
        expect(page.get_by_role('button', name='Save & print invoice')).to_have_count(0)  # no invoice until approved
        expect(page.get_by_text('I approve this order over the credit limit')).to_have_count(0)   # the counter cannot approve
        page.get_by_role('button', name='Save', exact=True).click()
        page.wait_for_url(re.compile(r'/orders/\d+$'))
        expect(page.locator('.alert-warn')).to_contain_text('Waiting for approval')
        expect(page.get_by_role('button', name='Make & print invoice')).to_have_count(0)
        expect(page.get_by_role('button', name='Dispatch', exact=True)).to_have_count(0)
        expect(page.get_by_role('button', name='Approve', exact=True)).to_have_count(0)
        order = SalesOrder.objects.get(company=self.w['company'])
        self.assertEqual((order.approval, order.status), ('awaiting', 'confirmed'))
        self.go(page, '/dispatch')
        expect(page.get_by_text('Over the credit limit: waits for approval')).to_be_visible()

        owner = self.open()
        self.sign_in(owner, 'owner')
        card = owner.locator('.stat', has_text='Waiting for approval')
        expect(card.locator('.stat-value')).to_have_text('1')
        card.click()
        owner.wait_for_url(re.compile(r'/orders\?status=awaiting_approval'))
        owner.locator('tr', has_text=order.number).click()
        owner.get_by_role('button', name='Approve', exact=True).click()
        expect(owner.locator('.alert-info')).to_contain_text('Approved over the credit limit by Asha')
        expect(owner.get_by_role('button', name='Make & print invoice')).to_be_visible()
        order.refresh_from_db()
        self.assertEqual((order.approval, order.approved_by_id), ('approved', self.w['owner'].id))
        self.no_problems()

    # ── every page opens without an error, on a laptop and on tablets, for the owner and the counter staff ────────
    # ── the client's way (1 Dec): tick many orders, send them on one trip, print the delivery sheet, record the trip ──
    def test_trip_of_many_orders_and_its_results(self):
        from apps.ledger.services import customer_due
        from apps.logistics.models import Trip
        from apps.masters.models import Customer, DeliveryAddress
        from apps.sales import services as sales
        from apps.sales.models import SalesOrder
        w = self.w
        brew = Customer.objects.create(company=w['company'], code='CUST-0002', name='Brew & Bean', mobile='9820011002',
                                       contact_person='Imran', billing_address='Colaba, Mumbai', state_code='27')
        DeliveryAddress.objects.create(customer=brew, address='Shop 9, Colaba', area='A South', receiver_name='Imran',
                                       is_default=True)
        today = timezone.localdate()
        for customer, litres in ((w['customer'], '10'), (brew, '20'), (brew, '10')):    # ₹1,800 + ₹50; ₹3,600 + ₹100; ₹1,850
            sales.save_order(w['staff'], {'customer': customer, 'required_date': today, 'delivery_type': SalesOrder.DELIVERY,
                                          'remarks': '', 'cans_returned': 0,
                                          'lines': [{'product': w['plain'], 'quantity': Decimal(litres), 'rate': Decimal('180')}]})
        page = self.open()
        self.sign_in(page)
        self.go(page, '/dispatch')
        page.get_by_role('button', name=re.compile('^A South')).click()                 # one area at a time …
        expect(page.locator('.pick-table tbody tr')).to_have_count(2)
        page.get_by_role('button', name=re.compile('^All areas')).click()                # … or all of them
        page.get_by_label('Tick every order shown').check()
        expect(page.locator('.action-bar')).to_contain_text('3 orders ticked')
        page.get_by_role('button', name='Send out on one trip').click()
        page.locator('.choice', has_text='Santosh').click()
        page.get_by_role('button', name='Send 3 orders & print sheet').click()
        page.wait_for_url(re.compile(r'/dispatch/trips/\d+$'))
        self.wait_for_print(page)
        sheet = page.locator('#print-root')
        expect(sheet).to_contain_text('Delivery Sheet')
        expect(sheet).to_contain_text('P. Bal')
        expect(sheet.locator('tbody tr').first).to_contain_text('Brew & Bean')        # by area: A South first
        trip = Trip.objects.get(company=w['company'])
        self.assertEqual(SalesOrder.objects.filter(company=w['company'], status='out_for_delivery').count(), 3)

        # all the trip's challans, half a sheet per copy: on A5 paper (the default) each copy is one A5 sheet …
        page.get_by_role('button', name=re.compile('^All challans')).click()
        self.wait_for_print(page, 2)
        challans = page.locator('#print-root .doc.challan')
        expect(challans.locator('.ch-sheet')).to_have_count(6)
        expect(challans.locator('.ch-sheet').nth(1)).to_contain_text('Office Copy')
        # … on A4 paper one sheet per order: the Customer copy on top, the Office copy below the line to cut along
        w['company'].paper_size = 'A4'
        w['company'].save(update_fields=['paper_size'])
        page.get_by_role('button', name=re.compile('^All challans')).click()
        self.wait_for_print(page, 3)
        challans = page.locator('#print-root .doc.challan.paper-A4')
        expect(challans.locator('.ch-sheet')).to_have_count(3)
        expect(challans.locator('.ch')).to_have_count(6)
        first = challans.locator('.ch-sheet').first
        expect(first.locator('.ch').first).to_contain_text('Customer Copy')
        expect(first.locator('.ch.cut')).to_contain_text('Office Copy')
        expect(first).to_contain_text(re.compile(rf'{re.escape(trip.number)}\s+·\s+line 1'))   # its line on the delivery sheet

        # Brew & Bean has two orders on the trip (lines 1 and 2): the second line starts from what the first leaves
        page.get_by_role('button', name='Mark all delivered').click()
        line_one, line_two = page.locator('.results-table tbody tr').nth(0), page.locator('.results-table tbody tr').nth(1)
        paid = line_one.get_by_label('Paid at Brew & Bean')
        paid.fill('5600')
        expect(line_one).to_contain_text('Brew & Bean owes ₹5,550.00 in all.')        # both orders, not one
        save = page.get_by_role('button', name='Save results')
        expect(save).to_be_disabled()
        paid.fill('5550')
        expect(line_one).to_contain_text('₹0.00')
        expect(line_two).to_contain_text('1 full out · holds 2 after line 1')          # the 2 cans of line 1
        empties = line_two.locator('.stepper input')
        empties.fill('3')
        expect(empties).to_have_value('2')                                             # no more than they hold then
        empties.fill('0')
        line_two.get_by_label('Paid at Brew & Bean').fill('1')
        expect(line_two).to_contain_text('Nothing is due.')                            # line 1's money paid it already
        expect(save).to_be_disabled()
        line_two.get_by_label('Paid at Brew & Bean').fill('')
        save.click()
        expect(page.locator('.card-title', has_text=re.compile('^Results$'))).to_be_visible()
        trip.refresh_from_db()
        self.assertEqual(trip.status, 'back')
        self.assertEqual((customer_due(brew), customer_due(w['customer'])), (Decimal('0.00'), Decimal('1850.00')))

        # Home: the Customer dues card shows what is still to be paid, and opens the Customer dues report
        self.go(page, '/')
        card = page.locator('.stat', has_text='Customer dues')
        expect(card).to_contain_text('₹1,850')
        expect(card).to_contain_text('1 customer still to pay')
        card.click()
        page.wait_for_url(re.compile(r'/reports\?r=dues$'))
        expect(page.locator('#main')).to_contain_text('Sharma Cafe')
        self.no_problems()

    # ── a company on a smaller plan (core/plans.py): modules off the plan are not on the screens; view only later ───
    def test_a_company_on_a_smaller_plan(self):
        from datetime import timedelta
        from apps.accounts.models import Subscription
        from apps.logistics import services as logistics
        from apps.logistics.models import Dispatch
        from apps.sales import services as sales
        from apps.sales.models import SalesOrder
        w = self.w
        today = timezone.localdate()
        Subscription.objects.create(company=w['company'], plan='starter', max_logins=2, status='trial',
                                    ends_on=today + timedelta(days=5))
        order = sales.save_order(w['staff'], {'customer': w['customer'], 'required_date': today, 'remarks': '',
                                              'delivery_type': SalesOrder.DELIVERY, 'cans_returned': 0,
                                              'lines': [{'product': w['plain'], 'quantity': Decimal('10'), 'rate': Decimal('180')}]})
        logistics.dispatch_order(w['staff'], order, w['driver'])          # sent from its order page: in every plan
        trip_number = Dispatch.objects.get(order=order).trip.number

        page = self.open()
        self.sign_in(page, 'owner')
        expect(page.locator('.plan-banner')).to_contain_text('Trial until')
        menu = page.locator('.sb-nav')
        expect(menu).to_contain_text('Orders')
        for name in ('Dispatch & delivery', 'Payments', 'Reports'):
            expect(menu).not_to_contain_text(name)
        for path in ('/dispatch', '/reports', '/payments'):
            self.go(page, path)
            expect(page.get_by_text('Not in your plan')).to_be_visible()
        self.go(page, f'/orders/{order.id}')
        expect(page.locator('#main')).to_contain_text(trip_number)
        expect(page.locator('a[href^="/dispatch/trips/"]')).to_have_count(0)  # the trip page is not in the plan
        self.go(page, '/settings')
        page.get_by_role('tab', name='Users').click()
        expect(page.get_by_text('Your plan')).to_be_visible()
        expect(page.locator('#main')).to_contain_text('2 of 2 logins in use')
        expect(page.get_by_role('button', name='Add user')).to_be_disabled()  # every login the plan allows is in use

        Subscription.objects.filter(company=w['company']).update(status='suspended')
        self.go(page, '/')
        expect(page.locator('.plan-banner')).to_contain_text('View only')
        expect(page.locator('.plan-banner')).to_contain_text('on hold')
        self.no_problems()

    # ── the expense book (7 Dec): the owner tells the driver to pay a vendor from his collection, takes part of the
    #    rest, sees it on the driver's statement, then cancels both — the money goes back each time ──────────────────
    def test_expense_from_a_drivers_collection_and_part_hand_over(self):
        from apps.ledger import services as ledger
        from apps.ledger.models import Expense, ExpenseCategory
        from apps.sales import services as sales
        from apps.sales.models import SalesOrder
        w = self.w
        order = sales.save_order(w['staff'], {'customer': w['customer'], 'required_date': timezone.localdate(),
                                              'delivery_type': SalesOrder.DELIVERY, 'remarks': '', 'cans_returned': 0,
                                              'lines': [{'product': w['choco'], 'quantity': Decimal('30'), 'rate': Decimal('240')}]})
        sales.issue_invoice(w['staff'], order)
        ledger.record_payment(w['staff'], w['customer'], Decimal('5000'), 'cash', f'driver:{w["driver"].id}', order=order)

        def holds():                                                               # what Santosh holds now
            return ledger.holder_money(w['company'], None, w['driver'])['balance']
        bill = Path(self.dist).parent / f'bill-{os.getpid()}.png'
        write_png(bill)
        self.addCleanup(lambda: bill.unlink(missing_ok=True))

        page = self.open()
        self.sign_in(page, 'owner')
        self.go(page, '/expenses')
        page.get_by_role('button', name='Categories').click()                     # the owner's own category
        cats = page.get_by_role('dialog', name='Expense categories')
        cats.get_by_label('New category').fill('Freezer service')
        cats.get_by_role('button', name='Add', exact=True).click()
        expect(cats).to_contain_text('Freezer service')
        cats.get_by_role('button', name='Done').click()

        page.locator('#main').get_by_role('button', name='Add expense').first.click()
        form = page.get_by_role('dialog', name='Add expense')
        form.get_by_label('Amount').fill('6000')
        form.get_by_label('Spent on').select_option(label='Vendor / supplies')
        form.get_by_label('Paid to').fill('Gupta Packaging')
        form.get_by_role('button', name='Staff / driver').click()
        form.get_by_label('Paid by').select_option(f'driver:{w["driver"].id}')
        # more than he holds: allowed — the rest is from his own pocket, and the business will owe it to him
        expect(form.get_by_text(re.compile('the rest is from their own pocket — after saving, you owe Santosh ₹1,000.00'))).to_be_visible()
        save = form.get_by_role('button', name='Save expense')
        expect(save).to_be_enabled()
        form.get_by_label('Amount').fill('1000')
        expect(form.get_by_text(re.compile('Santosh holds ₹5,000.00 from collections — this comes off it'))).to_be_visible()
        form.locator('input[type=file]').set_input_files(str(bill))
        expect(form.locator('.logo-preview img')).to_be_visible()                 # the photo, made small, is shown
        save.click()
        expect(form).to_have_count(0)
        row = page.locator('#main tr', has_text='Gupta Packaging')
        expect(row).to_contain_text('Santosh (driver)')
        expect(row).to_contain_text('1,000.00')
        self.assertEqual(holds(), Decimal('4000'))
        expense = Expense.objects.get(company=w['company'])
        self.assertTrue(expense.bill.startswith('data:image/jpeg;base64,'))
        row.get_by_role('button', name='See').click()
        photo = page.get_by_role('dialog', name=re.compile('^Bill'))
        expect(photo.locator('img')).to_be_visible()
        photo.get_by_role('button', name='Close').click()

        self.go(page, '/payments')
        staff_money = page.locator('section.card', has=page.get_by_role('heading', name='Money with staff'))
        line = staff_money.locator('tr', has_text='Santosh')
        expect(line).to_contain_text('₹4,000.00')
        expect(line).to_contain_text('₹1,000.00')                                  # bills he paid
        line.get_by_role('button', name='Take money').click()
        take = page.get_by_role('dialog', name=re.compile('^Money from Santosh'))
        amount = take.get_by_label('Amount you received')
        expect(amount).to_have_value('4000')                                       # all he holds, to start with
        amount.fill('2500')                                                        # part of it today
        expect(take.get_by_text(re.compile('₹1,500.00 stays with Santosh'))).to_be_visible()
        take.get_by_role('button', name=re.compile('^Received')).click()
        expect(take).to_have_count(0)
        expect(line).to_contain_text('₹1,500.00')
        self.assertEqual(holds(), Decimal('1500'))

        line.get_by_role('button', name='Statement').click()
        book = page.get_by_role('dialog', name=re.compile('money statement$'))
        expect(book.locator('tbody tr')).to_have_count(3)                         # received, paid out, handed over
        expect(book.locator('.stat', has_text='Holding at the end')).to_contain_text('₹1,500.00')
        book.locator('tr', has_text='Handed over to').get_by_role('button', name='Cancel').click()
        undo = page.get_by_role('dialog', name='Cancel this hand-over?')
        undo.get_by_role('button', name='Entered by mistake').click()
        undo.get_by_role('button', name='Cancel hand-over').click()
        expect(undo).to_have_count(0)
        expect(book.locator('.stat', has_text='Holding at the end')).to_contain_text('₹4,000.00')
        self.assertEqual(holds(), Decimal('4000'))
        book.get_by_role('button', name='Close').click()

        self.go(page, '/expenses')
        page.locator('#main tr', has_text='Gupta Packaging').get_by_role('button', name='Cancel').click()
        undo = page.get_by_role('dialog', name=re.compile('^Cancel EXP'))     # (a '/' in the pattern breaks the selector)
        undo.get_by_role('button', name='Entered twice').click()
        undo.get_by_role('button', name='Cancel expense').click()
        expect(page.locator('#main tr', has_text='Gupta Packaging')).to_contain_text('Cancelled: Entered twice')
        self.assertEqual(holds(), Decimal('5000'))                                 # all of it is his to hand over again

        # a ₹7,000 bill he paid, ₹2,000 of it from his own pocket: the owner owes him and pays him back
        diesel = ExpenseCategory.objects.get(company=w['company'], name='Diesel / fuel')
        ledger.record_expense(w['owner'], timezone.localdate(), Decimal('7000'), diesel, 'HP petrol pump', 'staff',
                              holder=f'driver:{w["driver"].id}')
        self.go(page, '/payments')
        line = staff_money.locator('tr', has_text='Santosh')
        expect(line).to_contain_text('You owe ₹2,000.00')
        line.get_by_role('button', name='Pay back').click()
        back = page.get_by_role('dialog', name=re.compile('^Pay back Santosh'))
        expect(back.get_by_label('Amount you gave them')).to_have_value('2000')
        back.get_by_role('button', name=re.compile('^Paid')).click()
        expect(back).to_have_count(0)
        expect(staff_money.get_by_text('Nothing pending')).to_be_visible()
        self.assertEqual(holds(), Decimal('0'))
        self.no_problems()

    def test_every_page_on_laptop_and_tablet(self):
        from apps.ledger import services as ledger
        from apps.sales import services as sales
        from apps.sales.models import SalesOrder
        w = self.w
        order = sales.save_order(w['staff'], {'customer': w['customer'], 'required_date': timezone.localdate(),
                                              'delivery_type': SalesOrder.DELIVERY, 'remarks': '', 'cans_returned': 0,
                                              'lines': [{'product': w['plain'], 'quantity': Decimal('15'), 'rate': Decimal('180')}]})
        sales.issue_invoice(w['staff'], order)
        ledger.record_payment(w['staff'], w['customer'], Decimal('500'), 'upi', f'user:{w["staff"].id}', order=order)
        from apps.logistics import services as logistics
        going = sales.save_order(w['staff'], {'customer': w['customer'], 'required_date': timezone.localdate(),
                                              'delivery_type': SalesOrder.DELIVERY, 'remarks': '', 'cans_returned': 0,
                                              'lines': [{'product': w['choco'], 'quantity': Decimal('10'), 'rate': Decimal('240')}]})
        trip = logistics.dispatch_orders(w['staff'], [going], w['driver'])
        ledger.ensure_categories(w['company'])                                      # the expense book with entries
        from apps.ledger.models import ExpenseCategory
        tea = ExpenseCategory.objects.get(company=w['company'], name='Tea & small expenses')
        ledger.record_expense(w['owner'], timezone.localdate(), Decimal('800'), tea, 'Tea stall', 'staff',
                              holder=f'user:{w["staff"].id}')                      # ₹300 more than Ravi's ₹500: owed
        reports = ['daily-sales', 'sales-by-customer', 'sales-by-product', 'delivery-status', 'payments', 'cans',
                   'pending-payments', 'dues', 'cancelled-invoices']
        shared = ['/', '/orders/new', '/orders', f'/orders/{order.id}', f'/orders/{order.id}/edit', '/dispatch', '/customers',
                  '/customers/new', f'/customers/{w["customer"].id}', f'/dispatch/trips/{trip.id}', '/payments'] + [
                      f'/reports?r={r}' for r in reports]
        owner_only = ['/products', '/fleet', '/settings', '/expenses', '/reports?r=expense-register',
                      '/reports?r=expenses-by-category']
        for who, paths in (('owner', shared + owner_only), ('counter', shared[:-1])):
            for size, touch in ((LAPTOP, False), (TABLET_LANDSCAPE, True), (TABLET_PORTRAIT, True)):
                page = self.open(size, touch)
                self.sign_in(page, who)
                for path in paths:
                    with self.subTest(who=who, size=size, path=path):
                        self.go(page, path)
                        expect(page.locator('.banner-title').first).to_be_visible()
                        page.wait_for_load_state('networkidle')
                        expect(page.locator('.alert-error')).to_have_count(0)
                        overflow = page.evaluate('document.documentElement.scrollWidth - window.innerWidth')
                        self.assertLessEqual(overflow, 1, f'{path} scrolls sideways at {size}')
        self.no_problems()
