from django.contrib import admin

from .models import (
    ClassGateWindow,
    FaceGateCommand,
    FaceGateDevice,
    FaceGateEnrollment,
    FaceGatePunch,
    SchoolGateShift2,
)


@admin.register(FaceGateDevice)
class FaceGateDeviceAdmin(admin.ModelAdmin):
    list_display = ['device_id', 'label', 'tenant', 'protocol', 'is_active', 'last_seen_at', 'next_employee_number']
    list_filter = ['is_active', 'tenant']
    search_fields = ['device_id', 'label']
    readonly_fields = ['id', 'next_employee_number', 'created_at', 'updated_at']


@admin.register(FaceGateEnrollment)
class FaceGateEnrollmentAdmin(admin.ModelAdmin):
    list_display = ['user', 'device', 'device_employee_number', 'status', 'biometrics', 'last_note_time']
    list_filter = ['status', 'device']
    search_fields = ['user__email', 'user__first_name', 'user__last_name']
    readonly_fields = ['id', 'device_employee_number', 'created_at', 'updated_at']
    raw_id_fields = ['user']


@admin.register(FaceGateCommand)
class FaceGateCommandAdmin(admin.ModelAdmin):
    list_display = ['id', 'device', 'cmd_code', 'status', 'return_code', 'attempts', 'created_at', 'completed_at']
    list_filter = ['status', 'cmd_code', 'device']
    readonly_fields = ['id', 'created_at', 'sent_at', 'completed_at']
    raw_id_fields = ['enrollment']


@admin.register(FaceGatePunch)
class FaceGatePunchAdmin(admin.ModelAdmin):
    list_display = ['occurred_at', 'user', 'person_type', 'device', 'window', 'action', 'outcome']
    list_filter = ['person_type', 'outcome', 'action', 'device']
    search_fields = ['user__email', 'user__first_name', 'user__last_name']
    raw_id_fields = ['user', 'enrollment']
    readonly_fields = ['created_at']


@admin.register(ClassGateWindow)
class ClassGateWindowAdmin(admin.ModelAdmin):
    list_display = ['tenant', 'class_ref', 'early_start', 'early_end', 'clockout_start', 'clockout_end']
    list_filter = ['tenant']


@admin.register(SchoolGateShift2)
class SchoolGateShift2Admin(admin.ModelAdmin):
    list_display = ['tenant', 'early_start', 'early_end', 'clockout_start', 'clockout_end']
