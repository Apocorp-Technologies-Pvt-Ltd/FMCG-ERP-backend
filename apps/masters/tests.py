from apps.masters.models import Customer
from core.testing import Base


class Customers(Base):
    def create(self, **body):
        self.login(self.staff)
        data = {'name': 'Brew & Bean', 'mobile': '+91 98200-11002', 'billing_address': 'Bandra West', **body}
        return self.client.post('/api/customers/', data, format='json')

    def test_create_gives_code_and_default_drop_location(self):
        response = self.create()
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['code'], 'CUST-0002')            # CUST-0001 is already taken
        self.assertEqual(response.data['mobile'], '9820011002')
        self.assertEqual(len(response.data['addresses']), 1)
        self.assertTrue(response.data['addresses'][0]['is_default'])
        self.assertEqual(response.data['addresses'][0]['address'], 'Bandra West')

    def test_mobile_must_be_unique(self):
        response = self.create(mobile='9820011001')
        self.assertEqual(response.status_code, 400)
        self.assertIn('Sharma Cafe', response.data['detail'])
        self.assertEqual(self.create(mobile='12345').status_code, 400)

    def test_gstin_checked_and_state_taken_from_it(self):
        self.assertEqual(self.create(gstin='27AAPFU0939F1ZX').status_code, 400)
        response = self.create(gstin='29aagcb7383j1z4')
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual((response.data['gstin'], response.data['state_code']), ('29AAGCB7383J1Z4', '29'))

    def test_one_default_drop_location(self):
        response = self.create(addresses=[{'label': 'A', 'address': 'One'}, {'label': 'B', 'address': 'Two', 'is_default': True}])
        self.assertEqual([a['is_default'] for a in response.data['addresses']], [True, False])   # default listed first
        self.assertEqual(response.data['addresses'][0]['label'], 'B')

    def test_cannot_take_over_another_customers_drop_location(self):
        response = self.create()
        response = self.client.patch(f'/api/customers/{response.data["id"]}/',
                                     {'addresses': [{'id': self.address.id, 'address': 'Hijack'}]}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_only_owner_switches_customers_off(self):
        self.login(self.staff)
        self.assertEqual(self.client.patch(f'/api/customers/{self.customer.id}/', {'is_active': False}, format='json').status_code, 400)
        self.login(self.owner)
        self.assertEqual(self.client.patch(f'/api/customers/{self.customer.id}/', {'is_active': False}, format='json').status_code, 200)

    def test_search_by_name_or_mobile(self):
        self.login(self.staff)
        self.assertEqual(self.client.get('/api/customers/?search=11001').data['count'], 1)
        self.assertEqual(self.client.get('/api/customers/?search=sharma').data['count'], 1)
        self.assertEqual(self.client.get('/api/customers/?search=zzz').data['count'], 0)

    def test_no_delete(self):
        self.login(self.owner)
        self.assertEqual(self.client.delete(f'/api/customers/{self.customer.id}/').status_code, 405)
        self.assertTrue(Customer.objects.filter(pk=self.customer.pk).exists())


class Products(Base):
    def test_only_owner_adds_products(self):
        self.login(self.staff)
        body = {'name': 'Mango', 'unit': 'L', 'default_rate': '235'}
        self.assertEqual(self.client.post('/api/products/', body, format='json').status_code, 403)
        self.login(self.owner)
        response = self.client.post('/api/products/', body, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['code'], 'P-003')       # P-001 and P-002 are already taken
        self.assertEqual(self.client.post('/api/products/', {**body, 'name': 'mango'}, format='json').status_code, 400)

    def test_gst_on_needs_hsn(self):
        self.gst_on()
        response = self.client.post('/api/products/', {'name': 'Pista', 'unit': 'L', 'default_rate': '260'}, format='json')
        self.assertEqual(response.status_code, 400)
        ok = self.client.post('/api/products/', {'name': 'Pista', 'unit': 'L', 'default_rate': '260', 'hsn': '2106',
                                                 'gst_rate': '5'}, format='json')
        self.assertEqual(ok.status_code, 201, ok.data)

    def test_rate_and_hsn_rules(self):
        self.login(self.owner)
        self.assertEqual(self.client.post('/api/products/', {'name': 'X', 'unit': 'L', 'default_rate': '0'}, format='json').status_code, 400)
        self.assertEqual(self.client.post('/api/products/', {'name': 'Y', 'unit': 'L', 'default_rate': '9', 'hsn': '12'}, format='json').status_code, 400)


class CustomerRates(Base):
    def test_owner_sets_rates_staff_reads(self):
        self.login(self.staff)
        url = f'/api/customers/{self.customer.id}/rates/'
        self.assertEqual(self.client.post(url, [{'product': self.plain.id, 'rate': '170'}], format='json').status_code, 403)
        self.login(self.owner)
        self.assertEqual(self.client.post(url, [{'product': self.plain.id, 'rate': '170'}], format='json').status_code, 200)
        rates = {r['product_name']: r['rate'] for r in self.client.get(url).data}
        self.assertEqual(str(rates['Plain Mix']), '170.00')
        self.assertIsNone(rates['Chocolate'])
