# apps/accounts/serializers.py
import base64
import binascii
import re

from django.contrib.auth.password_validation import validate_password
from django.db import transaction
from django.utils import timezone
from rest_framework import serializers

from core import plans
from core.api import clean_text
from core.gst import STATES, fssai_problem, gstin_problem, pan_problem, state_name
from core.permissions import (ALL_PERMS, DEFAULT_STAFF_PRESET, OWNER, PRESET_PERMS, STAFF, blocked_perms, perms_of,
                              set_perms, with_needs)

from .models import Company, User

PREFIX_RE = re.compile(r'^[A-Z0-9]{1,4}$')
LOGO_RE = re.compile(r'^data:image/(png|jpeg|webp);base64,([A-Za-z0-9+/]+={0,2})$')
LOGO_MAX_BYTES = 300 * 1024
COLOR_RE = re.compile(r'^#[0-9A-Fa-f]{6}$')
MAX_TERMS_LINES = 5
NEWLINE = chr(10)
USERNAME_RE = re.compile(r'^[a-z0-9._-]{3,40}$')


def check_logo(value):
    if not value:
        return ''
    match = LOGO_RE.match(value)
    if not match:
        raise serializers.ValidationError('The logo must be a PNG, JPEG or WebP picture.')
    try:
        raw = base64.b64decode(match.group(2), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise serializers.ValidationError('The logo picture is damaged. Please choose it again.') from exc
    if len(raw) > LOGO_MAX_BYTES:
        raise serializers.ValidationError('The logo is bigger than 300 KB. Please use a smaller picture.')
    kind = match.group(1)
    looks_right = {
        'png': raw.startswith(b'\x89PNG\r\n\x1a\n'),
        'jpeg': raw.startswith(b'\xff\xd8\xff'),
        'webp': raw[:4] == b'RIFF' and raw[8:12] == b'WEBP',
    }[kind]
    if not looks_right:
        raise serializers.ValidationError('The logo file is not a real picture.')
    return value


def check_gstin(value):
    value = (value or '').strip().upper()
    if value:
        problem = gstin_problem(value)
        if problem:
            raise serializers.ValidationError(problem)
    return value


def check_state(value):
    value = (value or '').strip()
    if value and value not in STATES:
        raise serializers.ValidationError('Choose a state from the list.')
    return value


class CompanySettingsSerializer(serializers.ModelSerializer):
    state_name = serializers.SerializerMethodField()

    class Meta:
        model = Company
        fields = ['code', 'name', 'address', 'mobile', 'email', 'logo', 'logo_has_name', 'brand_name', 'fssai_no', 'fssai_expiry',
                  'gst_enabled', 'gstin', 'state_code', 'state_name', 'pan', 'bank_details', 'invoice_title', 'footer_note',
                  'declaration', 'doc_color',
                  'prefix_order', 'prefix_invoice', 'prefix_tax_invoice', 'prefix_challan', 'fy_start_month',
                  'show_discount', 'rate_warning_pct', 'paper_size', 'invoice_copies', 'can_size_litres', 'can_deposit']
        read_only_fields = ['code', 'gst_enabled', 'can_size_litres']     # a can is 10 litres (apps/sales/cans.py)
        extra_kwargs = {'fssai_no': {'max_length': 20}}                    # spaces between the digits are taken out

    def get_state_name(self, obj):
        return state_name(obj.state_code)

    def validate_name(self, value):
        value = clean_text(value)
        if not value:
            raise serializers.ValidationError('Business name is needed — it is printed on every document.')
        return value

    def validate_invoice_title(self, value):
        return clean_text(value) or 'Invoice'

    def validate_logo(self, value):
        return check_logo(value)

    def validate_gstin(self, value):
        return check_gstin(value)

    def validate_state_code(self, value):
        return check_state(value)

    def validate_brand_name(self, value):
        return clean_text(value)

    def validate_fssai_no(self, value):
        value = (value or '').replace(' ', '')
        if value and fssai_problem(value):
            raise serializers.ValidationError(fssai_problem(value))
        return value

    def validate_pan(self, value):
        return (value or '').strip().upper()            # checked against the GSTIN in validate()

    def validate_footer_note(self, value):
        lines = [' '.join(line.split()) for line in str(value or '').splitlines()]
        lines = [line for line in lines if line]
        if len(lines) > MAX_TERMS_LINES:
            raise serializers.ValidationError(f'At most {MAX_TERMS_LINES} lines.')
        return NEWLINE.join(lines)

    def validate_declaration(self, value):
        value = NEWLINE.join(' '.join(line.split()) for line in str(value or '').splitlines()).strip()
        if len(value) > 600:
            raise serializers.ValidationError('Keep the declaration under 600 characters.')
        return value

    def validate_doc_color(self, value):
        if not COLOR_RE.match(value or ''):
            raise serializers.ValidationError('Choose a colour.')
        red, green, blue = (int(value[i:i + 2], 16) / 255 for i in (1, 3, 5))
        if 0.2126 * red + 0.7152 * green + 0.0722 * blue > 0.6:
            raise serializers.ValidationError('This colour is too light: white headings on it could not be read. Choose a darker one.')
        return value.upper()

    def validate_rate_warning_pct(self, value):
        if value is not None and not (0 < value <= 100):
            raise serializers.ValidationError('Use a number between 1 and 100, or leave it empty for no warning.')
        return value

    def validate_can_deposit(self, value):
        if value is None or not (0 <= value <= 100000):
            raise serializers.ValidationError('Enter the deposit per can in rupees (0 for no deposit).')
        return value

    def _prefix(self, value):
        value = (value or '').strip().upper()
        if not PREFIX_RE.match(value):
            raise serializers.ValidationError('Use 1 to 4 capital letters or digits (keeps tax invoice numbers within 16 characters).')
        return value

    validate_prefix_order = validate_prefix_invoice = validate_prefix_tax_invoice = validate_prefix_challan = _prefix

    def validate(self, attrs):
        current = {f: getattr(self.instance, f) for f in ('prefix_order', 'prefix_invoice', 'prefix_tax_invoice',
                                                           'prefix_challan', 'gstin', 'state_code', 'fy_start_month', 'pan')}
        merged = {**current, **attrs}
        prefixes = [merged[f] for f in ('prefix_order', 'prefix_invoice', 'prefix_tax_invoice', 'prefix_challan')]
        if len(set(prefixes)) != len(prefixes):
            raise serializers.ValidationError({'prefix_invoice': 'Each document needs its own prefix.'})
        if self.instance.gst_enabled and (not merged['gstin'] or not merged['state_code']):
            raise serializers.ValidationError({'gstin': 'GST billing is ON, so GSTIN and state are needed. Switch GST off first to clear them.'})
        if merged['gstin'] and merged['state_code'] and merged['gstin'][:2] != merged['state_code']:
            raise serializers.ValidationError({'state_code': f'The GSTIN is from {state_name(merged["gstin"][:2])}, but the state chosen is {state_name(merged["state_code"])}.'})
        if merged['gstin'] and not merged['state_code']:
            attrs['state_code'] = merged['gstin'][:2]
        if merged['pan'] and ('pan' in attrs or 'gstin' in attrs):
            problem = pan_problem(merged['pan'], merged['gstin'])
            if problem:
                raise serializers.ValidationError({'pan': problem})
        return attrs


class UserSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, required=False, trim_whitespace=False)
    locked = serializers.SerializerMethodField()
    # the app permissions of a counter-staff login (core/permissions.py PERMISSIONS); an owner has every one
    permissions = serializers.ListField(child=serializers.CharField(max_length=60), required=False, max_length=len(ALL_PERMS))

    class Meta:
        model = User
        fields = ['id', 'username', 'full_name', 'mobile', 'role', 'is_active', 'permissions', 'password', 'locked',
                  'last_login', 'created_at']
        read_only_fields = ['last_login', 'created_at']

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data['permissions'] = perms_of(instance, plan=False)       # as given: kept while a module is off the plan
        return data

    def validate_permissions(self, value):
        unknown = sorted(set(value) - set(ALL_PERMS))
        if unknown:
            raise serializers.ValidationError(f'Unknown permission: {", ".join(unknown)}.')
        return with_needs(value)                  # what they need comes with them

    def get_locked(self, obj):
        return bool(obj.locked_until and obj.locked_until > timezone.now())

    @property
    def _me(self):
        return self.context['request'].user

    def validate_username(self, value):
        value = (value or '').strip().lower()
        if not USERNAME_RE.match(value):
            raise serializers.ValidationError('3 to 40 small letters, digits, dot, dash or underscore — no spaces.')
        clash = User.objects.filter(company=self._me.company, username=value)
        if self.instance:
            clash = clash.exclude(pk=self.instance.pk)
        if clash.exists():
            raise serializers.ValidationError('This username is already taken.')
        return value

    def validate_full_name(self, value):
        return clean_text(value)

    def validate_password(self, value):
        user = self.instance or User(company=self._me.company, username=self.initial_data.get('username', ''))
        validate_password(value, user)
        return value

    def validate(self, attrs):
        if self.instance is None and not attrs.get('password'):
            raise serializers.ValidationError({'password': 'Set a password for the new user.'})
        if self.instance is not None:
            role = attrs.get('role', self.instance.role)
            active = attrs.get('is_active', self.instance.is_active)
            if self.instance.pk == self._me.pk and (role != OWNER or not active):
                raise serializers.ValidationError({'role': 'You cannot remove your own owner access.'})
            if self.instance.role == OWNER and (role != OWNER or not active):
                others = User.objects.filter(company=self._me.company, role=OWNER, is_active=True).exclude(pk=self.instance.pk)
                if not others.exists():
                    raise serializers.ValidationError({'role': 'The company needs at least one active owner.'})
        return attrs

    @transaction.atomic
    def create(self, validated_data):
        password = validated_data.pop('password')
        perms = validated_data.pop('permissions', None)
        company = Company.objects.select_for_update().get(pk=self._me.company_id)   # one login at a time per company
        if validated_data.get('is_active', True):
            plans.check_free_login(company)
        user = User.objects.create_user(company=company, password=password, **validated_data)
        if user.role == STAFF:
            set_perms(user, PRESET_PERMS[DEFAULT_STAFF_PRESET] if perms is None else perms)
        return user

    @transaction.atomic
    def update(self, instance, validated_data):
        password = validated_data.pop('password', None)
        perms = validated_data.pop('permissions', None)
        if validated_data.get('is_active') and not instance.is_active:     # switched back on: needs a free login
            plans.check_free_login(Company.objects.select_for_update().get(pk=instance.company_id), user=instance)
        for field, value in validated_data.items():
            setattr(instance, field, value)
        if password:
            instance.set_password(password)       # also ends every sign-in this user had (see core/auth.py)
            instance.failed_logins = 0
            instance.locked_until = None
        instance.save()
        if perms is not None and instance.role == STAFF:
            set_perms(instance, perms)
        return instance


def me_payload(user):
    company = user.company
    return {
        'user': {'id': user.id, 'username': user.username, 'name': user.display_name, 'role': user.role,
                 'perms': perms_of(user)},
        'company': {'code': company.code, 'name': company.name, 'gst_enabled': company.gst_enabled,
                    'state_code': company.state_code, 'fy_start_month': company.fy_start_month,
                    'can_size_litres': company.can_size_litres, 'can_deposit': company.can_deposit,
                    'show_discount': company.show_discount, 'rate_warning_pct': company.rate_warning_pct,
                    'paper_size': company.paper_size, 'has_logo': bool(company.logo),
                    # the subscription: plan, today's state (view only?), modules, logins (core/plans.py)
                    'plan': {**plans.summary(company), 'blocked_perms': blocked_perms(company)}},
    }
