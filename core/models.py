# core/models.py — the base every company-owned record uses, document number counters and the audit log.
from django.conf import settings
from django.db import models


class CompanyModel(models.Model):
    """A record that belongs to one company. Every query in the API is filtered by the signed-in user's company."""
    company = models.ForeignKey('accounts.Company', on_delete=models.PROTECT, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class Sequence(models.Model):
    """The last number used in one series (orders, invoices, …) for one financial year. See core/numbering.py."""
    company = models.ForeignKey('accounts.Company', on_delete=models.CASCADE, related_name='+')
    series = models.CharField(max_length=20)
    fy = models.CharField(max_length=10, blank=True)     # '26-27'; blank for series that never reset (customer codes)
    last = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['company', 'series', 'fy'], name='uniq_sequence')]

    def __str__(self):
        return f'{self.series} {self.fy}: {self.last}'


class AuditLog(models.Model):
    """Who did what: cancellations, edits after printing, rate and settings changes, GST switches, user changes."""
    company = models.ForeignKey('accounts.Company', on_delete=models.CASCADE, related_name='+')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    action = models.CharField(max_length=40)
    target = models.CharField(max_length=40)
    target_id = models.CharField(max_length=40, blank=True)
    label = models.CharField(max_length=160, blank=True)
    detail = models.JSONField(default=dict, blank=True)
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-at', '-id']
        indexes = [models.Index(fields=['company', '-at'], name='audit_company_at')]

    def __str__(self):
        return f'{self.at:%Y-%m-%d %H:%M} {self.action} {self.target} {self.label}'


def audit(user, action, target, target_id='', label='', **detail):
    AuditLog.objects.create(company_id=user.company_id, user=user, action=action, target=target,
                            target_id=str(target_id), label=str(label)[:160], detail=detail)
