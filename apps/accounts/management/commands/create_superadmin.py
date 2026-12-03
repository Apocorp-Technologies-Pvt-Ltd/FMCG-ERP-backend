"""python manage.py create_superadmin --username furqan --full-name "Furqan"      (asks for the password twice, hidden)

A system administrator for the Django admin: a superuser in the platform company "apocorp", never inside a client's
business. Run it again for the same username to reset its password or unlock it. Sign in to the admin with
company code apocorp + this username + password.
Without a terminal (e.g. a one-off server task), the password can come from the SUPERADMIN_PASSWORD variable."""
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.accounts.management.passwords import ask_password, need_up_to_date_database
from apps.accounts.models import PLATFORM_CODE, User, platform_company
from apps.accounts.serializers import USERNAME_RE


class Command(BaseCommand):
    help = 'Creates a system administrator (superuser) for the Django admin, or resets its password.'

    def add_arguments(self, parser):
        parser.add_argument('--username', required=True, help='3 to 40 small letters, digits, dot, dash or underscore')
        parser.add_argument('--full-name', default='', help='shown in the admin, e.g. "Furqan"')

    def handle(self, *args, **opts):
        need_up_to_date_database()
        username = opts['username'].strip().lower()
        if not USERNAME_RE.match(username):
            raise CommandError('Username: 3 to 40 small letters, digits, dot, dash or underscore, no spaces.')
        existing = User.objects.filter(company__code=PLATFORM_CODE, username=username).first()
        password = ask_password('SUPERADMIN_PASSWORD', existing or User(username=username, full_name=opts['full_name']))

        with transaction.atomic():
            company = platform_company()
            user = User.objects.select_for_update().filter(company=company, username=username).first()
            if user is None:
                User.objects.create_superuser(username, password, full_name=opts['full_name'])
                done = 'created'
            else:
                user.set_password(password)
                user.is_active = user.is_staff = user.is_superuser = True
                user.failed_logins, user.locked_until = 0, None
                if opts['full_name']:
                    user.full_name = opts['full_name']
                user.save()
                done = 'updated (new password, unlocked)'
        self.stdout.write(self.style.SUCCESS(
            f'System administrator "{username}" {done}. Django admin sign-in: company code {PLATFORM_CODE}, '
            f'username {username}, and the password you typed.'))
