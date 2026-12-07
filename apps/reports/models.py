# apps/reports/models.py — no tables: only the permissions for the reports and the Home figures, so they show in the
# Django permission lists ("reports | report | Can see the Daily sales report") like every other permission.
from django.db import models


class Report(models.Model):
    class Meta:
        managed = False                  # no table in the database
        default_permissions = ()
        permissions = [
            ('view_daily_sales', 'Can see the Daily sales report'),
            ('view_sales_by_customer', 'Can see the Sales by customer report'),
            ('view_sales_by_product', 'Can see the Sales by product report'),
            ('view_delivery_status', 'Can see the Delivery status report'),
            ('view_payments_report', 'Can see the Payments received report'),
            ('view_cans_report', 'Can see the Cans with customers report'),
            ('view_pending_payments', 'Can see the Pending payments report'),
            ('view_dues', 'Can see the Customer dues report'),
            ('view_cancelled_invoices', 'Can see the Cancelled invoices report'),
            ('view_invoice_register', 'Can see the Invoice register'),
            ('view_challan_register', 'Can see the Delivery challan register'),
            ('view_pending_orders', 'Can see the Pending orders report'),
            ('view_price_lists', 'Can see the Customer price lists report'),
            ('view_expenses', 'Can see the expense reports (register, by category)'),
            ('export_report', 'Can export reports to Excel and PDF'),
            ('view_money_figures', 'Can see money figures on Home'),
        ]
