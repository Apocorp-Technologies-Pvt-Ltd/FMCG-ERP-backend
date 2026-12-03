# apps/accounts/admin.py — the Django admin (system administration), for ApoCorp's own administrators.
#
#   Sign-in    company code + username + password, with the same lock-out as the app; only logins with
#              "admin site access" get in. System administrators belong to the company "apocorp".
#   Companies  add a company with its first owner login (a new tenant); name, contact details and on / off; its
#              subscription (plan, modules, logins allowed, until when — core/plans.py). The owner keeps GST,
#              numbering, printing and cans on the app's Settings page, where they are checked.
#   Logins     add, change role, switch off, unlock, reset the password, give admin access — within the logins the
#              plan allows. Never deleted: logins sign invoices, payments and logs.
from datetime import timedelta

from django import forms
from django.contrib import admin, messages
from django.contrib.admin.forms import AdminAuthenticationForm
from django.contrib.auth import authenticate
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin
from django.contrib.auth.forms import BaseUserCreationForm
from django.contrib.auth.models import Permission
from django.contrib.auth.forms import UserChangeForm as DjangoUserChangeForm
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db.models import Count, Q
from django.utils import timezone

from core import plans
from core.admin import ReadOnlyAdmin
from core.permissions import DEFAULT_STAFF_PRESET, PRESET_PERMS, STAFF, set_perms

from .backends import LoginRefused
from .models import PLATFORM_CODE, Company, GstSwitchLog, Subscription, User
from .serializers import USERNAME_RE
from .services import CODE_RULE, code_problem, create_owner, username_problem

USERNAME_RULE = '3 to 40 small letters, digits, dot, dash or underscore — no spaces.'
APP_LABELS = ['masters', 'sales', 'logistics', 'ledger', 'reports', 'accounts', 'core']


class CompanyAdminLoginForm(AdminAuthenticationForm):
    """The admin sign-in asks for the company code too (usernames repeat across companies) and uses the app's
    sign-in backend, so wrong passwords lock the login exactly as in the app."""
    company_code = forms.CharField(label='Company code', max_length=30, widget=forms.TextInput(
        attrs={'autofocus': True, 'autocapitalize': 'none', 'autocomplete': 'organization', 'spellcheck': 'false'}))
    field_order = ['company_code', 'username', 'password']

    def __init__(self, request=None, *args, **kwargs):
        super().__init__(request, *args, **kwargs)
        self.fields['username'].widget.attrs.pop('autofocus', None)

    def clean(self):
        code = (self.cleaned_data.get('company_code') or '').strip().lower()
        username = (self.cleaned_data.get('username') or '').strip().lower()
        password = self.cleaned_data.get('password')
        if code and username and password:
            try:
                self.user_cache = authenticate(self.request, company_code=code, username=username, password=password)
            except LoginRefused as exc:
                raise ValidationError(str(exc), code='invalid_login') from exc
            if self.user_cache is None:
                raise ValidationError('Company code, username or password is wrong.', code='invalid_login')
            self.confirm_login_allowed(self.user_cache)
        return self.cleaned_data

    def confirm_login_allowed(self, user):
        if not user.is_active or not user.is_staff:
            raise ValidationError('This login has no access to the admin site. Owners and counter staff use the app.',
                                  code='no_admin_access')


admin.site.site_header = 'erp44 Sales & Logistics · system administration'
admin.site.site_title = 'erp44 admin'
admin.site.index_title = 'Companies, logins and records'
admin.site.site_url = None              # the app is on its own address; no "View site" link
admin.site.login_form = CompanyAdminLoginForm


def clean_username_value(value):
    value = (value or '').strip().lower()
    if not USERNAME_RE.match(value):
        raise ValidationError(USERNAME_RULE)
    return value


def check_free_login(company, user=None):
    """The logins the company's plan allows (core/plans.py): before a login is added or switched back on."""
    try:
        plans.check_free_login(company, user=user)
    except plans.PlanRefused as exc:
        raise ValidationError(str(exc.detail)) from exc


class UserAddForm(BaseUserCreationForm):
    class Meta:
        model = User
        fields = ('company', 'username', 'full_name', 'mobile', 'role')

    def clean_username(self):
        return clean_username_value(self.cleaned_data.get('username'))

    def clean(self):
        data = super().clean()
        if data.get('company'):
            check_free_login(data['company'])
        return data


class UserEditForm(DjangoUserChangeForm):
    class Meta(DjangoUserChangeForm.Meta):
        model = User
        fields = '__all__'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if 'user_permissions' in self.fields:     # only this system's permissions (not Django's own tables)
            self.fields['user_permissions'].queryset = (Permission.objects.filter(content_type__app_label__in=APP_LABELS)
                                                        .select_related('content_type'))

    def clean_username(self):
        return clean_username_value(self.cleaned_data.get('username'))

    def clean(self):
        data = super().clean()
        # (self.instance still holds the saved values here: switched back on = needs a free login)
        if self.instance.pk and not self.instance.is_active and data.get('is_active'):
            check_free_login(self.instance.company, user=self.instance)
        return data


def module_help():
    plans_text = ' · '.join(f'{name}: {", ".join(plans.MODULE_NAMES[m] for m in modules) or "none"}'
                            for _, name, modules in plans.PLANS if modules is not None)
    return f'Only for the Custom plan (the other plans set their own: {plans_text}).'


class SubscriptionForm(forms.ModelForm):
    modules = forms.MultipleChoiceField(
        choices=[(key, f'{name} — {what}') for key, name, what in plans.MODULES], required=False,
        widget=forms.CheckboxSelectMultiple, help_text=module_help())

    class Meta:
        model = Subscription
        fields = ('plan', 'modules', 'max_logins', 'status', 'ends_on', 'grace_days', 'notes')

    def clean_modules(self):
        chosen = self.cleaned_data.get('modules') or []
        return [key for key in plans.MODULE_KEYS if key in chosen]


def plan_today(sub):
    """'Active until 31 Mar 2027' / 'Ended 5 Dec 2026 — view only from 21 Dec 2026' … for the admin lists."""
    if sub is None:
        return 'No subscription — no limits'
    state = sub.state()
    if state == plans.VIEW_ONLY:
        return 'VIEW ONLY (suspended)' if sub.status == plans.SUSPENDED else f'VIEW ONLY since {plans.day_text(sub.grace_until + timedelta(days=1))}'
    if state == plans.GRACE:
        return f'Ended {plans.day_text(sub.ends_on)} — view only after {plans.day_text(sub.grace_until)}'
    name = sub.get_status_display().split(' ')[0]
    return f'{name} until {plans.day_text(sub.ends_on)}' if sub.ends_on else f'{name}, no end date'


class SubscriptionInline(admin.StackedInline):
    model = Subscription
    form = SubscriptionForm
    extra = 0
    max_num = 1
    can_delete = True
    verbose_name_plural = 'Subscription (none = every module, no limits)'
    fields = ('plan', 'modules', 'max_logins', ('status', 'ends_on', 'grace_days'), 'today', 'notes')
    readonly_fields = ('today',)

    @admin.display(description='Today')
    def today(self, obj):
        if obj is None or not obj.pk:
            return '—'
        used = plans.logins_in_use(obj.company)
        return f'{plan_today(obj)} · {used} of {obj.max_logins} logins in use'


class CompanyAddForm(forms.ModelForm):
    """A new company and its first owner login in one go (as `manage.py create_company` does)."""
    owner_username = forms.CharField(label='Owner\'s username', initial='owner', max_length=40,
                                     help_text='The owner signs in to the app with the company code, this username and '
                                               'the password below, then adds the other logins (Settings & users).')
    owner_full_name = forms.CharField(label='Owner\'s name', max_length=80, required=False)
    password1 = forms.CharField(label='Owner\'s password', strip=False, widget=forms.PasswordInput(attrs={'autocomplete': 'new-password'}))
    password2 = forms.CharField(label='Password again', strip=False, widget=forms.PasswordInput(attrs={'autocomplete': 'new-password'}))

    class Meta:
        model = Company
        fields = ('code', 'name', 'address', 'mobile', 'email')

    def clean_code(self):
        code = (self.cleaned_data.get('code') or '').strip().lower()
        problem = code_problem(code)
        if problem:
            raise ValidationError(problem)
        return code

    def clean_name(self):
        name = ' '.join((self.cleaned_data.get('name') or '').split())
        if not name:
            raise ValidationError('The business name is printed on every document.')
        return name

    def clean_owner_username(self):
        username = (self.cleaned_data.get('owner_username') or '').strip().lower()
        problem = username_problem(username)
        if problem:
            raise ValidationError(problem)
        return username

    def clean(self):
        data = super().clean()
        first, second = data.get('password1'), data.get('password2')
        if first and second and first != second:
            self.add_error('password2', 'The two passwords are different.')
        elif first and data.get('owner_username'):
            try:
                validate_password(first, User(username=data['owner_username'], full_name=data.get('owner_full_name', '')))
            except ValidationError as exc:
                self.add_error('password1', exc)
        return data


@admin.register(Company)
class CompanyAdmin(admin.ModelAdmin):
    list_display = ('code', 'name', 'is_active', 'plan', 'plan_state', 'logins')
    list_filter = ('is_active', 'subscription__plan', 'subscription__status')
    search_fields = ('code', 'name')
    ordering = ('code',)
    inlines = [SubscriptionInline]
    EDITABLE = ('name', 'address', 'mobile', 'email', 'is_active')
    fieldsets = (
        (None, {'fields': ('code', 'name', 'is_active', 'address', 'mobile', 'email'),
                'description': 'Switching a company off stops every login of that company at once. To keep it '
                               'readable but stop changes (for example, if the subscription is not paid), set its '
                               'subscription to Suspended instead. GST, numbering, printing and cans are changed by the '
                               'company\'s owner on the app\'s Settings page, where they are checked.'}),
        ('Settings (the owner changes these in the app)', {'classes': ('collapse',), 'fields': (
            'gst_enabled', 'gstin', 'state_code', 'pan', 'bank_details', 'invoice_title', 'footer_note', 'declaration',
            'brand_name', 'fssai_no', 'fssai_expiry', 'logo_has_name', 'doc_color', 'prefix_order', 'prefix_invoice', 'prefix_tax_invoice', 'prefix_challan', 'fy_start_month',
            'show_discount', 'rate_warning_pct', 'paper_size', 'invoice_copies', 'can_size_litres', 'can_deposit')}),
    )
    add_fieldsets = (
        ('The business', {'fields': ('code', 'name', 'address', 'mobile', 'email'),
                          'description': 'Company code: typed on the sign-in page — ' + CODE_RULE + ' It cannot be '
                                         'changed later. The owner fills in GST, numbering and printing in the app.'}),
        ('Its first login: the owner', {'fields': ('owner_username', 'owner_full_name', 'password1', 'password2')}),
    )

    def get_queryset(self, request):
        return (super().get_queryset(request).select_related('subscription')
                .annotate(login_count=Count('users', filter=Q(users__is_active=True))))

    def get_form(self, request, obj=None, change=False, **kwargs):
        if obj is None:
            kwargs['form'] = CompanyAddForm
        return super().get_form(request, obj, change=change, **kwargs)

    def get_fieldsets(self, request, obj=None):
        return self.add_fieldsets if obj is None else self.fieldsets

    def get_inline_instances(self, request, obj=None):
        if obj is not None and obj.code == PLATFORM_CODE:
            return []                           # the administrators' own company has no subscription
        return super().get_inline_instances(request, obj)

    @admin.display(description='plan', ordering='subscription__plan')
    def plan(self, obj):
        sub = plans.subscription_of(obj)
        return sub.get_plan_display() if sub else '—'

    @admin.display(description='today', ordering='subscription__ends_on')
    def plan_state(self, obj):
        return '—' if obj.code == PLATFORM_CODE else plan_today(plans.subscription_of(obj))

    @admin.display(description='logins in use', ordering='login_count')
    def logins(self, obj):
        sub = plans.subscription_of(obj)
        return f'{obj.login_count} of {sub.max_logins}' if sub else obj.login_count

    def get_readonly_fields(self, request, obj=None):
        if obj is None:
            return []
        fields = [f for _, opts in self.fieldsets for f in opts['fields'] if f not in self.EDITABLE]
        if obj.code == PLATFORM_CODE:
            fields.append('is_active')          # never lock the administrators out
        return fields

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        if not change:                          # a new company: its first login, the owner
            data = form.cleaned_data
            create_owner(obj, data['owner_username'], data['password1'], data.get('owner_full_name') or 'Owner')

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Subscription)
class SubscriptionAdmin(admin.ModelAdmin):
    """Every company's plan in one list — sort by "until" to see the renewals coming up."""
    form = SubscriptionForm
    list_display = ('company', 'plan', 'status', 'ends_on', 'today', 'logins')
    list_filter = ('plan', 'status')
    search_fields = ('company__code', 'company__name')
    ordering = ('ends_on',)
    list_select_related = ('company',)
    fields = ('company', 'plan', 'modules', 'max_logins', ('status', 'ends_on', 'grace_days'), 'notes')

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(
            login_count=Count('company__users', filter=Q(company__users__is_active=True)))

    def get_readonly_fields(self, request, obj=None):
        return ('company',) if obj is not None else ()

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == 'company':          # client companies without a subscription yet
            kwargs['queryset'] = Company.objects.exclude(code=PLATFORM_CODE).filter(subscription__isnull=True).order_by('code')
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    @admin.display(description='today')
    def today(self, obj):
        return plan_today(obj)

    @admin.display(description='logins in use', ordering='login_count')
    def logins(self, obj):
        return f'{obj.login_count} of {obj.max_logins}'


@admin.register(User)
class UserAdmin(DjangoUserAdmin):
    form = UserEditForm
    add_form = UserAddForm
    list_display = ('username', 'company', 'full_name', 'role', 'is_active', 'locked', 'is_staff', 'is_superuser', 'last_login')
    list_filter = ('company', 'role', 'is_active', 'is_staff', 'is_superuser')
    search_fields = ('username', 'full_name', 'mobile', 'company__code', 'company__name')
    ordering = ('company__code', 'username')
    list_select_related = ('company',)
    filter_horizontal = ('groups', 'user_permissions')
    readonly_fields = ('failed_logins', 'last_login', 'created_at')
    actions = ['unlock_logins']
    fieldsets = (
        (None, {'fields': ('company', 'username', 'password')}),
        ('Person', {'fields': ('full_name', 'mobile')}),
        ('In the app', {'fields': ('role', 'is_active'), 'description':
            'Owner: everything, including settings, users and their permissions. Counter staff: only the permissions '
            'below. "Active" off = the login cannot sign in (use this instead of deleting).'}),
        ('What this login may do', {'fields': ('user_permissions', 'groups'), 'description':
            'For counter staff these are the permissions the app checks on every action — the same list the owner '
            'sets in the app (Settings & users). Owners always have everything. For an administrator they are also '
            'what they may do in this admin site.'}),
        ('Wrong passwords', {'fields': ('failed_logins', 'locked_until'), 'description':
            'After 5 wrong passwords the login is locked for 15 minutes. Empty "locked until" (or use the '
            '"Unlock" action on the list) to let them in now.'}),
        ('Admin site access (this site only)', {'classes': ('collapse',), 'fields': ('is_staff', 'is_superuser'),
            'description': 'Only for ApoCorp\'s own administrators. Owners and counter staff need neither.'}),
        ('Dates', {'fields': ('last_login', 'created_at')}),
    )
    add_fieldsets = (
        (None, {'classes': ('wide',), 'fields': ('company', 'username', 'full_name', 'mobile', 'role', 'password1', 'password2'),
                'description': 'Username: ' + USERNAME_RULE + ' Owners can also add logins themselves in the app '
                               '(Settings & users).'}),
    )

    @admin.display(boolean=True, description='locked')
    def locked(self, obj):
        return bool(obj.locked_until and obj.locked_until > timezone.now())

    @admin.action(description='Unlock the selected logins (after too many wrong passwords)', permissions=['change'])
    def unlock_logins(self, request, queryset):
        count = queryset.update(failed_logins=0, locked_until=None)
        self.message_user(request, f'{count} login{"" if count == 1 else "s"} unlocked.', messages.SUCCESS)

    def get_readonly_fields(self, request, obj=None):
        fields = list(super().get_readonly_fields(request, obj))
        if obj is not None:
            fields.append('company')            # documents stay with the company they were made in
        if not request.user.is_superuser:
            fields += ['is_staff', 'is_superuser', 'groups', 'user_permissions']   # no handing out more power
        return fields

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        if not change and obj.role == STAFF:       # a new counter-staff login starts with the recommended set
            set_perms(obj, PRESET_PERMS[DEFAULT_STAFF_PRESET])

    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        user = form.instance
        if change and user.role == STAFF:          # like the owner's screen: what a permission needs comes with it
            set_perms(user, [f'{p.content_type.app_label}.{p.codename}'
                             for p in user.user_permissions.select_related('content_type')])

    def has_change_permission(self, request, obj=None):
        if obj is not None and obj.is_superuser and not request.user.is_superuser:
            return False                        # nobody below a superuser changes a superuser (or their password)
        return super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(GstSwitchLog)
class GstSwitchLogAdmin(ReadOnlyAdmin):
    list_display = ('at', 'company', 'turned_on', 'user')
    list_filter = ('company', 'turned_on')
    list_select_related = ('company', 'user')
