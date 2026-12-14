from django.contrib import admin
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db.models import Q

from alerts.models import Alert
from governance.models import AuditEntry, TOTPDevice
from governance.permissions import user_role
from ingestion.models import (
    AssessmentRecord,
    AssignmentSubmission,
    AttendanceRecord,
    DataImportLog,
    LmsActivity,
    QuarantinedRecord,
)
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
from scoring.models import RiskModelVersion, RiskSnapshot, ScoringRun

SENSITIVE_INDIVIDUAL_MODELS = {
    Alert,
    AssessmentRecord,
    AssignmentSubmission,
    AttendanceRecord,
    Enrolment,
    LmsActivity,
    MentorAssignment,
    QuarantinedRecord,
    RiskSnapshot,
    Student,
}

TENANT_LOOKUPS = {
    UserProfile: ('institution_id',),
    Institution: ('pk',),
    FacultyMentor: ('institution_id',),
    Student: ('institution_id',),
    Course: ('institution_id',),
    Section: ('institution_id', 'course__institution_id'),
    Enrolment: ('institution_id', 'student__institution_id', 'course__institution_id'),
    MentorAssignment: ('institution_id', 'student__institution_id', 'mentor__institution_id'),
    AttendanceRecord: ('institution_id', 'student__institution_id', 'course__institution_id'),
    AssessmentRecord: ('institution_id', 'student__institution_id', 'course__institution_id'),
    AssignmentSubmission: (
        'institution_id',
        'student__institution_id',
        'course__institution_id',
    ),
    LmsActivity: ('institution_id', 'student__institution_id', 'course__institution_id'),
    QuarantinedRecord: ('institution_id',),
    RiskModelVersion: ('institution_id',),
    RiskSnapshot: ('student__institution_id',),
    ScoringRun: ('institution_id', 'model_version__institution_id'),
    Alert: ('student__institution_id', 'mentor__institution_id'),
    AuditEntry: ('institution_id',),
    TOTPDevice: ('user__profile__institution_id',),
    DataImportLog: ('institution_id',),
}
NULLABLE_INSTITUTION_MODELS = {
    Student,
    Section,
    Enrolment,
    MentorAssignment,
    AttendanceRecord,
    AssessmentRecord,
    AssignmentSubmission,
    LmsActivity,
    QuarantinedRecord,
    DataImportLog,
}


class AdminRoleOnly:
    """Keep admin rows and related-object operations inside the user's institution."""

    def _institution_id(self, request):
        if request.user.is_superuser:
            return None
        return UserProfile.objects.filter(user_id=request.user.pk).values_list(
            'institution_id', flat=True
        ).first()

    def _scope_queryset(self, request, queryset):
        if request.user.is_superuser:
            return queryset
        institution_id = self._institution_id(request)
        lookups = TENANT_LOOKUPS.get(queryset.model)
        if institution_id is None or lookups is None:
            return queryset.none()
        for lookup in lookups:
            if lookup == 'pk':
                queryset = queryset.filter(pk=institution_id)
            elif lookup == 'institution_id' and queryset.model in NULLABLE_INSTITUTION_MODELS:
                queryset = queryset.filter(
                    Q(institution_id=institution_id) | Q(institution__isnull=True)
                )
            else:
                queryset = queryset.filter(**{lookup: institution_id})
        if queryset.model is DataImportLog:
            queryset = queryset.filter(
                Q(institution_id=institution_id)
                | Q(institution__isnull=True, uploaded_by__profile__institution_id=institution_id)
            )
        return queryset

    def _object_is_in_scope(self, request, obj):
        if obj is None or request.user.is_superuser:
            return True
        if obj.pk is None:
            return False
        model = self.model
        if not isinstance(obj, model):
            parent_model = getattr(self, 'parent_model', None)
            if parent_model is None or not isinstance(obj, parent_model):
                return False
            model = parent_model
        return self._scope_queryset(request, model._default_manager.all()).filter(pk=obj.pk).exists()

    def _related_queryset(self, request, model, queryset, field_name):
        if request.user.is_superuser:
            return queryset
        institution_id = self._institution_id(request)
        if institution_id is None:
            return queryset.none()
        if model is get_user_model():
            return queryset.filter(profile__institution_id=institution_id).distinct()
        return self._scope_queryset(request, queryset)

    def _related_objects_are_in_scope(self, request, obj):
        if request.user.is_superuser:
            return True
        institution_id = self._institution_id(request)
        if institution_id is None:
            return False
        for field in obj._meta.concrete_fields:
            if not field.is_relation or not field.many_to_one:
                continue
            related = getattr(obj, field.name, None)
            if related is None:
                continue
            related_model = field.remote_field.model
            if related_model is get_user_model():
                user_queryset = self._related_queryset(
                    request,
                    related_model,
                    related_model._default_manager.all(),
                    field.name,
                )
                if not user_queryset.filter(pk=related.pk).exists():
                    return False
                continue
            if related_model not in TENANT_LOOKUPS:
                return False
            related_queryset = self._scope_queryset(
                request, related_model._default_manager.all()
            )
            if not related_queryset.filter(pk=related.pk).exists():
                return False
        return True

    def _has_model_access(self, request):
        if not (
            request.user.is_authenticated
            and request.user.is_active
            and request.user.is_staff
        ):
            return False
        if request.user.is_superuser:
            return True
        return (
            user_role(request.user) == 'admin'
            and self.model not in SENSITIVE_INDIVIDUAL_MODELS
            and self._institution_id(request) is not None
        )

    def get_queryset(self, request):
        return self._scope_queryset(request, super().get_queryset(request))

    def has_module_permission(self, request):
        return self._has_model_access(request)

    def has_view_permission(self, request, obj=None):
        return self._has_model_access(request) and self._object_is_in_scope(request, obj)

    def has_change_permission(self, request, obj=None):
        return self._has_model_access(request) and self._object_is_in_scope(request, obj)

    def has_add_permission(self, request, obj=None):
        if self.model is Institution and not request.user.is_superuser:
            return False
        return self._has_model_access(request)

    def has_delete_permission(self, request, obj=None):
        if self.model in {Institution, AuditEntry} and not request.user.is_superuser:
            return False
        return self._has_model_access(request) and self._object_is_in_scope(request, obj)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        related_model = db_field.remote_field.model
        queryset = kwargs.get('queryset', related_model._default_manager.all())
        kwargs['queryset'] = self._related_queryset(
            request, related_model, queryset, db_field.name
        )
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def formfield_for_manytomany(self, db_field, request, **kwargs):
        related_model = db_field.remote_field.model
        queryset = kwargs.get('queryset', related_model._default_manager.all())
        kwargs['queryset'] = self._related_queryset(
            request, related_model, queryset, db_field.name
        )
        return super().formfield_for_manytomany(db_field, request, **kwargs)

    def get_search_results(self, request, queryset, search_term):
        queryset, may_have_duplicates = super().get_search_results(
            request, queryset, search_term
        )
        return self._scope_queryset(request, queryset), may_have_duplicates

    def save_model(self, request, obj, form, change):
        if not self._has_model_access(request):
            raise PermissionDenied
        institution_id = self._institution_id(request)
        if not request.user.is_superuser:
            if change and not self._object_is_in_scope(request, obj):
                raise PermissionDenied
            if hasattr(obj, 'institution_id'):
                if obj.institution_id not in (None, institution_id):
                    raise PermissionDenied
                obj.institution_id = institution_id
            if not self._related_objects_are_in_scope(request, obj):
                raise PermissionDenied
        super().save_model(request, obj, form, change)

    def delete_model(self, request, obj):
        if not self.has_delete_permission(request, obj):
            raise PermissionDenied
        super().delete_model(request, obj)

    def delete_queryset(self, request, queryset):
        if not self.has_delete_permission(request):
            raise PermissionDenied
        super().delete_queryset(request, self._scope_queryset(request, queryset))


@admin.register(UserProfile)
class UserProfileAdmin(AdminRoleOnly, admin.ModelAdmin):
    list_display = ('user', 'role', 'department', 'institution')
    list_filter = ('role', 'department')


@admin.register(Institution)
class InstitutionAdmin(AdminRoleOnly, admin.ModelAdmin):
    list_display = ('name', 'domain', 'active')


@admin.register(FacultyMentor)
class FacultyMentorAdmin(AdminRoleOnly, admin.ModelAdmin):
    list_display = ('name', 'department', 'email', 'institution')
    list_filter = ('department',)


@admin.register(Student)
class StudentAdmin(AdminRoleOnly, admin.ModelAdmin):
    list_display = ('student_id', 'name', 'programme', 'department', 'year', 'mentor')
    list_filter = ('department', 'programme', 'year')
    search_fields = ('student_id', 'name')


@admin.register(Course)
class CourseAdmin(AdminRoleOnly, admin.ModelAdmin):
    list_display = ('code', 'name', 'department', 'credits')
    search_fields = ('code', 'name')


@admin.register(Section)
class SectionAdmin(AdminRoleOnly, admin.ModelAdmin):
    list_display = ('course', 'name', 'semester', 'instructor')


@admin.register(Enrolment)
class EnrolmentAdmin(AdminRoleOnly, admin.ModelAdmin):
    list_display = ('student', 'course', 'semester', 'section')
    list_filter = ('semester',)


@admin.register(MentorAssignment)
class MentorAssignmentAdmin(AdminRoleOnly, admin.ModelAdmin):
    list_display = ('mentor', 'student', 'active', 'assigned_at')


@admin.register(AttendanceRecord)
class AttendanceRecordAdmin(AdminRoleOnly, admin.ModelAdmin):
    list_display = ('student', 'course', 'recorded_on', 'percentage')


@admin.register(AssessmentRecord)
class AssessmentRecordAdmin(AdminRoleOnly, admin.ModelAdmin):
    list_display = ('student', 'course', 'assessment_name', 'recorded_on', 'score')


@admin.register(AssignmentSubmission)
class AssignmentSubmissionAdmin(AdminRoleOnly, admin.ModelAdmin):
    list_display = ('student', 'course', 'assignment_name', 'submitted')


@admin.register(LmsActivity)
class LmsActivityAdmin(AdminRoleOnly, admin.ModelAdmin):
    list_display = ('student', 'course', 'activity_date', 'login_count')


@admin.register(QuarantinedRecord)
class QuarantinedRecordAdmin(AdminRoleOnly, admin.ModelAdmin):
    list_display = ('source_type', 'row_number', 'created_at')


@admin.register(RiskModelVersion)
class RiskModelVersionAdmin(AdminRoleOnly, admin.ModelAdmin):
    list_display = (
        'version_name', 'effective_from', 'is_active', 'medium_threshold',
        'high_threshold', 'sudden_drop_k',
    )
    list_filter = ('is_active',)
    readonly_fields = ('created_at',)


@admin.register(RiskSnapshot)
class RiskSnapshotAdmin(AdminRoleOnly, admin.ModelAdmin):
    list_display = ('student', 'model_version', 'band', 'score', 'computed_at')


@admin.register(ScoringRun)
class ScoringRunAdmin(AdminRoleOnly, admin.ModelAdmin):
    list_display = ('model_version', 'status', 'processed_students', 'started_at')


@admin.register(Alert)
class AlertAdmin(AdminRoleOnly, admin.ModelAdmin):
    list_display = ('student', 'mentor', 'status', 'breach_at', 'acknowledged_at')


@admin.register(AuditEntry)
class AuditEntryAdmin(AdminRoleOnly, admin.ModelAdmin):
    list_display = ('action', 'actor', 'ip_address', 'created_at')
    readonly_fields = ('created_at',)


@admin.register(TOTPDevice)
class TOTPDeviceAdmin(admin.ModelAdmin):
    list_display = ('user', 'confirmed', 'created_at')
    fields = ('user', 'confirmed', 'created_at')
    readonly_fields = fields

    @staticmethod
    def _is_global_superuser(request):
        user = request.user
        return (
            user.is_authenticated
            and user.is_active
            and user.is_staff
            and user.is_superuser
        )

    def has_module_permission(self, request):
        return self._is_global_superuser(request)

    def has_view_permission(self, request, obj=None):
        return self._is_global_superuser(request)

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(DataImportLog)
class DataImportLogAdmin(AdminRoleOnly, admin.ModelAdmin):
    list_display = ('source_type', 'status', 'processed_records', 'quarantined_records')
