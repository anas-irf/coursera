"""Undo ``seed_dev``: remove the seeded people and everything that hangs off them.

Only the e-mail addresses listed in ``data/people.py`` and the students made for the visitors of
the demo are touched.  Their courses go with them (so do the enrolments of anybody in those
courses), and so do the notifications that point at those courses and enrolments and the
files that were uploaded.  Reference data (categories, languages) stays, and the Plus plans get
the name and price back an administrator may have changed.  Revenue pools of the months the
removed earnings belonged to go with them.
"""
from functools import partial

from django.core.files.storage import default_storage
from django.db import transaction
from django.db.models import Q

from apps.accounts.models import User
from apps.accounts.services import VISITOR_DOMAIN
from apps.assessments.models import AssignmentSubmission
from apps.billing import plans
from apps.billing.models import CourseraRevenuePool, InstructorEarning
from apps.billing.services import pricing
from apps.certificates.models import Certificate
from apps.courses.models import Course
from apps.learning.models import Enrollment
from apps.notifications.models import Notification

from .data.people import EMAILS


def _delete_files(names):
    """Delete the files no row points at: a seed that followed the reset may have written some again."""
    in_use = {*Course.objects.filter(thumbnail__in=names).values_list('thumbnail', flat=True),
              *AssignmentSubmission.objects.filter(submission_file__in=names)
              .values_list('submission_file', flat=True)}
    for name in set(names) - in_use:
        default_storage.delete(name)


@transaction.atomic
def reset():
    """Delete the seeded rows; returns ``{'users': n, 'courses': n, ...}``.

    The files go once the transaction is committed: a run that fails rolls the rows back, and they
    must still find their files.
    """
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

    files = list(courses.exclude(thumbnail='').values_list('thumbnail', flat=True))
    files += list(AssignmentSubmission.objects
                  .filter(Q(student__in=users) | Q(assignment__course__in=courses))
                  .exclude(submission_file='').values_list('submission_file', flat=True))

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
