# apps/accounts/services.py — setting up a new company (a new tenant): the company, its first owner login and, if
# given, its subscription. Used by the Django admin ("Add company") and by `python manage.py create_company`, so both
# check the same things.
import re

from django.db import transaction

from core.permissions import OWNER

from .models import PLATFORM_CODE, Company, Subscription, User
from .serializers import USERNAME_RE

CODE_RE = re.compile(r'^[a-z0-9][a-z0-9_-]{1,29}$')
CODE_RULE = '2 to 30 small letters, digits, - or _ (starting with a letter or digit), e.g. creamline.'
USERNAME_RULE = '3 to 40 small letters, digits, dot, dash or underscore — no spaces.'


def code_problem(code):
    """What is wrong with a new company code (None if it is fine)."""
    if not CODE_RE.match(code):
        return f'Company code: {CODE_RULE}'
    if code == PLATFORM_CODE:
        return f'"{PLATFORM_CODE}" is kept for the system administrators.'
    if Company.objects.filter(code=code).exists():
        return f'There is already a company with the code "{code}".'
    return None


def username_problem(username):
    return None if USERNAME_RE.match(username) else f'Username: {USERNAME_RULE}'


def create_owner(company, username, password, full_name='Owner'):
    """The company's first login: an owner (the password must already be checked)."""
    return User.objects.create_user(company=company, username=username, password=password, role=OWNER,
                                    full_name=full_name or 'Owner')


@transaction.atomic
def create_company(code, name, owner_username, owner_password, owner_full_name='Owner', subscription=None):
    """A new company with its first owner login. `subscription`: Subscription fields, or None for no limits."""
    company = Company.objects.create(code=code, name=name.strip())
    create_owner(company, owner_username, owner_password, owner_full_name)
    if subscription is not None:
        Subscription.objects.create(company=company, **subscription)
    return company
