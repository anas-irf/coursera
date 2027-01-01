"""The edge proxy in front of a deployment, and how the app recognises it.

The public address of a deployment can be a proxy (``frontend/worker``, a Cloudflare Worker) that
serves the React app and passes ``/api`` and ``/ws`` on.  The app then also has an address of its
own, the one the platform gave it.  A caller who uses that one goes around the proxy, which is the
only one that knows the visitor's address and therefore what the rate limits count.  So the proxy
adds a secret both sides know (``EDGE_SECRET``) and the app refuses what comes without it: HTTP in
``apps.core.middleware.EdgeMiddleware``, WebSockets in ``apps.messaging.middleware``.
"""
from django.conf import settings
from django.utils.crypto import constant_time_compare


def admits(secret):
    """Whether a request that carries ``secret`` may enter (every request, while none is configured)."""
    return not settings.EDGE_SECRET or constant_time_compare(secret or '', settings.EDGE_SECRET)
