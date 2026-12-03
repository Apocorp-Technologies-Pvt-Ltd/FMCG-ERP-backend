# Moves the employee switches of 26 Nov (User.rights) onto Django permissions (core/permissions.py PERMISSIONS), then
# removes the switches. Every existing counter-staff login keeps exactly what it could do: all counter work, minus any
# area the owner had switched off. Owners need no permissions (they can always do everything).
from django.db import migrations

REPORTS = ['reports.view_daily_sales', 'reports.view_sales_by_customer', 'reports.view_sales_by_product',
           'reports.view_delivery_status', 'reports.view_payments_report', 'reports.view_cans_report',
           'reports.view_pending_payments', 'reports.view_dues']
# what counter staff could do before (frozen here: a migration must not change when the code changes later)
STANDARD = ['masters.view_customer', 'masters.add_customer', 'masters.change_customer', 'sales.view_salesorder',
            'sales.add_salesorder', 'sales.change_salesorder', 'sales.change_rate', 'sales.give_discount',
            'sales.add_invoice', 'sales.print_invoice', 'logistics.view_dispatch', 'logistics.add_dispatch',
            'logistics.change_dispatch', 'ledger.add_payment', 'ledger.view_payment', 'reports.export_report',
            'reports.view_money_figures', *REPORTS]
# a switch that was off → the permissions it covered
SWITCHED_OFF = {
    'take_orders': ['sales.add_salesorder', 'sales.change_salesorder', 'sales.add_invoice'],
    'change_rates': ['sales.change_rate'],
    'give_discount': ['sales.give_discount'],
    'record_payments': ['ledger.add_payment'],
    'dispatch': ['logistics.view_dispatch', 'logistics.add_dispatch', 'logistics.change_dispatch'],
    'edit_customers': ['masters.add_customer', 'masters.change_customer'],
    'see_figures': ['ledger.view_payment', 'reports.export_report', 'reports.view_money_figures', *REPORTS],
}


def forwards(apps, schema_editor):
    # the new permissions are normally made after all migrations; this one needs them now
    from django.contrib.auth.management import create_permissions
    for app_config in apps.get_app_configs():
        app_config.models_module = True
        create_permissions(app_config, apps=apps, verbosity=0)
        app_config.models_module = None
    User = apps.get_model('accounts', 'User')
    Permission = apps.get_model('auth', 'Permission')
    rows = {f'{p.content_type.app_label}.{p.codename}': p for p in Permission.objects.select_related('content_type')}
    for user in User.objects.filter(role='staff'):
        rights = user.rights or {}
        perms = set(STANDARD)
        for switch, covered in SWITCHED_OFF.items():
            if rights.get(switch, True) is False:
                perms -= set(covered)
        user.user_permissions.add(*[rows[p] for p in sorted(perms) if p in rows])


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0004_employee_rights'),
        ('auth', '0012_alter_user_first_name_max_length'),
        ('contenttypes', '0002_remove_content_type_name'),
        ('masters', '0003_permissions'),
        ('sales', '0004_permissions'),
        ('ledger', '0003_permissions'),
        ('logistics', '0003_admin_names'),
        ('reports', '0001_permissions'),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
        migrations.RemoveField(model_name='user', name='rights'),
    ]
