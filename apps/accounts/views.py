# apps/accounts/views.py — sign-in, my account, settings, the GST switch and users.
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.db.models import Q
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.exceptions import AuthenticationFailed, ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.tokens import RefreshToken

from core.api import CompanyViewSet
from core.auth import SIGN_IN_AGAIN, check_token_user, issue_tokens
from core.exceptions import RuleError
from core.gst import STATE_CHOICES
from core.models import audit
from core.permissions import IsOwner, OwnerCanChange, catalogue, need

from .backends import CompanyBackend, LoginRefused
from .models import Company, GstSwitchLog, User
from .serializers import CompanySettingsSerializer, UserSerializer, me_payload


class PublicView(APIView):
    """No sign-in needed. A refused sign-in still answers 401, so the app knows to show the sign-in page."""
    authentication_classes = []
    permission_classes = [AllowAny]

    def get_authenticate_header(self, request):
        return 'Bearer'


class LoginView(PublicView):
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'login'

    def post(self, request):
        code = str(request.data.get('company_code', '')).strip().lower()
        username = str(request.data.get('username', '')).strip().lower()
        password = str(request.data.get('password', ''))
        if not code or not username or not password:
            raise ValidationError({'detail': 'Fill in company code, username and password.'})
        try:
            user = CompanyBackend().authenticate(request, company_code=code, username=username, password=password)
        except LoginRefused as exc:
            raise AuthenticationFailed(str(exc)) from exc
        return Response({**issue_tokens(user), **me_payload(user)})


class RefreshView(PublicView):
    """Swaps a refresh token for a new pair (the old one stops working). Re-checks the user every time."""

    def post(self, request):
        try:
            old = RefreshToken(str(request.data.get('refresh', '')))
        except TokenError as exc:
            raise AuthenticationFailed(SIGN_IN_AGAIN) from exc
        user = User.objects.select_related('company').filter(pk=old.get('user_id')).first()
        check_token_user(user, old)
        try:
            old.blacklist()
        except Exception:        # already rotated by a parallel request: fine, it is dead either way
            pass
        return Response(issue_tokens(user))


class LogoutView(PublicView):
    def post(self, request):
        try:
            RefreshToken(str(request.data.get('refresh', ''))).blacklist()
        except Exception:
            pass
        return Response(status=status.HTTP_204_NO_CONTENT)


class MeView(APIView):
    def get(self, request):
        return Response(me_payload(request.user))


class ChangePasswordView(APIView):
    view_only_ok = True                         # a view-only company can still change its passwords (core/plans.py)

    def post(self, request):
        user = request.user
        need(user, 'accounts.change_own_password')       # owners always; counter staff only if the owner allows it
        if not user.check_password(str(request.data.get('current_password', ''))):
            raise ValidationError({'current_password': 'Your current password is not right.'})
        new = str(request.data.get('new_password', ''))
        try:
            validate_password(new, user)
        except DjangoValidationError as exc:
            raise ValidationError({'new_password': exc.messages}) from exc
        user.set_password(new)
        user.save(update_fields=['password'])
        audit(user, 'password_changed', 'user', user.pk, user.username)
        return Response(issue_tokens(user))       # this device stays signed in; every other one is signed out


class MetaView(APIView):
    """Lists the screens need: states, units, statuses, reasons."""

    def get(self, request):
        from apps.logistics.models import Dispatch
        from apps.masters.models import Product
        from apps.sales.models import SalesOrder
        pairs = lambda choices: [{'value': v, 'label': label} for v, label in choices]  # noqa: E731
        return Response({
            'states': [{'value': code, 'label': name} for code, name in STATE_CHOICES],
            'units': pairs(Product.UNITS),
            'product_kinds': pairs(Product.KINDS),
            'order_statuses': pairs(SalesOrder.STATUSES),
            'delivery_types': pairs(SalesOrder.DELIVERY_TYPES),
            'fail_reasons': pairs(Dispatch.FAIL_REASONS),
            'access': catalogue(),               # the permissions the owner can give, and the ready-made sets
        })


class SettingsView(APIView):
    """Everyone reads (printing needs the business details); only the owner changes."""
    permission_classes = [OwnerCanChange]

    def get(self, request):
        return Response(CompanySettingsSerializer(request.tenant).data)

    def patch(self, request):
        company = request.tenant
        before = CompanySettingsSerializer(company).data
        serializer = CompanySettingsSerializer(company, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        after = serializer.data
        changed = sorted(k for k in after if k != 'logo' and before.get(k) != after.get(k))
        if before.get('logo') != after.get('logo'):
            changed.append('logo')
        if changed:
            audit(request.user, 'settings_changed', 'settings', company.pk, ', '.join(changed),
                  changes={k: [before.get(k), after.get(k)] for k in changed if k != 'logo'})
        return Response(after)


class GstSwitchView(APIView):
    """Switches GST billing ON or OFF. Only invoices made after the switch change; old ones reprint as issued."""
    permission_classes = [IsOwner]

    def post(self, request):
        from apps.masters.models import Product
        enabled = request.data.get('enabled')
        if not isinstance(enabled, bool):
            raise ValidationError({'detail': 'Say whether GST billing should be on (true) or off (false).'})
        with transaction.atomic():
            company = Company.objects.select_for_update().get(pk=request.tenant.pk)
            if company.gst_enabled != enabled:
                if enabled:
                    problems = []
                    if not company.gstin:
                        problems.append('Fill in the business GSTIN.')
                    if not company.state_code:
                        problems.append('Choose the business state.')
                    missing = list(Product.objects.filter(company=company, is_active=True)
                                   .filter(Q(hsn='') | Q(gst_rate__isnull=True)).order_by('name')
                                   .values_list('name', flat=True))
                    if missing:
                        shown = ', '.join(missing[:8]) + (f' and {len(missing) - 8} more' if len(missing) > 8 else '')
                        problems.append(f'Add the HSN code and GST % to these products: {shown}.')
                    if problems:
                        raise RuleError({'detail': 'GST billing cannot be switched on yet.', 'problems': problems})
                company.gst_enabled = enabled
                company.save(update_fields=['gst_enabled'])
                GstSwitchLog.objects.create(company=company, turned_on=enabled, user=request.user)
                audit(request.user, 'gst_on' if enabled else 'gst_off', 'settings', company.pk, 'GST billing')
        request.user.company = request.tenant = company
        return Response(CompanySettingsSerializer(company).data)


class GstLogView(APIView):
    permission_classes = [IsOwner]

    def get(self, request):
        rows = GstSwitchLog.objects.filter(company=request.tenant).select_related('user')[:100]
        return Response([{'turned_on': r.turned_on, 'at': r.at, 'by': r.user.display_name} for r in rows])


class UserViewSet(CompanyViewSet):
    queryset = User.objects.order_by('-is_active', 'role', 'username')
    serializer_class = UserSerializer
    permission_classes = [IsOwner]
    pagination_class = None

    def perform_create(self, serializer):
        user = serializer.save()
        audit(self.request.user, 'user_added', 'user', user.pk, user.username, role=user.role)

    def perform_update(self, serializer):
        password_reset = bool(serializer.validated_data.get('password'))
        user = serializer.save()
        audit(self.request.user, 'user_changed', 'user', user.pk, user.username,
              fields=sorted(k for k in serializer.validated_data if k != 'password'), password_reset=password_reset)

    @action(detail=True, methods=['post'])
    def unlock(self, request, pk=None):
        user = self.get_object()
        user.failed_logins = 0
        user.locked_until = None
        user.save(update_fields=['failed_logins', 'locked_until'])
        audit(request.user, 'user_unlocked', 'user', user.pk, user.username)
        return Response(UserSerializer(user, context={'request': request}).data)


class AuditLogView(APIView):
    permission_classes = [IsOwner]

    def get(self, request):
        from core.models import AuditLog
        rows = AuditLog.objects.filter(company=request.tenant).select_related('user')[:200]
        return Response([{'at': r.at, 'by': r.user.display_name if r.user else '', 'action': r.action,
                          'target': r.target, 'label': r.label, 'detail': r.detail} for r in rows])
