# core/tenant.py — request.tenant: the company a request works for, read the same way everywhere.
#
# Like the ERP's TenantMiddleware, but the company is never taken from something the browser sends (the ERP reads an
# X-Tenant-ID header and then has to check it). Here it comes from the signed sign-in token: core/auth.py fills in
# request.tenant when it accepts the token, and core/permissions.IsCompanyUser refuses any request whose tenant is not
# the signed-in user's own company. This middleware only makes sure the attribute is always there (None until then),
# also for the Django admin and the health check.


class TenantMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.tenant = None
        return self.get_response(request)


def set_tenant(request, company):
    """Called by the token check (core/auth.py) once the token is accepted."""
    raw = getattr(request, '_request', request)          # the Django request behind DRF's
    raw.tenant = company
