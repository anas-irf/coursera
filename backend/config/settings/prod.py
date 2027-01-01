"""Production settings: everything from base, plus what a deployment must supply.

``wsgi.py`` and ``asgi.py`` select this module unless ``DJANGO_SETTINGS_MODULE``
says otherwise.  Starting without a required variable raises
``ImproperlyConfigured`` naming every missing one, so a half-configured
deployment fails at boot instead of running with a development default.
"""
from urllib.parse import urlsplit

from django.core.exceptions import ImproperlyConfigured

from .base import *  # noqa: F401,F403
from .base import (
    CORS_ALLOW_ALL_ORIGINS, DATABASES, DB_ENGINE, DEMO_MODE, EDGE_SECRET, FILE_UPLOAD_MAX_MEMORY_SIZE,
    INSTALLED_APPS, MEDIA_URL, STRIPE_SECRET_KEY, STRIPE_WEBHOOK_SECRET,
)
from .env import env_bool, env_str

_missing = []
_problems = []


def _need(name):
    """The variable's value; a missing one is collected and reported with the others."""
    value = env_str(name)
    if not value:
        _missing.append(name)
    return value


DEBUG = env_bool('DEBUG', False)

SECRET_KEY = _need('SECRET_KEY')
if SECRET_KEY.startswith(('django-insecure-', 'change-me')):
    _problems.append('SECRET_KEY is a placeholder (it starts with "django-insecure-" or "change-me")')

ALLOWED_HOSTS = [host.strip() for host in _need('ALLOWED_HOSTS').split(',') if host.strip()]
CORS_ALLOWED_ORIGINS = [origin.strip() for origin in _need('CORS_ALLOWED_ORIGINS').split(',') if origin.strip()]
FRONTEND_URL = _need('FRONTEND_URL')

if CORS_ALLOW_ALL_ORIGINS:
    _problems.append('CORS_ALLOW_ALL_ORIGINS must not be true in production')

if DB_ENGINE != 'sqlite' and not DATABASES['default']['PASSWORD']:
    _missing.append('DATABASE_URL or DB_PASSWORD')

# the in-memory channel layer works inside one process only
if env_str('CHANNEL_LAYER') != 'memory':
    _need('REDIS_URL')

# a configured Stripe account needs its webhook secret (an empty one is refused, see billing)
if STRIPE_SECRET_KEY and not STRIPE_WEBHOOK_SECRET:
    _missing.append('STRIPE_WEBHOOK_SECRET')

# Uploads go to a Cloudflare R2 bucket when one is named: a platform that empties its disk at every
# restart cannot keep them.  The edge proxy serves the bucket from the site's own address, so a file
# is FRONTEND_URL/media/<name> and its key in the bucket is media/<name>.
R2_BUCKET = env_str('R2_BUCKET')
if R2_BUCKET:
    from boto3.s3.transfer import TransferConfig
    from botocore.config import Config

    _site = urlsplit(FRONTEND_URL)
    STORAGES = {
        'default': {
            'BACKEND': 'storages.backends.s3.S3Storage',
            'OPTIONS': {
                'bucket_name': R2_BUCKET,
                'endpoint_url': f'https://{_need("R2_ACCOUNT_ID")}.r2.cloudflarestorage.com',
                'region_name': 'auto',
                'access_key': _need('R2_ACCESS_KEY_ID'),
                'secret_key': _need('R2_SECRET_ACCESS_KEY'),
                'location': MEDIA_URL.strip('/'),
                'url_protocol': f'{_site.scheme}:',
                'custom_domain': _site.netloc,
                'querystring_auth': False,
                # like the file system: a second file of the same name gets a name of its own
                'file_overwrite': False,
                # one part at a time and large files on disk: the server may have little memory
                'max_memory_size': FILE_UPLOAD_MAX_MEMORY_SIZE,
                'transfer_config': TransferConfig(use_threads=False),
                # R2 does not know the checksums newer clients add on their own
                'client_config': Config(
                    signature_version='s3v4', s3={'addressing_style': 'path'},
                    request_checksum_calculation='when_required',
                    response_checksum_validation='when_required'),
            },
        },
        'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
    }

if _missing or _problems:
    raise ImproperlyConfigured(
        'Production settings are incomplete. '
        + (f'Set: {", ".join(_missing)}. ' if _missing else '')
        + (f'Fix: {"; ".join(_problems)}.' if _problems else '')
    )

# A portfolio demo (DEMO_MODE) is filled once with `manage.py seed_dev --force`: the seeding tools
# exist in production only then.  Without demo mode nothing can create demo accounts.
if DEMO_MODE:
    INSTALLED_APPS = [*INSTALLED_APPS, 'apps.seeding']

# Every visitor of a demo can open the administrator's list of users, so nobody may leave their own
# name and address there: sign-up is closed unless it is opened on purpose.
SIGNUP_OPEN = env_bool('SIGNUP_OPEN', not DEMO_MODE)

# Behind the edge proxy the visitor's address of the site is in X-Forwarded-Host.  Only then: without
# the secret anybody could send the header (EdgeMiddleware refuses what does not carry it).
USE_X_FORWARDED_HOST = bool(EDGE_SECRET)

# HTTPS only.  Behind a TLS terminating proxy set BEHIND_TLS_PROXY so the
# proxy's X-Forwarded-Proto header is trusted (never set it without a proxy).
SECURE_SSL_REDIRECT = True
if env_bool('BEHIND_TLS_PROXY', False):
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
SECURE_HSTS_SECONDS = 31536000
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = True
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
AUTH_COOKIE_SECURE = True
