from django.contrib import admin

from alerts.models import Alert
from governance.models import AuditEntry, TOTPDevice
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


class AdminRoleOnly:
    """Lightweight admin guard kept compatible with the modular app split."""

    def has_module_permission(self, request):
        return bool(request.user.is_authenticated and request.user.is_staff)

    def has_view_permission(self, request, obj=None):
        return bool(request.user.is_authenticated and request.user.is_staff)

    def has_change_permission(self, request, obj=None):
        return bool(request.user.is_authenticated and request.user.is_staff)

    def has_add_permission(self, request):
        return bool(request.user.is_authenticated and request.user.is_staff)

    def has_delete_permission(self, request, obj=None):
        return bool(request.user.is_authenticated and request.user.is_staff)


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
class TOTPDeviceAdmin(AdminRoleOnly, admin.ModelAdmin):
    list_display = ('user', 'confirmed', 'created_at')


@admin.register(DataImportLog)
class DataImportLogAdmin(AdminRoleOnly, admin.ModelAdmin):
    list_display = ('source_type', 'status', 'processed_records', 'quarantined_records')
