# The Django admin: sign-in with company code (same lock-out as the app), who may enter, view-only records, logins,
# companies on / off, and that the admin is off unless ADMIN_URL is set.
import os
from importlib import reload
from io import StringIO
from unittest import mock

from django.contrib.auth.models import Permission
from django.core.cache import cache
from django.core.management import call_command
from django.test import override_settings
from django.urls import clear_url_caches

import config.urls
from apps.accounts.models import PLATFORM_CODE, Company, User
from apps.ledger.models import Payment
from apps.sales.models import Invoice
from core.testing import PASSWORD, Base

ADMIN_PASSWORD = 'Admin#Strong2026'


def reload_urls():
    reload(config.urls)
    clear_url_caches()


@override_settings(ADMIN_URL='admin/')
class AdminSite(Base):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()          # switches ADMIN_URL on, then the URLs are rebuilt with the admin in them
        reload_urls()

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        reload_urls()

    def setUp(self):
        cache.clear()

    def make_superadmin(self, username='Furqan', password=ADMIN_PASSWORD):
        with mock.patch.dict(os.environ, {'SUPERADMIN_PASSWORD': password}):
            call_command('create_superadmin', username=username, full_name='Furqan', stdout=StringIO())
        return User.objects.get(company__code=PLATFORM_CODE, username=username.lower())

    def sign_in(self, code, username, password):
        return self.client.post('/admin/login/', {'company_code': code, 'username': username, 'password': password,
                                                  'next': '/admin/'})

    def test_superadmin_signs_in_with_company_code(self):
        admin_user = self.make_superadmin()
        self.assertTrue(admin_user.is_superuser and admin_user.is_staff and admin_user.is_owner)
        self.assertEqual(admin_user.company.code, PLATFORM_CODE)               # never inside a client's company
        page = self.client.get('/admin/login/')
        self.assertContains(page, 'Company code')
        self.assertNotContains(page, PLATFORM_CODE)                            # the public page gives nothing away
        self.assertEqual(self.sign_in(' APOCORP ', 'Furqan', ADMIN_PASSWORD).status_code, 302)
        self.assertContains(self.client.get('/admin/'), 'Companies, logins and records')

    def test_running_the_command_again_resets_the_password(self):
        self.make_superadmin()
        self.make_superadmin(password='Another#Strong2026')
        self.assertContains(self.sign_in(PLATFORM_CODE, 'furqan', ADMIN_PASSWORD), 'is wrong')
        self.assertEqual(self.sign_in(PLATFORM_CODE, 'furqan', 'Another#Strong2026').status_code, 302)
        with mock.patch.dict(os.environ, {'SUPERADMIN_PASSWORD': '12345678'}):            # weak passwords refused
            with self.assertRaisesMessage(Exception, 'Password not accepted'):
                call_command('create_superadmin', username='weak', stdout=StringIO())

    def test_owner_and_counter_staff_cannot_enter_the_admin(self):
        for user in ('owner', 'counter'):
            response = self.sign_in('acme', user, PASSWORD)
            self.assertContains(response, 'no access to the admin site')
            self.assertNotIn('_auth_user_id', self.client.session)

    def test_wrong_passwords_lock_the_admin_sign_in_like_the_app(self):
        self.make_superadmin()
        for _ in range(5):
            self.assertContains(self.sign_in(PLATFORM_CODE, 'furqan', 'wrong-password'), 'is wrong')
        self.assertContains(self.sign_in(PLATFORM_CODE, 'furqan', ADMIN_PASSWORD), 'Too many wrong passwords')
        self.make_superadmin()                                                    # running the command unlocks
        self.assertEqual(self.sign_in(PLATFORM_CODE, 'furqan', ADMIN_PASSWORD).status_code, 302)

    def test_orders_invoices_and_money_are_view_only(self):
        order = self.new_order(issue_invoice=True)
        self.client.post('/api/payments/', {'order': order['id'], 'amount': '100', 'mode': 'cash',
                                            'received_by': f'user:{self.staff.id}'}, format='json')
        self.client.force_login(self.make_superadmin())
        invoice = Invoice.objects.get(order_id=order['id'])
        payment = Payment.objects.get(order_id=order['id'])
        for base in (f'/admin/sales/invoice/{invoice.id}/', f'/admin/ledger/payment/{payment.id}/',
                     f'/admin/sales/salesorder/{order["id"]}/'):
            page = self.client.get(base + 'change/')
            self.assertEqual(page.status_code, 200, base)
            self.assertNotContains(page, 'name="_save"')                           # no Save button: view only
            self.assertEqual(self.client.post(base + 'change/', {}).status_code, 403, base)
            self.assertEqual(self.client.get(base + 'delete/').status_code, 403, base)
        self.assertEqual(self.client.get('/admin/sales/invoice/add/').status_code, 403)
        self.assertContains(self.client.get('/admin/sales/invoice/'), invoice.number)

    def test_add_a_login_for_a_company(self):
        self.client.force_login(self.make_superadmin())
        form = {'company': self.company.id, 'username': ' Shop.Boy ', 'full_name': 'Raju', 'mobile': '', 'role': 'staff',
                'password1': 'Counter#Strong26', 'password2': 'Counter#Strong26', '_save': 'Save'}
        self.assertEqual(self.client.post('/admin/accounts/user/add/', form).status_code, 302)
        user = User.objects.get(company=self.company, username='shop.boy')
        self.assertEqual((user.role, user.is_staff, user.is_superuser), ('staff', False, False))
        login = self.client.post('/api/auth/login/', {'company_code': 'acme', 'username': 'shop.boy',
                                                      'password': 'Counter#Strong26'}, format='json')
        self.assertEqual(login.status_code, 200)                                  # works in the app at once
        again = self.client.post('/admin/accounts/user/add/', form)
        self.assertEqual(again.status_code, 200)                                  # same username, same company: refused
        self.assertEqual(User.objects.filter(username='shop.boy').count(), 1)
        other = {**form, 'company': self.other.id, 'username': 'counter'}         # "counter" is free in the other company
        self.assertEqual(self.client.post('/admin/accounts/user/add/', other).status_code, 302)
        bad = {**form, 'username': 'has space'}
        self.assertContains(self.client.post('/admin/accounts/user/add/', bad), 'no spaces')

    def test_the_permission_list_in_the_admin_drives_the_app(self):
        from django.contrib.auth.models import Permission
        from core.permissions import perms_of
        self.client.force_login(self.make_superadmin())
        page = self.client.get(f'/admin/accounts/user/{self.staff.id}/change/')
        self.assertContains(page, 'What this login may do')
        self.assertContains(page, 'Can take new orders')
        self.assertNotContains(page, 'Can add session')                       # only this system's permissions
        chosen = Permission.objects.filter(content_type__app_label='sales', codename__in=['view_salesorder', 'add_salesorder'])
        form = {'username': 'counter', 'full_name': 'Ravi', 'mobile': '', 'role': 'staff', 'is_active': 'on',
                'user_permissions': [p.id for p in chosen], 'locked_until_0': '', 'locked_until_1': '', '_save': 'Save'}
        response = self.client.post(f'/admin/accounts/user/{self.staff.id}/change/', form)
        self.assertEqual(response.status_code, 302)
        staff = User.objects.get(pk=self.staff.pk)
        self.assertEqual(perms_of(staff), ['masters.view_customer', 'sales.view_salesorder', 'sales.add_salesorder'])   # needs added
        self.login(staff)
        body = {'customer': self.customer.id, 'lines': [{'product': self.plain.id, 'quantity': '10', 'rate': '180'}]}
        self.assertEqual(self.client.post('/api/orders/', body, format='json').status_code, 201)
        self.assertEqual(self.client.get('/api/reports/daily-sales/').status_code, 403)

    def test_unlock_action_and_no_deleting_logins(self):
        self.client.force_login(self.make_superadmin())
        User.objects.filter(pk=self.staff.pk).update(failed_logins=3, locked_until='2099-01-01T00:00:00Z')
        response = self.client.post('/admin/accounts/user/', {'action': 'unlock_logins', '_selected_action': [self.staff.id]})
        self.assertEqual(response.status_code, 302)
        self.staff.refresh_from_db()
        self.assertEqual((self.staff.failed_logins, self.staff.locked_until), (0, None))
        self.assertEqual(self.client.get(f'/admin/accounts/user/{self.staff.id}/delete/').status_code, 403)

    def test_switching_a_company_off_stops_its_logins(self):
        admin_user = self.make_superadmin()
        self.client.force_login(admin_user)
        no_subscription = {'subscription-TOTAL_FORMS': '0', 'subscription-INITIAL_FORMS': '0',
                           'subscription-MIN_NUM_FORMS': '0', 'subscription-MAX_NUM_FORMS': '1'}
        response = self.client.post(f'/admin/accounts/company/{self.company.id}/change/',
                                    {'name': 'Acme Mixes', 'address': 'Andheri East, Mumbai', '_save': 'Save', **no_subscription})
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Company.objects.get(pk=self.company.pk).is_active)
        login = self.client.post('/api/auth/login/', {'company_code': 'acme', 'username': 'owner', 'password': PASSWORD}, format='json')
        self.assertNotEqual(login.status_code, 200)
        platform = admin_user.company                                             # the administrators' own company
        self.client.post(f'/admin/accounts/company/{platform.id}/change/', {'name': 'x', '_save': 'Save'})
        self.assertTrue(Company.objects.get(pk=platform.pk).is_active)            # cannot be switched off
        self.assertNotContains(self.client.get(f'/admin/accounts/company/{platform.id}/change/'), 'subscription-TOTAL_FORMS')

    def test_add_a_company_with_its_owner_and_plan(self):
        self.client.force_login(self.make_superadmin())
        self.assertEqual(self.client.get('/admin/accounts/company/add/').status_code, 200)
        form = {'code': ' Creamline ', 'name': 'Creamline Mixes', 'address': 'Pune', 'mobile': '', 'email': '',
                'owner_username': 'owner', 'owner_full_name': 'Neha', 'password1': PASSWORD, 'password2': PASSWORD,
                'subscription-TOTAL_FORMS': '1', 'subscription-INITIAL_FORMS': '0', 'subscription-MIN_NUM_FORMS': '0',
                'subscription-MAX_NUM_FORMS': '1', 'subscription-0-plan': 'standard', 'subscription-0-max_logins': '3',
                'subscription-0-status': 'trial', 'subscription-0-ends_on': '2099-12-31', 'subscription-0-grace_days': '7',
                'subscription-0-notes': '', '_save': 'Save'}
        response = self.client.post('/admin/accounts/company/add/', form)
        self.assertEqual(response.status_code, 302, response.content[:3000])
        company = Company.objects.get(code='creamline')
        owner = User.objects.get(company=company)
        self.assertEqual((owner.username, owner.role, owner.full_name), ('owner', 'owner', 'Neha'))
        sub = company.subscription
        self.assertEqual((sub.plan, sub.max_logins, sub.status, sub.module_keys()), ('standard', 3, 'trial', ['dispatch', 'reports', 'expenses']))
        login = self.client.post('/api/auth/login/', {'company_code': 'creamline', 'username': 'owner', 'password': PASSWORD},
                                 format='json')
        self.assertEqual(login.status_code, 200)                                  # the owner signs in to the app
        self.assertEqual((login.data['company']['plan']['state'], login.data['company']['plan']['plan']), ('trial', 'Standard'))
        listing = self.client.get('/admin/accounts/company/')
        self.assertContains(listing, 'Trial until 31 Dec 2099')
        self.assertContains(listing, '1 of 3')                                    # logins in use of allowed
        self.assertContains(self.client.get('/admin/accounts/subscription/'), 'Creamline Mixes')

        for code, problem in (('acme', 'already a company'), ('apocorp', 'kept for the system administrators'),
                              ('a b', '2 to 30 small letters')):
            again = self.client.post('/admin/accounts/company/add/', {**form, 'code': code})
            self.assertContains(again, problem)
        weak = self.client.post('/admin/accounts/company/add/', {**form, 'code': 'other2', 'password1': 'abc', 'password2': 'abc'})
        self.assertContains(weak, 'too short')
        self.assertFalse(Company.objects.filter(code='other2').exists())

    def test_the_admin_keeps_to_the_logins_the_plan_allows(self):
        from apps.accounts.models import Subscription
        self.client.force_login(self.make_superadmin())
        Subscription.objects.create(company=self.company, max_logins=2)          # owner + counter: all in use
        form = {'company': self.company.id, 'username': 'counter2', 'full_name': '', 'mobile': '', 'role': 'staff',
                'password1': PASSWORD, 'password2': PASSWORD, 'usable_password': 'true'}
        self.assertContains(self.client.post('/admin/accounts/user/add/', form), 'allows 2 active logins')
        self.assertFalse(User.objects.filter(username='counter2').exists())

    def test_admin_helper_without_superuser_rights(self):
        boss = self.make_superadmin()
        helper = User.objects.create_user(company=boss.company, username='helper', password=ADMIN_PASSWORD, is_staff=True)
        helper.user_permissions.add(Permission.objects.get(codename='view_invoice'))
        self.client.force_login(helper)
        self.assertEqual(self.client.get('/admin/sales/invoice/').status_code, 200)
        self.assertEqual(self.client.get('/admin/accounts/user/').status_code, 403)       # only what was given
        helper.user_permissions.add(*Permission.objects.filter(codename__in=['view_user', 'change_user']))
        page = self.client.get(f'/admin/accounts/user/{self.staff.id}/change/')
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, 'name="is_superuser"')                               # cannot hand out more power
        self.assertEqual(self.client.get(f'/admin/accounts/user/{boss.id}/password/').status_code, 403)

    def test_createsuperuser_puts_the_login_in_the_platform_company(self):
        user = User.objects.create_superuser('root', ADMIN_PASSWORD)
        self.assertEqual(user.company.code, PLATFORM_CODE)
        self.assertEqual(User.objects.get_by_natural_key('root'), user)     # even though "owner" repeats elsewhere

    def test_admin_is_off_without_admin_url(self):
        with self.settings(ADMIN_URL=''):
            reload_urls()
            self.assertEqual(self.client.get('/admin/login/').status_code, 404)
        reload_urls()
        self.assertEqual(self.client.get('/admin/login/').status_code, 200)


class LoginCommands(Base):
    """create_company and create_login: passwords asked hidden (or from a variable), checked like the app's."""

    def setUp(self):
        cache.clear()

    def app_login(self, code, username, password):
        return self.client.post('/api/auth/login/', {'company_code': code, 'username': username, 'password': password},
                                format='json')

    def test_create_company_with_owner(self):
        with mock.patch.dict(os.environ, {'OWNER_PASSWORD': 'Owner#Strong2026'}):
            call_command('create_company', code='Creamline', name='Creamline Mixes', stdout=StringIO())
        owner = User.objects.get(company__code='creamline', username='owner')
        self.assertTrue(owner.is_owner and not owner.is_staff and not owner.is_superuser)
        self.assertEqual(self.app_login('creamline', 'owner', 'Owner#Strong2026').status_code, 200)
        with mock.patch.dict(os.environ, {'OWNER_PASSWORD': 'password'}):
            with self.assertRaisesMessage(Exception, 'Password not accepted'):
                call_command('create_company', code='weakco', name='Weak', stdout=StringIO())
            with self.assertRaisesMessage(Exception, 'kept for the system administrators'):
                call_command('create_company', code=PLATFORM_CODE, name='x', stdout=StringIO())
        self.assertFalse(Company.objects.filter(code='weakco').exists())

    def test_create_login_and_reset_it(self):
        with mock.patch.dict(os.environ, {'LOGIN_PASSWORD': 'Counter#Strong26'}):
            call_command('create_login', company='acme', username='Counter2', full_name='Raju', stdout=StringIO())
        user = User.objects.get(company=self.company, username='counter2')
        self.assertEqual((user.role, user.full_name), ('staff', 'Raju'))
        self.assertEqual(self.app_login('acme', 'counter2', 'Counter#Strong26').status_code, 200)
        User.objects.filter(pk=user.pk).update(is_active=False, failed_logins=4)
        with mock.patch.dict(os.environ, {'LOGIN_PASSWORD': 'Another#Strong26'}):
            call_command('create_login', company='acme', username='counter2', stdout=StringIO())
        user.refresh_from_db()
        self.assertEqual((user.is_active, user.failed_logins, user.full_name), (True, 0, 'Raju'))
        self.assertEqual(self.app_login('acme', 'counter2', 'Another#Strong26').status_code, 200)
        with mock.patch.dict(os.environ, {'LOGIN_PASSWORD': 'Another#Strong26'}):
            with self.assertRaisesMessage(Exception, 'No company with the code'):
                call_command('create_login', company='nope', username='x1y', stdout=StringIO())
            with self.assertRaisesMessage(Exception, 'create_superadmin'):
                call_command('create_login', company=PLATFORM_CODE, username='sneaky', stdout=StringIO())
