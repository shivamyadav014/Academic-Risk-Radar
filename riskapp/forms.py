import hashlib

from django import forms
from django.conf import settings
from django.contrib.auth import password_validation
from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db.models import Q

from governance.permissions import user_role
from profiles.models import FacultyMentor, Student, UserProfile

from .models import NotificationTemplate


class RateLimitedAuthenticationForm(AuthenticationForm):
    role = forms.ChoiceField(
        choices=UserProfile.ROLE_CHOICES,
        label='Sign in as',
        widget=forms.Select(attrs={'autocomplete': 'off'}),
    )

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


class NotificationTemplateForm(forms.ModelForm):
    class Meta:
        model = NotificationTemplate
        fields = ('key', 'subject', 'body', 'enabled')
        widgets = {
            'subject': forms.TextInput(attrs={'maxlength': 200}),
            'body': forms.Textarea(attrs={'rows': 8}),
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
    student = forms.ModelChoiceField(queryset=Student.objects.none(), required=False)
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
        if instance is not None:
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
        if existing.exists():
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
            self.add_error('student', 'Select the student profile linked to this account.')
        if cleaned.get('role') != 'student' and cleaned.get('student'):
            self.add_error('student', 'Only student accounts can be linked to a student profile.')
        return cleaned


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
