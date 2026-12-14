import hashlib
import logging
import smtplib

from django import forms
from django.conf import settings
from django.contrib.auth import password_validation
from django.contrib.auth.forms import AuthenticationForm, PasswordResetForm
from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.mail import EmailMultiAlternatives
from django.db.models import Q
from django.template import loader

from governance.permissions import user_role
from profiles.models import Course, Enrolment, FacultyMentor, Section, Student, UserProfile

from .models import NotificationTemplate

logger = logging.getLogger(__name__)


class RateLimitedAuthenticationForm(AuthenticationForm):
    role = forms.ChoiceField(
        choices=UserProfile.ROLE_CHOICES,
        label='Sign in as',
        widget=forms.Select(attrs={'autocomplete': 'off'}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['role'].widget.attrs['class'] = 'login-role-select'
        self.fields['username'].widget.attrs.update({
            'placeholder': 'Username',
            'aria-label': 'Username',
        })
        self.fields['password'].widget.attrs.update({
            'placeholder': 'Password',
            'aria-label': 'Password',
        })

    def _attempt_keys(self):
        username = (self.data.get('username') or '').strip().casefold()
        remote_ip = self.request.META.get('REMOTE_ADDR', 'unknown')
        keys = []
        for value in (f'username:{username}', f'ip:{remote_ip}'):
            digest = hashlib.sha256(value.encode('utf-8')).hexdigest()
            keys.append(f'login-failures:{digest}')
        return keys

    def clean(self):
        keys = self._attempt_keys()
        failure_limit = settings.AUTH_FAILURE_LIMIT
        if any((cache.get(key) or 0) >= failure_limit for key in keys):
            raise ValidationError(
                'Too many unsuccessful sign-in attempts. Try again in '
                f'{max(1, settings.AUTH_FAILURE_WINDOW_SECONDS // 60)} minutes.'
            )
        try:
            cleaned_data = super().clean()
        except ValidationError:
            for key in keys:
                cache.add(key, 0, timeout=settings.AUTH_FAILURE_WINDOW_SECONDS)
                cache.incr(key)
            raise
        if user_role(self.get_user()) != cleaned_data['role']:
            raise ValidationError('The selected role does not match this account.')
        for key in keys:
            cache.delete(key)
        return cleaned_data


class DiagnosticPasswordResetForm(PasswordResetForm):
    def send_mail(
        self,
        subject_template_name,
        email_template_name,
        context,
        from_email,
        to_email,
        html_email_template_name=None,
    ):
        subject = loader.render_to_string(subject_template_name, context)
        subject = ''.join(subject.splitlines())
        body = loader.render_to_string(email_template_name, context)
        email_message = EmailMultiAlternatives(subject, body, from_email, [to_email])
        if html_email_template_name is not None:
            html_email = loader.render_to_string(html_email_template_name, context)
            email_message.attach_alternative(html_email, 'text/html')

        # Django's default implementation catches and suppresses every send error.
        try:
            email_message.send()
        except smtplib.SMTPAuthenticationError as exc:
            logger.error(
                'Password reset SMTP authentication failed (error_type=%s)',
                type(exc).__name__,
            )
            return
        except (smtplib.SMTPConnectError, smtplib.SMTPServerDisconnected) as exc:
            logger.error(
                'Password reset SMTP connection/login failed (error_type=%s)',
                type(exc).__name__,
            )
            return
        except smtplib.SMTPException as exc:
            logger.error(
                'Password reset SMTP email delivery failed (error_type=%s)',
                type(exc).__name__,
            )
            return
        except OSError as exc:
            logger.error(
                'Password reset SMTP connection failed (error_type=%s)',
                type(exc).__name__,
            )
            return


class NotificationTemplateForm(forms.ModelForm):
    class Meta:
        model = NotificationTemplate
        fields = ('key', 'subject', 'body', 'enabled')
        widgets = {
            'subject': forms.TextInput(attrs={'maxlength': 200}),
            'body': forms.Textarea(attrs={'rows': 8}),
        }


class CourseCatalogForm(forms.ModelForm):
    code = forms.CharField(max_length=30, label='Course code')
    name = forms.CharField(max_length=150, label='Subject name')
    department = forms.CharField(max_length=100, required=False)

    class Meta:
        model = Course
        fields = ('code', 'name', 'department')
        widgets = {
            'code': forms.TextInput(attrs={'placeholder': 'e.g. CSE101'}),
            'name': forms.TextInput(attrs={'placeholder': 'e.g. Data Structures'}),
            'department': forms.TextInput(attrs={'placeholder': 'e.g. Computer Science'}),
        }


class AiSupportAssistantForm(forms.Form):
    FOCUS_CHOICES = (
        ('general', 'Overall support check-in'),
        ('attendance', 'Attendance support plan'),
        ('assessment', 'Assessment and study plan'),
        ('assignment', 'Assignment catch-up plan'),
        ('lms_activity', 'LMS engagement plan'),
    )

    focus_area = forms.ChoiceField(
        choices=FOCUS_CHOICES,
        initial='general',
        required=False,
        label='Build a support plan for',
        help_text='Choose a focus area, or keep the overall plan to use the strongest current signals.',
    )

    def clean_focus_area(self):
        return self.cleaned_data['focus_area'] or 'general'
    question = forms.CharField(
        required=False,
        max_length=500,
        label='What should the support team focus on?',
        widget=forms.Textarea(attrs={
            'rows': 3,
            'placeholder': 'Example: What is a respectful first question for the next check-in?',
        }),
        help_text=(
            'Do not enter names, student IDs, contact details, health information, '
            'or other sensitive personal information.'
        ),
    )
    use_external_ai = forms.BooleanField(
        required=False,
        label='Use the configured AI provider with a de-identified academic-signal summary.',
    )


class InstitutionUserForm(forms.Form):
    username = forms.CharField(max_length=150)
    email = forms.EmailField()
    first_name = forms.CharField(max_length=150, required=False)
    last_name = forms.CharField(max_length=150, required=False)
    role = forms.ChoiceField(choices=UserProfile.ROLE_CHOICES)
    department = forms.CharField(max_length=100, required=False)
    student_profile_action = forms.ChoiceField(
        choices=(
            ('existing', 'Link an existing student profile'),
            ('create', 'Create a new student profile'),
        ),
        required=False,
        initial='existing',
        label='Student profile setup',
    )
    student = forms.ModelChoiceField(queryset=Student.objects.none(), required=False)
    student_name = forms.CharField(max_length=120, required=False, label='Student name')
    student_id = forms.CharField(max_length=20, required=False, label='Student ID')
    programme = forms.CharField(max_length=100, required=False)
    year = forms.IntegerField(min_value=1, required=False, initial=1)
    primary_mentor = forms.ModelChoiceField(
        queryset=FacultyMentor.objects.none(),
        required=False,
        empty_label='Leave unassigned',
        label='Primary mentor',
        help_text='Choose a mentor now, or leave unassigned and set one later.',
    )
    password = forms.CharField(
        required=False,
        widget=forms.PasswordInput,
        strip=False,
        help_text='Required for new accounts. Leave blank to keep an existing password.',
    )
    is_active = forms.BooleanField(required=False, initial=True)

    def __init__(self, *args, institution_id, instance=None, **kwargs):
        self.instance = instance
        self.institution_id = institution_id
        super().__init__(*args, **kwargs)
        self.fields['student'].queryset = Student.objects.filter(
            institution_id=institution_id
        ).filter(user__isnull=True)
        self.fields['primary_mentor'].queryset = FacultyMentor.objects.filter(
            institution_id=institution_id,
            user__is_active=True,
            user__profile__role='mentor',
            user__profile__institution_id=institution_id,
        ).select_related('user').order_by('name')
        if instance is not None:
            for field_name in (
                'student_profile_action',
                'student_name',
                'student_id',
                'programme',
                'year',
                'primary_mentor',
            ):
                self.fields.pop(field_name)
            profile = UserProfile.objects.filter(user=instance).first()
            self.fields['username'].initial = instance.username
            self.fields['username'].disabled = True
            self.fields['email'].initial = instance.email
            self.fields['first_name'].initial = instance.first_name
            self.fields['last_name'].initial = instance.last_name
            self.fields['role'].initial = profile.role if profile else 'student'
            self.fields['department'].initial = profile.department if profile else ''
            self.fields['is_active'].initial = instance.is_active
            current_student = Student.objects.filter(
                user=instance, institution_id=institution_id
            ).first()
            if current_student:
                self.fields['student'].queryset = Student.objects.filter(
                    institution_id=institution_id
                ).filter(Q(user__isnull=True) | Q(pk=current_student.pk))
                self.fields['student'].initial = current_student

    def clean_username(self):
        username = self.cleaned_data['username']
        existing = User.objects.filter(username=username)
        if self.instance:
            existing = existing.exclude(pk=self.instance.pk)
        account = existing.select_related('profile').first()
        if account:
            linked_student = Student.objects.filter(user=account).first()
            if linked_student:
                raise forms.ValidationError(
                    f'That username is already in use and is linked to '
                    f'{linked_student.name} ({linked_student.student_id}).'
                )
            raise forms.ValidationError('That username is already in use.')
        return username

    def clean_email(self):
        email = self.cleaned_data['email']
        existing = User.objects.filter(email__iexact=email)
        if self.instance:
            existing = existing.exclude(pk=self.instance.pk)
        if existing.exists():
            raise forms.ValidationError('That email is already in use.')
        return email

    def clean(self):
        cleaned = super().clean()
        password = cleaned.get('password')
        if self.instance is None and not password:
            self.add_error('password', 'A password is required for a new account.')
        elif password:
            try:
                password_validation.validate_password(password, self.instance)
            except ValidationError as exc:
                self.add_error('password', exc)
        if cleaned.get('role') == 'student' and not cleaned.get('student'):
            if (cleaned.get('student_profile_action') or 'existing') == 'create':
                if not cleaned.get('student_name'):
                    self.add_error('student_name', 'Enter the student name.')
                student_id = cleaned.get('student_id')
                if not student_id:
                    self.add_error('student_id', 'Enter the student ID.')
                elif Student.objects.filter(student_id=student_id).exists():
                    self.add_error('student_id', 'A student with this ID already exists.')
                if not cleaned.get('year'):
                    self.add_error('year', 'Enter the student year.')
            else:
                self.add_error('student', 'Select an existing profile or create a new one.')
        elif cleaned.get('role') == 'student' and (
            cleaned.get('student_profile_action') or 'existing'
        ) == 'create':
            self.add_error('student', 'Clear the existing profile when creating a new one.')
        if cleaned.get('role') != 'student' and cleaned.get('student'):
            self.add_error('student', 'Only student accounts can be linked to a student profile.')
        if (
            cleaned.get('role') != 'student'
            and cleaned.get('student_profile_action') == 'create'
        ):
            self.add_error('student_profile_action', 'Only student accounts can create a student profile.')
        if cleaned.get('role') != 'student' and cleaned.get('primary_mentor'):
            self.add_error('primary_mentor', 'Only student accounts can have a primary mentor.')
        return cleaned


class StudentAccountLinkForm(forms.Form):
    student_id = forms.IntegerField(widget=forms.HiddenInput)
    account = forms.ModelChoiceField(
        queryset=User.objects.none(),
        label='Student login',
        empty_label='Choose an available student account',
    )

    def __init__(self, *args, institution_id, student, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['account'].queryset = User.objects.filter(
            profile__role='student',
            profile__institution_id=institution_id,
        ).filter(
            Q(student_profile__isnull=True) | Q(student_profile=student)
        ).order_by('username')
        self.fields['account'].widget.attrs['id'] = f'student-login-{student.pk}'
        self.fields['student_id'].initial = student.pk
        self.fields['account'].initial = student.user_id

    def clean_student_id(self):
        return self.cleaned_data['student_id']


class StudentChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return f'{obj.name} ({obj.student_id})'


class MentorChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        username = obj.user.username if obj.user_id else obj.email
        return f'{obj.name} ({username})'


class StudentMentorAssignmentForm(forms.Form):
    student = StudentChoiceField(
        queryset=Student.objects.none(),
        label='Student',
    )
    mentor = MentorChoiceField(
        queryset=FacultyMentor.objects.none(),
        required=False,
        empty_label='Unassigned',
        label='Primary mentor',
    )

    def __init__(self, *args, institution_id, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['student'].queryset = Student.objects.filter(
            institution_id=institution_id
        ).filter(
            Q(user__isnull=True)
            | Q(user__profile__role='student', user__profile__institution_id=institution_id)
        ).select_related('mentor', 'user')
        self.fields['mentor'].queryset = FacultyMentor.objects.filter(
            institution_id=institution_id,
            user__is_active=True,
            user__profile__role='mentor',
            user__profile__institution_id=institution_id,
        ).order_by('name')


class EnrolmentStudentChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return f'{obj.student_id} - {obj.name}'


class EnrolmentSectionChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return f'{obj.course.code} - {obj.name} - {obj.semester}'


class EnrolmentProvisioningForm(forms.ModelForm):
    student = EnrolmentStudentChoiceField(
        queryset=Student.objects.none(),
        to_field_name='student_id',
        label='Student ID',
    )
    course = forms.ModelChoiceField(
        queryset=Course.objects.none(),
        label='Course',
    )
    section = EnrolmentSectionChoiceField(
        queryset=Section.objects.none(),
        label='Section and academic term',
        help_text='The enrolment term is taken from the selected section.',
    )

    class Meta:
        model = Enrolment
        fields = ('student', 'course', 'section')

    def __init__(self, *args, institution_id, **kwargs):
        self.institution_id = institution_id
        super().__init__(*args, **kwargs)
        if institution_id is None:
            return

        self.fields['student'].queryset = Student.objects.filter(
            institution_id=institution_id,
        ).order_by('student_id')
        self.fields['course'].queryset = Course.objects.filter(
            institution_id=institution_id,
        ).order_by('code')
        self.fields['section'].queryset = Section.objects.filter(
            course__institution_id=institution_id,
        ).filter(
            Q(institution_id=institution_id) | Q(institution__isnull=True)
        ).select_related('course').order_by('course__code', 'semester', 'name')

    def clean(self):
        cleaned_data = super().clean()
        student = cleaned_data.get('student')
        course = cleaned_data.get('course')
        section = cleaned_data.get('section')
        if not student or not course or not section:
            return cleaned_data

        if section.course_id != course.pk:
            self.add_error('section', 'Select a section belonging to the selected course.')
            return cleaned_data

        duplicate = Enrolment.objects.filter(
            student=student,
            course=course,
            semester=section.semester,
        )
        if self.instance.pk:
            duplicate = duplicate.exclude(pk=self.instance.pk)
        if duplicate.exists():
            self.add_error(
                None,
                'This student is already enrolled in this course for the selected academic term.',
            )
        return cleaned_data

    def save(self, commit=True):
        enrolment = super().save(commit=False)
        enrolment.semester = self.cleaned_data['section'].semester
        enrolment.institution_id = self.institution_id
        if commit:
            enrolment.save()
        return enrolment
