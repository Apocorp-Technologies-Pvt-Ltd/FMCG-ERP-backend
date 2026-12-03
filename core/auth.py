# core/auth.py — sign-in tokens.
#
# A token carries the user's company ("cid") and a fingerprint of their password ("pwv"). Every request reloads the
# user, so a switched-off user, a switched-off company or a changed password ends access at once — not when the
# token runs out.
import hashlib
import zoneinfo

from django.utils import timezone
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.exceptions import InvalidToken
from rest_framework_simplejwt.settings import api_settings
from rest_framework_simplejwt.tokens import RefreshToken

from core.tenant import set_tenant

SIGN_IN_AGAIN = 'Please sign in again.'


def password_version(user):
    return hashlib.sha256(user.password.encode()).hexdigest()[:16]


def issue_tokens(user):
    refresh = RefreshToken.for_user(user)
    refresh['cid'] = user.company_id
    refresh['pwv'] = password_version(user)
    return {'access': str(refresh.access_token), 'refresh': str(refresh)}


def check_token_user(user, token):
    """The rules every token must pass, for normal requests and for token renewal alike."""
    if user is None or not user.is_active:
        raise AuthenticationFailed('Your login is switched off. Contact the owner.', code='user_inactive')
    if not user.company.is_active:
        raise AuthenticationFailed('This company account is switched off.', code='company_inactive')
    if token.get('cid') != user.company_id or token.get('pwv') != password_version(user):
        raise AuthenticationFailed(SIGN_IN_AGAIN, code='token_stale')


def activate_company_time_zone(company):
    """'Today', the order date and report days follow the company's clock."""
    try:
        timezone.activate(zoneinfo.ZoneInfo(company.time_zone or 'Asia/Kolkata'))
    except (zoneinfo.ZoneInfoNotFoundError, ValueError):
        timezone.deactivate()


class CompanyJWTAuthentication(JWTAuthentication):
    def get_user(self, validated_token):
        from apps.accounts.models import User
        try:
            user_id = validated_token[api_settings.USER_ID_CLAIM]
        except KeyError as exc:
            raise InvalidToken(SIGN_IN_AGAIN) from exc
        user = User.objects.select_related('company', 'company__subscription').filter(pk=user_id).first()
        check_token_user(user, validated_token)
        return user

    def authenticate(self, request):
        result = super().authenticate(request)
        if result is not None:
            company = result[0].company
            set_tenant(request, company)         # request.tenant: the company named in the signed token (core/tenant.py)
            activate_company_time_zone(company)
        return result
