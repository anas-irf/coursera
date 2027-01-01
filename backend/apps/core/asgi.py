"""What the ASGI entry point (``config/asgi.py``) needs around the Django application."""
import asyncio
from functools import partialmethod


class ConcurrencyLimit:
    """Handles at most ``limit`` requests at the same time; the others wait for their turn.

    Under ASGI every request runs in a thread of its own, with a database connection of its own, so
    a burst of requests opens as many connections.  A small managed PostgreSQL allows few (20 on the
    smallest plan of Heroku) and refuses the rest, which visitors would see as errors.
    """

    def __init__(self, app, limit):
        self.app = app
        self.slots = asyncio.Semaphore(limit)

    async def __call__(self, scope, receive, send):
        async with self.slots:
            await self.app(scope, receive, send)


def limit_concurrency(app, limit):
    """``app`` with at most ``limit`` requests at a time; ``app`` itself when ``limit`` is 0."""
    return ConcurrencyLimit(app, limit) if limit else app


def leave_uploads_to_django():
    """Turn off the form parser of Twisted, the HTTP server below Daphne.

    It reads every uploaded form into memory, at more than ten times the size of the file, and holds
    up all other requests while it does.  Daphne makes no use of the result, and Django parses the
    form again, with large files on disk.  Twisted has a switch for it, which Daphne does not offer.
    """
    from daphne.http_protocol import WebRequest

    WebRequest.__init__ = partialmethod(WebRequest.__init__, parsePOSTFormSubmission=False)
