"""The reset of the demo (``seed_dev --reset``) while visitors use the site.

These tests work in two database sessions at once and need the locks of PostgreSQL; CI has it.
"""
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from django.db import OperationalError, connection, transaction

import factories as f
from apps.accounts import services
from apps.seeding import reset

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(connection.vendor != 'postgresql', reason='SQLite has one writer at a time'),
]

STUDENT = 'demo.student@example.com'


@pytest.fixture
def visitor():
    """``visitor(work)`` runs ``work()`` in a database session of its own (a thread) and returns its future."""
    with ThreadPoolExecutor() as pool:
        def submit(work):
            def run():
                try:
                    return work()
                finally:
                    connection.close()
            return pool.submit(run)
        yield submit


@pytest.fixture
def change(visitor):
    """A visitor in the middle of a change; ``change()`` commits it."""
    student = f.make_student(email=STUDENT)
    written, finish = threading.Event(), threading.Event()

    def write():
        with transaction.atomic():
            f.make_notification(student)
            written.set()
            finish.wait()

    saving = visitor(write)
    written.wait()

    def commit():
        finish.set()
        saving.result()

    yield commit
    commit()


def test_the_reset_waits_until_nobody_is_in_the_middle_of_a_change(change, monkeypatch):
    pauses = []
    monkeypatch.setattr(reset, 'time', SimpleNamespace(
        monotonic=time.monotonic, sleep=lambda seconds: (pauses.append(seconds), change())))

    removed = reset.reset()

    assert len(pauses) == 1 and removed['users'] == 1
    assert not f.User.objects.exists() and not f.Notification.objects.exists()


def test_the_reset_does_not_wait_forever(change):
    with pytest.raises(OperationalError), transaction.atomic():
        reset._hold_writers(patience=0)


def test_while_the_reset_runs_visitors_can_read_and_not_write(visitor):
    stranger = f.make_student(email='someone.else@example.org')

    def write():
        with connection.cursor() as cursor:
            cursor.execute("SET lock_timeout = '50ms'")
        f.make_notification(stranger)

    with transaction.atomic():
        reset.reset()
        assert visitor(f.User.objects.count).result() == 1
        with pytest.raises(OperationalError):
            visitor(write).result()
    visitor(write).result()
    assert f.Notification.objects.get().recipient == stranger


def somebody_waits():
    """Whether another database session waits for a lock that this one holds."""
    with connection.cursor() as cursor:
        cursor.execute('SELECT EXISTS (SELECT 1 FROM pg_locks'
                       ' WHERE NOT granted AND pg_backend_pid() = ANY (pg_blocking_pids(pid)))')
        return cursor.fetchone()[0]


@pytest.mark.parametrize('button', ['login', 'new-student'])
def test_a_demo_button_pressed_during_the_reset_waits_for_the_new_data(api, settings, visitor, button):
    settings.DEMO_MODE = True
    f.make_student(email=STUDENT)

    with transaction.atomic():
        reset.reset()
        account = f.make_student(email=STUDENT)
        answer = visitor(lambda: api.post(f'/api/v1/auth/demo/{button}/', {'role': 'student'}, format='json'))
        while not (somebody_waits() or answer.done()):
            pass
        assert not answer.done()

    r = answer.result()
    assert r.status_code == 200
    assert (r.json()['user']['uuid'] == str(account.uuid)) is (button == 'login')
    assert api.get('/api/v1/auth/profile/').status_code == 200


def test_the_reset_does_not_come_between_a_new_student_and_their_session(api, settings, visitor, monkeypatch):
    settings.DEMO_MODE = True
    record_login, held_back = services.record_login, []

    def start_a_reset():
        with transaction.atomic():
            reset._hold_writers(patience=0)

    def record_login_while_a_reset_starts(*args):
        held_back.append(visitor(start_a_reset).exception())
        record_login(*args)

    monkeypatch.setattr(services, 'record_login', record_login_while_a_reset_starts)

    assert api.post('/api/v1/auth/demo/new-student/').status_code == 200
    assert isinstance(held_back[0], OperationalError)
