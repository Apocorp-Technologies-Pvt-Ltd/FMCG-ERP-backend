"""python manage.py create_login --company creamline --username counter1 --full-name "Ravi"       (counter staff)
python manage.py create_login --company creamline --username owner2 --role owner                 (another owner)

Adds a login to a company from the terminal (the owner can do the same in the app: Settings & users). Run it again
for an existing login to reset its password and unlock it. The password is asked twice, hidden (or comes from the
LOGIN_PASSWORD variable on a server)."""
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.accounts.management.passwords import ask_password, need_up_to_date_database
from apps.accounts.models import PLATFORM_CODE, Company, User
from apps.accounts.serializers import USERNAME_RE
from core import plans
from core.permissions import DEFAULT_STAFF_PRESET, OWNER, PRESET_PERMS, STAFF, set_perms

ROLES = {'staff': STAFF, 'owner': OWNER}


class Command(BaseCommand):
    help = 'Adds an owner or counter-staff login to a company, or resets its password.'

    def add_arguments(self, parser):
        parser.add_argument('--company', required=True, help='company code, e.g. creamline')
        parser.add_argument('--username', required=True)
        parser.add_argument('--full-name', default='')
        parser.add_argument('--role', default='staff', choices=sorted(ROLES), help='staff = counter staff (default), or owner')
        parser.add_argument('--preset', choices=sorted(PRESET_PERMS), default=None,
                            help=f'counter staff: a ready-made set of permissions (new logins: {DEFAULT_STAFF_PRESET})')

    def handle(self, *args, **opts):
        need_up_to_date_database()
        code = opts['company'].strip().lower()
        username = opts['username'].strip().lower()
        if code == PLATFORM_CODE:
            raise CommandError('System administrators are made with: python manage.py create_superadmin')
        company = Company.objects.filter(code=code).first()
        if company is None:
            raise CommandError(f'No company with the code "{code}". Create it first with create_company.')
        if not USERNAME_RE.match(username):
            raise CommandError('Username: 3 to 40 small letters, digits, dot, dash or underscore, no spaces.')
        role = ROLES[opts['role']]
        existing = User.objects.filter(company=company, username=username).first()
        if existing is None or not existing.is_active:            # a new login, or one switched back on
            try:
                plans.check_free_login(company, user=existing)
            except plans.PlanRefused as exc:
                raise CommandError(str(exc.detail)) from exc
        password = ask_password('LOGIN_PASSWORD',
                                existing or User(company=company, username=username, full_name=opts['full_name']))
        with transaction.atomic():
            if existing is None:
                user = User.objects.create_user(company=company, username=username, password=password, role=role,
                                                full_name=opts['full_name'])
                if role == STAFF:
                    set_perms(user, PRESET_PERMS[opts['preset'] or DEFAULT_STAFF_PRESET])
                done = 'created'
            else:
                existing.set_password(password)
                existing.role, existing.is_active = role, True
                existing.failed_logins, existing.locked_until = 0, None
                if opts['full_name']:
                    existing.full_name = opts['full_name']
                existing.save()
                if role == STAFF and opts['preset']:
                    set_perms(existing, PRESET_PERMS[opts['preset']])
                done = 'updated (new password, unlocked, switched on)'
        label = 'Owner' if role == OWNER else 'Counter staff'
        self.stdout.write(self.style.SUCCESS(
            f'{label} login "{username}" {done} for {company.name}. '
            f'App sign-in: company code {code}, username {username}.'))
