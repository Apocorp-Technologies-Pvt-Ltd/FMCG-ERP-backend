# core/health.py — GET /api/health/ for the load balancer (AWS ALB target group / ECS / App Runner health check).
# No sign-in, no data: it only says whether the app can reach its database, and answers 503 when it cannot, so AWS
# replaces a broken container.
#
# It runs as the FIRST middleware, before Django checks the host name and before any HTTPS redirect: the load
# balancer calls it by the container's private IP over plain HTTP, which ALLOWED_HOSTS would otherwise refuse.
from django.db import connection
from django.http import JsonResponse

PATH = '/api/health/'


def database_ok():
    try:
        with connection.cursor() as cursor:
            cursor.execute('SELECT 1')
            cursor.fetchone()
        return True
    except Exception:
        return False


class HealthCheckMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.path != PATH:
            return self.get_response(request)
        if request.method not in ('GET', 'HEAD'):
            response = JsonResponse({'detail': 'Method not allowed.'}, status=405)
            response['Allow'] = 'GET, HEAD'
        elif database_ok():
            response = JsonResponse({'status': 'ok', 'database': 'ok'})
        else:
            response = JsonResponse({'status': 'error', 'database': 'unreachable'}, status=503)
        response['Cache-Control'] = 'no-store'
        return response
