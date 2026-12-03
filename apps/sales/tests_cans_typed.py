# Full cans typed by the counter (client meeting, 1 Dec): the number of full cans going out starts at what the items
# need and can be changed with − / +. The deposit follows the typed number; a typed number is kept when the items do
# not change, and every typed number that differs from what the items need is in the activity log.
from decimal import Decimal as D

from core.models import AuditLog
from core.testing import Base

# the Base order: Chocolate 3 L (1 can) + Plain 5 L (1 can) = 2 cans → ₹100 deposit at ₹50 a can


class TypedCans(Base):
    def patch(self, order, **body):
        response = self.client.patch(f'/api/orders/{order["id"]}/', body, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        return response.data

    def test_typed_full_cans_set_the_deposit(self):
        order = self.new_order(cans_out=3)
        self.assertEqual((order['cans_out'], D(order['deposit']), D(str(order['due']))), (3, D('150'), D('1650')))
        log = AuditLog.objects.get(action='cans_set_by_hand')
        self.assertEqual((log.label, log.detail), (order['number'], {'worked_out': 2, 'typed': 3}))

        order = self.patch(order, remarks='Call first')                       # items unchanged: the typed 3 stays
        self.assertEqual((order['cans_out'], D(order['deposit'])), (3, D('150')))
        order = self.patch(order, cans_out=0)                                 # none out: no deposit
        self.assertEqual((order['cans_out'], D(order['deposit'])), (0, D('0')))
        order = self.patch(order, lines=[{'product': self.plain.id, 'quantity': '20', 'rate': '180'}])
        self.assertEqual(order['cans_out'], 2)                                # new items, no number typed: worked out
        self.assertEqual(AuditLog.objects.filter(action='cans_set_by_hand').count(), 2)

    def test_worked_out_when_not_typed_and_limits(self):
        order = self.new_order()
        self.assertEqual((order['cans_out'], D(order['deposit'])), (2, D('100')))
        self.assertFalse(AuditLog.objects.filter(action='cans_set_by_hand').exists())
        self.login(self.staff)
        too_many = self.client.post('/api/orders/', {'customer': self.customer.id, 'cans_out': 1001,
                                                     'lines': [{'product': self.plain.id, 'quantity': '10', 'rate': '180'}]},
                                    format='json')
        self.assertEqual(too_many.status_code, 400)

    def test_counted_cans_cannot_be_typed_again(self):
        order = self.new_order(delivery_type='pickup', cans_out=3)
        self.client.post(f'/api/orders/{order["id"]}/collect/', {'received_by': 'Rohit'}, format='json')
        self.login(self.owner)
        refused = self.client.patch(f'/api/orders/{order["id"]}/', {'cans_out': 1}, format='json')
        self.assertEqual(refused.status_code, 400)                            # delivered: the cans are counted
        cans = self.client.get(f'/api/customers/{self.customer.id}/cans/').data
        self.assertEqual((cans['cans'], D(str(cans['deposit']))), (3, D('150')))
