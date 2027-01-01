"""
ASGI config for the Coursera clone.

It exposes the ASGI callable as a module-level variable named ``application``.

For more information on this file, see
https://docs.djangoproject.com/en/5.2/howto/deployment/asgi/
"""

import os

import django
from django.core.asgi import get_asgi_application

# Set Django settings module before any Django imports
# production unless told otherwise: it refuses to start without its required variables
# (manage.py defaults to the development settings)
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings.prod')

# Initialize Django before importing other modules that use Django ORM
django.setup()

# Now import Django Channels modules
from channels.routing import ProtocolTypeRouter, URLRouter  # noqa: E402
from django.conf import settings  # noqa: E402
from apps.core.asgi import leave_uploads_to_django, limit_concurrency  # noqa: E402
from apps.messaging.routing import websocket_urlpatterns  # noqa: E402
from apps.messaging.middleware import JWTAuthMiddlewareStack  # noqa: E402

leave_uploads_to_django()

application = ProtocolTypeRouter({
    "http": limit_concurrency(get_asgi_application(), settings.MAX_CONCURRENT_REQUESTS),
    "websocket": JWTAuthMiddlewareStack(
        URLRouter(
            websocket_urlpatterns
        )
    ),
})
