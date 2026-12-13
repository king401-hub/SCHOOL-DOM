from django.contrib import admin

from .models import DeveloperAccount, DeveloperApiKey, DeveloperPasswordReset


@admin.register(DeveloperAccount)
class DeveloperAccountAdmin(admin.ModelAdmin):
    list_display = ['email', 'tenant', 'contact_name', 'is_active', 'created_at']
    list_filter = ['is_active']
    search_fields = ['email', 'contact_name', 'tenant__name']
    readonly_fields = ['id', 'password', 'created_at']
    raw_id_fields = ['tenant']


@admin.register(DeveloperApiKey)
class DeveloperApiKeyAdmin(admin.ModelAdmin):
    list_display = ['label', 'account', 'is_active', 'created_at', 'revoked_at']
    list_filter = ['is_active']
    search_fields = ['label', 'account__email']
    raw_id_fields = ['account']
    readonly_fields = ['id', 'token', 'created_at']


@admin.register(DeveloperPasswordReset)
class DeveloperPasswordResetAdmin(admin.ModelAdmin):
    list_display = ['account', 'sent_at', 'attempts', 'used_at']
    raw_id_fields = ['account']
    readonly_fields = ['code_hash', 'challenge', 'sent_at']
