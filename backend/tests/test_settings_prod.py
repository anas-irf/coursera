"""The production settings refuse to start unconfigured and switch on HTTPS-only behaviour.

``config.settings.prod`` is imported in a subprocess on a *copy* of the settings
package in a temporary folder, with a minimal environment: no ``.env`` of the
developer and nothing of the test run can leak into the result.
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

CONFIG = Path(__file__).resolve().parents[1] / 'config'

# the smallest environment a deployment must provide
VALID = {
    'SECRET_KEY': 'k' * 60,
    'ALLOWED_HOSTS': 'api.example.com, www.example.com',
    'CORS_ALLOWED_ORIGINS': 'https://app.example.com',
    'FRONTEND_URL': 'https://app.example.com',
    'DB_PASSWORD': 'a-database-password',
    'REDIS_URL': 'redis://cache.example.com:6379/0',
}

PROBE = """
import json, sys
from django.core.exceptions import ImproperlyConfigured
try:
    module = __import__(sys.argv[1], fromlist=['x'])
except ImproperlyConfigured as error:
    print(json.dumps({'error': str(error)}))
    sys.exit(0)
names = ['DEBUG', 'SECRET_KEY', 'ALLOWED_HOSTS', 'CORS_ALLOWED_ORIGINS', 'FRONTEND_URL',
         'SECURE_SSL_REDIRECT', 'SECURE_PROXY_SSL_HEADER', 'SECURE_HSTS_SECONDS',
         'SESSION_COOKIE_SECURE', 'CSRF_COOKIE_SECURE', 'AUTH_COOKIE_SECURE',
         'DEMO_MODE', 'SERVE_MEDIA', 'INSTALLED_APPS', 'DATABASES', 'SIGNUP_OPEN',
         'USE_X_FORWARDED_HOST', 'FILE_UPLOAD_MAX_MEMORY_SIZE', 'STORAGES']
print(json.dumps({name: getattr(module, name, None) for name in names}, default=str))
"""

# what the configured storage asks of the bucket: every request is answered here, none is sent
STORAGE_PROBE = """
import io, json
from django.conf import settings
settings.configure()
from botocore.awsrequest import AWSResponse
from django.core.files.base import ContentFile
from django.utils.module_loading import import_string
from config.settings.prod import STORAGES

storage = import_string(STORAGES['default']['BACKEND'])(**STORAGES['default']['OPTIONS'])
requests = []

def answer(request, **kwargs):
    requests.append([request.method, request.url, sorted(name.lower() for name in request.headers)])
    raw = io.BytesIO()
    raw.stream = lambda *args, **options: iter(())
    return AWSResponse(request.url, 404 if request.method == 'HEAD' else 200, {}, raw)

storage.connection.meta.client.meta.events.register('before-send.s3', answer)
name = storage.save('course_thumbnails/python basics.png', ContentFile(b'picture'))
print(json.dumps({'url': storage.url(name), 'requests': requests}))
"""

R2 = {
    'R2_BUCKET': 'uploads',
    'R2_ACCOUNT_ID': 'account',
    'R2_ACCESS_KEY_ID': 'an-id',
    'R2_SECRET_ACCESS_KEY': 'a-key',
}


@pytest.fixture(scope='module')
def package(tmp_path_factory):
    """A copy of backend/config, so settings/env.py looks for a .env in an empty folder."""
    root = tmp_path_factory.mktemp('settings_copy')
    shutil.copytree(CONFIG, root / 'config', ignore=shutil.ignore_patterns('__pycache__'))
    return root


def run(package, probe, *args, **env):
    """What ``probe`` prints with exactly ``env`` as the environment."""
    environment = {key: os.environ[key] for key in ('PATH', 'SYSTEMROOT', 'TEMP', 'TMP') if key in os.environ}
    environment.update({'PYTHONPATH': str(package), 'PYTHONIOENCODING': 'utf-8', **env})
    result = subprocess.run(  # noqa: S603  (our own interpreter and constants)
        [sys.executable, '-c', probe, *args], cwd=package, env=environment,
        capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def load(package, module='config.settings.prod', **env):
    """Import ``module`` with exactly ``env`` as the environment; the result dict or ``{'error': ...}``."""
    return run(package, PROBE, module, **env)


def test_production_refuses_to_start_without_its_variables_and_names_them_all(package):
    outcome = load(package)

    for name in VALID:
        assert name in outcome['error']


@pytest.mark.parametrize('overrides,fragment', [
    ({'SECRET_KEY': 'django-insecure-development-only-key'}, 'SECRET_KEY is a placeholder'),
    ({'SECRET_KEY': 'change-me-to-a-long-random-string'}, 'SECRET_KEY is a placeholder'),
    ({'CORS_ALLOW_ALL_ORIGINS': 'True'}, 'CORS_ALLOW_ALL_ORIGINS must not be true'),
    ({'STRIPE_SECRET_KEY': 'sk_test_x'}, 'STRIPE_WEBHOOK_SECRET'),
])
def test_production_refuses_unsafe_values(package, overrides, fragment):
    outcome = load(package, **{**VALID, **overrides})

    assert fragment in outcome['error']


def test_a_complete_environment_gives_https_only_settings(package):
    settings = load(package, **VALID)

    assert settings['DEBUG'] is False
    assert settings['SECRET_KEY'] == VALID['SECRET_KEY']
    assert settings['ALLOWED_HOSTS'] == ['api.example.com', 'www.example.com']
    assert settings['CORS_ALLOWED_ORIGINS'] == ['https://app.example.com']
    assert settings['SECURE_SSL_REDIRECT'] is True
    assert settings['SESSION_COOKIE_SECURE'] is True
    assert settings['CSRF_COOKIE_SECURE'] is True
    assert settings['AUTH_COOKIE_SECURE'] is True    # the session cookies of the browser
    assert settings['SECURE_HSTS_SECONDS'] == 31536000
    assert settings['SECURE_PROXY_SSL_HEADER'] is None


def test_the_proxy_header_is_trusted_only_when_asked_for(package):
    settings = load(package, **VALID, BEHIND_TLS_PROXY='True')

    assert settings['SECURE_PROXY_SSL_HEADER'] == ['HTTP_X_FORWARDED_PROTO', 'https']


def test_a_single_process_deployment_may_use_the_memory_layer_and_sqlite(package):
    env = {key: value for key, value in VALID.items() if key not in ('REDIS_URL', 'DB_PASSWORD')}

    settings = load(package, **env, CHANNEL_LAYER='memory', DB_ENGINE='sqlite')

    assert 'error' not in settings


def test_the_database_of_a_platform_comes_as_one_url_and_is_encrypted(package):
    env = {key: value for key, value in VALID.items() if key != 'DB_PASSWORD'}
    url = 'postgres://owner:p%40ss@db.example.com:5433/demo'

    database = load(package, **env, DATABASE_URL=url, DB_HOST='ignored.example.com')['DATABASES']['default']

    assert database['ENGINE'] == 'django.db.backends.postgresql'
    assert (database['USER'], database['PASSWORD'], database['HOST'], database['PORT'], database['NAME']) == (
        'owner', 'p@ss', 'db.example.com', 5433, 'demo')
    assert database['OPTIONS'] == {'sslmode': 'require'}

    local = load(package, **env, DATABASE_URL=f'{url}?sslmode=disable')['DATABASES']['default']
    assert local['OPTIONS'] == {'sslmode': 'disable'}


def test_uploads_stay_on_the_disk_unless_a_bucket_is_named(package):
    assert load(package, **VALID)['STORAGES'] is None      # Django's own default


def test_a_bucket_needs_its_credentials(package):
    error = load(package, **VALID, R2_BUCKET='uploads')['error']

    assert all(name in error for name in R2 if name != 'R2_BUCKET')


def test_uploads_go_to_the_bucket_and_are_linked_on_the_site_itself(package):
    outcome = run(package, STORAGE_PROBE, **VALID, **R2)

    assert outcome['url'] == 'https://app.example.com/media/course_thumbnails/python%20basics.png'
    key = 'https://account.r2.cloudflarestorage.com/uploads/media/course_thumbnails/python%20basics.png'
    # it looks for a file of that name first: a second upload never replaces the first
    assert [request[:2] for request in outcome['requests']] == [['HEAD', key], ['PUT', key]]
    assert not [name for name in outcome['requests'][1][2] if 'checksum' in name]     # R2 refuses them


def test_a_demo_is_closed_for_sign_up_unless_it_is_opened_on_purpose(package):
    assert load(package, **VALID)['SIGNUP_OPEN'] is True
    assert load(package, **VALID, DEMO_MODE='True')['SIGNUP_OPEN'] is False
    assert load(package, **VALID, DEMO_MODE='True', SIGNUP_OPEN='True')['SIGNUP_OPEN'] is True


def test_the_forwarded_host_is_trusted_only_behind_the_edge_proxy(package):
    assert load(package, **VALID)['USE_X_FORWARDED_HOST'] is False
    assert load(package, **VALID, EDGE_SECRET='both-sides-know-it')['USE_X_FORWARDED_HOST'] is True


def test_a_small_server_keeps_large_uploads_out_of_its_memory(package):
    assert load(package, **VALID)['FILE_UPLOAD_MAX_MEMORY_SIZE'] == 100 * 1024 * 1024
    assert load(package, **VALID, UPLOAD_MEMORY_MB='2')['FILE_UPLOAD_MAX_MEMORY_SIZE'] == 2 * 1024 * 1024


def test_the_web_entry_points_default_to_production():
    for name in ('wsgi.py', 'asgi.py'):
        source = (CONFIG / name).read_text(encoding='utf-8')

        assert "'DJANGO_SETTINGS_MODULE', 'config.settings.prod'" in source


def test_development_needs_no_configuration(package):
    settings = load(package, module='config.settings.dev')

    assert settings['DEBUG'] is True
    assert settings['SECRET_KEY'].startswith('django-insecure-')
    assert settings['ALLOWED_HOSTS'] == ['localhost', '127.0.0.1']
    assert 'http://localhost:3000' in settings['CORS_ALLOWED_ORIGINS']
    assert settings['SESSION_COOKIE_SECURE'] is None  # Django's own default: off


def test_production_is_no_demo_unless_asked_and_then_can_be_seeded(package):
    plain = load(package, **VALID)

    assert plain['DEMO_MODE'] is False and plain['SERVE_MEDIA'] is False
    assert 'apps.seeding' not in plain['INSTALLED_APPS']

    demo = load(package, **VALID, DEMO_MODE='True', SERVE_MEDIA='True')

    assert demo['DEMO_MODE'] is True and demo['SERVE_MEDIA'] is True
    assert demo['INSTALLED_APPS'][-1] == 'apps.seeding'
    assert demo['SECURE_SSL_REDIRECT'] is True            # a demo is still served over HTTPS only


def test_development_runs_as_a_demo_unless_told_otherwise(package):
    assert load(package, module='config.settings.dev')['DEMO_MODE'] is True
    assert load(package, module='config.settings.dev', DEMO_MODE='False')['DEMO_MODE'] is False
