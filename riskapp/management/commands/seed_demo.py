from __future__ import annotations

from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from ingestion.models import AssessmentRecord, AssignmentSubmission, AttendanceRecord, LmsActivity
from profiles.models import (
    Course,
    Enrolment,
    FacultyMentor,
    Institution,
    MentorAssignment,
    Section,
    Student,
    UserProfile,
)
from riskapp.services import score_students
from scoring.models import RiskModelVersion, RiskSnapshot

DEMO_INSTITUTION = 'Demo University'
DEMO_END_DATE = timezone.localdate()
DEMO_SEMESTER = '2026-fall'
DEMO_STUDENT_COUNT = 300
DEMO_MENTOR_COUNT = 5
DEMO_RUN_KEY = 'seed-demo-v2-2026-11-05'
DEMO_PASSWORD = 'demo1234'
DEMO_COURSES = (
    ('CSE101', 'Data Structures', 3),
    ('CSE205', 'Operating Systems', 4),
    ('CSE210', 'Database Systems', 3),
    ('CSE220', 'Computer Networks', 3),
)
DEMO_LOGINS = (
    ('student_demo', 'student', 'aisha@student.edu', 'CSE', False),
    ('instructor_demo', 'instructor', 'instructor@demo.example.edu', 'CSE', False),
    ('mentor_demo', 'mentor', 'mentor.demo@example.com', 'CSE', False),
    ('hod_demo', 'hod', 'hod@demo.example.edu', 'CSE', False),
    ('dean_demo', 'dean', 'dean@demo.example.edu', 'Academics', False),
    ('admin_demo', 'admin', 'admin@demo.example.edu', 'Administration', True),
)


def _bulk_upsert_by_student(model, objects, key_fields, update_fields):
    student_ids = {obj.student_id for obj in objects}
    existing = model.objects.filter(student_id__in=student_ids)
    existing_by_key = {
        tuple(getattr(row, field) for field in key_fields): row
        for row in existing
    }
    updates = []
    creates = []
    for obj in objects:
        key = tuple(getattr(obj, field) for field in key_fields)
        current = existing_by_key.get(key)
        if current is None:
            creates.append(obj)
            continue
        for field in update_fields:
            setattr(current, field, getattr(obj, field))
        updates.append(current)
    if updates:
        model.objects.bulk_update(updates, update_fields, batch_size=500)
    if creates:
        model.objects.bulk_create(creates, batch_size=500)


class Command(BaseCommand):
    help = 'Create the deterministic Academic Risk Radar demonstration cohort.'

    @transaction.atomic
    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError('seed_demo is available only when DEBUG is true.')

        institution, _ = Institution.objects.get_or_create(name=DEMO_INSTITUTION)
        model, _ = RiskModelVersion.objects.get_or_create(
            version_name='v1-demo',
            defaults={
                'institution': institution,
                'attendance_weight': 0.35,
                'assessment_weight': 0.35,
                'assignment_weight': 0.20,
                'lms_weight': 0.10,
                'low_threshold': 35.0,
                'medium_threshold': 55.0,
                'high_threshold': 75.0,
                'sudden_drop_k': 3.0,
                'is_active': True,
            },
        )
        if model.institution_id != institution.pk:
            model.institution = institution
            model.save(update_fields=['institution'])

        User = get_user_model()
        users = {}
        for username, role, email, department, is_staff in DEMO_LOGINS:
            user, _ = User.objects.get_or_create(
                username=username,
                defaults={'email': email, 'is_staff': is_staff},
            )
            changed_fields = []
            if user.email != email:
                user.email = email
                changed_fields.append('email')
            if user.is_staff != is_staff:
                user.is_staff = is_staff
                changed_fields.append('is_staff')
            if not user.check_password(DEMO_PASSWORD):
                user.set_password(DEMO_PASSWORD)
                changed_fields.append('password')
            if changed_fields:
                user.save(update_fields=changed_fields)
            profile, _ = UserProfile.objects.get_or_create(
                user=user,
                defaults={'role': role, 'department': department, 'institution': institution},
            )
            profile.role = role
            profile.department = department
            profile.institution = institution
            profile.save(update_fields=['role', 'department', 'institution'])
            users[role] = user

        courses = []
        for code, name, credits in DEMO_COURSES:
            course, _ = Course.objects.get_or_create(
                code=code,
                defaults={
                    'name': name,
                    'credits': credits,
                    'department': 'CSE',
                    'institution': institution,
                },
            )
            course.name = name
            course.credits = credits
            course.department = 'CSE'
            course.institution = institution
            course.save(update_fields=['name', 'credits', 'department', 'institution'])
            courses.append(course)

        sections = []
        for index, course in enumerate(courses):
            section_name = 'A' if index == 0 else 'B' if index == 1 else 'A'
            section, _ = Section.objects.get_or_create(
                course=course,
                name=section_name,
                semester=DEMO_SEMESTER,
                defaults={
                    'instructor': users['instructor'],
                    'institution': institution,
                },
            )
            section.instructor = users['instructor']
            section.institution = institution
            section.save(update_fields=['instructor', 'institution'])
            sections.append(section)

        mentor_rows = []
        for index in range(DEMO_MENTOR_COUNT):
            email = 'mentor.demo@example.com' if index == 0 else f'mentor.{index + 1:02d}@demo.example.edu'
            mentor, _ = FacultyMentor.objects.get_or_create(
                email=email,
                defaults={
                    'name': 'Dr. Meera Iyer' if index == 0 else f'Demo Mentor {index + 1}',
                    'department': 'CSE',
                    'institution': institution,
                    'user': users['mentor'] if index == 0 else None,
                },
            )
            mentor.name = 'Dr. Meera Iyer' if index == 0 else f'Demo Mentor {index + 1}'
            mentor.department = 'CSE'
            mentor.institution = institution
            mentor.user = users['mentor'] if index == 0 else None
            mentor.save(update_fields=['name', 'department', 'institution', 'user'])
            mentor_rows.append(mentor)

        student_ids = [
            'S-2024-101' if index == 0 else f'S-2024-{101 + index}'
            for index in range(DEMO_STUDENT_COUNT)
        ]
        existing_students = Student.objects.in_bulk(student_ids, field_name='student_id')
        new_students = []
        students_to_update = []
        for index, student_id in enumerate(student_ids):
            mentor = (
                mentor_rows[0]
                if index < 15
                else mentor_rows[((index - 15) % (DEMO_MENTOR_COUNT - 1)) + 1]
            )
            student_user = users['student'] if index == 0 else None
            student_name = 'Aisha Khan' if index == 0 else f'Demo Student {index + 1:03d}'
            student_email = 'aisha@student.edu' if index == 0 else f'student.{index + 1:03d}@demo.example.edu'
            student = existing_students.get(student_id)
            if student is None:
                new_students.append(
                    Student(
                        student_id=student_id,
                        name=student_name,
                        email=student_email,
                        institution=institution,
                        programme='B.Tech CSE',
                        department='CSE',
                        year=2,
                        mentor=mentor,
                        user=student_user,
                    )
                )
                continue
            student.name = student_name
            student.email = student_email
            student.institution = institution
            student.programme = 'B.Tech CSE'
            student.department = 'CSE'
            student.year = 2
            student.mentor = mentor
            student.user = student_user
            students_to_update.append(student)
        if new_students:
            Student.objects.bulk_create(new_students, batch_size=500)
        if students_to_update:
            Student.objects.bulk_update(
                students_to_update,
                ['name', 'email', 'institution', 'programme', 'department', 'year', 'mentor', 'user'],
                batch_size=500,
            )
        students_by_id = Student.objects.in_bulk(student_ids, field_name='student_id')
        students = [students_by_id[student_id] for student_id in student_ids]
        student_pk_list = [student.pk for student in students]

        desired_enrolments = []
        for student in students:
            for course, section in zip(courses, sections):
                desired_enrolments.append(
                    Enrolment(
                        student=student,
                        course=course,
                        semester=DEMO_SEMESTER,
                        section=section,
                        institution=institution,
                    )
                )
        existing_enrolments = {
            (row.student_id, row.course_id): row
            for row in Enrolment.objects.filter(
                student_id__in=student_pk_list,
                course_id__in=[course.pk for course in courses],
            )
        }
        enrolments_to_create = []
        enrolments_to_update = []
        for enrolment in desired_enrolments:
            current = existing_enrolments.get((enrolment.student_id, enrolment.course_id))
            if current is None:
                enrolments_to_create.append(enrolment)
                continue
            current.semester = enrolment.semester
            current.section = enrolment.section
            current.institution = institution
            enrolments_to_update.append(current)
        if enrolments_to_update:
            Enrolment.objects.bulk_update(
                enrolments_to_update, ['semester', 'section', 'institution'], batch_size=500
            )
        if enrolments_to_create:
            Enrolment.objects.bulk_create(enrolments_to_create, batch_size=500)

        existing_assignments = {
            (row.student_id, row.mentor_id): row
            for row in MentorAssignment.objects.filter(student_id__in=student_pk_list)
        }
        assignments_to_create = []
        assignments_to_update = []
        desired_mentor_by_student = {}
        for index, student in enumerate(students):
            mentor = (
                mentor_rows[0]
                if index < 15
                else mentor_rows[((index - 15) % (DEMO_MENTOR_COUNT - 1)) + 1]
            )
            desired_mentor_by_student[student.pk] = mentor.pk
            assignment = existing_assignments.get((student.pk, mentor.pk))
            if assignment is None:
                assignments_to_create.append(
                    MentorAssignment(student=student, mentor=mentor, institution=institution, active=True)
                )
            else:
                assignment.active = True
                assignment.institution = institution
                assignments_to_update.append(assignment)
        for assignment in existing_assignments.values():
            if (
                assignment.active
                and desired_mentor_by_student.get(assignment.student_id) != assignment.mentor_id
            ):
                assignment.active = False
                assignments_to_update.append(assignment)
        if assignments_to_update:
            MentorAssignment.objects.bulk_update(assignments_to_update, ['active', 'institution'], batch_size=500)
        if assignments_to_create:
            MentorAssignment.objects.bulk_create(assignments_to_create, batch_size=500)

        weekly_dates = [
            DEMO_END_DATE - timedelta(weeks=11 - week)
            for week in range(12)
        ]
        attendance_rows = []
        assessment_rows = []
        assignment_rows = []
        lms_rows = []
        for index, student in enumerate(students):
            deteriorating = index < 15
            for week, recorded_on in enumerate(weekly_dates):
                course = courses[week % len(courses)]
                if deteriorating and week >= 8:
                    attendance_percentage = (48, 38, 28, 18)[week - 8]
                    score = (55, 40, 25, 10)[week - 8]
                    submitted = week == 8
                    login_count, resource_views = ((1, 3), (0, 2), (0, 1), (0, 0))[week - 8]
                elif deteriorating:
                    attendance_percentage = 90 - week
                    score = 82 - week
                    submitted = True
                    login_count, resource_views = 5, 19 - week
                else:
                    attendance_percentage = 90
                    score = 82
                    submitted = True
                    login_count = 5
                    resource_views = 18
                total = 20
                attended = round(total * attendance_percentage / 100)
                attendance_rows.append(
                    AttendanceRecord(
                        student=student,
                        course=course,
                        attended=attended,
                        total=total,
                        percentage=attended * 100.0 / total,
                        recorded_on=recorded_on,
                        institution=institution,
                    )
                )
                assessment_rows.append(
                    AssessmentRecord(
                        student=student,
                        course=course,
                        score=score,
                        max_score=100,
                        assessment_name=f'Demo quiz W{week + 1:02d}',
                        recorded_on=recorded_on,
                        institution=institution,
                    )
                )
                due_date = recorded_on + timedelta(days=5)
                assignment_rows.append(
                    AssignmentSubmission(
                        student=student,
                        course=course,
                        assignment_name=f'Demo assignment W{week + 1:02d}',
                        submitted=submitted,
                        due_date=due_date,
                        submitted_on=due_date - timedelta(days=1) if submitted else None,
                        institution=institution,
                    )
                )
                lms_rows.append(
                    LmsActivity(
                        student=student,
                        course=course,
                        login_count=login_count,
                        resource_views=resource_views,
                        activity_date=recorded_on,
                        institution=institution,
                    )
                )

        _bulk_upsert_by_student(
            AttendanceRecord,
            attendance_rows,
            ('student_id', 'course_id', 'recorded_on'),
            ('attended', 'total', 'percentage', 'institution'),
        )
        _bulk_upsert_by_student(
            AssessmentRecord,
            assessment_rows,
            ('student_id', 'course_id', 'assessment_name', 'recorded_on'),
            ('score', 'max_score', 'institution'),
        )
        _bulk_upsert_by_student(
            AssignmentSubmission,
            assignment_rows,
            ('student_id', 'course_id', 'assignment_name'),
            ('submitted', 'due_date', 'submitted_on', 'institution'),
        )
        _bulk_upsert_by_student(
            LmsActivity,
            lms_rows,
            ('student_id', 'course_id', 'activity_date'),
            ('login_count', 'resource_views', 'institution'),
        )

        score_students(
            students=student_pk_list,
            model=model,
            run_key=DEMO_RUN_KEY,
        )
        if not RiskSnapshot.objects.filter(
            student=students[0],
            model_version=model,
            run_key=DEMO_RUN_KEY,
        ).exists():
            raise CommandError('Demo scoring did not create a snapshot for the seeded student.')

        self.stdout.write(
            self.style.SUCCESS(
                f'Seeded {len(students)} students, 4 courses/sections, and 12 weeks of each signal; '
                '15 students have deteriorating trends. Six role logins are ready.'
            )
        )
