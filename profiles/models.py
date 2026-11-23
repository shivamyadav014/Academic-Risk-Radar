from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone


class Institution(models.Model):
    name = models.CharField(max_length=150, unique=True)
    domain = models.CharField(max_length=150, blank=True)
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = 'riskapp_institution'

    def __str__(self) -> str:
        return self.name


class UserProfile(models.Model):
    ROLE_CHOICES = [
        ('student', 'Student'),
        ('mentor', 'Faculty Mentor'),
        ('instructor', 'Course Instructor'),
        ('hod', 'Head of Department'),
        ('dean', 'Dean of Academics'),
        ('admin', 'System Administrator'),
    ]

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='profile'
    )
    role = models.CharField(max_length=20, choices=ROLE_CHOICES, default='student')
    department = models.CharField(max_length=100, blank=True)
    institution = models.ForeignKey(
        Institution, on_delete=models.PROTECT, null=True, blank=True, related_name='user_profiles'
    )

    class Meta:
        db_table = 'riskapp_userprofile'

    def __str__(self) -> str:
        return f'{self.user} ({self.role})'


class FacultyMentor(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='mentor_profile',
    )
    name = models.CharField(max_length=120)
    email = models.EmailField()
    institution = models.ForeignKey(
        Institution, on_delete=models.PROTECT, null=True, blank=True, related_name='mentors'
    )
    department = models.CharField(max_length=100, blank=True)

    class Meta:
        db_table = 'riskapp_facultymentor'

    def __str__(self) -> str:
        return self.name


class Student(models.Model):
    student_id = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=120)
    email = models.EmailField()
    institution = models.ForeignKey(
        Institution, on_delete=models.PROTECT, null=True, blank=True, related_name='students'
    )
    programme = models.CharField(max_length=100, blank=True)
    department = models.CharField(max_length=100, blank=True)
    year = models.IntegerField(default=1)
    mentor = models.ForeignKey(
        FacultyMentor, on_delete=models.SET_NULL, null=True, blank=True, related_name='mentees'
    )
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='student_profile',
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = 'riskapp_student'

    def __str__(self) -> str:
        return self.name


class Course(models.Model):
    code = models.CharField(max_length=30, unique=True)
    name = models.CharField(max_length=150)
    institution = models.ForeignKey(
        Institution, on_delete=models.PROTECT, null=True, blank=True, related_name='courses'
    )
    credits = models.IntegerField(default=3)
    department = models.CharField(max_length=100, blank=True)

    class Meta:
        db_table = 'riskapp_course'

    def __str__(self) -> str:
        return f'{self.code} - {self.name}'


class Section(models.Model):
    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name='sections')
    name = models.CharField(max_length=20)
    semester = models.CharField(max_length=40)
    instructor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='sections_taught',
    )
    institution = models.ForeignKey(
        Institution, on_delete=models.PROTECT, null=True, blank=True, related_name='sections'
    )

    class Meta:
        db_table = 'riskapp_coursesection'
        unique_together = (('course', 'name', 'semester'),)

    def __str__(self) -> str:
        return f'{self.course.code} - {self.name}'


class Enrolment(models.Model):
    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name='enrolments')
    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name='enrolments')
    semester = models.CharField(max_length=40)
    section = models.ForeignKey(
        Section,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='enrolments',
        db_column='section_record_id',
    )
    institution = models.ForeignKey(
        Institution, on_delete=models.PROTECT, null=True, blank=True, related_name='enrolments'
    )

    class Meta:
        db_table = 'riskapp_enrolment'
        unique_together = (('student', 'course', 'semester'),)

    def __str__(self) -> str:
        return f'{self.student.name} - {self.course.code}'


class MentorAssignment(models.Model):
    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name='mentor_assignments')
    mentor = models.ForeignKey(FacultyMentor, on_delete=models.CASCADE, related_name='mentor_assignments')
    active = models.BooleanField(default=True)
    assigned_at = models.DateTimeField(default=timezone.now)
    institution = models.ForeignKey(
        Institution, on_delete=models.PROTECT, null=True, blank=True, related_name='mentor_assignments'
    )

    class Meta:
        db_table = 'riskapp_mentorassignment'
        unique_together = (('student', 'mentor'),)

    def __str__(self) -> str:
        return f'{self.student.name} -> {self.mentor.name}'
