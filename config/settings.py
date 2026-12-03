"""
ApoCorp Soft-Serve (Sales & Logistics) — settings.

On a PC, configuration comes from backend/.env (KEY=value lines; start.py writes a first version for you).
On the server (AWS: the container's environment, secrets from AWS Secrets Manager / SSM Parameter Store):

  SECRET_KEY                                          long random string — required on the server
  DEBUG=1                                             development only (never on the server)
  DB_NAME / DB_USER / DB_PASSWORD / DB_HOST / DB_PORT   PostgreSQL (Amazon RDS on the server)
  DB_SSLMODE                                          'require' on the server (the default when DEBUG is off)
  ALLOWED_HOSTS                                       the API's name(s), e.g. api.sales.example.com
  CORS_ORIGINS                                        the web app address(es), e.g. https://sales.example.com
  TIME_ZONE                                           default Asia/Kolkata
  RUN_MIGRATIONS / GUNICORN_WORKERS                    read by start-server.sh (see there)
  ADMIN_URL                                           Django admin address. On a PC: admin/ (default). On the server it
                                                      is OFF unless set — use a hard-to-guess path, e.g. manage-7k2q9x/
"""
import os
import re
from datetime import timedelta
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

_dotenv = BASE_DIR / '.env'
if _dotenv.exists():
    for _line in _dotenv.read_text(encoding='utf-8').splitlines():
        if '=' in _line and not _line.strip().startswith('#'):
            _k, _v = _line.split('=', 1)
            os.environ.setdefault(_k.strip(), _v.strip())


def env_list(name, default=''):
    return [v.strip() for v in os.environ.get(name, default).split(',') if v.strip()]


DEBUG = os.environ.get('DEBUG', '0') == '1'
SECRET_KEY = os.environ.get('SECRET_KEY') or ('dev-only-insecure-softserve-key' if DEBUG else None)
if not SECRET_KEY or (not DEBUG and len(SECRET_KEY) < 40):
    raise RuntimeError('SECRET_KEY is not set (or is shorter than 40 characters). Set it in backend/.env or the App settings.')

if DEBUG:
    ALLOWED_HOSTS = ['*']
else:
    # Only these names are answered. The load balancer's health check (by private IP) is answered before this
    # check by core.health.HealthCheckMiddleware.
    ALLOWED_HOSTS = env_list('ALLOWED_HOSTS') or ['127.0.0.1', 'localhost']

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',

    'corsheaders',
    'rest_framework',
    'rest_framework_simplejwt.token_blacklist',

    'core',
    'apps.accounts',
    'apps.masters',
    'apps.sales',
    'apps.logistics',
    'apps.ledger',
    'apps.reports',
]

MIDDLEWARE = [
    'core.health.HealthCheckMiddleware',            # first: answers /api/health/ for the load balancer
    'corsheaders.middleware.CorsMiddleware',
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    # The API signs in with a token header, not cookies, so cross-site request forgery cannot ride on it — kept on as
    # a second lock (DRF views opt out of it by design). The Django admin uses cookies and is protected by it.
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'core.tenant.TenantMiddleware',                 # request.tenant (the company), filled in from the signed token
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'config.urls'
WSGI_APPLICATION = 'config.wsgi.application'
TEMPLATES = [{
    'BACKEND': 'django.template.backends.django.DjangoTemplates',
    'DIRS': [BASE_DIR / 'templates'],               # admin/login.html: the sign-in page with the company code
    'APP_DIRS': True,
    'OPTIONS': {'context_processors': [
        'django.template.context_processors.request',
        'django.contrib.auth.context_processors.auth',
        'django.contrib.messages.context_processors.messages',
    ]},
}]

DATABASES = {'default': {
    'ENGINE': 'django.db.backends.postgresql',
    'NAME': os.environ.get('DB_NAME', 'apocorp_softserve'),
    'USER': os.environ.get('DB_USER', 'postgres'),
    'PASSWORD': os.environ.get('DB_PASSWORD', ''),
    'HOST': os.environ.get('DB_HOST', 'localhost'),
    'PORT': os.environ.get('DB_PORT', '5432'),
    # Amazon RDS: encrypted connections (set rds.force_ssl = 1 on the database too)
    'OPTIONS': {'sslmode': os.environ.get('DB_SSLMODE', 'prefer' if DEBUG else 'require')},
    # Reuse connections on the server (not on a PC: the development server starts a thread per request).
    'CONN_MAX_AGE': 0 if DEBUG else 60,
    'CONN_HEALTH_CHECKS': True,
}}

AUTH_USER_MODEL = 'accounts.User'
# Users sign in with company code + username + password (see apps/accounts/backends.py). Usernames are unique
# per company, not across companies — Django's warning about a non-unique username is expected.
AUTHENTICATION_BACKENDS = ['apps.accounts.backends.CompanyBackend']
SILENCED_SYSTEM_CHECKS = ['auth.W004']
AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator', 'OPTIONS': {'min_length': 8}},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

LANGUAGE_CODE = 'en-in'
TIME_ZONE = os.environ.get('TIME_ZONE', 'Asia/Kolkata')
USE_I18N = False
USE_TZ = True

STATIC_URL = 'static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'
if not DEBUG:
    # the admin's styles and scripts: collected into the image (Dockerfile) and served by WhiteNoise, compressed.
    # (On a PC the development server serves them itself.)
    MIDDLEWARE.insert(MIDDLEWARE.index('django.middleware.security.SecurityMiddleware') + 1,
                      'whitenoise.middleware.WhiteNoiseMiddleware')
    STORAGES = {'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
                'staticfiles': {'BACKEND': 'whitenoise.storage.CompressedStaticFilesStorage'}}

# ── Django admin (system administration: companies, logins and roles; orders, invoices and money are view-only) ──
# Signed in with company code + username + password, like the app; only logins marked "staff" get in.
_admin = os.environ.get('ADMIN_URL', 'admin/' if DEBUG else '').strip().strip('/')
if _admin and (not re.fullmatch(r'[A-Za-z0-9_-]+(/[A-Za-z0-9_-]+)*', _admin) or _admin.split('/')[0] in ('api', 'static')):
    raise RuntimeError('ADMIN_URL may only use letters, digits, - and _ (e.g. manage-7k2q9x/), and not start with api or static.')
ADMIN_URL = f'{_admin}/' if _admin else ''       # '' = the admin is switched off
SESSION_COOKIE_AGE = 8 * 60 * 60                  # an admin sign-in lasts a working day at most
SESSION_EXPIRE_AT_BROWSER_CLOSE = True
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'
DATA_UPLOAD_MAX_MEMORY_SIZE = 2 * 1024 * 1024     # the biggest request is the settings page with a logo (≤ 300 KB)

REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': ('core.auth.CompanyJWTAuthentication',),
    'DEFAULT_PERMISSION_CLASSES': ('core.permissions.IsCompanyUser',),
    'DEFAULT_PAGINATION_CLASS': 'core.pagination.Pagination',
    'EXCEPTION_HANDLER': 'core.exceptions.exception_handler',
    'DEFAULT_THROTTLE_RATES': {'login': '20/min'},
    'DEFAULT_RENDERER_CLASSES': ('core.renderers.ExactJSONRenderer',),
    'DEFAULT_PARSER_CLASSES': ('rest_framework.parsers.JSONParser',),
    'COERCE_DECIMAL_TO_STRING': True,
}

SIMPLE_JWT = {
    # Tablets stay signed in through a working day; the short access token is renewed silently.
    'ACCESS_TOKEN_LIFETIME': timedelta(minutes=30),
    'REFRESH_TOKEN_LIFETIME': timedelta(days=7),
    'ROTATE_REFRESH_TOKENS': True,
    'BLACKLIST_AFTER_ROTATION': True,
    'AUTH_HEADER_TYPES': ('Bearer',),
    'UPDATE_LAST_LOGIN': False,
}

# Login safety
LOGIN_MAX_FAILURES = 5          # wrong passwords in a row before the login is locked
LOGIN_LOCK_MINUTES = 15

# The web app (S3 + CloudFront) is on another address than this API. Only the addresses listed in CORS_ORIGINS
# may call it. Sign-in uses a token in a header, not cookies, so no credentials are shared across sites.
CORS_ALLOWED_ORIGINS = env_list('CORS_ORIGINS')
CORS_ALLOW_CREDENTIALS = False
CORS_URLS_REGEX = r'^/api/.*$'
CORS_PREFLIGHT_MAX_AGE = 3600

# Security headers. The load balancer ends HTTPS in front of the app and passes X-Forwarded-Proto; it also redirects
# HTTP to HTTPS (listener rule).
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = 'same-origin'
SECURE_CROSS_ORIGIN_OPENER_POLICY = 'same-origin'
X_FRAME_OPTIONS = 'DENY'
CSRF_TRUSTED_ORIGINS = env_list('CSRF_TRUSTED_ORIGINS')
if not DEBUG:
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
    SECURE_SSL_REDIRECT = os.environ.get('SECURE_SSL_REDIRECT', '0') == '1'
    SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = True
    SECURE_HSTS_SECONDS = 60 * 60 * 24 * 365
    SECURE_HSTS_INCLUDE_SUBDOMAINS = False      # the API's own name only; the client's other sites are not affected
    # `manage.py check --deploy` notes these on purpose: the load balancer does the HTTP → HTTPS redirect (a Django
    # redirect would also bounce its health check), and HSTS covers only this host, without the preload list.
    SILENCED_SYSTEM_CHECKS += ['security.W008', 'security.W005', 'security.W021']

LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {'plain': {'format': '%(asctime)s %(levelname)s %(name)s: %(message)s'}},
    'handlers': {'console': {'class': 'logging.StreamHandler', 'formatter': 'plain'}},
    'root': {'handlers': ['console'], 'level': 'WARNING'},
    'loggers': {'django.request': {'handlers': ['console'], 'level': 'ERROR', 'propagate': False}},
}
