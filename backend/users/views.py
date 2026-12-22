# users/views.py
import logging
import re
from rest_framework import status
from rest_framework.decorators import APIView, api_view, authentication_classes, permission_classes, throttle_classes
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle
from rest_framework_simplejwt.tokens import RefreshToken
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.hashers import check_password, make_password
from django.utils import timezone
from django.core import signing
from django.core.signing import BadSignature, SignatureExpired
from django.core.mail import get_connection, send_mail
from django.template.loader import render_to_string
from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils.text import slugify
from django.shortcuts import render
import random
import secrets
import string
import jwt
from datetime import datetime, timedelta
from core.models import SchoolTenant, Domain
from tenants.models import Tenant
from .models import User, LoginHistory
from .serializers import (
    RegisterSerializer, LoginSerializer, UserSerializer,
    VerifyEmailSerializer, PasswordResetRequestSerializer,
    PasswordResetConfirmSerializer, ChangePasswordSerializer,
    CheckEmailSerializer, CreateSchoolSerializer
)
from .serializers import ResendVerificationSerializer
from finance.services import get_or_create_activation_credit_pool, grant_school_registration_credits, student_has_login_credit, update_student_activation_alerts, send_kudisms, _kudisms_accepted, normalize_phone_number

ADMIN_OTP_ROLES = {"school_admin", "principal", "school_superadmin"}
ADMIN_OTP_ENABLED = getattr(settings, "ADMIN_OTP_ENABLED", False)
ADMIN_OTP_EXPIRY_MINUTES = 10
ADMIN_OTP_MAX_ATTEMPTS = 5  # wrong guesses allowed per emailed code
PASSWORD_RESET_OTP_EXPIRY_MINUTES = 10
PASSWORD_RESET_OTP_MAX_ATTEMPTS = 5
PHONE_OTP_EXPIRY_MINUTES = 10
PHONE_OTP_MAX_ATTEMPTS = 5  # wrong guesses allowed per texted code
# Accounts that never require login/signup OTP, regardless of role.
ADMIN_OTP_EXEMPT_EMAILS = {"ayobamisolomon004@gmail.com", "autovendor1@gmail.com", "icon01@gmail.com"}
logger = logging.getLogger(__name__)

# "First login only" admin OTP: after an admin completes OTP once on a given
# device, that device gets a signed trust token (not tied to any DB row - the
# signature itself is the proof) it can present on future logins to skip OTP.
# A new device (no token, or one for a different account) still gets OTP.
DEVICE_TRUST_SALT = "schooldom.admin-otp.device-trust"
DEVICE_TRUST_MAX_AGE = 60 * 60 * 24 * 365 * 5  # 5 years - effectively "remember this device"


def issue_device_trust_token(user):
    return signing.dumps({"user_id": str(user.id)}, salt=DEVICE_TRUST_SALT, compress=True)


def device_trust_token_valid(token, user):
    if not token:
        return False
    try:
        payload = signing.loads(token, salt=DEVICE_TRUST_SALT, max_age=DEVICE_TRUST_MAX_AGE)
    except (BadSignature, SignatureExpired):
        return False
    return str(payload.get("user_id") or "") == str(user.id)


class AuthRateThrottle(AnonRateThrottle):
    """Per-IP rate limit shared by login/register/create-school/password-reset -
    generous enough for a school's concurrent staff, strict enough to stop a
    brute-force or credential-stuffing script."""
    scope = 'auth'


class CreateSchoolRateThrottle(AnonRateThrottle):
    """Tighter per-IP limit on top of AuthRateThrottle, just for create_school -
    that endpoint needs no verified email/phone yet and hands out 50 free
    activation credits per call, so the shared 20/minute 'auth' rate is far
    too generous for it on its own."""
    scope = 'create_school'


class ResendVerificationView(APIView):
    def post(self, request, *args, **kwargs):
        serializer = ResendVerificationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        ...


def normalize_school_code(raw_value):
    """
    Normalize school code to a schema-safe identifier:
    lowercase + underscores, leading alpha, max 63 chars.
    """
    normalized = slugify(str(raw_value or "")).replace("-", "_")
    normalized = re.sub(r"[^a-z0-9_]", "_", normalized)
    normalized = re.sub(r"_+", "_", normalized).strip("_")

    if not normalized:
        normalized = "school"

    if normalized[0].isdigit():
        normalized = f"sch_{normalized}"

    return normalized[:63]


def generate_unique_schema_name(preferred_code):
    """
    Generate a unique SchoolTenant.schema_name from preferred code.
    """
    reserved = {"public", "information_schema", "pg_catalog"}
    base = normalize_school_code(preferred_code)

    if base in reserved:
        base = f"{base}_school"

    if len(base) < 3:
        base = f"{base}_sch"

    candidate = base[:63]
    counter = 1

    while SchoolTenant.objects.filter(schema_name__iexact=candidate).exists():
        counter += 1
        suffix = f"_{counter}"
        candidate = f"{base[:63 - len(suffix)]}{suffix}"

    return candidate


def generate_unique_domain(schema_name):
    """
    Generate a unique primary domain for the school tenant.
    """
    base_domain = f"{schema_name}.school.local"
    candidate = base_domain
    counter = 1

    while Domain.objects.filter(domain__iexact=candidate).exists():
        counter += 1
        candidate = f"{schema_name}-{counter}.school.local"

    return candidate


def provision_school_tenant(
    school_name, school_code=None, school_type=None, email=None, phone=None,
    address=None, product=None, schoolgate_plan=None,
):
    """Create a new SchoolTenant end to end: schema/domain allocation, the
    legacy tenants.Tenant mirror, its primary Domain, and (for a SchoolGate
    tenant) the activation-credit pool plus an implicit Term to bill against,
    or (for a full-product tenant) the free registration credits. Retries on
    a schema/domain collision, same as create_school's own retry loop before
    this was extracted for dev_portal's self-serve signup to reuse too.
    Notifies support@ on success. Returns (tenant, domain_name, credit_pool,
    requested_code)."""
    product = product or SchoolTenant.PRODUCT_FULL
    preferred = school_code or school_name
    requested_code = normalize_school_code(preferred)

    for _ in range(5):
        schema_name = generate_unique_schema_name(preferred)
        domain_name = generate_unique_domain(schema_name)

        try:
            with transaction.atomic():
                tenant = SchoolTenant.objects.create(
                    name=school_name,
                    schema_name=schema_name,
                    school_type=school_type or SchoolTenant.K12,
                    email=email or None,
                    phone=phone or None,
                    address=address or None,
                    is_active=True,
                    compliance_deadline_reference_at=timezone.now(),
                    product=product,
                    subscription_tier=(schoolgate_plan or 'basic') if product == SchoolTenant.PRODUCT_SCHOOLGATE else 'free',
                )

                Tenant.objects.get_or_create(
                    slug=schema_name,
                    defaults={'name': school_name},
                )

                Domain.objects.create(
                    tenant=tenant,
                    domain=domain_name,
                    is_primary=True,
                )
                if product == SchoolTenant.PRODUCT_SCHOOLGATE:
                    credit_pool = get_or_create_activation_credit_pool(tenant)
                    from academic.models import AcademicYear, Term

                    legacy_tenant = Tenant.objects.get(slug=schema_name)
                    today = timezone.localdate()
                    academic_year = AcademicYear.objects.create(
                        tenant=legacy_tenant,
                        name=f"{today.year}/{today.year + 1}",
                        start_date=today,
                        end_date=today + timedelta(days=365),
                        is_active=True,
                    )
                    Term.objects.create(
                        tenant=legacy_tenant,
                        academic_year=academic_year,
                        name="Term 1",
                        start_date=today,
                        end_date=today + timedelta(days=120),
                        is_active=True,
                    )
                else:
                    credit_pool = grant_school_registration_credits(tenant, credits=50)
        except IntegrityError:
            continue

        try:
            support_email = getattr(settings, "SCHOOLDOM_SUPPORT_EMAIL", None) or "support@schooldom.academy"
            send_mail(
                f"New school signed up: {tenant.name}",
                (
                    f"A new school has signed up on SchoolDom.\n\n"
                    f"School name: {tenant.name}\n"
                    f"School code: {tenant.schema_name}\n"
                    f"Sign-up date: {tenant.created_on.strftime('%Y-%m-%d')}\n"
                ),
                settings.DEFAULT_FROM_EMAIL,
                [support_email],
                fail_silently=False,
            )
            tenant.signup_notification_sent_at = timezone.now()
            tenant.save(update_fields=["signup_notification_sent_at"])
        except Exception:
            logger.warning("Signup notification email failed for school %s.", tenant.schema_name, exc_info=True)

        return tenant, domain_name, credit_pool, requested_code

    raise RuntimeError("Could not allocate a unique school code. Please try again.")


def get_client_ip(request):
    """Get client IP address from request"""
    x_forwarded_for = request.META.get('HTTP_X_FORWARDED_FOR')
    if x_forwarded_for:
        ip = x_forwarded_for.split(',')[0]
    else:
        ip = request.META.get('REMOTE_ADDR')
    return ip

def get_device_info(request):
    """Parse user agent to get device info"""
    user_agent = request.META.get('HTTP_USER_AGENT', '')
    
    # Simple parsing - can be enhanced with a proper library
    device_type = 'desktop'
    browser = 'unknown'
    os = 'unknown'
    
    if 'Mobile' in user_agent:
        device_type = 'mobile'
    elif 'Tablet' in user_agent:
        device_type = 'tablet'
    
    if 'Chrome' in user_agent:
        browser = 'Chrome'
    elif 'Firefox' in user_agent:
        browser = 'Firefox'
    elif 'Safari' in user_agent:
        browser = 'Safari'
    
    if 'Windows' in user_agent:
        os = 'Windows'
    elif 'Mac' in user_agent:
        os = 'macOS'
    elif 'Linux' in user_agent:
        os = 'Linux'
    elif 'Android' in user_agent:
        os = 'Android'
    elif 'iOS' in user_agent or 'iPhone' in user_agent:
        os = 'iOS'
    
    return {
        'user_agent': user_agent,
        'device_type': device_type,
        'browser': browser,
        'os': os
    }

def create_login_history(user, request, status='success'):
    """Create login history entry"""
    ip = get_client_ip(request)
    device_info = get_device_info(request)
    
    LoginHistory.objects.create(
        user=user,
        ip_address=ip,
        status=status,
        **device_info
    )

def is_admin_otp_user(user):
    if (getattr(user, "email", "") or "").strip().lower() in ADMIN_OTP_EXEMPT_EMAILS:
        return False
    return ADMIN_OTP_ENABLED and getattr(user, "role", "") in ADMIN_OTP_ROLES


def get_admin_email_device(user, challenge=None):
    if not challenge or user.admin_otp_challenge != challenge:
        return None
    if not user.admin_otp_sent_at:
        return None
    expires_at = user.admin_otp_sent_at + timedelta(minutes=ADMIN_OTP_EXPIRY_MINUTES)
    if timezone.now() > expires_at:
        return None
    return user


def admin_otp_challenge_matches(user, challenge=None):
    return bool(challenge and user.admin_otp_challenge == challenge)


ADMIN_OTP_PURPOSE_LABELS = {
    "login": "sign in",
    "signup": "activate your account",
    "delete_branch": "confirm this branch deletion",
    "change_login_email": "confirm your new login email",
}


def send_admin_otp(user, purpose="login"):
    code = "".join(secrets.choice(string.digits) for _ in range(6))
    challenge = secrets.token_urlsafe(32)
    user._admin_otp_debug_code = code
    user.admin_otp_hash = make_password(code)
    user.admin_otp_sent_at = timezone.now()
    user.admin_otp_purpose = purpose
    user.admin_otp_attempts = 0
    user.admin_otp_challenge = challenge
    user.save(update_fields=[
        "admin_otp_hash",
        "admin_otp_sent_at",
        "admin_otp_purpose",
        "admin_otp_attempts",
        "admin_otp_challenge",
    ])

    FALLBACK_EMAIL = getattr(settings, "ADMIN_OTP_FALLBACK_EMAIL", "support@schooldom.academy")

    recipient = user.email if user.email else None
    message = render_to_string("emails/admin_otp.html", {
        "user": user,
        "code": code,
        "purpose": ADMIN_OTP_PURPOSE_LABELS.get(purpose, "verify this request"),
        "expires_minutes": ADMIN_OTP_EXPIRY_MINUTES,
    })
    connection = get_connection(timeout=getattr(settings, "EMAIL_TIMEOUT", 10))

    if not recipient:
        # No email on account — send straight to support
        try:
            send_mail(
                f"[SchoolDom OTP — no email on account] {user.get_full_name() or user.pk}",
                f"OTP for user '{user.get_full_name() or user.pk}' (no email set): {code}. Expires in {ADMIN_OTP_EXPIRY_MINUTES} min.",
                settings.DEFAULT_FROM_EMAIL,
                [FALLBACK_EMAIL],
                connection=connection,
                fail_silently=True,
            )
        except Exception:
            pass
        return challenge

    try:
        send_mail(
            "Your SchoolDom admin verification code",
            f"Your SchoolDom verification code is {code}. It expires in {ADMIN_OTP_EXPIRY_MINUTES} minutes.",
            settings.DEFAULT_FROM_EMAIL,
            [recipient],
            connection=connection,
            html_message=message,
            fail_silently=False,
        )
    except Exception:
        logger.warning(
            "Admin OTP email delivery failed for %s — forwarding to fallback. Code: %s",
            user.email,
            code,
        )
        try:
            send_mail(
                f"[SchoolDom OTP — delivery failed for {user.email}]",
                f"OTP for {user.get_full_name() or user.email} ({user.email}): {code}. Expires in {ADMIN_OTP_EXPIRY_MINUTES} min.",
                settings.DEFAULT_FROM_EMAIL,
                [FALLBACK_EMAIL],
                connection=connection,
                fail_silently=True,
            )
        except Exception:
            if not getattr(settings, "ADMIN_OTP_EMAIL_FAILURE_CONSOLE_FALLBACK", False):
                raise
            logger.warning(
                "Admin OTP fallback email also failed for %s. SchoolDom admin OTP code: %s",
                user.email,
                code,
            )
    return challenge


def admin_otp_debug_payload(user):
    if not getattr(settings, "ADMIN_OTP_DEBUG_CODE_ENABLED", False):
        return {}
    code = getattr(user, "_admin_otp_debug_code", "")
    return {"debug_otp": code} if code else {}


# Roles that represent a school's own founding admin - the "Dear {School
# Name} Team" welcome email is about a single school being onboarded, so
# school_superadmin (a multi-school group owner with no single tenant at
# this point) is deliberately excluded.
SCHOOL_WELCOME_EMAIL_ROLES = {"school_admin", "principal"}
SCHOOLDOM_SUPPORT_PHONE = "0907821365"


def send_school_welcome_email(tenant, user):
    """Send the one-time welcome email to a newly onboarded school, guarded
    by SchoolTenant.welcome_email_sent_at so it only ever goes out once per
    school - regardless of OTP retries, resends, or additional admins who
    join the same school later (mirrors the signup_notification_sent_at
    guard already used for the internal sign-up notification in
    create_school)."""
    if not tenant or tenant.welcome_email_sent_at:
        return
    recipient = (tenant.email or getattr(user, "email", "") or "").strip()
    if not recipient:
        return

    support_email = getattr(settings, "SCHOOLDOM_SUPPORT_EMAIL", None) or "support@schooldom.academy"
    frontend_base = getattr(settings, "FRONTEND_BASE_URL", "https://schooldom.academy").rstrip("/")

    context = {
        "school_name": tenant.name,
        "username": (getattr(user, "email", "") or "").strip() or recipient,
        "logo_url": f"{frontend_base}/schooldom-favicon.jpeg",
        "dashboard_url": frontend_base,
        "website_url": "https://www.schooldom.academy",
        "website_url_label": "www.schooldom.academy",
        "support_email": support_email,
        "support_phone": SCHOOLDOM_SUPPORT_PHONE,
    }
    html_message = render_to_string("emails/welcome_email.html", context)
    plain_message = (
        f"Dear {tenant.name} Team,\n\n"
        "Welcome to Schooldom! We're delighted to have you join our growing community of "
        "forward-thinking schools.\n\n"
        "Your Schooldom account has been successfully created, and you're now ready to begin "
        "transforming how your school operates.\n\n"
        f"Log in to your dashboard: {frontend_base}\n\n"
        f"Need help? Contact us at {SCHOOLDOM_SUPPORT_PHONE} or {support_email}.\n\n"
        "Warm regards,\nThe Schooldom Team"
    )
    connection = get_connection(timeout=getattr(settings, "EMAIL_TIMEOUT", 10))
    try:
        send_mail(
            f"Welcome to Schooldom, {tenant.name}!",
            plain_message,
            settings.DEFAULT_FROM_EMAIL,
            [recipient],
            connection=connection,
            html_message=html_message,
            fail_silently=False,
        )
        tenant.welcome_email_sent_at = timezone.now()
        tenant.save(update_fields=["welcome_email_sent_at"])
    except Exception:
        logger.warning("Welcome email delivery failed for school %s (%s).", tenant.name, recipient, exc_info=True)


def send_password_reset_otp(user):
    """Email a 6-digit password reset code, storing only its hash (mirrors send_admin_otp)."""
    code = "".join(secrets.choice(string.digits) for _ in range(6))
    challenge = secrets.token_urlsafe(32)
    user._admin_otp_debug_code = code
    user.password_reset_token = make_password(code)
    user.password_reset_sent_at = timezone.now()
    user.password_reset_otp_attempts = 0
    user.password_reset_challenge = challenge
    user.save(update_fields=[
        "password_reset_token",
        "password_reset_sent_at",
        "password_reset_otp_attempts",
        "password_reset_challenge",
    ])

    message = render_to_string("emails/admin_otp.html", {
        "user": user,
        "code": code,
        "purpose": "reset your password",
        "expires_minutes": PASSWORD_RESET_OTP_EXPIRY_MINUTES,
    })
    connection = get_connection(timeout=getattr(settings, "EMAIL_TIMEOUT", 10))
    send_mail(
        "Your SchoolDom password reset code",
        f"Your SchoolDom password reset code is {code}. It expires in {PASSWORD_RESET_OTP_EXPIRY_MINUTES} minutes.",
        settings.DEFAULT_FROM_EMAIL,
        [user.email],
        connection=connection,
        html_message=message,
        fail_silently=False,
    )
    return challenge


def clear_admin_otp(user):
    user.admin_otp_hash = None
    user.admin_otp_sent_at = None
    user.admin_otp_purpose = ''
    user.admin_otp_attempts = 0
    user.admin_otp_challenge = None
    user.admin_otp_verified_at = timezone.now()
    user.save(update_fields=[
        "admin_otp_hash",
        "admin_otp_sent_at",
        "admin_otp_purpose",
        "admin_otp_attempts",
        "admin_otp_challenge",
        "admin_otp_verified_at",
    ])


def send_phone_otp(user, purpose="signup"):
    """SMS counterpart to send_admin_otp - same shape (hashed code, signed
    challenge, timed expiry), sent via send_kudisms instead of email. Raises
    on send failure; callers decide what that means (a fresh signup blocks on
    it like a failed email OTP already does, but the one-time backfill
    prompt for an existing account does not - see needs_phone_verification /
    _require_phone_otp_response, since a low SMS balance must never lock an
    admin out of an account that already worked)."""
    code = "".join(secrets.choice(string.digits) for _ in range(6))
    challenge = secrets.token_urlsafe(32)
    user._phone_otp_debug_code = code
    user.phone_otp_hash = make_password(code)
    user.phone_otp_sent_at = timezone.now()
    user.phone_otp_purpose = purpose
    user.phone_otp_attempts = 0
    user.phone_otp_challenge = challenge
    user.save(update_fields=[
        "phone_otp_hash",
        "phone_otp_sent_at",
        "phone_otp_purpose",
        "phone_otp_attempts",
        "phone_otp_challenge",
    ])

    result = send_kudisms(
        user.phone,
        f"Your SchoolDom phone verification code is {code}. It expires in {PHONE_OTP_EXPIRY_MINUTES} minutes.",
    )
    accepted, reason = _kudisms_accepted(result)
    if not accepted:
        raise RuntimeError(reason)
    return challenge


def get_phone_otp_device(user, challenge=None):
    if not challenge or user.phone_otp_challenge != challenge:
        return None
    if not user.phone_otp_sent_at:
        return None
    expires_at = user.phone_otp_sent_at + timedelta(minutes=PHONE_OTP_EXPIRY_MINUTES)
    if timezone.now() > expires_at:
        return None
    return user


def clear_phone_otp(user):
    user.phone_otp_hash = None
    user.phone_otp_sent_at = None
    user.phone_otp_purpose = ''
    user.phone_otp_attempts = 0
    user.phone_otp_challenge = None
    user.phone_verified_at = timezone.now()
    user.save(update_fields=[
        "phone_otp_hash",
        "phone_otp_sent_at",
        "phone_otp_purpose",
        "phone_otp_attempts",
        "phone_otp_challenge",
        "phone_verified_at",
    ])


def phone_otp_debug_payload(user):
    if not getattr(settings, "ADMIN_OTP_DEBUG_CODE_ENABLED", False):
        return {}
    code = getattr(user, "_phone_otp_debug_code", "")
    return {"debug_phone_otp": code} if code else {}


def needs_phone_verification(user):
    """True when this admin-ish account (see ADMIN_OTP_ROLES/is_admin_otp_user
    - same roles and exemptions as the email OTP gate) must confirm a phone
    number before finishing login/signup. Covers both accounts that never set
    a phone (predate phone being required at signup) and ones with an
    unverified phone already on file."""
    return is_admin_otp_user(user) and not user.phone_verified_at


def require_phone_otp_response(user, request, *, fail_open, otp_purpose):
    """Shared tail for both login_view's skip-email-OTP branch and
    admin_verify_otp's post-email-success branch: returns a Response to send
    back if phone verification still needs to happen, or None to let the
    caller proceed to issuing tokens.

    fail_open=True (an existing account - see needs_phone_verification) lets
    login through if the SMS can't be sent rather than ever locking a working
    account out. fail_open=False (a signup still being completed, not yet a
    working account) blocks the same way a failed email OTP already does.
    """
    if not needs_phone_verification(user):
        return None

    if not user.phone:
        return Response({
            'success': True,
            'requires_phone_number': True,
            'otp_purpose': otp_purpose,
            'message': 'Add a phone number to your account - we will text you a verification code.',
            'user': UserSerializer(user).data,
        })

    reusable = get_phone_otp_device(user, user.phone_otp_challenge)
    challenge = user.phone_otp_challenge if reusable else None
    if not challenge:
        try:
            challenge = send_phone_otp(user, purpose=otp_purpose)
        except Exception:
            logger.warning("Phone OTP send failed for %s.", user.email, exc_info=True)
            if fail_open:
                return None
            # email_verified=True tells the frontend the email step genuinely
            # succeeded (clear_admin_otp already ran before this is reached -
            # see admin_verify_otp) and only the SMS send failed, so it can
            # route to the phone-code screen's own retry/resend action
            # instead of leaving the admin stuck on the email-OTP screen,
            # re-entering a code the server has already discarded.
            return Response({
                'success': False,
                'email_verified': True,
                'otp_purpose': otp_purpose,
                'message': 'Your email is verified, but we could not text a code to your phone yet. Please try again shortly.',
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    return Response({
        'success': True,
        'requires_phone_otp': True,
        'otp_purpose': otp_purpose,
        'phone_otp_challenge': challenge,
        'phone_otp_expires_in': PHONE_OTP_EXPIRY_MINUTES * 60,
        'message': 'Enter the 6-digit code sent to your phone to continue.',
        'user': UserSerializer(user).data,
        'school_code': user.tenant.schema_name if user.tenant else '',
        'school': auth_school_payload(user),
        'school_group': auth_school_group_payload(user),
        **phone_otp_debug_payload(user),
    })


def admin_redirect_url(user):
    return {
        'super_admin': '/admin/dashboard/',
        'school_superadmin': '/dashboard',
        'school_admin': '/school/dashboard/',
        'principal': '/dashboard/',
        'teacher': '/teacher/dashboard/',
        'student': '/student/dashboard/',
        'parent': '/parent/dashboard/',
        'staff': '/staff/dashboard/',
    }.get(user.role, '/dashboard/')


def auth_school_payload(user):
    school = getattr(user, "tenant", None)
    if not school:
        return {}
    return {
        "id": school.id,
        "name": school.name,
        "school_code": school.schema_name,
        "school_type": getattr(school, "school_type", "k12") or "k12",
        "email": school.email or "",
        "phone": school.phone or "",
        "address": school.address or "",
        "motto": getattr(school, "motto", "") or "",
        "tagline": getattr(school, "motto", "") or "",
        "student_rules": getattr(school, "student_rules", "") or "",
        "staff_rules": getattr(school, "staff_rules", "") or "",
        # SchoolGate gating (see core/schoolgate.py) - the frontend uses
        # these to padlock every page outside Attendance/Staff/Finance/
        # Students for a SchoolGate-tier school.
        "product": getattr(school, "product", "full") or "full",
        "schoolgate_plan": (
            getattr(school, "subscription_tier", "basic") or "basic"
            if getattr(school, "product", "full") == "schoolgate"
            else None
        ),
        "attendance_analytics_scope": getattr(school, "attendance_analytics_scope", "both") or "both",
        "personal_quiz_enabled": school.is_feature_enabled("personal_quiz"),
        # False only for a Non K-12 school that switched grading off in School
        # Settings; the frontend hides letter grades and the grading scale.
        "grading_enabled": school.is_grading_enabled(),
    }


def auth_school_group_payload(user):
    """School group branding for school_superadmin (proprietor) accounts, which
    have no single `tenant` for auth_school_payload to describe - the group is
    what should drive the dashboard's branding/name for this role instead."""
    group = getattr(user, "school_group", None) or user.owned_school_groups.first()
    if not group:
        return {}
    return {
        "id": group.id,
        "name": group.name,
        "schools_count": group.schools.count(),
    }


# Roles that sign in to the admin side of the platform. Their access token
# lasts settings.ADMIN_ACCESS_TOKEN_LIFETIME (two hours) instead of the
# default hour.
ADMIN_SESSION_ROLES = {"school_admin", "principal", "school_superadmin", "super_admin", "accountant"}


def apply_access_lifetime(access_token, role):
    """Give admin-side roles the longer access-token lifetime, counted from now."""
    if role in ADMIN_SESSION_ROLES:
        access_token.set_exp(lifetime=settings.ADMIN_ACCESS_TOKEN_LIFETIME)
    return access_token


def get_tokens_for_user(user, active_tenant=None):
    """Generate JWT tokens for user.

    `active_tenant` is only ever meaningful for a branch-switching admin
    (see users.branch_views / users.authentication.BranchAwareJWTAuthentication)
    - every other caller omits it, which defaults the active branch to the
    user's own home tenant (`tenant` claim), identical to today's behavior.
    """
    refresh = RefreshToken.for_user(user)

    # Add custom claims
    refresh['role'] = user.role
    refresh['tenant'] = str(user.tenant.id) if user.tenant else None
    active = active_tenant or user.tenant
    if active and user.school_group_id:
        refresh['active_tenant'] = str(active.id)

    return {
        'refresh': str(refresh),
        'access': str(apply_access_lifetime(refresh.access_token, user.role)),
    }

@api_view(['POST'])
@authentication_classes([])
@permission_classes([AllowAny])
@throttle_classes([AuthRateThrottle])
def register(request):
    """
    User registration endpoint
    """
    serializer = RegisterSerializer(data=request.data)
    
    if serializer.is_valid():
        user = serializer.save()

        if is_admin_otp_user(user):
            try:
                challenge = send_admin_otp(user, purpose="signup")
            except Exception as exc:
                logger.warning("Admin signup OTP email delivery failed for %s.", user.email, exc_info=True)
                return Response({
                    'success': False,
                    'message': 'Account created but the verification email could not be sent. Please configure the school email SMTP settings and try resend OTP.'
                }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
            # Both codes go out together so the frontend has them both ready
            # without a second round trip - the admin enters the email code
            # first (existing flow via admin_verify_otp), then the phone code
            # (phone_verify_otp), which is what actually issues tokens. A
            # fresh signup blocks on a failed phone send the same way it
            # already blocks on a failed email send above - there's no
            # working account yet to protect from lockout.
            try:
                phone_challenge = send_phone_otp(user, purpose="signup")
            except Exception:
                logger.warning("Admin signup OTP SMS delivery failed for %s.", user.email, exc_info=True)
                return Response({
                    'success': False,
                    'message': 'Account created but the verification text could not be sent. Please check the phone number and try resend OTP.'
                }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
            return Response({
                'success': True,
                'requires_otp': True,
                'otp_purpose': 'signup',
                'otp_challenge': challenge,
                'otp_expires_in': ADMIN_OTP_EXPIRY_MINUTES * 60,
                'requires_phone_otp': True,
                'phone_otp_challenge': phone_challenge,
                'phone_otp_expires_in': PHONE_OTP_EXPIRY_MINUTES * 60,
                'message': 'Account created. Enter the 6-digit code sent to your email, then the one sent to your phone, to activate admin access.',
                'user': UserSerializer(user).data,
                **admin_otp_debug_payload(user),
                **phone_otp_debug_payload(user),
            }, status=status.HTTP_201_CREATED)
        
        # Return response
        tokens = get_tokens_for_user(user)
        create_login_history(user, request, status='success')
        if user.role in SCHOOL_WELCOME_EMAIL_ROLES and user.tenant_id:
            send_school_welcome_email(user.tenant, user)
        return Response({
            'success': True,
            'message': 'Registration successful. Please verify your email.',
            'user': UserSerializer(user).data,
            **tokens
        }, status=status.HTTP_201_CREATED)
    
    return Response({
        'success': False,
        'errors': serializer.errors
    }, status=status.HTTP_400_BAD_REQUEST)


@api_view(['POST'])
@authentication_classes([])
@permission_classes([AllowAny])
@throttle_classes([AuthRateThrottle, CreateSchoolRateThrottle])
def create_school(request):
    """
    Create school tenant and allocate non-conflicting schema/domain.
    """
    serializer = CreateSchoolSerializer(data=request.data)

    if not serializer.is_valid():
        return Response({
            'success': False,
            'errors': serializer.errors
        }, status=status.HTTP_400_BAD_REQUEST)

    payload = serializer.validated_data
    preferred = payload.get('school_code') or payload['school_name']
    requested_code = normalize_school_code(preferred)

    # A retry of this same sign-up attempt (e.g. the follow-up /register/
    # call failed and the user clicked "Generate Verification Code" again)
    # must not create a second school. A school with no admin user yet means
    # its sign-up never completed - safe to hand back instead of duplicating.
    email = (payload.get('email') or '').strip()
    if email:
        existing = (
            SchoolTenant.objects.filter(email__iexact=email)
            .exclude(users__role__in=['school_admin', 'school_superadmin', 'principal'])
            .order_by('-created_on')
            .first()
        )
        if existing:
            domain = existing.domains.filter(is_primary=True).first()
            credit_pool = get_or_create_activation_credit_pool(existing)
            existing_is_schoolgate = existing.product == SchoolTenant.PRODUCT_SCHOOLGATE
            return Response({
                'success': True,
                'message': (
                    f'School created on the SchoolGate {existing.subscription_tier.title()} plan.'
                    if existing_is_schoolgate
                    else 'School created successfully with 50 free activation credits.'
                ),
                'school': {
                    'id': existing.id,
                    'name': existing.name,
                    'school_code': existing.schema_name,
                    'domain': domain.domain if domain else '',
                    'free_credits': credit_pool.balance,
                    'school_type': existing.school_type,
                    'product': existing.product,
                    'schoolgate_plan': existing.subscription_tier if existing_is_schoolgate else None,
                },
                'requested_code': requested_code,
                'conflict_resolved': existing.schema_name != requested_code,
            }, status=status.HTTP_201_CREATED)

    try:
        tenant, domain_name, credit_pool, requested_code = provision_school_tenant(
            school_name=payload['school_name'],
            school_code=payload.get('school_code'),
            school_type=payload.get('school_type'),
            email=payload.get('email'),
            phone=payload.get('phone'),
            address=payload.get('address'),
            product=payload.get('product'),
            schoolgate_plan=payload.get('schoolgate_plan'),
        )
    except RuntimeError as exc:
        return Response({'success': False, 'message': str(exc)}, status=status.HTTP_409_CONFLICT)

    is_schoolgate = tenant.product == SchoolTenant.PRODUCT_SCHOOLGATE
    return Response({
        'success': True,
        'message': (
            f'School created on the SchoolGate {tenant.subscription_tier.title()} plan.'
            if is_schoolgate
            else 'School created successfully with 50 free activation credits.'
        ),
        'school': {
            'id': tenant.id,
            'name': tenant.name,
            'school_code': tenant.schema_name,
            'domain': domain_name,
            'free_credits': credit_pool.balance,
            'school_type': tenant.school_type,
            'product': tenant.product,
            'schoolgate_plan': tenant.subscription_tier if is_schoolgate else None,
        },
        'requested_code': requested_code,
        'conflict_resolved': tenant.schema_name != requested_code,
    }, status=status.HTTP_201_CREATED)

@api_view(['POST'])
@authentication_classes([])
@permission_classes([AllowAny])
@throttle_classes([AuthRateThrottle])
def login_view(request):
    """
    User login endpoint
    """
    serializer = LoginSerializer(data=request.data)
    
    if serializer.is_valid():
        user = serializer.validated_data['user']

        if user.tenant_id and not user.tenant.is_active:
            create_login_history(user, request, status='failed')
            return Response({
                'success': False,
                'message': "Your school's account is suspended pending compliance documents. Contact support@schooldom.academy for help."
            }, status=status.HTTP_403_FORBIDDEN)

        # Update last login
        user.last_login = timezone.now()
        user.update_last_login_ip(get_client_ip(request))
        
        # Save device token if provided
        device_token = request.data.get('device_token')
        if device_token and device_token not in user.device_tokens:
            user.device_tokens.append(device_token)
            user.save(update_fields=['device_tokens'])
        
        cbt_desktop_client = request.META.get('HTTP_USER_AGENT', '').startswith('SchoolDom-CBT-Win7')
        device_trusted = device_trust_token_valid(request.data.get('device_trust_token'), user)
        if is_admin_otp_user(user) and not cbt_desktop_client and not device_trusted:
            purpose = "login" if user.is_verified else "signup"
            try:
                challenge = send_admin_otp(user, purpose=purpose)
            except Exception as exc:
                create_login_history(user, request, status='failed')
                logger.warning("Admin login OTP email delivery failed for %s.", user.email, exc_info=True)
                return Response({
                    'success': False,
                    'message': 'Could not send the admin verification code. Please configure the school email SMTP settings.'
                }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
            create_login_history(user, request, status='success')
            return Response({
                'success': True,
                'requires_otp': True,
                'otp_purpose': purpose,
                'otp_challenge': challenge,
                'otp_expires_in': ADMIN_OTP_EXPIRY_MINUTES * 60,
                'message': 'Enter the 6-digit OTP sent to your email to continue.',
                'user': UserSerializer(user).data,
                'school_code': user.tenant.schema_name if user.tenant else '',
                'school': auth_school_payload(user),
                'school_group': auth_school_group_payload(user),
                **admin_otp_debug_payload(user),
            })

        phone_response = require_phone_otp_response(user, request, fail_open=True, otp_purpose="login")
        if phone_response:
            create_login_history(user, request, status='success')
            return phone_response

        tokens = get_tokens_for_user(user)
        create_login_history(user, request, status='success')
        if not user.is_verified:
            return Response({
                'success': True,
                'requires_verification': True,
                'message': 'Please verify your email address.',
                'user': UserSerializer(user).data,
                'school_code': user.tenant.schema_name if user.tenant else '',
                'school': auth_school_payload(user),
                'school_group': auth_school_group_payload(user),
                **tokens
            })

        return Response({
            'success': True,
            'message': 'Login successful',
            'user': UserSerializer(user).data,
            'school_code': user.tenant.schema_name if user.tenant else '',
            'school': auth_school_payload(user),
            'school_group': auth_school_group_payload(user),
            'redirect_url': admin_redirect_url(user),
            'device_trust_token': issue_device_trust_token(user) if is_admin_otp_user(user) else None,
            **tokens
        })

    return Response({
        'success': False,
        'errors': serializer.errors
    }, status=status.HTTP_400_BAD_REQUEST)


@api_view(['POST'])
@authentication_classes([])
@permission_classes([AllowAny])
@throttle_classes([AuthRateThrottle])
def exchange_impersonation_code(request):
    """Trades a one-time "login as" code (minted only by a platform
    superadmin from the Control Panel - see control_panel.py's
    login_as_view) for a real signed-in session, with the exact same
    response shape login_view's success case returns so the frontend's
    existing post-login handling needs no impersonation-specific branch.

    This is a genuine authentication bypass by design (no password, no
    OTP, for support/debugging) - its only guardrails are the code itself
    (32 random bytes, works once, expires in 60s - deleted from the cache
    the instant it's looked up here, success or not) and the permanent
    audit trail below, which is silent to the impersonated user (no email,
    no notification, nothing in their own activity history) but never
    skipped.
    """
    from django.core.cache import cache

    code = str(request.data.get('code') or '').strip()
    if not code:
        return Response({'success': False, 'message': 'code is required.'}, status=status.HTTP_400_BAD_REQUEST)

    cache_key = f'impersonation_code:{code}'
    entry = cache.get(cache_key)
    cache.delete(cache_key)
    if not entry:
        return Response({'success': False, 'message': 'This link has expired or already been used.'}, status=status.HTTP_400_BAD_REQUEST)

    target_user = User.objects.filter(id=entry.get('user_id')).first()
    if not target_user or not target_user.is_active:
        return Response({'success': False, 'message': 'This account is no longer available.'}, status=status.HTTP_400_BAD_REQUEST)

    tokens = get_tokens_for_user(target_user)

    if target_user.tenant_id:
        try:
            from core.models import AuditLog
            AuditLog.objects.create(
                user_id=entry.get('actor_id'),
                tenant_id=target_user.tenant_id,
                action='LOGIN',
                model_name='User',
                object_id=str(target_user.id),
                ip_address=get_client_ip(request),
                user_agent=request.META.get('HTTP_USER_AGENT', '')[:1000],
                metadata={
                    'impersonation': True,
                    'target_email': target_user.email,
                    'target_role': target_user.role,
                },
            )
        except Exception:
            logger.warning('Failed to write impersonation audit log for %s.', target_user.email, exc_info=True)

    return Response({
        'success': True,
        'message': 'Signed in.',
        'user': UserSerializer(target_user).data,
        'school_code': target_user.tenant.schema_name if target_user.tenant else '',
        'school': auth_school_payload(target_user),
        'school_group': auth_school_group_payload(target_user),
        'redirect_url': admin_redirect_url(target_user),
        **tokens,
    })


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def logout_view(request):
    """
    User logout endpoint
    """
    try:
        # Update last logout in login history
        last_login = LoginHistory.objects.filter(
            user=request.user
        ).order_by('-login_time').first()
        
        if last_login:
            last_login.logout_time = timezone.now()
            last_login.save()
        
        # Blacklist refresh token if provided
        refresh_token = request.data.get('refresh_token')
        if refresh_token:
            try:
                token = RefreshToken(refresh_token)
                token.blacklist()
            except Exception:
                pass
        
        logout(request)
        
        return Response({
            'success': True,
            'message': 'Logout successful'
        })
    except Exception as e:
        return Response({
            'success': False,
            'message': str(e)
        }, status=status.HTTP_400_BAD_REQUEST)

@api_view(['POST'])
@authentication_classes([])
@permission_classes([AllowAny])
def verify_email(request):
    """
    Verify email with verification code
    """
    serializer = VerifyEmailSerializer(data=request.data)
    
    if serializer.is_valid():
        email = serializer.validated_data['email']
        code = serializer.validated_data['code']
        
        try:
            user = User.objects.get(email=email)
            
            if user.verify_email(code):
                return Response({
                    'success': True,
                    'message': 'Email verified successfully'
                })
            else:
                return Response({
                    'success': False,
                    'message': 'Invalid verification code'
                }, status=status.HTTP_400_BAD_REQUEST)
                
        except User.DoesNotExist:
            return Response({
                'success': False,
                'message': 'User not found'
            }, status=status.HTTP_404_NOT_FOUND)
    
    return Response({
        'success': False,
        'errors': serializer.errors
    }, status=status.HTTP_400_BAD_REQUEST)

@api_view(['POST'])
@authentication_classes([])
@permission_classes([AllowAny])
def resend_verification(request):
    """
    Resend verification email
    """
    serializer = ResendVerificationSerializer(data=request.data)
    
    if serializer.is_valid():
        email = serializer.validated_data['email']
        
        try:
            user = User.objects.get(email=email)
            
            if user.is_verified:
                return Response({
                    'success': False,
                    'message': 'Email already verified'
                }, status=status.HTTP_400_BAD_REQUEST)
            
            # Generate new token
            token = user.generate_email_verification_token()
            
            # Send email
            subject = 'Verify Your Email'
            message = render_to_string('emails/verify_emails.html', {
                'user': user,
                'token': token,
                'site_url': getattr(settings, 'FRONTEND_BASE_URL', '').rstrip('/'),
                'school': getattr(user, 'tenant', None),
            })
            
            send_mail(
                subject,
                message,
                settings.DEFAULT_FROM_EMAIL,
                [user.email],
                html_message=message,
                fail_silently=False
            )
            
            return Response({
                'success': True,
                'message': 'Verification email sent'
            })
            
        except User.DoesNotExist:
            return Response({
                'success': False,
                'message': 'User not found'
            }, status=status.HTTP_404_NOT_FOUND)
    
    return Response({
        'success': False,
        'errors': serializer.errors
    }, status=status.HTTP_400_BAD_REQUEST)


@api_view(['POST'])
@authentication_classes([])
@permission_classes([AllowAny])
def admin_verify_otp(request):
    email = str(request.data.get('email') or '').strip().lower()
    code = str(request.data.get('code') or request.data.get('otp') or '').strip()
    challenge = str(request.data.get('challenge') or request.data.get('otp_challenge') or '').strip()
    if not email or not code or not challenge:
        return Response({
            'success': False,
            'message': 'Email, OTP code, and challenge are required.'
        }, status=status.HTTP_400_BAD_REQUEST)
    if not re.fullmatch(r"\d{6}", code):
        return Response({
            'success': False,
            'message': 'OTP must be a 6-digit code.'
        }, status=status.HTTP_400_BAD_REQUEST)
    try:
        user = User.objects.get(email__iexact=email)
    except User.DoesNotExist:
        return Response({'success': False, 'message': 'Invalid OTP challenge.'}, status=status.HTTP_404_NOT_FOUND)
    if not is_admin_otp_user(user):
        return Response({'success': False, 'message': 'OTP verification is only required for admin accounts.'}, status=status.HTTP_400_BAD_REQUEST)
    otp_user = get_admin_email_device(user, challenge=challenge)
    if not otp_user:
        create_login_history(user, request, status='failed')
        return Response({'success': False, 'message': 'Invalid OTP challenge.'}, status=status.HTTP_400_BAD_REQUEST)

    # A 6-digit code is guessable, and this endpoint has no per-IP throttle, so
    # each code only allows ADMIN_OTP_MAX_ATTEMPTS guesses. That limit is on the
    # code, not the account: signing in again issues a fresh code and resets it.
    too_many_response = Response(
        {'success': False, 'message': 'Too many incorrect codes. Please sign in again to get a new code.'},
        status=status.HTTP_429_TOO_MANY_REQUESTS,
    )
    if user.admin_otp_attempts >= ADMIN_OTP_MAX_ATTEMPTS:
        create_login_history(user, request, status='failed')
        return too_many_response

    if not user.admin_otp_hash or not check_password(code, user.admin_otp_hash):
        user.admin_otp_attempts += 1
        user.save(update_fields=['admin_otp_attempts'])
        create_login_history(user, request, status='failed')
        remaining = max(ADMIN_OTP_MAX_ATTEMPTS - user.admin_otp_attempts, 0)
        if remaining == 0:
            return too_many_response
        return Response({
            'success': False,
            'message': f'Invalid OTP code. {remaining} attempt{"s" if remaining != 1 else ""} remaining.'
        }, status=status.HTTP_400_BAD_REQUEST)

    otp_purpose = user.admin_otp_purpose or 'login'
    if not user.is_verified:
        user.is_verified = True
        user.email_verified_at = timezone.now()
        user.save(update_fields=['is_verified', 'email_verified_at'])
        if user.role in SCHOOL_WELCOME_EMAIL_ROLES and user.tenant_id:
            send_school_welcome_email(user.tenant, user)
    user.last_login = timezone.now()
    user.update_last_login_ip(get_client_ip(request))
    user.reset_login_attempts()
    clear_admin_otp(user)
    create_login_history(user, request, status='success')

    # A fresh signup (purpose="signup") isn't a working account yet, so it
    # blocks on the phone step the same way a failed email OTP already does
    # (fail_open=False). An existing account completing its regular login
    # email OTP (purpose="login") must never be locked out by a low SMS
    # balance (fail_open=True) - see require_phone_otp_response.
    phone_response = require_phone_otp_response(user, request, fail_open=(otp_purpose != 'signup'), otp_purpose=otp_purpose)
    if phone_response:
        return phone_response

    tokens = get_tokens_for_user(user)
    return Response({
        'success': True,
        'message': 'Admin verification successful.',
        'user': UserSerializer(user).data,
        'school_code': user.tenant.schema_name if user.tenant else '',
        'school': auth_school_payload(user),
        'school_group': auth_school_group_payload(user),
        'redirect_url': admin_redirect_url(user),
        'device_trust_token': issue_device_trust_token(user),
        **tokens
    })


@api_view(['POST'])
@authentication_classes([])
@permission_classes([AllowAny])
def admin_resend_otp(request):
    email = str(request.data.get('email') or '').strip().lower()
    challenge = str(request.data.get('challenge') or request.data.get('otp_challenge') or '').strip()
    if not email:
        return Response({'success': False, 'message': 'Email is required.'}, status=status.HTTP_400_BAD_REQUEST)
    try:
        user = User.objects.get(email__iexact=email)
    except User.DoesNotExist:
        return Response({'success': False, 'message': 'User not found.'}, status=status.HTTP_404_NOT_FOUND)
    if not is_admin_otp_user(user):
        return Response({'success': False, 'message': 'OTP resend is only available for admin accounts.'}, status=status.HTTP_400_BAD_REQUEST)
    if challenge and not admin_otp_challenge_matches(user, challenge=challenge):
        return Response({'success': False, 'message': 'Invalid OTP challenge.'}, status=status.HTTP_400_BAD_REQUEST)
    purpose = 'login' if user.is_verified else 'signup'
    try:
        next_challenge = send_admin_otp(user, purpose=purpose)
    except Exception as exc:
        logger.warning("Admin OTP resend email delivery failed for %s.", user.email, exc_info=True)
        return Response({'success': False, 'message': 'Could not send OTP. Please configure the school email SMTP settings.'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
    return Response({
        'success': True,
        'message': 'A new OTP code has been sent.',
        'requires_otp': True,
        'otp_purpose': purpose,
        'otp_challenge': next_challenge,
        'otp_expires_in': ADMIN_OTP_EXPIRY_MINUTES * 60,
        **admin_otp_debug_payload(user),
    })


@api_view(['POST'])
@authentication_classes([])
@permission_classes([AllowAny])
@throttle_classes([AuthRateThrottle])
def set_phone_and_send_otp(request):
    """For an admin account that has no phone on file yet (the
    requires_phone_number response from login/signup/admin_verify_otp) -
    there's no session at this point to authenticate the request any other
    way, so this re-checks the password, then saves the phone and sends its
    OTP in one step."""
    email = str(request.data.get('email') or '').strip().lower()
    password = str(request.data.get('password') or '')
    phone = str(request.data.get('phone') or '').strip()
    if not (email and password and phone):
        return Response({'success': False, 'message': 'Email, password, and phone are required.'}, status=status.HTTP_400_BAD_REQUEST)
    if not normalize_phone_number(phone).startswith('234'):
        return Response({'success': False, 'message': 'Enter a valid Nigerian phone number.'}, status=status.HTTP_400_BAD_REQUEST)
    try:
        user = User.objects.get(email__iexact=email)
    except User.DoesNotExist:
        return Response({'success': False, 'message': 'Invalid credentials.'}, status=status.HTTP_400_BAD_REQUEST)
    if not user.check_password(password):
        return Response({'success': False, 'message': 'Invalid credentials.'}, status=status.HTTP_400_BAD_REQUEST)
    if not needs_phone_verification(user):
        return Response({'success': False, 'message': 'Phone verification is not required for this account.'}, status=status.HTTP_400_BAD_REQUEST)
    user.phone = phone
    user.save(update_fields=['phone'])
    try:
        challenge = send_phone_otp(user, purpose='login')
    except Exception:
        logger.warning("Phone OTP send failed for %s after setting phone.", user.email, exc_info=True)
        return Response({'success': False, 'message': 'Could not send the verification code. Please try again shortly.'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
    return Response({
        'success': True,
        'requires_phone_otp': True,
        'otp_purpose': 'login',
        'phone_otp_challenge': challenge,
        'phone_otp_expires_in': PHONE_OTP_EXPIRY_MINUTES * 60,
        'message': 'Enter the 6-digit code sent to your phone to continue.',
        **phone_otp_debug_payload(user),
    })


@api_view(['POST'])
@authentication_classes([])
@permission_classes([AllowAny])
def phone_verify_otp(request):
    email = str(request.data.get('email') or '').strip().lower()
    code = str(request.data.get('code') or request.data.get('otp') or '').strip()
    challenge = str(request.data.get('challenge') or request.data.get('phone_otp_challenge') or '').strip()
    if not email or not code or not challenge:
        return Response({'success': False, 'message': 'Email, code, and challenge are required.'}, status=status.HTTP_400_BAD_REQUEST)
    if not re.fullmatch(r"\d{6}", code):
        return Response({'success': False, 'message': 'Code must be 6 digits.'}, status=status.HTTP_400_BAD_REQUEST)
    try:
        user = User.objects.get(email__iexact=email)
    except User.DoesNotExist:
        return Response({'success': False, 'message': 'Invalid verification challenge.'}, status=status.HTTP_404_NOT_FOUND)
    if not is_admin_otp_user(user):
        return Response({'success': False, 'message': 'Phone verification is only required for admin accounts.'}, status=status.HTTP_400_BAD_REQUEST)
    otp_user = get_phone_otp_device(user, challenge=challenge)
    if not otp_user:
        return Response({'success': False, 'message': 'Verification code expired or invalid - request a new one.'}, status=status.HTTP_400_BAD_REQUEST)

    too_many_response = Response(
        {'success': False, 'message': 'Too many incorrect codes. Please sign in again to get a new code.'},
        status=status.HTTP_429_TOO_MANY_REQUESTS,
    )
    if user.phone_otp_attempts >= PHONE_OTP_MAX_ATTEMPTS:
        return too_many_response
    if not user.phone_otp_hash or not check_password(code, user.phone_otp_hash):
        user.phone_otp_attempts += 1
        user.save(update_fields=['phone_otp_attempts'])
        remaining = max(PHONE_OTP_MAX_ATTEMPTS - user.phone_otp_attempts, 0)
        if remaining == 0:
            return too_many_response
        return Response({
            'success': False,
            'message': f'Invalid code. {remaining} attempt{"s" if remaining != 1 else ""} remaining.'
        }, status=status.HTTP_400_BAD_REQUEST)

    clear_phone_otp(user)  # sets phone_verified_at
    user.last_login = timezone.now()
    user.update_last_login_ip(get_client_ip(request))
    user.reset_login_attempts()
    create_login_history(user, request, status='success')
    tokens = get_tokens_for_user(user)
    return Response({
        'success': True,
        'message': 'Phone verified.',
        'user': UserSerializer(user).data,
        'school_code': user.tenant.schema_name if user.tenant else '',
        'school': auth_school_payload(user),
        'school_group': auth_school_group_payload(user),
        'redirect_url': admin_redirect_url(user),
        'device_trust_token': issue_device_trust_token(user),
        **tokens
    })


@api_view(['POST'])
@authentication_classes([])
@permission_classes([AllowAny])
@throttle_classes([AuthRateThrottle])
def phone_resend_otp(request):
    email = str(request.data.get('email') or '').strip().lower()
    challenge = str(request.data.get('challenge') or request.data.get('phone_otp_challenge') or '').strip()
    if not email:
        return Response({'success': False, 'message': 'Email is required.'}, status=status.HTTP_400_BAD_REQUEST)
    try:
        user = User.objects.get(email__iexact=email)
    except User.DoesNotExist:
        return Response({'success': False, 'message': 'User not found.'}, status=status.HTTP_404_NOT_FOUND)
    if not is_admin_otp_user(user):
        return Response({'success': False, 'message': 'Phone OTP resend is only available for admin accounts.'}, status=status.HTTP_400_BAD_REQUEST)
    if challenge and user.phone_otp_challenge != challenge:
        return Response({'success': False, 'message': 'Invalid verification challenge.'}, status=status.HTTP_400_BAD_REQUEST)
    if not user.phone:
        return Response({'success': False, 'message': 'No phone number on file yet.'}, status=status.HTTP_400_BAD_REQUEST)
    purpose = user.phone_otp_purpose or 'login'
    try:
        next_challenge = send_phone_otp(user, purpose=purpose)
    except Exception:
        logger.warning("Phone OTP resend failed for %s.", user.email, exc_info=True)
        return Response({'success': False, 'message': 'Could not send the code. Please try again shortly.'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
    return Response({
        'success': True,
        'message': 'A new code has been sent to your phone.',
        'requires_phone_otp': True,
        'otp_purpose': purpose,
        'phone_otp_challenge': next_challenge,
        'phone_otp_expires_in': PHONE_OTP_EXPIRY_MINUTES * 60,
        **phone_otp_debug_payload(user),
    })

@api_view(['POST'])
@authentication_classes([])
@permission_classes([AllowAny])
@throttle_classes([AuthRateThrottle])
def password_reset_request(request):
    """
    Request password reset: emails a 6-digit OTP code (not a link).
    Response shape is identical whether or not the account exists, so it
    can't be used to enumerate registered emails.
    """
    serializer = PasswordResetRequestSerializer(data=request.data)

    if serializer.is_valid():
        email = serializer.validated_data['email']
        generic_message = 'If an account exists with this email, a 6-digit code has been sent.'

        try:
            user = User.objects.get(email__iexact=email)
        except User.DoesNotExist:
            return Response({
                'success': True,
                'message': generic_message,
                'requires_otp': True,
                'otp_challenge': secrets.token_urlsafe(32),
                'otp_expires_in': PASSWORD_RESET_OTP_EXPIRY_MINUTES * 60,
            })

        try:
            challenge = send_password_reset_otp(user)
        except Exception:
            logger.warning("Password reset OTP email delivery failed for %s.", email, exc_info=True)
            return Response({
                'success': False,
                'message': 'Could not send the reset code. Please try again shortly.'
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

        return Response({
            'success': True,
            'message': generic_message,
            'requires_otp': True,
            'otp_challenge': challenge,
            'otp_expires_in': PASSWORD_RESET_OTP_EXPIRY_MINUTES * 60,
            **admin_otp_debug_payload(user),
        })

    return Response({
        'success': False,
        'errors': serializer.errors
    }, status=status.HTTP_400_BAD_REQUEST)


@api_view(['POST'])
@authentication_classes([])
@permission_classes([AllowAny])
@throttle_classes([AuthRateThrottle])
def password_reset_resend_otp(request):
    """Resend a password reset OTP code."""
    email = str(request.data.get('email') or '').strip().lower()
    challenge = str(request.data.get('challenge') or '').strip()
    generic_response = {
        'success': True,
        'message': 'A new code has been sent if the account exists.',
        'requires_otp': True,
        'otp_challenge': secrets.token_urlsafe(32),
        'otp_expires_in': PASSWORD_RESET_OTP_EXPIRY_MINUTES * 60,
    }
    if not email:
        return Response({'success': False, 'message': 'Email is required.'}, status=status.HTTP_400_BAD_REQUEST)
    try:
        user = User.objects.get(email__iexact=email)
    except User.DoesNotExist:
        return Response(generic_response)
    if challenge and user.password_reset_challenge != challenge:
        return Response({'success': False, 'message': 'Invalid reset session. Please start over.'}, status=status.HTTP_400_BAD_REQUEST)
    try:
        next_challenge = send_password_reset_otp(user)
    except Exception:
        logger.warning("Password reset OTP resend failed for %s.", email, exc_info=True)
        return Response({'success': False, 'message': 'Could not resend the code. Please try again shortly.'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
    return Response({
        'success': True,
        'message': 'A new code has been sent.',
        'requires_otp': True,
        'otp_challenge': next_challenge,
        'otp_expires_in': PASSWORD_RESET_OTP_EXPIRY_MINUTES * 60,
        **admin_otp_debug_payload(user),
    })


@api_view(['POST'])
@authentication_classes([])
@permission_classes([AllowAny])
@throttle_classes([AuthRateThrottle])
def password_reset_confirm(request):
    """
    Confirm password reset with the emailed OTP code.
    """
    serializer = PasswordResetConfirmSerializer(data=request.data)

    if serializer.is_valid():
        email = serializer.validated_data['email']
        code = serializer.validated_data['code']
        challenge = serializer.validated_data['challenge']
        new_password = serializer.validated_data['password']
        invalid_response = Response({'success': False, 'message': 'Invalid or expired code.'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            user = User.objects.get(email__iexact=email)
        except User.DoesNotExist:
            return invalid_response

        if not user.password_reset_challenge or user.password_reset_challenge != challenge:
            return invalid_response

        if not user.password_reset_sent_at or timezone.now() - user.password_reset_sent_at > timedelta(minutes=PASSWORD_RESET_OTP_EXPIRY_MINUTES):
            return Response({'success': False, 'message': 'This code has expired. Please request a new one.'}, status=status.HTTP_400_BAD_REQUEST)

        if not user.password_reset_token or not check_password(code, user.password_reset_token):
            user.password_reset_otp_attempts += 1
            if user.password_reset_otp_attempts >= PASSWORD_RESET_OTP_MAX_ATTEMPTS:
                user.password_reset_token = None
                user.password_reset_challenge = None
                user.save(update_fields=['password_reset_otp_attempts', 'password_reset_token', 'password_reset_challenge'])
                return Response({'success': False, 'message': 'Too many incorrect attempts. Please request a new code.'}, status=status.HTTP_400_BAD_REQUEST)
            user.save(update_fields=['password_reset_otp_attempts'])
            remaining = PASSWORD_RESET_OTP_MAX_ATTEMPTS - user.password_reset_otp_attempts
            return Response({
                'success': False,
                'message': f'Incorrect code. {remaining} attempt{"s" if remaining != 1 else ""} remaining.'
            }, status=status.HTTP_400_BAD_REQUEST)

        # Success
        user.set_password(new_password)
        user.password_reset_token = None
        user.password_reset_sent_at = None
        user.password_reset_otp_attempts = 0
        user.password_reset_challenge = None
        user.last_password_change = timezone.now()
        user.login_attempts = 0
        user.is_locked = False
        user.save(update_fields=[
            'password',
            'password_reset_token',
            'password_reset_sent_at',
            'password_reset_otp_attempts',
            'password_reset_challenge',
            'last_password_change',
            'login_attempts',
            'is_locked',
        ])

        return Response({
            'success': True,
            'message': 'Password reset successful. You can now sign in with your new password.'
        })

    return Response({
        'success': False,
        'errors': serializer.errors
    }, status=status.HTTP_400_BAD_REQUEST)

@api_view(['POST'])
@permission_classes([IsAuthenticated])
def change_password(request):
    """
    Change password for authenticated user
    """
    serializer = ChangePasswordSerializer(data=request.data)
    
    if serializer.is_valid():
        user = request.user
        
        # Check old password
        if not user.check_password(serializer.validated_data['old_password']):
            return Response({
                'success': False,
                'message': 'Current password is incorrect'
            }, status=status.HTTP_400_BAD_REQUEST)
        
        # Set new password
        user.set_password(serializer.validated_data['new_password'])
        user.last_password_change = timezone.now()
        user.save()
        
        return Response({
            'success': True,
            'message': 'Password changed successfully'
        })
    
    return Response({
        'success': False,
        'errors': serializer.errors
    }, status=status.HTTP_400_BAD_REQUEST)


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def request_email_change_otp(request):
    """Emails the signed-in user a one-time code at their CURRENT address
    before they're allowed to change the email they sign in with -
    unconditional, same as the finance subaccount settlement-change gate and
    branch_views.branch_request_delete_otp, because this protects account
    access itself, not just login."""
    user = request.user
    challenge = send_admin_otp(user, purpose="change_login_email")
    return Response({
        'success': True,
        'message': 'A verification code was sent to your current email address.',
        'otp_challenge': challenge,
        'otp_expires_in': ADMIN_OTP_EXPIRY_MINUTES * 60,
    })


def _verify_email_change_step_up(request, user):
    """Password + emailed-OTP gate for changing the email a user signs in
    with. Returns an error Response to short-circuit the caller, or None
    once both checks pass (the OTP code is consumed on success so it can't
    be replayed) - same shape as finance._verify_subaccount_change_step_up
    and branch_views._verify_delete_branch_step_up."""
    current_password = str(request.data.get('current_password') or '')
    otp_code = str(request.data.get('otp_code') or '').strip()
    otp_challenge = str(request.data.get('otp_challenge') or '').strip()

    if not (current_password and otp_code and otp_challenge):
        return Response(
            {'success': False, 'message': 'Changing your login email needs your password and the emailed verification code.'},
            status=status.HTTP_400_BAD_REQUEST,
        )
    if not user.check_password(current_password):
        return Response({'success': False, 'message': 'Incorrect password.'}, status=status.HTTP_400_BAD_REQUEST)

    otp_user = get_admin_email_device(user, challenge=otp_challenge)
    if not otp_user:
        return Response(
            {'success': False, 'message': 'Verification code expired or invalid - request a new one.'},
            status=status.HTTP_400_BAD_REQUEST,
        )
    if user.admin_otp_attempts >= ADMIN_OTP_MAX_ATTEMPTS:
        return Response(
            {'success': False, 'message': 'Too many incorrect codes - request a new one.'},
            status=status.HTTP_429_TOO_MANY_REQUESTS,
        )
    if not user.admin_otp_hash or not check_password(otp_code, user.admin_otp_hash):
        user.admin_otp_attempts += 1
        user.save(update_fields=['admin_otp_attempts'])
        remaining = max(ADMIN_OTP_MAX_ATTEMPTS - user.admin_otp_attempts, 0)
        return Response(
            {'success': False, 'message': f'Invalid verification code. {remaining} attempt(s) remaining.'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    clear_admin_otp(user)
    return None


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def change_login_email(request):
    """Change the email the signed-in user signs in with - password +
    emailed OTP required (see request_email_change_otp /
    _verify_email_change_step_up above). The code is sent to the CURRENT
    address, not the new one, so this can't be used to hijack an account by
    pointing it at an attacker-controlled inbox."""
    from django.core.exceptions import ValidationError as DjangoValidationError
    from django.core.validators import validate_email as django_validate_email

    user = request.user
    new_email = str(request.data.get('new_email') or '').strip().lower()

    if not new_email:
        return Response({'success': False, 'message': 'A new email address is required.'}, status=status.HTTP_400_BAD_REQUEST)
    try:
        django_validate_email(new_email)
    except DjangoValidationError:
        return Response({'success': False, 'message': 'Enter a valid email address.'}, status=status.HTTP_400_BAD_REQUEST)
    if new_email == user.email.strip().lower():
        return Response({'success': False, 'message': 'That is already your email address.'}, status=status.HTTP_400_BAD_REQUEST)
    if User.objects.filter(email__iexact=new_email).exclude(pk=user.pk).exists():
        return Response({'success': False, 'message': 'That email is already in use by another account.'}, status=status.HTTP_400_BAD_REQUEST)

    error = _verify_email_change_step_up(request, user)
    if error:
        return error

    old_email = user.email
    user.email = new_email
    user.save(update_fields=['email'])
    logger.info("User %s changed their login email from %s to %s", user.pk, old_email, new_email)

    return Response({'success': True, 'message': 'Your login email has been updated.', 'email': new_email})


@api_view(['GET'])
@permission_classes([AllowAny])
def check_email(request):
    """
    Check if email exists (for registration)
    """
    serializer = CheckEmailSerializer(data=request.query_params)
    
    if serializer.is_valid():
        result = serializer.validate_email(serializer.validated_data['email'])
        return Response(result)
    
    return Response({
        'success': False,
        'errors': serializer.errors
    }, status=status.HTTP_400_BAD_REQUEST)

@api_view(['GET'])
@permission_classes([IsAuthenticated])
def me(request):
    """
    Get current user information
    """
    user = request.user
    data = UserSerializer(user).data
    
    # Add role-specific profile data
    if user.role == 'student' and hasattr(user, 'student_profile'):
        data['profile'] = {
            'student_id': user.student_profile.student_id,
            'admission_number': user.student_profile.admission_number,
            'guardian_name': user.student_profile.guardian_name
        }
    elif user.role == 'teacher' and hasattr(user, 'teacher_profile'):
        data['profile'] = {
            'employee_id': user.teacher_profile.employee_id,
            'qualification': user.teacher_profile.qualification,
            'specialization': user.teacher_profile.specialization
        }
    elif user.role == 'parent' and hasattr(user, 'parent_profile'):
        data['profile'] = {
            'occupation': user.parent_profile.occupation,
            'children_count': user.parent_profile.children.count()
        }
    
    return Response(data)

@api_view(['POST'])
@permission_classes([AllowAny])
def refresh_token(request):
    """
    Refresh access token
    """
    from .authentication import SESSION_TIMED_OUT

    refresh_token = request.data.get('refresh')
    
    if not refresh_token:
        return Response({
            'success': False,
            'message': 'Refresh token required'
        }, status=status.HTTP_401_UNAUTHORIZED)
    
    try:
        token = RefreshToken(refresh_token)
        user_id = token.get('user_id')
        user = None
        if user_id:
            user = User.objects.filter(id=user_id).first()
            if user and user.tenant_id and not user.tenant.is_active:
                # Suspension only blocked *new* logins before this - a user
                # already signed in when their school got suspended could
                # keep refreshing forever without ever seeing it. Reject the
                # refresh too, so an existing session actually ends.
                return Response({
                    'success': False,
                    'message': "Your school's account is suspended pending compliance documents. Contact support@schooldom.academy for help."
                }, status=status.HTTP_401_UNAUTHORIZED)
            if user and user.role == 'student':
                if user.tenant:
                    update_student_activation_alerts(user.tenant)
                if not student_has_login_credit(user):
                    return Response({
                        'success': False,
                        'message': 'Account inactive. Contact admin.'
                    }, status=status.HTTP_401_UNAUTHORIZED)
        # Access access_token to trigger rotation if enabled. Use the account's
        # current role (falling back to the claim) so an admin keeps the longer
        # lifetime on every refresh.
        access_token = str(apply_access_lifetime(token.access_token, user.role if user else token.get('role')))
        data = {
            'access': access_token
        }
        # Include new refresh token if rotation occurred
        new_refresh = str(token)
        if new_refresh != refresh_token:
            data['refresh'] = new_refresh
        return Response(data)
    except Exception as e:
        import logging
        logger = logging.getLogger(__name__)
        logger.warning(f"Token refresh failed: {str(e)}")
        return Response({
            'success': False,
            'message': SESSION_TIMED_OUT
        }, status=status.HTTP_401_UNAUTHORIZED)
