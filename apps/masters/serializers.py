# apps/masters/serializers.py
import re
from decimal import Decimal

from django.db import transaction
from rest_framework import serializers

from apps.accounts.serializers import check_gstin, check_state
from core.api import clean_text
from core.gst import fssai_problem, state_name
from core.numbering import next_counter
from core.permissions import can

from .models import Customer, DeliveryAddress, Driver, Product, Vehicle

MOBILE_HINT = 'Enter a 10-digit mobile number.'


def free_code(model, company, series, pattern):
    """The next code in the series that is not already used (codes typed in or imported earlier are skipped)."""
    while True:
        code = pattern.format(next_counter(company, series))
        if not model.objects.filter(company=company, code=code).exists():
            return code


def normalise_mobile(value, required=True):
    """'+91 98765-43210' → '9876543210'."""
    digits = re.sub(r'\D', '', str(value or ''))
    if len(digits) == 12 and digits.startswith('91'):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith('0'):
        digits = digits[1:]
    if not digits and not required:
        return ''
    if len(digits) != 10:
        raise serializers.ValidationError(MOBILE_HINT)
    return digits


class DeliveryAddressSerializer(serializers.ModelSerializer):
    id = serializers.IntegerField(required=False)

    class Meta:
        model = DeliveryAddress
        fields = ['id', 'label', 'address', 'landmark', 'area', 'map_link', 'receiver_name', 'receiver_mobile',
                  'is_default', 'is_active']
        extra_kwargs = {'receiver_mobile': {'max_length': 20}}

    def validate_label(self, value):
        return clean_text(value) or 'Main'

    def validate_address(self, value):
        value = (value or '').strip()
        if not value:
            raise serializers.ValidationError('Enter the drop address.')
        return value

    def validate_landmark(self, value):
        return clean_text(value)

    def validate_area(self, value):
        return clean_text(value)

    def validate_receiver_name(self, value):
        return clean_text(value)

    def validate_receiver_mobile(self, value):
        return normalise_mobile(value, required=False)


class CustomerListSerializer(serializers.ModelSerializer):
    area = serializers.SerializerMethodField()
    drop_address = serializers.SerializerMethodField()
    cans = serializers.IntegerField(read_only=True, default=0)
    due = serializers.DecimalField(max_digits=14, decimal_places=2, read_only=True, default=0)

    class Meta:
        model = Customer
        fields = ['id', 'code', 'name', 'contact_person', 'mobile', 'area', 'drop_address', 'gstin', 'is_active', 'cans', 'due']

    def get_area(self, obj):
        address = obj.default_address
        return address.area if address else ''

    def get_drop_address(self, obj):
        address = obj.default_address
        return address.address if address else ''


class CustomerSerializer(serializers.ModelSerializer):
    addresses = DeliveryAddressSerializer(many=True, required=False)
    state_name = serializers.SerializerMethodField()
    account = serializers.SerializerMethodField()
    credit_limit = serializers.DecimalField(max_digits=12, decimal_places=2, required=False, allow_null=True,
                                            max_value=1000000000)

    class Meta:
        model = Customer
        fields = ['id', 'code', 'name', 'contact_person', 'mobile', 'alt_mobile', 'email', 'credit_limit', 'billing_address', 'gstin',
                  'state_code', 'state_name', 'fssai_no', 'fssai_expiry', 'is_active', 'addresses', 'account', 'created_at',
                  'updated_at']
        read_only_fields = ['code', 'created_at', 'updated_at']
        extra_kwargs = {'mobile': {'max_length': 20}, 'alt_mobile': {'max_length': 20},
                        'fssai_no': {'max_length': 20}}           # spaces typed between the digits are taken out

    def get_state_name(self, obj):
        return state_name(obj.state_code)

    def get_account(self, obj):
        """Cans with the customer, deposit held, and the amount still due with how it is made up."""
        from apps.ledger.services import customer_balance, customer_cans
        if not obj.pk:
            return None
        return {**customer_cans(obj), **customer_balance(obj)}

    @property
    def _company(self):
        return self.context['request'].tenant

    def validate_name(self, value):
        value = clean_text(value)
        if not value:
            raise serializers.ValidationError('Enter the customer or shop name.')
        return value

    def validate_contact_person(self, value):
        return clean_text(value)

    def validate_mobile(self, value):
        value = normalise_mobile(value)
        clash = Customer.objects.filter(company=self._company, mobile=value)
        if self.instance:
            clash = clash.exclude(pk=self.instance.pk)
        other = clash.first()
        if other:
            raise serializers.ValidationError(f'This mobile number is already saved for {other.name} ({other.code}).')
        return value

    def validate_alt_mobile(self, value):
        return normalise_mobile(value, required=False)

    def validate_billing_address(self, value):
        value = (value or '').strip()
        if not value:
            raise serializers.ValidationError('Enter the billing address — it is printed on the invoice.')
        return value

    def validate_gstin(self, value):
        return check_gstin(value)

    def validate_state_code(self, value):
        return check_state(value)

    def validate_fssai_no(self, value):
        value = (value or '').replace(' ', '')
        if value and fssai_problem(value):
            raise serializers.ValidationError(fssai_problem(value))
        return value

    def validate_credit_limit(self, value):
        current = self.instance.credit_limit if self.instance is not None else None
        if value != current and not can(self.context['request'].user, 'masters.change_credit_limit'):
            raise serializers.ValidationError('The owner has not allowed you to set credit limits.')
        if value is not None and value < 0:
            raise serializers.ValidationError('A credit limit cannot be less than 0. Leave it empty for no limit.')
        return value

    def validate_is_active(self, value):
        if self.instance is not None and value != self.instance.is_active and not can(self.context['request'].user, 'masters.switch_customer'):
            raise serializers.ValidationError('The owner has not allowed you to switch customers on or off.')
        return value

    def validate(self, attrs):
        gstin = attrs.get('gstin', self.instance.gstin if self.instance else '')
        state = attrs.get('state_code', self.instance.state_code if self.instance else '')
        if gstin and state and gstin[:2] != state:
            raise serializers.ValidationError({'state_code': f'The GSTIN is from {state_name(gstin[:2])}, but the state chosen is {state_name(state)}.'})
        if gstin and not state:
            attrs['state_code'] = gstin[:2]
        elif not state and self._company.gst_enabled:
            attrs['state_code'] = self._company.state_code      # GST is ON: a blank state means the business's own state

        addresses = attrs.get('addresses')
        if addresses is not None:
            if self.instance is not None:
                own_ids = set(self.instance.addresses.values_list('id', flat=True))
                if any(a.get('id') and a['id'] not in own_ids for a in addresses):
                    raise serializers.ValidationError({'addresses': 'One of the drop locations does not belong to this customer.'})
            active = [a for a in addresses if a.get('is_active', True)]
            if not active and (self.instance is not None or addresses):
                raise serializers.ValidationError({'addresses': 'Keep at least one drop location.'})
            defaults = [a for a in active if a.get('is_default')]
            if len(defaults) > 1:
                raise serializers.ValidationError({'addresses': 'Only one drop location can be the default.'})
            for a in addresses:
                a['is_default'] = False
            if active:
                (defaults[0] if defaults else active[0])['is_default'] = True
        return attrs

    def _save_addresses(self, customer, addresses):
        existing = {a.id: a for a in customer.addresses.all()}
        for data in addresses:
            address_id = data.pop('id', None)
            if address_id:
                address = existing[address_id]
                for field, value in data.items():
                    setattr(address, field, value)
                address.save()
            else:
                DeliveryAddress.objects.create(customer=customer, **data)

    @transaction.atomic
    def create(self, validated_data):
        addresses = validated_data.pop('addresses', None) or [{
            'label': 'Main', 'address': validated_data['billing_address'], 'is_default': True, 'is_active': True,
        }]
        company = validated_data['company']
        validated_data['code'] = free_code(Customer, company, 'customer', 'CUST-{:04d}')
        customer = Customer.objects.create(**validated_data)
        self._save_addresses(customer, addresses)
        return customer

    @transaction.atomic
    def update(self, instance, validated_data):
        addresses = validated_data.pop('addresses', None)
        for field, value in validated_data.items():
            setattr(instance, field, value)
        instance.save()
        if addresses is not None:
            self._save_addresses(instance, addresses)
        return instance


class ProductSerializer(serializers.ModelSerializer):
    class Meta:
        model = Product
        fields = ['id', 'code', 'name', 'short_name', 'kind', 'unit', 'pack_size', 'default_rate', 'hsn', 'gst_rate',
                  'returnable_can', 'is_active']
        read_only_fields = ['code']

    def validate_name(self, value):
        value = clean_text(value)
        if not value:
            raise serializers.ValidationError('Enter the product or flavour name.')
        clash = Product.objects.filter(company=self.context['request'].tenant, name__iexact=value)
        if self.instance:
            clash = clash.exclude(pk=self.instance.pk)
        if clash.exists():
            raise serializers.ValidationError('A product with this name already exists.')
        return value

    def validate_pack_size(self, value):
        return clean_text(value)

    def validate_short_name(self, value):
        """The column heading on the driver's delivery sheet (VAN, CHO, BSC …): letters and digits only."""
        value = ''.join(str(value or '').split()).upper()
        if value and not value.isalnum():
            raise serializers.ValidationError('Use letters and numbers only, e.g. VAN or BSC.')
        return value

    def validate_default_rate(self, value):
        if value is None or value <= 0:
            raise serializers.ValidationError('The default rate must be more than 0.')
        return value

    def validate_hsn(self, value):
        value = re.sub(r'\s', '', value or '')
        if value and not re.fullmatch(r'\d{4}|\d{6}|\d{8}', value):
            raise serializers.ValidationError('An HSN code has 4, 6 or 8 digits.')
        return value

    def validate_gst_rate(self, value):
        if value is not None and not (Decimal('0') <= value <= Decimal('40')):
            raise serializers.ValidationError('GST % must be between 0 and 40.')
        return value

    def validate(self, attrs):
        company = self.context['request'].tenant
        merged = {f: attrs.get(f, getattr(self.instance, f, None)) for f in ('hsn', 'gst_rate', 'is_active')}
        if merged['is_active'] is None:
            merged['is_active'] = True
        if company.gst_enabled and merged['is_active'] and (not merged['hsn'] or merged['gst_rate'] is None):
            raise serializers.ValidationError({'hsn': 'GST billing is ON, so every active product needs an HSN code and GST %.'})
        return attrs

    @transaction.atomic
    def create(self, validated_data):
        validated_data['code'] = free_code(Product, validated_data['company'], 'product', 'P-{:03d}')
        return super().create(validated_data)


class CustomerRateItemSerializer(serializers.Serializer):
    product = serializers.IntegerField()
    rate = serializers.DecimalField(max_digits=12, decimal_places=2, allow_null=True)

    def validate_rate(self, value):
        if value is not None and value <= 0:
            raise serializers.ValidationError('A rate must be more than 0. Leave it empty to use the default rate.')
        return value


class DriverSerializer(serializers.ModelSerializer):
    class Meta:
        model = Driver
        fields = ['id', 'name', 'mobile', 'is_active']
        extra_kwargs = {'mobile': {'max_length': 20}}

    def validate_name(self, value):
        value = clean_text(value)
        if not value:
            raise serializers.ValidationError("Enter the driver's name.")
        return value

    def validate_mobile(self, value):
        return normalise_mobile(value)


class VehicleSerializer(serializers.ModelSerializer):
    class Meta:
        model = Vehicle
        fields = ['id', 'number', 'description', 'is_active']

    def validate_number(self, value):
        value = re.sub(r'[\s-]', '', value or '').upper()
        if not re.fullmatch(r'[A-Z0-9]{4,15}', value):
            raise serializers.ValidationError('Enter the vehicle number, e.g. MH12AB1234.')
        clash = Vehicle.objects.filter(company=self.context['request'].tenant, number=value)
        if self.instance:
            clash = clash.exclude(pk=self.instance.pk)
        if clash.exists():
            raise serializers.ValidationError('This vehicle is already in the list.')
        return value

    def validate_description(self, value):
        return clean_text(value)
