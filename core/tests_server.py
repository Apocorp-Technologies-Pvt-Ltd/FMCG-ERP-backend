# Checks of how the app behaves on the server (AWS): health check, which web addresses may call the API, unknown
# host names refused, and the security headers.
from unittest import mock

from django.db import connection
from django.test import TestCase, override_settings

APP = 'https://sales.example.com'


class Health(TestCase):
    def test_health_needs_no_sign_in_and_shows_no_data(self):
        response = self.client.get('/api/health/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'status': 'ok', 'database': 'ok'})
        self.assertEqual(response['Cache-Control'], 'no-store')

    def test_health_reports_a_broken_database(self):
        with mock.patch.object(connection, 'cursor', side_effect=Exception('down')):
            response = self.client.get('/api/health/')
        self.assertEqual(response.status_code, 503)

    @override_settings(DEBUG=False, ALLOWED_HOSTS=['api.sales.example.com'], SECURE_SSL_REDIRECT=True)
    def test_load_balancer_check_by_private_ip_over_http(self):
        # the ALB calls http://10.0.1.23:8000/api/health/ — no allowed host name, no HTTPS
        self.assertEqual(self.client.get('/api/health/', HTTP_HOST='10.0.1.23:8000').status_code, 200)
        self.assertEqual(self.client.get('/api/meta/', HTTP_HOST='10.0.1.23:8000').status_code, 400)

    def test_health_is_read_only(self):
        self.assertEqual(self.client.post('/api/health/').status_code, 405)


@override_settings(CORS_ALLOWED_ORIGINS=[APP])
class Cors(TestCase):
    def preflight(self, origin):
        return self.client.options('/api/auth/login/', HTTP_ORIGIN=origin, HTTP_ACCESS_CONTROL_REQUEST_METHOD='POST',
                                   HTTP_ACCESS_CONTROL_REQUEST_HEADERS='content-type,authorization')

    def test_the_web_app_may_call_the_api(self):
        response = self.preflight(APP)
        self.assertEqual(response['Access-Control-Allow-Origin'], APP)
        self.assertIn('authorization', response['Access-Control-Allow-Headers'])
        self.assertNotIn('Access-Control-Allow-Credentials', response)       # tokens in a header, never cookies

    def test_other_sites_may_not(self):
        self.assertNotIn('Access-Control-Allow-Origin', self.preflight('https://evil.example.net'))


@override_settings(DEBUG=False, ALLOWED_HOSTS=['api.sales.example.com'], SECURE_HSTS_SECONDS=31536000,
                   SECURE_PROXY_SSL_HEADER=('HTTP_X_FORWARDED_PROTO', 'https'))
class ServerHeaders(TestCase):
    def test_unknown_host_names_are_refused(self):
        self.assertEqual(self.client.get('/api/meta/', HTTP_HOST='attacker.example').status_code, 400)

    def test_security_headers_on_https(self):
        response = self.client.post('/api/auth/login/', {}, content_type='application/json',
                                    HTTP_HOST='api.sales.example.com', HTTP_X_FORWARDED_PROTO='https')
        self.assertEqual(response.status_code, 400)                 # empty sign-in form, but the headers are what count
        self.assertEqual(response['X-Frame-Options'], 'DENY')
        self.assertEqual(response['X-Content-Type-Options'], 'nosniff')
        self.assertIn('max-age=31536000', response['Strict-Transport-Security'])
