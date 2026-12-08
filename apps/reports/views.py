# apps/reports/views.py
from django.http import HttpResponse
from django.utils import timezone
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.sales.views import date_param
from core.permissions import REPORT_PERMS, IsCompanyUser, can, need

from .exports import to_excel, to_pdf
from .reports import REPORTS, home

MAX_DAYS = 400


class HomeView(APIView):
    def get(self, request):
        data = home(request.tenant)
        if not can(request.user, 'reports.view_money_figures'):
            for key in ('sales_today', 'received_today', 'customer_dues', 'customers_owing'):
                data['kpis'].pop(key, None)
        if not can(request.user, 'ledger.hand_over_payment'):
            data['kpis'].pop('with_staff', None)
            data['kpis'].pop('owed_to_staff', None)
        if not can(request.user, 'sales.approve_credit'):
            data['kpis'].pop('awaiting_approval', None)
        if not can(request.user, 'ledger.view_expense'):        # also off when the plan has no expense book
            data['kpis'].pop('expenses_month', None)
        return Response(data)


class ReportView(APIView):
    """GET /api/reports/<name>/?date=… or ?date_from=…&date_to=… [&customer=…|&driver=…] [&export=xlsx|pdf]"""
    def get(self, request, name):
        if name not in REPORTS:
            raise NotFound('There is no such report.')
        func, period = REPORTS[name]
        need(request.user, REPORT_PERMS[name])
        today = timezone.localdate()
        kwargs = {}
        if period == 'none':
            pass
        elif period == 'day':
            kwargs['day'] = date_param(request, 'date') or today
        else:
            date_from = date_param(request, 'date_from') or today.replace(day=1)
            date_to = date_param(request, 'date_to') or today
            if date_from > date_to:
                raise ValidationError({'detail': 'The "from" date is after the "to" date.'})
            if (date_to - date_from).days > MAX_DAYS:
                raise ValidationError({'detail': 'Choose a period of about a year or less.'})
            kwargs.update(date_from=date_from, date_to=date_to)
        for key in ('customer', 'driver'):
            raw = request.query_params.get(key, '')
            if raw:
                if not raw.isdigit():
                    raise ValidationError({'detail': f'Unknown {key}.'})
                kwargs[key] = int(raw)
        receiver = request.query_params.get('receiver', '')
        if receiver:
            kwargs['receiver'] = receiver
        company = request.tenant
        report = func(company, **kwargs)

        export = request.query_params.get('export', '')
        if export in ('xlsx', 'pdf'):
            need(request.user, 'reports.export_report')
            stamp = (kwargs.get('day') or kwargs.get('date_from') or today).strftime('%Y-%m-%d')
            filename = f'{name}-{stamp}.{export}'
            if export == 'xlsx':
                body = to_excel(report, company.name)
                kind = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
            else:
                body = to_pdf(report, company.name)
                kind = 'application/pdf'
            response = HttpResponse(body, content_type=kind)
            response['Content-Disposition'] = f'attachment; filename="{filename}"'
            return response
        return Response(report)


class ReportListView(APIView):
    """The reports this login may open (an empty list hides the Reports page)."""
    permission_classes = [IsCompanyUser]

    def get(self, request):
        return Response([{'name': name, 'period': period} for name, (_, period) in REPORTS.items()
                         if can(request.user, REPORT_PERMS[name])])
