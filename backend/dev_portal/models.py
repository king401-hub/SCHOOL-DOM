"""A SchoolGate school's self-serve developer portal: one account per
school (core.SchoolTenant), separate from the school's own school_admin
login (users.User) - a school that runs its day-to-day on a different
platform still gets its own identity here for API keys and SMS billing,
without ever touching the main SchoolDom admin dashboard.

Deliberately a lightweight, hand-rolled credential (make_password/
check_password, not AbstractBaseUser) and a bearer token (not a session
cookie) - this account only ever does two things: call dev_portal.views
(its own dashboard) and issue/revoke the keys that call
dev_portal.partner_api (the outside platform's day-to-day calls)."""
import uuid

from django.contrib.auth.hashers import check_password, make_password
from django.db import models


class DeveloperAccount(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.OneToOneField(
        'core.SchoolTenant', on_delete=models.CASCADE, related_name='developer_account',
    )
    email = models.EmailField(unique=True)
    password = models.CharField(max_length=128)
    contact_name = models.CharField(max_length=120, blank=True, default='')
    is_active = models.BooleanField(default=True)
    email_verified_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Developer Account'
        verbose_name_plural = 'Developer Accounts'
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.email} ({self.tenant.name})'

    def set_password(self, raw_password):
        self.password = make_password(raw_password)

    def check_password(self, raw_password):
        return check_password(raw_password, self.password)

    # DRF's IsAuthenticated permission only checks this attribute - letting
    # it duck-type as a "user" is simpler than giving this model a second,
    # parallel is_authenticated-only wrapper class.
    @property
    def is_authenticated(self):
        return True


class DeveloperApiKey(models.Model):
    """A self-serve bearer token for dev_portal.partner_api - same plain
    token, blank-or-deactivate-to-revoke convention as
    device_fleet.Device.auth_token, but a list per account (not a single
    field) so a key can be rotated without downtime."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    account = models.ForeignKey(DeveloperAccount, on_delete=models.CASCADE, related_name='api_keys')
    label = models.CharField(max_length=80, blank=True, default='')
    token = models.CharField(max_length=64, unique=True, blank=True, default='', db_index=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = 'Developer API Key'
        verbose_name_plural = 'Developer API Keys'
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.label or "API key"} ({self.account.email})'


class DeveloperPasswordReset(models.Model):
    """OTP-code password reset for a DeveloperAccount - mirrors
    users.User's password_reset_token/_challenge/_otp_attempts fields and
    users/views.py's send_password_reset_otp/password_reset_confirm flow,
    just on its own table since DeveloperAccount isn't a users.User row."""

    id = models.BigAutoField(primary_key=True)
    account = models.ForeignKey(DeveloperAccount, on_delete=models.CASCADE, related_name='password_resets')
    code_hash = models.CharField(max_length=128)
    challenge = models.CharField(max_length=64)
    sent_at = models.DateTimeField(auto_now_add=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = 'Developer Password Reset'
        verbose_name_plural = 'Developer Password Resets'
        ordering = ['-sent_at']
