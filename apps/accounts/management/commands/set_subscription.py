"""python manage.py set_subscription --company creamline                              (shows it)
python manage.py set_subscription --company creamline --plan standard --logins 5 --until 2027-03-31
python manage.py set_subscription --company creamline --status trial --until 2026-12-31
python manage.py set_subscription --company creamline --plan custom --modules dispatch,payments
python manage.py set_subscription --company creamline --status suspended            (view only at once)
python manage.py set_subscription --company creamline --remove                      (no limits again)

A company's subscription from the terminal (the same as the Django admin: Companies → the company → Subscription).
Plans: starter, standard, complete, custom. Modules: dispatch, payments, reports (core/plans.py)."""
from datetime import date

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from apps.accounts.management.passwords import need_up_to_date_database
from apps.accounts.models import PLATFORM_CODE, Company, Subscription
from core import plans


def a_day(text):
    if text.strip().lower() in ('none', 'no', ''):
        return None
    try:
        return date.fromisoformat(text.strip())
    except ValueError as exc:
        raise CommandError(f'Write the date as YEAR-MONTH-DAY, e.g. 2027-03-31 (or "none"), not "{text}".') from exc


class Command(BaseCommand):
    help = "Shows or sets a company's subscription: plan, modules, logins allowed, status and until when."

    def add_arguments(self, parser):
        parser.add_argument('--company', required=True, help='company code, e.g. creamline')
        parser.add_argument('--plan', choices=[key for key, *_ in plans.PLANS])
        parser.add_argument('--modules', help=f'custom plan: comma-separated, from {", ".join(plans.MODULE_KEYS)}')
        parser.add_argument('--logins', type=int, help='active logins allowed, owners included')
        parser.add_argument('--status', choices=[key for key, _ in plans.STATUS_CHOICES])
        parser.add_argument('--until', help='paid / trial until (YEAR-MONTH-DAY), or "none" for no end date')
        parser.add_argument('--grace', type=int, help='days after that date it still works fully (default 15)')
        parser.add_argument('--note', help='for ApoCorp only (price agreed, invoice number …)')
        parser.add_argument('--remove', action='store_true', help='remove the subscription: no limits again')

    def handle(self, *args, **opts):
        need_up_to_date_database()
        code = opts['company'].strip().lower()
        if code == PLATFORM_CODE:
            raise CommandError('The system administrators\' company has no subscription.')
        company = Company.objects.filter(code=code).first()
        if company is None:
            raise CommandError(f'No company with the code "{code}".')
        sub = plans.subscription_of(company)

        if opts['remove']:
            if sub is not None:
                sub.delete()
            self.stdout.write(self.style.SUCCESS(f'{company.name}: no subscription — every module, no limits.'))
            return

        changes = {key: opts[key] for key in ('plan', 'status', 'note') if opts[key] is not None}
        if opts['logins'] is not None:
            changes['max_logins'] = opts['logins']
        if opts['grace'] is not None:
            changes['grace_days'] = opts['grace']
        if opts['until'] is not None:
            changes['ends_on'] = a_day(opts['until'])
        if opts['modules'] is not None:
            chosen = [m.strip().lower() for m in opts['modules'].split(',') if m.strip()]
            unknown = sorted(set(chosen) - set(plans.MODULE_KEYS))
            if unknown:
                raise CommandError(f'Unknown module: {", ".join(unknown)}. Use {", ".join(plans.MODULE_KEYS)}.')
            changes['modules'] = [m for m in plans.MODULE_KEYS if m in chosen]
        if 'note' in changes:
            changes['notes'] = changes.pop('note')

        if changes:
            sub = sub or Subscription(company=company)
            for field, value in changes.items():
                setattr(sub, field, value)
            try:
                sub.full_clean(exclude=['company'])
            except ValidationError as exc:
                raise CommandError(' '.join(f'{k}: {" ".join(v)}' for k, v in exc.message_dict.items())) from exc
            sub.save()
            company.subscription = sub
        if sub is None:
            self.stdout.write(f'{company.name}: no subscription — every module, no limits.')
            return
        info = plans.summary(company)
        modules = ', '.join(plans.MODULE_NAMES[m] for m in info['modules']) or 'none (orders, invoices, deliveries, payments and cans only)'
        until = plans.day_text(sub.ends_on) or 'no end date'
        self.stdout.write(self.style.SUCCESS(
            f'{company.name}: {sub.get_plan_display()} · {sub.get_status_display()} · until {until} '
            f'(+{sub.grace_days} grace days) · today: {plans.STATE_NAMES[info["state"]]}\n'
            f'  modules: {modules}\n  logins: {info["logins"]["used"]} in use of {info["logins"]["allowed"]}'))
        if info['logins']['used'] > info['logins']['allowed']:
            self.stdout.write(self.style.WARNING('  More logins are switched on than the plan allows: the ones there keep '
                                                 'working, but no more can be added or switched on.'))
