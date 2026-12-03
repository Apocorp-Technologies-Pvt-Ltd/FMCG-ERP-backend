# apps/accounts/backends.py — sign-in with company code + username + password, with lock-out after wrong passwords.
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.backends import ModelBackend
from django.utils import timezone

from .models import User

WRONG_LOGIN = 'Company code, username or password is wrong.'


class LoginRefused(Exception):
    pass


class CompanyBackend(ModelBackend):
    """Company code + username + password, with lock-out. Permission checks (only used by the Django admin, for
    admin staff who are not superusers) come from ModelBackend: groups and permissions given in the admin."""

    def authenticate(self, request, company_code=None, username=None, password=None, **kwargs):
        user = (User.objects.select_related('company')
                .filter(company__code=company_code, company__is_active=True, username=username).first())
        if user is None:
            User().set_password(password)          # same work as a real check, so timing gives nothing away
            raise LoginRefused(WRONG_LOGIN)

        now = timezone.now()
        if user.locked_until and user.locked_until > now:
            minutes = max(1, int((user.locked_until - now).total_seconds() // 60) + 1)
            raise LoginRefused(f'Too many wrong passwords. Try again in {minutes} minute{"s" if minutes > 1 else ""}, '
                               'or ask the owner to reset your password.')

        if not user.check_password(password):
            user.failed_logins += 1
            if user.failed_logins >= settings.LOGIN_MAX_FAILURES:
                user.locked_until = now + timedelta(minutes=settings.LOGIN_LOCK_MINUTES)
                user.failed_logins = 0
            user.save(update_fields=['failed_logins', 'locked_until'])
            raise LoginRefused(WRONG_LOGIN)

        if not user.is_active:
            raise LoginRefused('Your login is switched off. Contact the owner.')

        user.failed_logins = 0
        user.locked_until = None
        user.last_login = now
        user.save(update_fields=['failed_logins', 'locked_until', 'last_login'])
        return user

    def get_user(self, user_id):
        return User.objects.filter(pk=user_id, is_active=True).first()
