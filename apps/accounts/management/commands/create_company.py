"""python manage.py create_company --code creamline --name "Creamline Mixes" --username owner

Creates a company (the client's business) with its first OWNER login. The password is asked twice, hidden (or comes
from the OWNER_PASSWORD variable on a server). The owner then adds the other logins in the app: Settings & users.
The same can be done in the Django admin (Companies → Add company), which can also set the subscription; from the
terminal, set it with `python manage.py set_subscription`. Without one the company has no limits."""
from django.core.management.base import BaseCommand, CommandError

from apps.accounts.management.passwords import ask_password, need_up_to_date_database
from apps.accounts.models import Company, User
from apps.accounts.services import code_problem, create_company, username_problem


class Command(BaseCommand):
    help = 'Creates a company with its first owner login.'

    def add_arguments(self, parser):
        parser.add_argument('--code', required=True, help='company code typed on the sign-in page, e.g. creamline')
        parser.add_argument('--name', required=True, help='business name printed on invoices')
        parser.add_argument('--username', default='owner')
        parser.add_argument('--full-name', default='Owner')
        parser.add_argument('--only-if-missing', action='store_true', help='do nothing if the company exists')

    def handle(self, *args, **opts):
        need_up_to_date_database()
        code = opts['code'].strip().lower()
        username = opts['username'].strip().lower()
        if opts['only_if_missing'] and Company.objects.filter(code=code).exists():
            self.stdout.write(f'Company "{code}" already exists - left as it is.')
            return
        problem = code_problem(code) or username_problem(username)
        if problem:
            raise CommandError(problem)
        password = ask_password('OWNER_PASSWORD', User(username=username, full_name=opts['full_name']))
        create_company(code, opts['name'], username, password, opts['full_name'])
        self.stdout.write(self.style.SUCCESS(
            f'Created company "{code}" with owner login "{username}". '
            f'App sign-in: company code {code}, username {username}.'))
