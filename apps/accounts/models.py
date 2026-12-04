# apps/accounts/models.py — the company (with its settings page), its subscription and the people who sign in.
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.base_user import AbstractBaseUser, BaseUserManager
from django.contrib.auth.models import PermissionsMixin
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models

from core import plans
from core.permissions import OWNER, STAFF


class Company(models.Model):
    """One business using the system. The settings page (Owner only) edits these fields."""
    PAPER_SIZES = [('A5', 'A5'), ('A4', 'A4')]

    code = models.SlugField(max_length=30, unique=True, help_text='Typed on the sign-in page')
    name = models.CharField(max_length=120)
    address = models.TextField(blank=True)
    mobile = models.CharField(max_length=15, blank=True)
    email = models.EmailField(blank=True)
    logo = models.TextField(blank=True, help_text='PNG / JPEG / WebP picture as a data URL, at most 300 KB')

    # billing
    gst_enabled = models.BooleanField(default=False)
    gstin = models.CharField(max_length=15, blank=True)
    state_code = models.CharField(max_length=2, blank=True)
    bank_details = models.TextField(blank=True, help_text='Bank / UPI details printed in the invoice footer')
    invoice_title = models.CharField(max_length=30, default='Invoice')
    footer_note = models.CharField('terms', max_length=300, blank=True, help_text='Printed on invoices, one point per line')

    # the rest of the letterhead (printed on invoices; GST details only while GST billing is on)
    brand_name = models.CharField(max_length=60, blank=True, help_text='e.g. GOLLAGUL — printed as "Brand name"')
    fssai_no = models.CharField('FSSAI licence no.', max_length=14, blank=True)
    fssai_expiry = models.DateField('FSSAI licence valid until', null=True, blank=True)
    pan = models.CharField('PAN', max_length=10, blank=True)
    declaration = models.TextField(blank=True, help_text='Printed on invoices above the signatures, e.g. the food warranty')
    doc_color = models.CharField('colour of the printed documents', max_length=7, default='#122C41')
    logo_has_name = models.BooleanField(default=False, help_text='The logo already shows the business name, so it is '
                                                                 'printed large instead of the name')

    # numbering
    prefix_order = models.CharField(max_length=4, default='SO')
    prefix_invoice = models.CharField(max_length=4, default='INV')
    prefix_tax_invoice = models.CharField(max_length=4, default='TI')
    prefix_challan = models.CharField(max_length=4, default='DC')
    fy_start_month = models.PositiveSmallIntegerField(default=4, validators=[MinValueValidator(1), MaxValueValidator(12)])

    # order screen and printing
    show_discount = models.BooleanField(default=True)
    rate_warning_pct = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    paper_size = models.CharField(max_length=2, choices=PAPER_SIZES, default='A5')
    invoice_copies = models.PositiveSmallIntegerField(default=2, validators=[MinValueValidator(1), MaxValueValidator(3)])

    # returnable cans
    can_size_litres = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal('10'))
    can_deposit = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('50'))    # ₹ per can; 0 = no deposit

    time_zone = models.CharField(max_length=40, default='Asia/Kolkata')
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name_plural = 'companies'

    def __str__(self):
        return f'{self.name} ({self.code})'


# System administrators (Django admin superusers) sign in to their own company, never inside a client's business.
PLATFORM_CODE = 'apocorp'
PLATFORM_NAME = 'ApoCorp - system administration'


def platform_company():
    company, _ = Company.objects.get_or_create(code=PLATFORM_CODE, defaults={'name': PLATFORM_NAME})
    return company


class Subscription(models.Model):
    """What a company pays for: plan (its modules), logins allowed and until when. Set by ApoCorp in the Django admin
    or with `python manage.py set_subscription`; core/plans.py says what it means and the server enforces it. A company
    without one keeps everything with no limits."""
    company = models.OneToOneField(Company, on_delete=models.CASCADE, related_name='subscription')
    plan = models.CharField(max_length=10, choices=plans.PLAN_CHOICES, default=plans.STANDARD)
    modules = models.JSONField(default=list, blank=True, help_text='Custom plan only: the modules it includes.')
    max_logins = models.PositiveSmallIntegerField(
        'logins allowed', default=5, validators=[MinValueValidator(1), MaxValueValidator(500)],
        help_text='Active logins at most, owners included. Switched-off logins do not count.')
    status = models.CharField(max_length=10, choices=plans.STATUS_CHOICES, default=plans.ACTIVE)
    ends_on = models.DateField('paid / trial until', null=True, blank=True,
                               help_text='The renewal date (or the last day of the trial). Empty = no end date.')
    grace_days = models.PositiveSmallIntegerField(
        default=15, validators=[MaxValueValidator(90)],
        help_text='Days after that date the company still works fully, with a warning, before it becomes view only.')
    notes = models.TextField(blank=True, help_text='For ApoCorp only (price agreed, invoice number …). Not shown in the app.')
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        until = f' until {plans.day_text(self.ends_on)}' if self.ends_on else ''
        return f'{self.get_plan_display()} · {self.get_status_display()}{until}'

    def module_keys(self):
        chosen = plans.PLAN_MODULES.get(self.plan)
        if chosen is None:                                    # custom: the modules ticked
            chosen = self.modules if isinstance(self.modules, list) else []
        return [key for key in plans.MODULE_KEYS if key in chosen]

    @property
    def grace_until(self):
        return self.ends_on + timedelta(days=self.grace_days) if self.ends_on else None

    def state(self, today=None):
        return plans.subscription_state(self, today)


class UserManager(BaseUserManager):
    def create_user(self, company, username, password, role=STAFF, **extra):
        user = self.model(company=company, username=username.strip().lower(), role=role, **extra)
        user.set_password(password)
        user.save()
        return user

    def create_superuser(self, username, password=None, **extra):
        """Used by `manage.py createsuperuser` too: a system administrator in the platform company."""
        extra.update(is_staff=True, is_superuser=True)
        extra.setdefault('role', OWNER)
        return self.create_user(platform_company(), username, password, **extra)

    def get_by_natural_key(self, username):
        # usernames repeat across companies (every company has an "owner"); the natural key is the platform login
        return self.get(company__code=PLATFORM_CODE, username=username)


class User(AbstractBaseUser, PermissionsMixin):
    ROLES = [(OWNER, 'Owner'), (STAFF, 'Counter staff')]

    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name='users')
    username = models.CharField(max_length=40)
    full_name = models.CharField(max_length=80, blank=True)
    mobile = models.CharField(max_length=15, blank=True)
    role = models.CharField(max_length=10, choices=ROLES, default=STAFF)
    is_active = models.BooleanField(default=True)
    is_staff = models.BooleanField('admin site access', default=False,
                                   help_text='Can sign in to the Django admin (system administration). Not needed for the app.')
    failed_logins = models.PositiveSmallIntegerField(default=0)
    locked_until = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    USERNAME_FIELD = 'username'
    REQUIRED_FIELDS = []
    objects = UserManager()

    class Meta:
        constraints = [models.UniqueConstraint(fields=['company', 'username'], name='uniq_username_per_company')]
        permissions = [('change_own_password', 'Can change their own password')]     # owners always can

    def __str__(self):
        return f'{self.username} @ {self.company_id}'

    @property
    def is_owner(self):
        return self.role == OWNER

    @property
    def display_name(self):
        return self.full_name or self.username


class GstSwitchLog(models.Model):
    """Every time GST billing is switched on or off: when, and by whom (spec 6)."""
    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name='gst_switches')
    turned_on = models.BooleanField()
    user = models.ForeignKey(User, on_delete=models.PROTECT, related_name='+')
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-at', '-id']
