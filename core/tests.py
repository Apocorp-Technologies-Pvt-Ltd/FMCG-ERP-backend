from datetime import date
from decimal import Decimal as D

from django.test import SimpleTestCase

from apps.sales.calc import BadFreight, DiscountTooBig, LineIn, compute
from core.gst import gstin_problem
from core.money import amount_in_words, number_in_words
from core.numbering import fy_label


class MoneyWords(SimpleTestCase):
    def test_words(self):
        self.assertEqual(number_in_words(0), 'Zero')
        self.assertEqual(number_in_words(15), 'Fifteen')
        self.assertEqual(number_in_words(100), 'One Hundred')
        self.assertEqual(number_in_words(12345678), 'One Crore Twenty Three Lakh Forty Five Thousand Six Hundred Seventy Eight')
        self.assertEqual(amount_in_words(D('1250.50')), 'Rupees One Thousand Two Hundred Fifty and Fifty Paise Only')
        self.assertEqual(amount_in_words(D('1050')), 'Rupees One Thousand Fifty Only')


class FinancialYear(SimpleTestCase):
    def test_april_start(self):
        self.assertEqual(fy_label(date(2026, 11, 25)), '26-27')
        self.assertEqual(fy_label(date(2027, 3, 31)), '26-27')
        self.assertEqual(fy_label(date(2027, 4, 1)), '27-28')
        self.assertEqual(fy_label(date(2099, 12, 1)), '99-00')

    def test_january_start(self):
        self.assertEqual(fy_label(date(2026, 11, 25), 1), '2026')


class Gstin(SimpleTestCase):
    def test_checks(self):
        self.assertIsNone(gstin_problem('27AAPFU0939F1ZV'))
        self.assertIn('last character', gstin_problem('27AAPFU0939F1ZX'))
        self.assertIn('15 characters', gstin_problem('27AAPFU0939F1Z'))
        self.assertIn('state code', gstin_problem('99AAPFU0939F1ZV'))
        self.assertIn('format', gstin_problem('27aapfu0939f1zv'))


class Totals(SimpleTestCase):
    def test_plain_round_off(self):
        result = compute([LineIn(D('3'), D('33.33'))])
        self.assertEqual(result['subtotal'], D('99.99'))
        self.assertEqual(result['total'], D('100.00'))
        self.assertEqual(result['round_off'], D('0.01'))
        self.assertEqual(result['tax_total'], D('0'))

    def test_discount_shared_by_amount(self):
        result = compute([LineIn(D('1'), D('100')), LineIn(D('1'), D('200'))], discount=D('30'))
        self.assertEqual([l['discount_share'] for l in result['lines']], [D('10.00'), D('20.00')])
        self.assertEqual(result['total'], D('270.00'))

    def test_discount_rounding_paise_go_to_biggest_line(self):
        result = compute([LineIn(D('1'), D('100')), LineIn(D('1'), D('100')), LineIn(D('1'), D('100.01'))], discount=D('10'))
        self.assertEqual(sum(l['discount_share'] for l in result['lines']), D('10.00'))

    def test_intra_state_gst(self):
        result = compute([LineIn(D('5'), D('200'), D('5'))], with_gst=True, intra_state=True)
        self.assertEqual((result['cgst'], result['sgst'], result['igst']), (D('25.00'), D('25.00'), D('0')))
        self.assertEqual(result['total'], D('1050.00'))

    def test_inter_state_gst(self):
        result = compute([LineIn(D('5'), D('200'), D('5'))], with_gst=True, intra_state=False)
        self.assertEqual((result['cgst'], result['igst']), (D('0'), D('50.00')))

    def test_discount_too_big(self):
        with self.assertRaises(DiscountTooBig):
            compute([LineIn(D('1'), D('100'))], discount=D('101'))

    def test_freight_added_to_the_bill(self):
        result = compute([LineIn(D('1'), D('100')), LineIn(D('1'), D('200'))], discount=D('30'), freight=D('50'))
        self.assertEqual((result['freight'], result['taxable_value'], result['total']), (D('50.00'), D('320.00'), D('320.00')))
        self.assertEqual([l['freight_share'] for l in result['lines']], [D('16.67'), D('33.33')])   # by value after discount

    def test_freight_is_taxed_with_the_goods(self):
        result = compute([LineIn(D('5'), D('200'), D('5'))], with_gst=True, intra_state=True, freight=D('100'))
        self.assertEqual((result['taxable_value'], result['cgst'], result['sgst'], result['total']),
                         (D('1100.00'), D('27.50'), D('27.50'), D('1155.00')))

    def test_freight_with_mixed_gst_rates_is_shared_by_value(self):
        result = compute([LineIn(D('1'), D('1000'), D('5')), LineIn(D('1'), D('500'), D('18'))], with_gst=True,
                         intra_state=False, freight=D('150'))
        self.assertEqual([l['freight_share'] for l in result['lines']], [D('100.00'), D('50.00')])
        self.assertEqual((result['igst'], result['total']), (D('154.00'), D('1804.00')))   # 5 % of 1,100 + 18 % of 550

    def test_freight_after_a_full_discount_and_no_negative_freight(self):
        result = compute([LineIn(D('1'), D('100')), LineIn(D('1'), D('300'))], discount=D('400'), freight=D('40'))
        self.assertEqual([l['freight_share'] for l in result['lines']], [D('10.00'), D('30.00')])
        self.assertEqual(result['total'], D('40.00'))
        with self.assertRaises(BadFreight):
            compute([LineIn(D('1'), D('100'))], freight=D('-1'))
