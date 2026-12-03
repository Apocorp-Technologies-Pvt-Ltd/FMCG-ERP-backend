# core/testing.py — shared set-up for the automated tests: two companies, an owner and a counter-staff login,
# products, a customer with a drop location, a driver and a vehicle. Requests use real sign-in tokens.
from decimal import Decimal

from django.utils import timezone
from rest_framework.test import APITestCase

from apps.accounts.models import Company, User
from apps.masters.models import Customer, DeliveryAddress, Driver, Product, Vehicle
from core.auth import issue_tokens
from core.numbering import fy_label
from core.permissions import OWNER, PRESET_PERMS, STAFF, set_perms

PASSWORD = 'Strong#Pass44'


class Base(APITestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = Company.objects.create(code='acme', name='Acme Mixes', address='Andheri East, Mumbai',
                                             mobile='9876500000', gstin='27AAPFU0939F1ZV', state_code='27')
        cls.owner = User.objects.create_user(company=cls.company, username='owner', password=PASSWORD, role=OWNER, full_name='Asha')
        cls.staff = User.objects.create_user(company=cls.company, username='counter', password=PASSWORD, role=STAFF, full_name='Ravi')
        set_perms(cls.staff, PRESET_PERMS['standard'])       # all counter work, as before the permission lists
        cls.plain = Product.objects.create(company=cls.company, code='P-001', name='Plain Mix', kind='plain', unit='L',
                                           default_rate=Decimal('180'), hsn='2106', gst_rate=Decimal('5'))
        cls.choco = Product.objects.create(company=cls.company, code='P-002', name='Chocolate', unit='L',
                                           default_rate=Decimal('240'), hsn='2106', gst_rate=Decimal('5'))
        cls.customer = Customer.objects.create(company=cls.company, code='CUST-0001', name='Sharma Cafe', mobile='9820011001',
                                               billing_address='Malad West, Mumbai')
        cls.address = DeliveryAddress.objects.create(customer=cls.customer, address='Shop 4, Malad West', landmark='Opp. station',
                                                     area='North zone', receiver_name='Rohit', receiver_mobile='9820011009',
                                                     is_default=True)
        cls.driver = Driver.objects.create(company=cls.company, name='Santosh', mobile='9930033001')
        cls.vehicle = Vehicle.objects.create(company=cls.company, number='MH02EX4412')

        cls.other = Company.objects.create(code='other', name='Other Co')
        cls.other_owner = User.objects.create_user(company=cls.other, username='owner', password=PASSWORD, role=OWNER)
        cls.other_product = Product.objects.create(company=cls.other, code='P-001', name='Their Mix', unit='L', default_rate=Decimal('99'))
        cls.other_customer = Customer.objects.create(company=cls.other, code='CUST-0001', name='Their Cafe', mobile='9000000001',
                                                     billing_address='Pune')

    def login(self, user):
        self.client.credentials(HTTP_AUTHORIZATION='Bearer ' + issue_tokens(user)['access'])

    def fy(self):
        return fy_label(timezone.localdate(), 4)

    def new_order(self, lines=None, user=None, **extra):
        """Creates an order through the API and returns its JSON."""
        self.login(user or self.staff)
        body = {'customer': self.customer.id,
                'lines': lines or [{'product': self.choco.id, 'quantity': '3', 'rate': '200'},
                                   {'product': self.plain.id, 'quantity': '5', 'rate': '180'}], **extra}
        response = self.client.post('/api/orders/', body, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        return response.data

    def gst_on(self):
        self.login(self.owner)
        response = self.client.post('/api/settings/gst/', {'enabled': True}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
