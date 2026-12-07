# core/permissions.py — who may do what.
#
# Owner        everything, always (settings, GST switch, users and their permissions, activity log are owner-only).
# Counter staff exactly the permissions the owner gives them, one by one — like Django's "user permissions" list, and
#               stored there (auth.Permission on the login), so the Django admin shows and edits the very same list.
#
# PERMISSIONS is the list the app checks; each entry says what it covers in plain words and which other permissions it
# needs (taking orders needs seeing customers, and so on — they are added by themselves). The server checks every
# permission on every request; the screens only hide what the server would refuse anyway.
#
# On top, the company's subscription (core/plans.py): a permission of a module the plan does not include is off for
# everyone, the owner too (PERM_MODULE); a view-only company can open and print but not change anything; and every
# request must be for the signed-in user's own company (request.tenant, core/tenant.py).
from django.db.models import Q
from rest_framework import status
from rest_framework.exceptions import APIException
from rest_framework.permissions import SAFE_METHODS, BasePermission

from core import plans

OWNER = 'owner'
STAFF = 'staff'

#  permission                               area                   thing             what the owner reads                                       "not allowed to …"            needs
PERMISSIONS = [
    ('masters.view_customer',               'Customers',           'customer',       'Can see customers (search, details, cans and dues)',    'see customers',               []),
    ('masters.add_customer',                'Customers',           'customer',       'Can add customers',                                     'add customers',               ['masters.view_customer']),
    ('masters.change_customer',             'Customers',           'customer',       'Can change customers and their drop locations',         'change customers',            ['masters.view_customer']),
    ('masters.switch_customer',             'Customers',           'customer',       'Can switch customers on and off',                       'switch customers on or off',  ['masters.change_customer']),
    ('masters.change_customerrate',         'Customers',           'special rate',   'Can set special rates for a customer',                  'set special rates',           ['masters.view_customer']),
    ('masters.change_credit_limit',         'Customers',           'customer',       "Can set customers' credit limits",                      'set credit limits',           ['masters.change_customer']),
    ('masters.view_product',                'Products',            'product',        'Can see the Products & rates page',                     'see the products page',       []),
    ('masters.add_product',                 'Products',            'product',        'Can add products',                                      'add products',                ['masters.view_product']),
    ('masters.change_product',              'Products',            'product',        'Can change products and default rates',                 'change products or rates',    ['masters.view_product']),
    ('masters.view_driver',                 'Drivers & vehicles',  'driver',         'Can see the Drivers & vehicles page',                   'see drivers and vehicles',    []),
    ('masters.change_driver',               'Drivers & vehicles',  'driver',         'Can add and change drivers',                            'add or change drivers',       ['masters.view_driver']),
    ('masters.change_vehicle',              'Drivers & vehicles',  'vehicle',        'Can add and change vehicles',                           'add or change vehicles',      ['masters.view_driver']),
    ('sales.view_salesorder',               'Orders',              'order',          'Can see orders (the Orders list and order pages)',      'see orders',                  ['masters.view_customer']),
    ('sales.add_salesorder',                'Orders',              'order',          'Can take new orders',                                   'take new orders',             ['sales.view_salesorder']),
    ('sales.change_salesorder',             'Orders',              'order',          'Can change orders before the invoice is made',          'change orders',               ['sales.view_salesorder']),
    ('sales.change_rate',                   'Orders',              'order',          'Can type a rate other than the usual rate',             'change rates on an order',    ['sales.view_salesorder']),
    ('sales.give_discount',                 'Orders',              'order',          'Can give a discount',                                   'give a discount',             ['sales.view_salesorder']),
    ('sales.backdate_salesorder',           'Orders',              'order',          'Can enter or change the order date (back-date)',        'enter an order for another date', ['sales.view_salesorder']),
    ('sales.change_dispatched_salesorder',  'Orders',              'order',          'Can change the items of a dispatched order',            'change a dispatched order',   ['sales.change_salesorder']),
    ('sales.cancel_salesorder',             'Orders',              'order',          'Can cancel orders',                                     'cancel orders',               ['sales.view_salesorder']),
    ('sales.approve_credit',                'Orders',              'order',          "Can approve orders over a customer's credit limit",     'approve orders over the credit limit', ['sales.view_salesorder']),
    ('sales.add_invoice',                   'Invoices',            'invoice',        'Can make invoices',                                     'make invoices',               ['sales.view_salesorder']),
    ('sales.print_invoice',                 'Invoices',            'invoice',        'Can print and reprint invoices',                        'print invoices',              ['sales.view_salesorder']),
    ('sales.cancel_invoice',                'Invoices',            'invoice',        'Can cancel invoices',                                   'cancel invoices',             ['sales.view_salesorder']),
    ('logistics.view_dispatch',             'Dispatch & delivery', 'trip',           'Can see the dispatch desk, challans and trip sheets',   'see the dispatch desk',       ['sales.view_salesorder']),
    ('logistics.add_dispatch',              'Dispatch & delivery', 'trip',           'Can dispatch orders',                                   'dispatch orders',             ['logistics.view_dispatch']),
    ('logistics.change_dispatch',           'Dispatch & delivery', 'trip',           'Can record deliveries and customer pickups',            'record deliveries or pickups', ['logistics.view_dispatch']),
    ('ledger.add_payment',                  'Payments',            'payment',        'Can record payments received',                          'record payments',             ['sales.view_salesorder']),
    ('ledger.view_payment',                 'Payments',            'payment',        'Can see the Payments page (all money received)',        'see the payments list',       []),
    ('ledger.void_payment',                 'Payments',            'payment',        'Can cancel a payment entry',                            'cancel payment entries',      ['sales.view_salesorder']),
    ('ledger.hand_over_payment',            'Payments',            'payment',        'Can see money with staff and mark it received',         'take money hand-overs',       ['ledger.view_payment']),
    ('ledger.add_expense',                  'Expenses',            'expense',        'Can record expenses (paid from office cash, bank, UPI or by themselves)', 'record expenses', []),
    ('ledger.view_expense',                 'Expenses',            'expense',        'Can see all expenses (without it, only the ones they entered)', 'see all expenses', []),
    ('ledger.pay_from_others',              'Expenses',            'expense',        "Can record an expense paid by a driver or another person", 'record what someone else paid', ['ledger.add_expense']),
    ('ledger.void_expense',                 'Expenses',            'expense',        'Can cancel an expense entry (the money goes back)',     'cancel expense entries',      ['ledger.view_expense']),
    ('ledger.add_canentry',                 'Cans',                'cans & deposit', 'Can correct a customer\'s cans and deposit',            'correct cans and deposits',   ['masters.view_customer']),
    ('reports.view_daily_sales',            'Reports',             'report',         'Can see the Daily sales report',                        'see this report',             []),
    ('reports.view_sales_by_customer',      'Reports',             'report',         'Can see the Sales by customer report',                  'see this report',             []),
    ('reports.view_sales_by_product',       'Reports',             'report',         'Can see the Sales by product report',                   'see this report',             []),
    ('reports.view_delivery_status',        'Reports',             'report',         'Can see the Delivery status report',                    'see this report',             []),
    ('reports.view_payments_report',        'Reports',             'report',         'Can see the Payments received report',                  'see this report',             []),
    ('reports.view_cans_report',            'Reports',             'report',         'Can see the Cans with customers report',                'see this report',             []),
    ('reports.view_pending_payments',       'Reports',             'report',         'Can see the Pending payments report',                   'see this report',             []),
    ('reports.view_dues',                   'Reports',             'report',         'Can see the Customer dues report',                      'see this report',             []),
    ('reports.view_cancelled_invoices',     'Reports',             'report',         'Can see the Cancelled invoices report',                 'see this report',             []),
    ('reports.view_invoice_register',       'Reports',             'report',         'Can see the Invoice register',                          'see this report',             []),
    ('reports.view_challan_register',       'Reports',             'report',         'Can see the Delivery challan register',                 'see this report',             []),
    ('reports.view_pending_orders',         'Reports',             'report',         'Can see the Pending orders report',                     'see this report',             []),
    ('reports.view_price_lists',            'Reports',             'report',         'Can see the Customer price lists report',               'see this report',             []),
    ('reports.view_expenses',               'Reports',             'report',         'Can see the expense reports (register, by category)',   'see the expense reports',     []),
    ('reports.export_report',               'Reports',             'report',         'Can export reports to Excel and PDF',                   'export reports',              []),
    ('reports.view_money_figures',          'Home',                'figures',        'Can see money figures on Home (sales, money received today, customer dues)', 'see money figures', []),
    ('accounts.change_own_password',        'My account',          'password',       'Can change their own password',                         'change your own password',    []),
]
ALL_PERMS = [perm for perm, *_ in PERMISSIONS]
_INFO = {perm: (area, thing, label, refused, needs) for perm, area, thing, label, refused, needs in PERMISSIONS}

# report name (URL) → its permission
REPORT_PERMS = {
    'daily-sales': 'reports.view_daily_sales', 'sales-by-customer': 'reports.view_sales_by_customer',
    'sales-by-product': 'reports.view_sales_by_product', 'delivery-status': 'reports.view_delivery_status',
    'payments': 'reports.view_payments_report', 'cans': 'reports.view_cans_report',
    'pending-payments': 'reports.view_pending_payments', 'dues': 'reports.view_dues',
    'cancelled-invoices': 'reports.view_cancelled_invoices', 'invoice-register': 'reports.view_invoice_register',
    'challan-register': 'reports.view_challan_register', 'pending-orders': 'reports.view_pending_orders',
    'price-lists': 'reports.view_price_lists',
    'expense-register': 'reports.view_expenses', 'expenses-by-category': 'reports.view_expenses',
}

# permissions that belong to modules of the subscription (core/plans.py) — the plan must include every module listed;
# every other permission is in every plan. (The Dispatch desk & trips module is checked on its pages instead: sending
# one order needs the same permissions.)
_EXPENSE_PERMS = ['ledger.add_expense', 'ledger.view_expense', 'ledger.pay_from_others', 'ledger.void_expense']
PERM_MODULE = {
    'ledger.view_payment': (plans.PAYMENTS,), 'ledger.hand_over_payment': (plans.PAYMENTS,),
    **{perm: (plans.REPORTS,) for perm in REPORT_PERMS.values()}, 'reports.export_report': (plans.REPORTS,),
    **{perm: (plans.EXPENSES,) for perm in _EXPENSE_PERMS},
    'reports.view_expenses': (plans.REPORTS, plans.EXPENSES),
}

# Ready-made sets the owner can start from (each permission can still be changed after picking one). Changing one's own
# password is in none of them but "Everything": the owner ticks it for each login that may (4 Dec 2026, client's wish).
# Nor are the expense permissions (7 Dec 2026): money going out is the owner's to hand out, login by login.
_LOOK_UP = ['masters.view_customer', 'sales.view_salesorder']
_COUNTER = _LOOK_UP + ['masters.add_customer', 'masters.change_customer', 'sales.add_salesorder', 'sales.change_salesorder',
                       'sales.add_invoice', 'sales.print_invoice', 'ledger.add_payment']
_DISPATCH = ['logistics.view_dispatch', 'logistics.add_dispatch', 'logistics.change_dispatch']
_REPORTS_BEFORE_26_NOV = ('daily-sales', 'sales-by-customer', 'sales-by-product', 'delivery-status', 'payments', 'cans',
                          'pending-payments', 'dues')
PRESETS = [
    # key            label                                   permissions
    ('recommended', 'Counter manager (recommended)',        _COUNTER + _DISPATCH),
    ('counter',     'Counter desk only',                    _COUNTER),
    ('dispatch',    'Dispatch & delivery only',             _LOOK_UP + ['sales.print_invoice', 'ledger.add_payment'] + _DISPATCH),
    ('lookup',      'Look up only',                         _LOOK_UP),
    ('standard',    'All counter work (as before 26 Nov)',  _COUNTER + _DISPATCH + [
        'sales.change_rate', 'sales.give_discount', 'ledger.view_payment', 'reports.export_report', 'reports.view_money_figures',
        *[p for name, p in REPORT_PERMS.items() if name in _REPORTS_BEFORE_26_NOV]]),
    ('everything',  'Everything except settings and users', ALL_PERMS),
]
PRESET_PERMS = {key: sorted(set(perms)) for key, _, perms in PRESETS}
DEFAULT_STAFF_PRESET = 'recommended'           # a new counter-staff login starts with this


def is_owner(user):
    return getattr(user, 'role', None) == OWNER


def with_needs(perms):
    """The permissions plus everything they need (taking orders needs seeing orders and customers …)."""
    chosen = {p for p in perms if p in _INFO}
    stack = list(chosen)
    while stack:
        for need in _INFO[stack.pop()][4]:
            if need not in chosen:
                chosen.add(need)
                stack.append(need)
    return sorted(chosen, key=ALL_PERMS.index)


def blocked_perms(company):
    """The permissions the company's plan switches off (for everyone, the owner too)."""
    on = plans.modules_of(company)
    return [perm for perm in ALL_PERMS if not set(PERM_MODULE.get(perm, ())) <= on]


def in_plan(user, perm):
    company = getattr(user, 'company', None)
    return all(plans.has_module(company, module) for module in PERM_MODULE.get(perm, ()))


def perms_of(user, plan=True):
    """The app permissions this login has now — every one for an owner. plan=True leaves out the ones the company's
    plan switches off (what the login can really do); plan=False is what was given (the owner's users screen, so
    nothing is lost while a module is off)."""
    if is_owner(user):
        have = list(ALL_PERMS)
    elif not getattr(user, 'is_active', False):
        have = []
    else:
        given = user.get_all_permissions()      # its own permissions and its groups' (cached for the request)
        have = [perm for perm in ALL_PERMS if perm in given]
    if plan and have:
        off = set(blocked_perms(getattr(user, 'company', None)))
        have = [perm for perm in have if perm not in off]
    return have


def can(user, perm):
    if not in_plan(user, perm):
        return False
    return is_owner(user) or bool(getattr(user, 'is_active', False) and user.has_perm(perm))


class NotAllowed(APIException):
    status_code = status.HTTP_403_FORBIDDEN
    default_detail = 'The owner has not allowed you to do this.'
    default_code = 'not_allowed'


def need(user, perm):
    for module in PERM_MODULE.get(perm, ()):
        plans.require_module(getattr(user, 'company', None), module)
    if not can(user, perm):
        raise NotAllowed(f'The owner has not allowed you to {_INFO[perm][3]}. Ask the owner if you need it.')


def permission_objects(perms):
    """auth.Permission rows for 'app.codename' strings."""
    from django.contrib.auth.models import Permission
    query = Q()
    for perm in perms:
        app, codename = perm.split('.', 1)
        query |= Q(content_type__app_label=app, codename=codename)
    return Permission.objects.filter(query) if perms else Permission.objects.none()


def set_perms(user, perms):
    """Gives the login exactly these app permissions (plus what they need); permissions outside the app's list that
    the login has (Django admin rights of an administrator) are kept."""
    wanted = set(permission_objects(with_needs(perms)))
    app_rows = set(permission_objects(ALL_PERMS))
    keep = {p for p in user.user_permissions.all() if p not in app_rows}
    user.user_permissions.set(keep | wanted)
    for cache in ('_perm_cache', '_user_perm_cache', '_group_perm_cache'):
        user.__dict__.pop(cache, None)


def catalogue():
    """For the owner's screen: every permission with its area, thing, wording and what it needs, and the presets."""
    return {
        'permissions': [{'perm': perm, 'area': area, 'thing': thing, 'label': label, 'needs': needs}
                        for perm, area, thing, label, _, needs in PERMISSIONS],
        'presets': [{'key': key, 'label': label, 'perms': PRESET_PERMS[key]} for key, label, _ in PRESETS],
        'default_preset': DEFAULT_STAFF_PRESET,
    }


def Allowed(perm):
    """A DRF permission class: signed in AND has this permission (for views that belong wholly to one permission)."""
    class _Allowed(IsCompanyUser):
        def has_permission(self, request, view):
            if not super().has_permission(request, view):
                return False
            need(request.user, perm)
            return True
    _Allowed.__name__ = f'Allowed_{perm.replace(".", "_")}'
    return _Allowed


def view_only_ok(view):
    """Changes a view-only company may still make: its own password, and printing (which counts reprints). A view says
    so with `view_only_ok = True`, or a viewset with the names of those actions."""
    ok = getattr(view, 'view_only_ok', False)
    return ok is True or getattr(view, 'action', None) in (ok or ())


class IsCompanyUser(BasePermission):
    """Every page of the app goes through this (the other permission classes build on it): signed in, the request is
    for the user's own company (request.tenant, from the signed token), the page is in the company's plan
    (`module` on the view) and, if the company is view only, the request changes nothing."""
    message = 'Please sign in.'

    def has_permission(self, request, view):
        user = request.user
        if not (user and user.is_authenticated and getattr(user, 'company_id', None)):
            return False
        tenant = getattr(request, 'tenant', None)
        if tenant is None or tenant.pk != user.company_id:
            return False
        module = getattr(view, 'module', None)
        if module:
            plans.require_module(tenant, module)
        if request.method not in SAFE_METHODS and not view_only_ok(view):
            plans.check_view_only(tenant)
        return True


class IsOwner(IsCompanyUser):
    message = 'Only the owner can do this.'

    def has_permission(self, request, view):
        return super().has_permission(request, view) and is_owner(request.user)


class OwnerCanChange(IsCompanyUser):
    """Everyone can look; only the owner can change (the company settings)."""
    message = 'Only the owner can change this.'

    def has_permission(self, request, view):
        if not super().has_permission(request, view):
            return False
        return request.method in SAFE_METHODS or is_owner(request.user)
