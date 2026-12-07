# core/plans.py — what each company's subscription allows: its modules, how many logins, and until when.
#
# ApoCorp sets a company's subscription in the Django admin (Companies → the company → Subscription) or with
# `python manage.py set_subscription`. A company WITHOUT a subscription keeps everything with no limits, as before
# subscriptions existed (the demo company, and ApoCorp's own administration company).
#
#   Modules  Orders, invoices, customers, products, sending and delivering orders one by one, recording payments and
#            returnable cans are in every plan. The MODULES below come on top. A module the plan does not include is
#            refused by the server (core/permissions.py) and left off the screens.
#   Logins   at most `max_logins` active logins, owners included. Switched-off logins do not count.
#   Dates    trial or paid until `ends_on`, then `grace_days` more days with a warning, then the company is VIEW ONLY:
#            everything opens and prints, nothing changes, until ApoCorp renews it. "Suspended" makes it view only at
#            once. Nothing is ever deleted.
from datetime import timedelta

from django.core.exceptions import ObjectDoesNotExist
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import APIException

DISPATCH, PAYMENTS, REPORTS, EXPENSES = 'dispatch', 'payments', 'reports', 'expenses'
#  key        name                      what it covers (shown in the admin)
MODULES = [
    (DISPATCH, 'Dispatch desk & trips', 'The Dispatch & delivery page: orders by area, many orders on one trip, the '
                                        'driver\'s delivery sheet and recording a whole trip at once. Without it, '
                                        'orders are sent and delivered one by one from the order page.'),
    (PAYMENTS, 'Payments desk',         'The Payments page: all money received, money with staff and drivers, and '
                                        'hand-over to the owner. Without it, payments are still recorded on each order.'),
    (REPORTS,  'Reports & exports',     'The Reports page: sales, deliveries, payments, cans, dues and registers, with '
                                        'Excel and PDF.'),
    (EXPENSES, 'Expense book',          "The Expenses page: the business's other spending (diesel, repairs, vendors, "
                                        "rent …) with bill photos, paid from office cash, the bank, UPI or a staff "
                                        "member's or driver's collection. With Reports & exports, the expense reports."),
]
MODULE_KEYS = [key for key, *_ in MODULES]
MODULE_NAMES = {key: name for key, name, _ in MODULES}

STARTER, STANDARD, COMPLETE, CUSTOM = 'starter', 'standard', 'complete', 'custom'
#  key        name                               modules (None = the ones ticked on the subscription)
PLANS = [
    (STARTER,  'Starter',                         []),
    (STANDARD, 'Standard',                        [DISPATCH, REPORTS, EXPENSES]),
    (COMPLETE, 'Complete',                        [DISPATCH, PAYMENTS, REPORTS, EXPENSES]),
    (CUSTOM,   'Custom (the modules ticked)',     None),
]
PLAN_CHOICES = [(key, name) for key, name, _ in PLANS]
PLAN_MODULES = {key: modules for key, _, modules in PLANS}

TRIAL, ACTIVE, SUSPENDED = 'trial', 'active', 'suspended'
STATUS_CHOICES = [(TRIAL, 'Trial'), (ACTIVE, 'Active (paid)'), (SUSPENDED, 'Suspended (view only)')]

# what a company's subscription means today
UNLIMITED, GRACE, VIEW_ONLY = 'unlimited', 'grace', 'view_only'      # also TRIAL and ACTIVE
STATE_NAMES = {UNLIMITED: 'No limits', TRIAL: 'Trial', ACTIVE: 'Active', GRACE: 'Ended — in the grace days',
               VIEW_ONLY: 'View only'}

KEEP = ' Everything entered is kept and can still be opened and printed. Ask ApoCorp to renew it.'


class PlanRefused(APIException):
    status_code = status.HTTP_403_FORBIDDEN
    default_detail = 'Your plan does not include this. Ask ApoCorp to add it.'
    default_code = 'not_in_plan'


def day_text(day):
    return f'{day.day} {day:%b %Y}' if day else ''


def subscription_of(company):
    """The company's subscription, or None (= everything, no limits)."""
    if company is None:
        return None
    try:
        return company.subscription
    except ObjectDoesNotExist:
        return None


def modules_of(company):
    sub = subscription_of(company)
    return set(MODULE_KEYS) if sub is None else set(sub.module_keys())


def has_module(company, key):
    return key in modules_of(company)


def state_of(company, today=None):
    sub = subscription_of(company)
    return UNLIMITED if sub is None else sub.state(today)


def view_only_message(company):
    """Why the company is view only (empty when it is not)."""
    sub = subscription_of(company)
    if sub is None or sub.state() != VIEW_ONLY:
        return ''
    if sub.status == SUSPENDED:
        return 'This account is view only for now: the subscription is on hold.' + KEEP
    what = 'trial' if sub.status == TRIAL else 'subscription'
    return f'This account is view only: the {what} ended on {day_text(sub.ends_on)}.' + KEEP


def check_view_only(company):
    message = view_only_message(company)
    if message:
        raise PlanRefused(message, code='view_only')


def require_module(company, key):
    if company is not None and not has_module(company, key):
        raise PlanRefused(f'Your plan does not include the {MODULE_NAMES[key]}. Ask ApoCorp to add it.', code='not_in_plan')


def logins_in_use(company, leave_out=None):
    qs = company.users.filter(is_active=True)
    if leave_out is not None and leave_out.pk:
        qs = qs.exclude(pk=leave_out.pk)
    return qs.count()


def check_free_login(company, user=None):
    """Before a login is added or switched back on (`user`: the login being switched on, not counted twice)."""
    sub = subscription_of(company)
    if sub is None:
        return
    if logins_in_use(company, leave_out=user) >= sub.max_logins:
        allowed = f'{sub.max_logins} active login{"" if sub.max_logins == 1 else "s"}'
        raise PlanRefused(f'Your plan allows {allowed} and all are in use. Switch off a login that is no longer needed, '
                          'or ask ApoCorp for more.', code='no_free_login')


def summary(company):
    """For the screens (sign-in / my account): the plan, today's state, the modules and the logins."""
    sub = subscription_of(company)
    if sub is None:
        return {'plan': None, 'state': UNLIMITED, 'ends_on': None, 'grace_until': None, 'view_only': False, 'message': '',
                'modules': list(MODULE_KEYS), 'logins': {'used': None, 'allowed': None}}
    state = sub.state()
    return {'plan': sub.get_plan_display(), 'state': state, 'ends_on': sub.ends_on, 'grace_until': sub.grace_until,
            'view_only': state == VIEW_ONLY, 'message': view_only_message(company),
            'modules': sorted(sub.module_keys(), key=MODULE_KEYS.index),
            'logins': {'used': logins_in_use(company), 'allowed': sub.max_logins}}


def subscription_state(sub, today=None):
    """The state of one subscription today: trial / active, grace (ended, still working), or view only."""
    if sub.status == SUSPENDED:
        return VIEW_ONLY
    if sub.ends_on is None:
        return sub.status
    today = today or timezone.localdate()
    if today <= sub.ends_on:
        return sub.status
    if today <= sub.ends_on + timedelta(days=sub.grace_days):
        return GRACE
    return VIEW_ONLY
