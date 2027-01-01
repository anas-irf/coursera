"""A deployment behind the edge proxy: only what comes through the proxy gets in, with the visitor's
address, and a small server survives a burst of requests and a large upload."""
import asyncio
from unittest.mock import Mock

import pytest
from asgiref.sync import async_to_sync
from channels.testing import WebsocketCommunicator
from daphne.http_protocol import WebRequest

import factories as f
from apps.core.asgi import limit_concurrency
from config.asgi import application

SECRET = 'a-secret-both-sides-know'
LOGIN = '/api/v1/auth/login/'
CATALOGUE = '/api/v1/learning/courses/'


@pytest.fixture
def behind_the_edge(settings):
    settings.EDGE_SECRET = SECRET


# --------------------------------------------------------------------------- #
# HTTP
# --------------------------------------------------------------------------- #
@pytest.mark.django_db
def test_without_a_secret_there_is_no_proxy_to_go_around(api):
    assert api.get(CATALOGUE).status_code == 200


@pytest.mark.parametrize('headers', [
    {}, {'HTTP_X_EDGE_SECRET': ''}, {'HTTP_X_EDGE_SECRET': 'a-guess'}, {'HTTP_X_EDGE_SECRET': 'gu\xe9ss'},
])
def test_a_request_that_went_around_the_proxy_is_refused(api, behind_the_edge, headers):
    r = api.get(CATALOGUE, **headers)

    assert r.status_code == 403
    assert r.json()['code'] == 'edge_only'


@pytest.mark.django_db
def test_the_address_of_the_visitor_is_the_one_the_proxy_reports(api, student, behind_the_edge):
    r = api.post(LOGIN, {'email': student.email, 'password': f.DEFAULT_PASSWORD}, format='json',
                 HTTP_X_EDGE_SECRET=SECRET, HTTP_X_EDGE_CLIENT_IP='2001:db8::7',
                 HTTP_X_FORWARDED_FOR='198.51.100.9', REMOTE_ADDR='10.0.0.1')

    assert r.status_code == 200
    assert f.reload(student).last_login_ip == '2001:db8::7'


@pytest.mark.django_db
def test_the_address_header_alone_opens_nothing_and_is_ignored_without_a_proxy(api, student):
    api.post(LOGIN, {'email': student.email, 'password': f.DEFAULT_PASSWORD}, format='json',
             HTTP_X_EDGE_CLIENT_IP='203.0.113.7', REMOTE_ADDR='10.0.0.1')

    assert f.reload(student).last_login_ip == '10.0.0.1'


# --------------------------------------------------------------------------- #
# WebSockets
# --------------------------------------------------------------------------- #
@pytest.mark.django_db(transaction=True)
def test_a_socket_that_went_around_the_proxy_is_closed(behind_the_edge):
    cookie = f'coursera_access={f.access_token_for(f.make_student())}'.encode()
    browser = [(b'cookie', cookie), (b'origin', b'http://localhost:3000')]

    async def opens(headers):
        socket = WebsocketCommunicator(application, '/ws/user/', headers=headers)
        connected, _ = await socket.connect()
        await socket.disconnect()
        return connected

    assert async_to_sync(opens)([*browser, (b'x-edge-secret', SECRET.encode())]) is True
    assert async_to_sync(opens)(browser) is False
    assert async_to_sync(opens)([*browser, (b'x-edge-secret', b'a-guess')]) is False


# --------------------------------------------------------------------------- #
# the limit of concurrent requests
# --------------------------------------------------------------------------- #
def test_a_burst_is_handled_a_few_requests_at_a_time():
    running, most, answered = 0, 0, []

    async def app(scope, receive, send):
        nonlocal running, most
        running += 1
        most = max(most, running)
        await asyncio.sleep(0.01)
        running -= 1
        if scope['number'] == 1:
            raise RuntimeError('a request that fails gives its place back')
        answered.append(scope['number'])

    async def burst():
        limited = limit_concurrency(app, 2)
        return await asyncio.gather(*(limited({'number': n}, None, None) for n in range(6)),
                                    return_exceptions=True)

    outcomes = asyncio.run(burst())

    assert most == 2
    assert sorted(answered) == [0, 2, 3, 4, 5] and isinstance(outcomes[1], RuntimeError)


def test_without_a_limit_the_application_is_left_alone():
    async def app(scope, receive, send):
        """Nothing wraps it."""

    assert limit_concurrency(app, 0) is app


# --------------------------------------------------------------------------- #
# large uploads
# --------------------------------------------------------------------------- #
def test_the_server_does_not_read_an_upload_into_memory():
    form = (b'--limit\r\nContent-Disposition: form-data; name="submission_file"; filename="work.pdf"\r\n\r\n'
            b'%PDF-1.7\r\n--limit--\r\n')
    request = WebRequest(Mock())
    request.process = Mock()  # where the request would go on to the application
    request.requestHeaders.setRawHeaders(b'Content-Type', [b'multipart/form-data; boundary=limit'])
    request.gotLength(len(form))
    request.handleContentChunk(form)

    request.requestReceived(b'POST', b'/api/v1/?page=2', b'HTTP/1.1')

    request.process.assert_called_once_with()
    assert request.args == {b'page': [b'2']}  # the form is not in it
    assert request.content.read() == form  # Django gets it as it came
