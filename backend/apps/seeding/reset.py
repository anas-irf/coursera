"""Undo ``seed_dev``: remove the seeded people and everything that hangs off them.

Only the e-mail addresses listed in ``data/people.py`` and the students made for the visitors of
the demo are touched.  Their courses go with them (so do the enrolments of anybody in those
courses), and so do the notifications that point at those courses and enrolments and the
files that were uploaded.  Reference data (categories, languages) stays, and the Plus plans get
the name and price back an administrator may have changed.  Revenue pools of the months the
removed earnings belonged to go with them.
"""
import logging
import time
from functools import partial

from django.core.files.storage import default_storage
from django.db import OperationalError, connection, transaction
from django.db.models import Q
from psycopg2 import sql

from apps.accounts.models import User
from apps.accounts.services import VISITOR_DOMAIN
from apps.assessments.models import Assignment, AssignmentSubmission
from apps.billing import plans
from apps.billing.models import CourseraRevenuePool, InstructorEarning
from apps.billing.services import pricing
from apps.certificates.models import Certificate
from apps.content.models import Reading, Subtitle, VideoContent
from apps.courses.models import Course
from apps.learning.models import Enrollment
from apps.notifications.models import Notification

from .data.people import EMAILS

logger = logging.getLogger(__name__)

# the uploads of a course: the model, its file field and the way from there to the course
UPLOADS = (
    (Course, 'thumbnail', 'pk'),
    (VideoContent, 'video_file', 'lecture__section__course'),
    (Subtitle, 'file', 'video__lecture__section__course'),
    (Reading, 'file', 'lecture__section__course'),
    (Assignment, 'attachment', 'course'),
    (AssignmentSubmission, 'submission_file', 'assignment__course'),
)


def _uploads(courses, users):
    """The names of the files that were uploaded to ``courses``, and of what ``users`` handed in."""
    names = {name for model, field, course in UPLOADS
             for name in model.objects.filter(**{f'{course}__in': courses}).values_list(field, flat=True)}
    names.update(AssignmentSubmission.objects.filter(student__in=users).values_list('submission_file', flat=True))
    return names - {'', None}


def _delete_files(names):
    """Delete the files no row points at: a seed that followed the reset may have written some again.

    The rows are gone by now, so a file that cannot be deleted is logged and the others still go.
    """
    in_use = {name for model, field, _ in UPLOADS
              for name in model.objects.filter(**{f'{field}__in': names}).values_list(field, flat=True)}
    for name in names - in_use:
        try:
            default_storage.delete(name)
        except Exception:
            logger.exception('The file %s of a removed row could not be deleted', name)


def _hold_writers(patience=60):
    """Let whoever writes wait for the end of this transaction; reading goes on, with the old data.

    The site stays open during a reset.  A row that a visitor adds to something that is just being
    deleted (a sign-in adds one to the account) would make PostgreSQL refuse the whole run in the end.
    The locks are taken in a moment when nobody else is writing (the search for one ends after
    ``patience`` seconds): waiting for somebody while holding a part of them could block both.
    """
    if connection.vendor != 'postgresql':
        return      # SQLite has one writer at a time
    tables = connection.introspection.django_table_names(only_existing=True, include_views=False)
    lock = sql.SQL('LOCK TABLE {} IN EXCLUSIVE MODE NOWAIT').format(sql.SQL(', ').join(map(sql.Identifier, tables)))
    give_up = time.monotonic() + patience
    while True:
        try:
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute(lock)
            return
        except OperationalError:
            if time.monotonic() >= give_up:
                raise
            time.sleep(0.02)


@transaction.atomic
def reset():
    """Delete the seeded rows; returns ``{'users': n, 'courses': n, ...}``.

    The files go once the transaction is committed: a run that fails rolls the rows back, and they
    must still find their files.
    """
    _hold_writers()
    users = User.objects.filter(Q(email__in=EMAILS) | Q(email__endswith=f'@{VISITOR_DOMAIN}'))
    courses = Course.objects.filter(instructor__in=users)
    enrollments = Enrollment.objects.filter(Q(student__in=users) | Q(course__in=courses))

    # notifications point at their subject through a content type and a uuid, so
    # no foreign key removes them with the course
    subjects = [str(uuid) for queryset in (
        courses.values_list('uuid', flat=True),
        enrollments.values_list('uuid', flat=True),
        Certificate.objects.filter(enrollment__in=enrollments).values_list('uuid', flat=True),
    ) for uuid in queryset]
    notifications = Notification.objects.filter(object_id__in=subjects).count()
    Notification.objects.filter(object_id__in=subjects).delete()

    files = _uploads(courses, users)

    # a monthly pool is derived from the earnings of that month
    pool_months = set(InstructorEarning.objects.filter(instructor__in=users).values_list('month', flat=True))

    counts = {'users': users.count(), 'courses': courses.count(), 'enrolments': enrollments.count(),
              'notifications': notifications, 'files': len(files)}
    users.delete()      # cascades: profiles, courses, enrolments, attempts, messages, ...

    CourseraRevenuePool.objects.filter(month__in=pool_months).exclude(
        month__in=InstructorEarning.objects.values('month')).delete()

    for cycle, plan in plans.DEFAULTS.items():
        pricing.update_plan(cycle, name=plan.name, description=plan.description, price=plan.price)

    transaction.on_commit(partial(_delete_files, files))
    return counts
