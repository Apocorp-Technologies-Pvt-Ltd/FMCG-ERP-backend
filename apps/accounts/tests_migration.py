# The move from the 26 Nov employee switches (User.rights) to permissions: existing counter-staff logins keep exactly
# what they could do, minus any area the owner had switched off. Runs the real migration on a test database.
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

BEFORE = [('accounts', '0004_employee_rights')]


class RightsBecomePermissions(TransactionTestCase):
    def migrate(self, targets):
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(targets)
        return executor.loader.project_state(targets).apps

    def test_switches_carry_over(self):
        old = self.migrate(BEFORE)
        Company, User = old.get_model('accounts', 'Company'), old.get_model('accounts', 'User')
        company = Company.objects.create(code='mig', name='Migration Co')
        User.objects.create(company=company, username='owner', role='owner', password='x')
        User.objects.create(company=company, username='plain', role='staff', password='x')
        User.objects.create(company=company, username='limited', role='staff', password='x',
                            rights={'dispatch': False, 'see_figures': False, 'change_rates': False})

        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        self.migrate(executor.loader.graph.leaf_nodes())

        from apps.accounts.models import User as NewUser
        from core.permissions import PRESET_PERMS, perms_of
        plain = NewUser.objects.get(username='plain', company__code='mig')
        limited = NewUser.objects.get(username='limited', company__code='mig')
        self.assertEqual(sorted(perms_of(plain)), PRESET_PERMS['standard'])          # as before: all counter work
        mine = set(perms_of(limited))
        self.assertNotIn('logistics.view_dispatch', mine)
        self.assertNotIn('reports.view_daily_sales', mine)
        self.assertNotIn('sales.change_rate', mine)
        self.assertIn('sales.add_salesorder', mine)
        self.assertIn('ledger.add_payment', mine)
        self.assertFalse(NewUser.objects.get(username='owner', company__code='mig').user_permissions.exists())
