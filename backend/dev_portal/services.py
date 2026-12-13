"""Business logic for the developer portal - kept out of views.py/
partner_api.py so those stay thin request/response plumbing, same split
facegate uses between views.py and services.py.
"""
import secrets
import string
from datetime import timedelta
from types import SimpleNamespace

from django.conf import settings
from django.core.mail import get_connection, send_mail
from django.contrib.auth.hashers import make_password
from django.template.loader import render_to_string
from django.utils import timezone

from core.models import SchoolTenant
from facegate.models import FaceGateDevice
from facegate.services import enroll_user_on_device, unenroll_user_from_device
from rfid_attendance.services import _legacy_tenant_for_attendance
from users.app_views import _ensure_student_profile_for_tenant, _ensure_teacher_user_for_tenant
from users.views import provision_school_tenant

from .models import DeveloperAccount, DeveloperApiKey, DeveloperPasswordReset

PASSWORD_RESET_OTP_EXPIRY_MINUTES = 10
PASSWORD_RESET_OTP_MAX_ATTEMPTS = 5


def _random_strong_password():
    """A student pushed through the partner API never logs into SchoolDom
    directly - this just has to satisfy
    users.app_views._validate_student_password's rules (8+ chars, upper,
    lower, digit), mirroring _ensure_teacher_user_for_tenant's own
    auto-generated-password convention for the same "no human typed a
    password in" case."""
    return (
        secrets.choice(string.ascii_uppercase)
        + secrets.choice(string.ascii_lowercase)
        + secrets.choice(string.digits)
        + ''.join(secrets.choice(string.ascii_letters + string.digits) for _ in range(9))
    )


def signup(school_name, email, password, contact_name=''):
    """Fully self-serve: provisions a new SchoolGate SchoolTenant (same
    helper create_school uses) and the DeveloperAccount + first API key in
    one step - no SchoolDom staff/superadmin involved, per the product
    decision this replaces the old FaceGatePartner model with."""
    email = str(email or '').strip().lower()
    if not email:
        raise ValueError('email is required.')
    if DeveloperAccount.objects.filter(email__iexact=email).exists():
        raise ValueError('An account with this email already exists - sign in instead.')
    if not password or len(password) < 8:
        raise ValueError('password must be at least 8 characters.')
    if not school_name:
        raise ValueError('school_name is required.')

    tenant, _domain_name, _credit_pool, _requested_code = provision_school_tenant(
        school_name=school_name, product=SchoolTenant.PRODUCT_SCHOOLGATE,
    )
    account = DeveloperAccount(tenant=tenant, email=email, contact_name=contact_name or '')
    account.set_password(password)
    account.save()
    api_key = create_api_key(account, label='Default')
    return account, api_key


def create_api_key(account, label=''):
    return DeveloperApiKey.objects.create(
        account=account, label=label or '', token=secrets.token_hex(32),
    )


def revoke_api_key(account, key_id):
    key = account.api_keys.filter(pk=key_id, is_active=True).first()
    if key is None:
        return False
    key.is_active = False
    key.revoked_at = timezone.now()
    key.token = ''
    key.save(update_fields=['is_active', 'revoked_at', 'token'])
    return True


def send_password_reset_otp(account):
    """Email a 6-digit password reset code - same shape as
    users/views.py's send_password_reset_otp, reusing the same generic OTP
    email template with a different purpose string."""
    code = ''.join(secrets.choice(string.digits) for _ in range(6))
    challenge = secrets.token_urlsafe(32)
    DeveloperPasswordReset.objects.create(
        account=account, code_hash=make_password(code), challenge=challenge,
    )

    message = render_to_string('emails/admin_otp.html', {
        'user': SimpleNamespace(first_name=account.contact_name or account.email, email=account.email),
        'code': code,
        'purpose': 'reset your developer portal password',
        'expires_minutes': PASSWORD_RESET_OTP_EXPIRY_MINUTES,
    })
    connection = get_connection(timeout=getattr(settings, 'EMAIL_TIMEOUT', 10))
    send_mail(
        'Your SchoolDom developer portal password reset code',
        f'Your password reset code is {code}. It expires in {PASSWORD_RESET_OTP_EXPIRY_MINUTES} minutes.',
        settings.DEFAULT_FROM_EMAIL,
        [account.email],
        connection=connection,
        html_message=message,
    )
    return challenge


def confirm_password_reset(account, challenge, code, new_password):
    reset = (
        DeveloperPasswordReset.objects
        .filter(account=account, challenge=challenge, used_at__isnull=True)
        .order_by('-sent_at')
        .first()
    )
    if reset is None:
        raise ValueError('Reset code not found or already used.')
    if timezone.now() - reset.sent_at > timedelta(minutes=PASSWORD_RESET_OTP_EXPIRY_MINUTES):
        raise ValueError('Reset code has expired.')
    from django.contrib.auth.hashers import check_password as _check_password
    if not _check_password(code, reset.code_hash):
        reset.attempts += 1
        reset.save(update_fields=['attempts'])
        if reset.attempts >= PASSWORD_RESET_OTP_MAX_ATTEMPTS:
            reset.used_at = timezone.now()
            reset.save(update_fields=['used_at'])
        raise ValueError('Incorrect reset code.')
    if not new_password or len(new_password) < 8:
        raise ValueError('password must be at least 8 characters.')

    reset.used_at = timezone.now()
    reset.save(update_fields=['used_at'])
    account.set_password(new_password)
    account.save(update_fields=['password'])


def push_person(tenant, person_type, email, first_name='', last_name='', middle_name='',
                 guardian_name='', guardian_phone='', class_name=''):
    """Create/find the real User + profile for `person_type` ('student' or
    'staff') under `tenant`, through the exact same onboarding functions
    every other SchoolDom admin screen uses, then enroll them on every
    active facegate device the tenant owns. This single call is what
    "securely sync students and staff" and "add the student to the device
    remotely" both mean in practice - one push per add, no polling."""
    actor = SimpleNamespace(tenant=tenant, tenant_id=tenant.id)
    email = str(email or '').strip().lower()
    if not email:
        raise ValueError('email is required.')

    if person_type == 'student':
        password = _random_strong_password()
        profile = _ensure_student_profile_for_tenant(
            actor, email, first_name, last_name,
            guardian_name=guardian_name, guardian_phone=guardian_phone,
            middle_name=middle_name,
            student_password=password, confirm_student_password=password,
        )
        user = profile.user
        if class_name:
            legacy_tenant = _legacy_tenant_for_attendance(tenant)
            from academic.models import Class

            cls, _created = Class.objects.get_or_create(tenant=legacy_tenant, name=class_name)
            if profile.current_class_id != cls.id:
                profile.current_class = cls
                profile.save(update_fields=['current_class'])
    elif person_type == 'staff':
        user = _ensure_teacher_user_for_tenant(
            actor, email, first_name, last_name, phone=guardian_phone, middle_name=middle_name,
        )
    else:
        raise ValueError("person_type must be 'student' or 'staff'.")

    enrollments = [
        enroll_user_on_device(device, user)
        for device in FaceGateDevice.objects.filter(tenant=tenant, is_active=True)
    ]
    return user, enrollments


def remove_person(tenant, email):
    from users.models import User

    email = str(email or '').strip().lower()
    user = User.objects.filter(email__iexact=email, tenant_id=tenant.id).first()
    if user is None:
        return False
    for device in FaceGateDevice.objects.filter(tenant=tenant, is_active=True):
        unenroll_user_from_device(device, user)
    return True
