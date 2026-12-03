# apps/masters/models.py — one-time setup lists reused on every order: customers (with drop locations), products,
# customer-specific rates, drivers and vehicles. Nothing here is ever deleted; records are switched off instead.
from django.db import models
from django.db.models.functions import Lower

from core.models import CompanyModel


class Customer(CompanyModel):
    code = models.CharField(max_length=20)                  # CUST-0001, given by the system
    name = models.CharField(max_length=120)                 # customer / shop name
    contact_person = models.CharField(max_length=80, blank=True)
    mobile = models.CharField(max_length=10)
    alt_mobile = models.CharField(max_length=10, blank=True)
    email = models.EmailField(max_length=120, blank=True)
    billing_address = models.TextField()
    gstin = models.CharField(max_length=15, blank=True)
    state_code = models.CharField(max_length=2, blank=True)  # blank = same state as the business
    fssai_no = models.CharField('FSSAI licence no.', max_length=14, blank=True)      # printed on the invoice when given
    fssai_expiry = models.DateField('FSSAI licence valid until', null=True, blank=True)
    # what the customer may owe at most (orders not cancelled, bill + can deposit, less payments); empty = no limit
    credit_limit = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['name', 'id']
        constraints = [
            models.UniqueConstraint(fields=['company', 'code'], name='uniq_customer_code'),
            models.UniqueConstraint(fields=['company', 'mobile'], name='uniq_customer_mobile'),
        ]
        indexes = [models.Index(fields=['company', 'name'], name='customer_name')]
        permissions = [('switch_customer', 'Can switch customers on and off'),
                       ('change_credit_limit', "Can set customers' credit limits")]

    def __str__(self):
        return f'{self.name} ({self.mobile})'

    @property
    def default_address(self):
        return next((a for a in self.addresses.all() if a.is_default and a.is_active), None)


class DeliveryAddress(models.Model):
    """A drop location. Every customer has at least one (the default); a cafe chain can have one per outlet."""
    customer = models.ForeignKey(Customer, on_delete=models.CASCADE, related_name='addresses')
    label = models.CharField(max_length=40, default='Main')
    address = models.TextField()
    landmark = models.CharField(max_length=120, blank=True)
    area = models.CharField(max_length=60, blank=True)      # route / zone, used to sort the trip sheet
    map_link = models.URLField(max_length=500, blank=True)  # printed as a QR code on the challan
    receiver_name = models.CharField(max_length=80, blank=True)
    receiver_mobile = models.CharField(max_length=10, blank=True)
    is_default = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['-is_default', 'id']

    def __str__(self):
        return f'{self.label}: {self.address[:40]}'

    def drop_details(self):
        """The drop box printed on the challan — copied onto each trip so later edits never change old challans."""
        customer = self.customer
        return {
            'shop': customer.name,
            'label': self.label,
            'receiver_name': self.receiver_name or customer.contact_person,
            'receiver_mobile': self.receiver_mobile or customer.mobile,
            'address': self.address,
            'landmark': self.landmark,
            'area': self.area,
            'map_link': self.map_link,
        }


class Product(CompanyModel):
    PLAIN, FLAVOUR = 'plain', 'flavour'
    KINDS = [(PLAIN, 'Plain mix'), (FLAVOUR, 'Flavour')]
    UNITS = [('L', 'Litre'), ('Kg', 'Kg'), ('Pack', 'Pack')]

    code = models.CharField(max_length=20)                  # P-001, given by the system
    name = models.CharField(max_length=80)
    short_name = models.CharField(max_length=6, blank=True)   # column heading on the driver's delivery sheet, e.g. VAN
    kind = models.CharField(max_length=10, choices=KINDS, default=FLAVOUR)
    unit = models.CharField(max_length=6, choices=UNITS, default='L')
    pack_size = models.CharField(max_length=30, blank=True)  # printing only, e.g. "5 L can"
    default_rate = models.DecimalField(max_digits=12, decimal_places=2)
    hsn = models.CharField(max_length=8, blank=True)
    gst_rate = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    returnable_can = models.BooleanField(default=True)        # goes out in returnable cans (litre products)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['kind', 'name', 'id']    # plain mix first, then flavours A–Z (the order screen's tile order)
        constraints = [
            models.UniqueConstraint(fields=['company', 'code'], name='uniq_product_code'),
            models.UniqueConstraint(Lower('name'), 'company', name='uniq_product_name'),
        ]

    def __str__(self):
        return self.name


class CustomerRate(models.Model):
    """A price agreed with one customer for one product; it pre-fills instead of the default rate."""
    customer = models.ForeignKey(Customer, on_delete=models.CASCADE, related_name='rates')
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='customer_rates')
    rate = models.DecimalField(max_digits=12, decimal_places=2)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['customer', 'product'], name='uniq_customer_rate')]


class Driver(CompanyModel):
    name = models.CharField(max_length=80)
    mobile = models.CharField(max_length=10)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['-is_active', 'name', 'id']

    def __str__(self):
        return self.name


class Vehicle(CompanyModel):
    number = models.CharField(max_length=20)                # MH12AB1234
    description = models.CharField(max_length=60, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['-is_active', 'number', 'id']
        constraints = [models.UniqueConstraint(fields=['company', 'number'], name='uniq_vehicle_number')]

    def __str__(self):
        return self.number
