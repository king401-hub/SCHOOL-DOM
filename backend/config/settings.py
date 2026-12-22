# backend/config/settings/base.py
import os
import sys
from pathlib import Path
from datetime import timedelta

BASE_DIR = Path(__file__).resolve().parent.parent.parent

# Django 4.2's BaseContext.__copy__ does `copy(super())`, relying on an old
# copy.copy() fallback for `super` proxies to get a plain shallow copy of
# `self`. Python 3.14 no longer falls through that way, so every admin
# inclusion tag (search_form, result_list, submit_row, ...) raises
# AttributeError: 'super' object has no attribute 'dicts'. Patch it with an
# equivalent, version-safe implementation until Django ships a real fix.
if sys.version_info >= (3, 14):
    from django.template.context import BaseContext as _BaseContext

    def _base_context_copy(self):
        duplicate = self.__class__.__new__(self.__class__)
        duplicate.__dict__.update(self.__dict__)
        duplicate.dicts = self.dicts[:]
        return duplicate

    _BaseContext.__copy__ = _base_context_copy


def load_env_file(env_path: Path) -> None:
    """Load simple KEY=VALUE lines into os.environ if they are not already set."""
    if not env_path.exists():
        return
    for raw_line in env_path.read_text().splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key and key not in os.environ:
            os.environ[key] = value.strip().strip('"').strip("'")


# Allow a local .env at repo root or backend/.env for developer convenience.
for candidate in (BASE_DIR / ".env", BASE_DIR / "backend" / ".env"):
    load_env_file(candidate)


def env_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {'1', 'true', 'yes', 'on'}


def env_int(name: str, default: int) -> int:
    value = os.getenv(name)
    if value is None:
        return default
    try:
        return int(value.strip())
    except (TypeError, ValueError):
        return default


def env_list(name: str, default: str = "") -> list[str]:
    raw = os.getenv(name, default)
    return [item.strip() for item in raw.split(",") if item.strip()]

SECRET_KEY = os.getenv('DJANGO_SECRET_KEY', '')
if not SECRET_KEY:
    if env_bool('DEBUG', False):
        # Convenience fallback for local dev only - never used once DEBUG=False.
        SECRET_KEY = 'dev-secret-key-change-in-production'
    else:
        raise ValueError(
            "DJANGO_SECRET_KEY must be set via environment variable when DEBUG=False - "
            "refusing to start signing sessions/tokens with a publicly-known key in production."
        )

# ── Web Push (browser notifications) ────────────────────────────────────────
# Both keys are raw base64url (no PEM wrapper) - this is the exact format
# pywebpush's Vapid.from_string() and the browser's PushManager.subscribe()
# applicationServerKey both expect. Generate a pair with:
#   venv/Scripts/python -c "
#   import base64
#   from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
#   from py_vapid import Vapid02
#   v = Vapid02(); v.generate_keys()
#   priv = v.private_key.private_numbers().private_value.to_bytes(32, 'big')
#   pub = v.public_key.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
#   print('VAPID_PRIVATE_KEY=' + base64.urlsafe_b64encode(priv).decode().rstrip('='))
#   print('VAPID_PUBLIC_KEY=' + base64.urlsafe_b64encode(pub).decode().rstrip('='))
#   "
# Push silently no-ops if either key is blank.
VAPID_PUBLIC_KEY = os.getenv('VAPID_PUBLIC_KEY', '')
VAPID_PRIVATE_KEY = os.getenv('VAPID_PRIVATE_KEY', '')
VAPID_CLAIM_EMAIL = os.getenv('VAPID_CLAIM_EMAIL', 'mailto:support@schooldom.academy')

# ── Firebase Cloud Messaging (Android app push - closed/backgrounded app) ───
# Path to a Firebase service account JSON key (Project settings > Service
# accounts > Generate new private key in the Firebase console). Push silently
# no-ops if this is blank or the file is missing, same as the VAPID keys above.
FCM_SERVICE_ACCOUNT_PATH = os.getenv('FCM_SERVICE_ACCOUNT_PATH', '')

# ── Schooldom Secretary AI ──────────────────────────────────────────────────
# Ollama model for the admin secretary (must support tool calling).
# Recommended: llama3.2:3b (fast), llama3.1:8b (smarter), gemma3:4b
SECRETARY_OLLAMA_MODEL = os.getenv('SECRETARY_OLLAMA_MODEL', 'llama3.2:3b')
# Ollama model for Phoenix (ai_chat - plain chat, no tool calling). Same
# default as SECRETARY_OLLAMA_MODEL so Ollama never has to evict/reload a
# model just because one admin switched between chatting and asking the
# assistant to do something - kept as a SEPARATE env var (not one shared
# constant) so Phoenix can be dialed back to a smaller/faster model under
# real load without touching Secretary or redeploying code.
PHOENIX_OLLAMA_MODEL = os.getenv('PHOENIX_OLLAMA_MODEL', 'llama3.2:3b')

# ── OpenRouter (optional alternative LLM provider for ai_chat) ──────────────
# ai_chat's "SchoolDom AI" assistant can answer through OpenRouter's hosted
# API instead of the local Ollama instance above - see AI_PROVIDER below.
# ai_secretary's tool-calling Secretary agent routes through the same
# AI_PROVIDER flag (see agent.py's _call_model) - both surfaces share one
# provider switch.
# Get a key at https://openrouter.ai/keys - never hardcode it here.
OPENROUTER_API_KEY = os.getenv('OPENROUTER_API_KEY', '')
OPENROUTER_BASE_URL = os.getenv('OPENROUTER_BASE_URL', 'https://openrouter.ai/api/v1')
# qwen/qwen3.8-27b is free on OpenRouter as of writing, but free-tier models
# are rate-limited and can be withdrawn or swapped by OpenRouter at any time
# - see the README before relying on this for production traffic.
OPENROUTER_DEFAULT_MODEL = os.getenv('OPENROUTER_DEFAULT_MODEL', 'qwen/qwen3.8-27b')
# Switched to automatically whenever a message carries an attached image -
# the default model above is text-only. qwen2.5-vl-72b-instruct is Qwen's
# vision-language model on OpenRouter (verified available as of writing).
OPENROUTER_VISION_MODEL = os.getenv('OPENROUTER_VISION_MODEL', 'qwen/qwen2.5-vl-72b-instruct')
# Voice input (speech-to-text only, no spoken replies): Qwen has no
# transcription model on OpenRouter's catalog, so this uses ElevenLabs'
# Scribe v2 instead - same OpenRouter account/billing, just a different
# provider under the hood. Hits /audio/transcriptions, not /chat/completions.
OPENROUTER_TRANSCRIPTION_MODEL = os.getenv('OPENROUTER_TRANSCRIPTION_MODEL', 'elevenlabs/scribe-v2')
# Comma-separated backup models tried, in order, for a plain chat/tool-call
# request (never for vision or transcription - those keep a single model)
# whenever OPENROUTER_DEFAULT_MODEL's own call fails with something that
# looks like THAT model/provider being down right now - a timeout, rate
# limit, unknown-model, or 5xx - rather than an account-level problem (bad
# key, no credit, blocked) that would fail identically on every model. See
# openrouter_client.fallback_model_candidates/is_model_fallback_worthy.
# Set via OPENROUTER_FALLBACK_MODELS in .env - blank (default) disables this
# (today's single-model behaviour).
OPENROUTER_FALLBACK_MODELS = os.getenv('OPENROUTER_FALLBACK_MODELS', '')
OPENROUTER_TIMEOUT = int(os.getenv('OPENROUTER_TIMEOUT', '60'))
OPENROUTER_MAX_RETRIES = int(os.getenv('OPENROUTER_MAX_RETRIES', '3'))
# Optional - OpenRouter only uses these for its own public leaderboard
# attribution (https://openrouter.ai/docs#headers); the API works without them.
OPENROUTER_SITE_URL = os.getenv('OPENROUTER_SITE_URL', '')
OPENROUTER_SITE_NAME = os.getenv('OPENROUTER_SITE_NAME', 'SchoolDom')

# Which provider ai_chat's SchoolDom AI assistant talks to: 'ollama' (default)
# or 'openrouter'. Defaults to 'ollama' so this is purely additive - nothing
# changes for an existing deployment unless AI_PROVIDER is explicitly set.
AI_PROVIDER = os.getenv('AI_PROVIDER', 'ollama').strip().lower()

# Defaults to False (secure) - set DEBUG=true in your local .env for dev.
# A deploy that forgets to set this explicitly now fails safe instead of
# silently serving stack traces and settings values to every visitor.
DEBUG = env_bool('DEBUG', False)
# Keep local setup zero-config unless PostgreSQL is explicitly requested.
USE_SQLITE_FOR_DEV = env_bool('USE_SQLITE_FOR_DEV', True)
# When False and USE_SQLITE_FOR_DEV is also False: plain PostgreSQL (no tenants) for local dev.
# When True: full django-tenants PostgreSQL (production default when USE_SQLITE_FOR_DEV=False).
USE_DJANGO_TENANTS = env_bool('USE_DJANGO_TENANTS', not USE_SQLITE_FOR_DEV)

# Hosts / CSRF / CORS
ALLOWED_HOSTS = env_list('ALLOWED_HOSTS', '*' if DEBUG else '')
if DEBUG and (not ALLOWED_HOSTS or ALLOWED_HOSTS == ['*']):
    # Accept all hosts during development so phones on the LAN can reach :8000
    ALLOWED_HOSTS = ['*']
elif not DEBUG and not ALLOWED_HOSTS:
    # Previously defaulted to '*' here too, which accepted every Host header
    # in production if this env var was ever left unset. Fail loudly instead.
    raise ValueError(
        "ALLOWED_HOSTS must be set via the ALLOWED_HOSTS environment variable "
        "when DEBUG=False - refusing to start accepting every Host header in production."
    )

CSRF_TRUSTED_ORIGINS = env_list(
    'CSRF_TRUSTED_ORIGINS',
    'http://localhost:5173,http://127.0.0.1:5173,https://schooldom.academy'
)
USE_X_FORWARDED_HOST = env_bool('USE_X_FORWARDED_HOST', True)
SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')

# Cookies must never travel over plain HTTP in production (nginx already
# terminates/forwards HTTPS status via X-Forwarded-Proto above, so this is
# safe once DEBUG=False). Left insecure in DEBUG so local http://localhost
# dev still works.
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG
SESSION_COOKIE_SAMESITE = 'Lax'
CSRF_COOKIE_SAMESITE = 'Lax'
SECURE_CONTENT_TYPE_NOSNIFF = True

# Optional IP allowlist. Keep disabled until IP_WHITELIST contains your current public IP.
IP_WHITELIST_ENABLED = env_bool('IP_WHITELIST_ENABLED', False)
IP_WHITELIST_RANGES = env_list('IP_WHITELIST', '')
IP_WHITELIST_USE_X_FORWARDED_FOR = env_bool('IP_WHITELIST_USE_X_FORWARDED_FOR', True)

# apps that exist in every tenant (shared across all schools)
SHARED_APPS = [
    'django_tenants',
    'core',  # must be here because it contains the tenant model
    'settings_app',
    'ops',  # platform-level staff/roles, not tenant-scoped - lives with core
    'django_countries',
    'drf_spectacular',  # OpenAPI schema generation - not tenant-scoped, lives with core infra
    'django.contrib.contenttypes',
    'django.contrib.auth',
    'django.contrib.admin',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
]

TENANT_APPS = [
    'users',
    'schools',
    'exams',
    'academic',
    'notifications',
    'finance',
    'licensing',
    'fee_collections',
    'hr',
    'request_queue',
    'inventory',
    'alumni',
    'quizzes',
    'analytics',
    'attendance',
    'rfid_attendance',
    'attendance_analytics',
    'device_fleet',
    'facegate',
    'dev_portal',
    'ai_chat',
    'ai_secretary',
    'django_otp',
    'django_otp.plugins.otp_email',
    'rest_framework',
    'corsheaders',
    'django_filters',
    'django_countries',
]

_FLAT_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'django_otp',
    'django_otp.plugins.otp_email',
    'django_htmx',
    'rest_framework',
    'drf_spectacular',
    'corsheaders',
    'core',
    'settings_app',
    'ops',
    'tenants',
    'users',
    'academic',
    'exams',
    'notifications',
    'finance',
    'licensing',
    'fee_collections',
    'hr',
    'request_queue',
    'inventory',
    'alumni',
    'quizzes',
    'attendance',
    'rfid_attendance',
    'attendance_analytics',
    'device_fleet',
    'facegate',
    'dev_portal',
    'ai_chat',
    'ai_secretary',
    'superadmin_dashboard',
    'mail_inbox',
    'django_countries',
    'anymail',
]

if USE_SQLITE_FOR_DEV or not USE_DJANGO_TENANTS:
    INSTALLED_APPS = _FLAT_APPS
else:
    INSTALLED_APPS = SHARED_APPS + [
        app for app in TENANT_APPS if app not in SHARED_APPS
    ] + [
        'django_htmx',
        'tenants',
        'superadmin_dashboard',
        'mail_inbox',
        'anymail',
    ]

# django.contrib.admin's own LogEntry.user FK has no db_constraint=False -
# it's a shared app (public schema only), and AUTH_USER_MODEL (users.User)
# is tenant-scoped (a separate table per school schema), so there's no
# single users_user table for it to reference at the DB level. Since that
# migration lives inside the installed django package (not this project),
# it can't be edited directly - point Django at a local vendored copy
# instead (identical except for that one flag) so migrate_schemas --shared
# doesn't fail with "relation users_user does not exist".
MIGRATION_MODULES = {
    'admin': 'core.admin_migrations',
}

# middleware
MIDDLEWARE = [
    'corsheaders.middleware.CorsMiddleware',
    'middleware.ip_whitelist.IPWhitelistMiddleware',
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'middleware.invalid_uuid_session.InvalidUUIDSessionMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'middleware.idempotency.IdempotencyMiddleware',
    'django_otp.middleware.OTPMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    'django_htmx.middleware.HtmxMiddleware',
]

if USE_DJANGO_TENANTS:
    MIDDLEWARE.insert(0, 'django_tenants.middleware.main.TenantMainMiddleware')  # must be first

ROOT_URLCONF = 'config.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'backend' / 'config' / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'config.wsgi.application'

# Database Configuration
if USE_SQLITE_FOR_DEV:
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': BASE_DIR / 'db.sqlite3',
        }
    }
    DATABASE_ROUTERS = []
elif USE_DJANGO_TENANTS:
    DATABASES = {
        'default': {
            'ENGINE': 'django_tenants.postgresql_backend',
            'NAME': os.getenv('DB_NAME', 'virtual_school'),
            'USER': os.getenv('DB_USER', 'postgres'),
            'PASSWORD': os.getenv('DB_PASSWORD', ''),
            'HOST': os.getenv('DB_HOST', 'localhost'),
            'PORT': os.getenv('DB_PORT', '5432'),
            'ATOMIC_REQUESTS': True,
            # Without this, every single request opens and tears down a brand-new
            # Postgres connection (Django's default is 0 = never persist). TenantMainMiddleware
            # resets connection.schema_name/search_path at the start of every request regardless
            # of what a reused connection was left set to, so persistent connections are safe -
            # and are django-tenants' own documented production recommendation.
            'CONN_MAX_AGE': 60,
        }
    }
    DATABASE_ROUTERS = ('django_tenants.routers.TenantSyncRouter',)
else:
    # Plain PostgreSQL - used for local dev (127.0.0.1, no SSL needed) and for
    # production against a remote host like Supabase's pooler (over the public
    # internet, so DB_SSLMODE defaults to 'require' whenever DB_HOST isn't
    # local - override to 'disable' explicitly for a local, non-SSL Postgres).
    db_host = os.getenv('DB_HOST', '127.0.0.1')
    default_sslmode = 'disable' if db_host in ('127.0.0.1', 'localhost') else 'require'
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.postgresql',
            'NAME': os.getenv('DB_NAME', 'virtual_school'),
            'USER': os.getenv('DB_USER', 'postgres'),
            'PASSWORD': os.getenv('DB_PASSWORD', ''),
            'HOST': db_host,
            'PORT': os.getenv('DB_PORT', '5432'),
            'ATOMIC_REQUESTS': True,
            'CONN_MAX_AGE': 60,
            'OPTIONS': {'sslmode': os.getenv('DB_SSLMODE', default_sslmode)},
        }
    }
    DATABASE_ROUTERS = []

# Cache - deliberately the database backend, not Django's default LocMemCache.
# LocMemCache keeps its dict inside one process's memory, so with gunicorn
# running multiple worker processes (see the "schooldom" systemd service -
# 3 sync workers), a value written by the worker that handles request A is
# invisible to whichever worker happens to handle a later, related request B.
# Every one-shot cache.set()/cache.get() pair in this codebase is exactly
# that shape - the Control Panel's "Login as" link (config/control_panel.py
# login_as_view writes the code, users/views.py exchange_impersonation_code
# reads it back from a *different* incoming request), the RFID tap-to-capture
# poll (rfid_attendance/views.py), and IdempotencyMiddleware - so under
# LocMemCache they fail (or silently under-protect, for idempotency)
# whenever the two requests land on different workers, which in practice is
# most of the time. DatabaseCache reuses the same Postgres connection every
# other part of the app already depends on being reliable, instead of adding
# Redis/Memcached as a new service to install and keep running. Needs the
# cache table created once via `manage.py createcachetable` - not a model,
# so not a normal migration.
if 'test' in sys.argv:
    # `manage.py test` builds a fresh test database from migrations only -
    # nothing runs `createcachetable` against it, so DatabaseCache would
    # fail every cache.set()/get() with "no such table". A single test
    # process has no cross-worker visibility problem to begin with, so
    # LocMemCache is both correct and the simpler choice here.
    CACHES = {'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}}
else:
    CACHES = {
        'default': {
            'BACKEND': 'django.core.cache.backends.db.DatabaseCache',
            'LOCATION': 'django_cache_table',
        }
    }

# Tenant Configuration
TENANT_MODEL = "core.SchoolTenant"
TENANT_DOMAIN_MODEL = "core.Domain"
TENANT_SUBFOLDER_PREFIX = "schools"
SHOW_PUBLIC_IF_NO_TENANT_FOUND = True
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# Authentication
AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
    },
]

AUTH_USER_MODEL = 'users.User'

# REST Framework
REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': [
        'device_fleet.authentication.DeviceTokenAuthentication',
        'users.authentication.BranchAwareJWTAuthentication',
        'rest_framework.authentication.SessionAuthentication',
    ],
    'DEFAULT_PERMISSION_CLASSES': [
        'rest_framework.permissions.IsAuthenticated',
    ],
    'DEFAULT_PAGINATION_CLASS': 'rest_framework.pagination.PageNumberPagination',
    'PAGE_SIZE': 20,
    'DEFAULT_FILTER_BACKENDS': ['django_filters.rest_framework.DjangoFilterBackend'],
    'DEFAULT_THROTTLE_RATES': {
        # Shared by login/register/create-school/password-reset (see
        # users.views.AuthRateThrottle) - per-IP, not global.
        'auth': '20/minute',
        # create-school is public, needs no verified email/phone yet, and
        # hands out 50 free activation credits per call - 20/minute (the
        # shared 'auth' rate) is far too generous for that; this applies on
        # top of it (see users.views.CreateSchoolRateThrottle).
        'create_school': '10/hour',
    },
    'DEFAULT_SCHEMA_CLASS': 'drf_spectacular.openapi.AutoSchema',
}

# OpenAPI schema (drf-spectacular) - served at /api/schema/, browsable at
# /api/docs/ (Swagger) and /api/redoc/ (Redoc). drf_spectacular's own
# default for these views is AllowAny regardless of DEFAULT_PERMISSION_CLASSES
# above (confirmed: leaving SERVE_PERMISSIONS unset actually serves the
# schema to an anonymous request) - SERVE_PERMISSIONS overrides that back to
# IsAuthenticated, since this is an internal multi-tenant platform, not a
# public developer API. Sign in once in the browser tab and the UI's own
# "Try it out" calls (and just viewing the schema) work with that session.
SPECTACULAR_SETTINGS = {
    'TITLE': 'SchoolDom API',
    'DESCRIPTION': (
        'REST API for the SchoolDom school management platform - admin, teacher, '
        'student and parent dashboards, finance, attendance, exams, HR, the device '
        'fleet (kiosks/scanners), and the AI Secretary assistant. Generated directly '
        'from the live views/serializers, so it reflects exactly what is deployed.'
    ),
    'VERSION': '1.0.0',
    'SERVE_INCLUDE_SCHEMA': False,
    'SERVE_PERMISSIONS': ['rest_framework.permissions.IsAuthenticated'],
    # Most views here are plain function-based @api_view endpoints that parse
    # request.data by hand rather than through a serializer - drf-spectacular
    # can only introspect what it can see, so those show up with a generic/
    # thin request body in the generated schema instead of a fully typed one.
    # That is a limitation of auto-generation from this codebase's existing
    # view style, not a sign anything is misconfigured.
    'COMPONENT_SPLIT_REQUEST': True,
    'SORT_OPERATIONS': False,
}

# JWT Settings
SIMPLE_JWT = {
    'ACCESS_TOKEN_LIFETIME': timedelta(hours=1),
    'REFRESH_TOKEN_LIFETIME': timedelta(days=7),
    'ROTATE_REFRESH_TOKENS': True,
    'BLACKLIST_AFTER_ROTATION': False,  # Allow old tokens briefly to prevent race conditions
    'USERNAME_FIELD': 'email',
}

# Admin-side accounts (school admin, principal, proprietor, accountant, super
# admin) get a longer access token than everyone else (ACCESS_TOKEN_LIFETIME
# above), two hours by default. The web and mobile apps refresh silently, but
# the super-admin desktop panel signs out the moment its access token expires,
# so this is how long an admin stays signed in there. Applied in
# users.views.apply_access_lifetime, on login and again on every refresh.
ADMIN_ACCESS_TOKEN_LIFETIME = timedelta(minutes=env_int('ADMIN_ACCESS_TOKEN_MINUTES', 120))

# Email
# OTP codes are sent only to the recipient email. Configure these env vars with
# your school's SMTP provider before using admin OTP verification.
EMAIL_BACKEND = os.environ.get(
    'EMAIL_BACKEND',
    'django.core.mail.backends.smtp.EmailBackend',
)
DEFAULT_FROM_EMAIL = os.environ.get('DEFAULT_FROM_EMAIL', 'SchoolDom <noreply@schooldom.local>')
INAPPROPRIATE_QUESTION_REPORT_EMAIL = os.environ.get('INAPPROPRIATE_QUESTION_REPORT_EMAIL', '')
EMAIL_HOST = os.environ.get('EMAIL_HOST', 'localhost')
EMAIL_PORT = int(os.environ.get('EMAIL_PORT', '25'))
EMAIL_HOST_USER = os.environ.get('EMAIL_HOST_USER', '')
EMAIL_HOST_PASSWORD = os.environ.get('EMAIL_HOST_PASSWORD', '')
EMAIL_USE_TLS = env_bool('EMAIL_USE_TLS', False)
EMAIL_USE_SSL = env_bool('EMAIL_USE_SSL', False)
EMAIL_TIMEOUT = env_int('EMAIL_TIMEOUT', 10)

# Anymail (HTTP-API email, e.g. Resend) - used instead of raw SMTP when
# EMAIL_BACKEND is set to an anymail backend. Some VPS providers block
# outbound SMTP ports (25/465/587) by default; HTTP-API sending goes over
# 443, same as everything else, so it isn't affected by that.
ANYMAIL = {
    'RESEND_API_KEY': os.environ.get('RESEND_API_KEY', ''),
}

# mail_inbox: SchoolDom's own company mailboxes (support@, and more later),
# pulled in via IMAP by `manage.py poll_mail_accounts` rather than only being
# reachable through the mailbox provider's own webmail. Credentials stay in
# env vars, never the DB (same convention as every other provider credential
# here). The first account reuses EMAIL_HOST_USER/PASSWORD as its IMAP
# login - those two vars now just mean "the support mailbox credentials"
# rather than outbound SMTP creds, since outbound sending goes through
# Resend (see ANYMAIL/EMAIL_BACKEND above) and no longer shares a mailbox
# with IMAP. To add another mailbox later, append another dict with its own
# address/password env var.
MAIL_INBOX_IMAP_HOST = os.environ.get('MAIL_INBOX_IMAP_HOST', 'imap.zoho.com')
MAIL_INBOX_IMAP_PORT = env_int('MAIL_INBOX_IMAP_PORT', 993)
MAIL_INBOX_ACCOUNTS = [
    {
        'label': 'support',
        'address': EMAIL_HOST_USER,
        'password': EMAIL_HOST_PASSWORD,
        'imap_host': MAIL_INBOX_IMAP_HOST,
        'imap_port': MAIL_INBOX_IMAP_PORT,
    },
]
# Forward mail received by Resend (support@/enquiry@/billing@schooldom.academy)
# to a personal mailbox. Resend webhook -> /api/mail-inbox/resend-webhook/.
# RESEND_WEBHOOK_SECRET is the webhook's "whsec_..." signing secret; blank
# rejects every webhook. MAIL_FORWARD_TO is comma-separated; blank forwards
# nothing. MAIL_FORWARD_FROM must be on a domain verified in Resend.
RESEND_WEBHOOK_SECRET = os.environ.get('RESEND_WEBHOOK_SECRET', '')
# Full-access Resend key, used only by the forwarder (reading received mail is
# refused for a send-only key). Blank falls back to RESEND_API_KEY.
RESEND_FORWARD_API_KEY = os.environ.get('RESEND_FORWARD_API_KEY', '')
MAIL_FORWARD_TO = os.environ.get('MAIL_FORWARD_TO', '')
MAIL_FORWARD_FROM = os.environ.get('MAIL_FORWARD_FROM', '')
OTP_EMAIL_TOKEN_VALIDITY = int(os.environ.get('OTP_EMAIL_TOKEN_VALIDITY', '600'))
OTP_EMAIL_THROTTLE_FACTOR = int(os.environ.get('OTP_EMAIL_THROTTLE_FACTOR', '1'))

# CBT Admin App auto-update (see exams.exam_views.cbt_app_version). The
# SchoolDom Admin Sync Win7 desktop app checks GET /api/exams/cbt/version/ on
# every launch and offers to download+install when 'version' is newer than
# the installed one. 'version' and 'file_size_bytes' are NOT set here - the
# view reads them straight from the actual shipped installer
# (apps.app.views.admin_app_version/admin_app_installer_path), so they can
# never silently fall behind what's really been published again (0.2.12
# stayed configured here through two real releases, so neither 0.3.0 nor
# 0.3.1 ever prompted anyone to update). Update the *_NOTES/*_DATE/
# *_MANDATORY env vars (or just edit the defaults below) whenever you
# publish a new installer and want admins to see what changed.
CBT_ADMIN_APP_VERSION = {
    "release_notes": os.environ.get(
        "CBT_ADMIN_APP_RELEASE_NOTES",
        "- Fixed exam login: the class-based exam visibility rollout "
        "(0.3.0) sent an exam's class in a different format than a "
        "student's own class, so no exam was visible to any student - "
        "fixed, and the Class field on Create/Edit Exam is now a dropdown "
        "instead of free text, so this can't happen from a typo again\n"
        "- Several screens (Connecting, Connection Problem, Settings, Exam "
        "Login) now center their content on larger or maximized windows "
        "instead of staying pinned in the top-left corner\n"
        "- Carries forward 0.3.0's move to class-based exam visibility and "
        "removal of the per-exam LAN PIN from student login.",
    ),
    "release_date": os.environ.get("CBT_ADMIN_APP_RELEASE_DATE", "2026-10-25"),
    # Served straight from this server's own git-tracked installer folder
    # (schooldom-cbt-win7/release/) rather than a GitHub Release asset -
    # admin_app_installer_path() always resolves to the highest version
    # present there, so this URL stays correct across releases with no
    # per-version edits needed here.
    "download_url": os.environ.get(
        "CBT_ADMIN_APP_DOWNLOAD_URL",
        "https://schooldom.academy/app/download/admin/",
    ),
    "is_mandatory": env_bool("CBT_ADMIN_APP_UPDATE_MANDATORY", False),
}
ADMIN_OTP_ENABLED = env_bool('ADMIN_OTP_ENABLED', False)
ADMIN_OTP_EMAIL_FAILURE_CONSOLE_FALLBACK = env_bool(
    'ADMIN_OTP_EMAIL_FAILURE_CONSOLE_FALLBACK',
    DEBUG,
)
ADMIN_OTP_DEBUG_CODE_ENABLED = env_bool('ADMIN_OTP_DEBUG_CODE_ENABLED', False)

# Payments
PAYMENT_PROVIDER = os.getenv('PAYMENT_PROVIDER', 'flutterwave').strip().lower()

# Flutterwave
FLUTTERWAVE_TEST_MODE = env_bool('FLUTTERWAVE_TEST_MODE', False)

if FLUTTERWAVE_TEST_MODE:
    FLUTTERWAVE_SECRET_KEY = os.getenv('FLUTTERWAVE_SECRET_KEY_TEST') or os.getenv('FLUTTERWAVE_SECRET_KEY')
    FLUTTERWAVE_PUBLIC_KEY = os.getenv('FLUTTERWAVE_PUBLIC_KEY_TEST') or os.getenv('FLUTTERWAVE_PUBLIC_KEY')
else:
    FLUTTERWAVE_SECRET_KEY = os.getenv('FLUTTERWAVE_SECRET_KEY_LIVE') or os.getenv('FLUTTERWAVE_SECRET_KEY')
    FLUTTERWAVE_PUBLIC_KEY = os.getenv('FLUTTERWAVE_PUBLIC_KEY_LIVE') or os.getenv('FLUTTERWAVE_PUBLIC_KEY')

FLUTTERWAVE_BASE_URL = os.getenv('FLUTTERWAVE_BASE_URL', 'https://developersandbox-api.flutterwave.com')
FLUTTERWAVE_CALLBACK_URL = os.getenv('FLUTTERWAVE_CALLBACK_URL', '')
FLUTTERWAVE_WEBHOOK_SECRET_HASH = os.getenv('FLUTTERWAVE_WEBHOOK_SECRET_HASH', '')
FLUTTERWAVE_AUTO_SETTLE_SCHOOL_FEES = env_bool('FLUTTERWAVE_AUTO_SETTLE_SCHOOL_FEES', True)
FLUTTERWAVE_CUSTOMER_ENDPOINT = os.getenv('FLUTTERWAVE_CUSTOMER_ENDPOINT', '/customers')
FLUTTERWAVE_VIRTUAL_ACCOUNT_ENDPOINT = os.getenv('FLUTTERWAVE_VIRTUAL_ACCOUNT_ENDPOINT', '/virtual-accounts')
FLUTTERWAVE_REQUEST_TIMEOUT = env_int('FLUTTERWAVE_REQUEST_TIMEOUT', 25)
FLUTTERWAVE_SCENARIO_KEY = os.getenv('FLUTTERWAVE_SCENARIO_KEY', '')

# Paystack
PAYSTACK_TEST_MODE = env_bool('PAYSTACK_TEST_MODE', False)

if PAYSTACK_TEST_MODE:
    PAYSTACK_SECRET_KEY = os.getenv('PAYSTACK_SECRET_KEY_TEST') or os.getenv('PAYSTACK_SECRET_KEY', '')
    PAYSTACK_PUBLIC_KEY = os.getenv('PAYSTACK_PUBLIC_KEY_TEST') or os.getenv('PAYSTACK_PUBLIC_KEY', '')
else:
    PAYSTACK_SECRET_KEY = os.getenv('PAYSTACK_SECRET_KEY_LIVE') or os.getenv('PAYSTACK_SECRET_KEY', '')
    PAYSTACK_PUBLIC_KEY = os.getenv('PAYSTACK_PUBLIC_KEY_LIVE') or os.getenv('PAYSTACK_PUBLIC_KEY', '')

PAYSTACK_BASE_URL = os.getenv('PAYSTACK_BASE_URL', 'https://api.paystack.co')
PAYSTACK_CALLBACK_URL = os.getenv('PAYSTACK_CALLBACK_URL', '')
PAYSTACK_SCHOOLDOM_SUBACCOUNT = os.getenv('PAYSTACK_SCHOOLDOM_SUBACCOUNT', '')

# Kuda
KUDA_BASE_URL = os.getenv('KUDA_BASE_URL', '').rstrip('/')
KUDA_API_KEY = os.getenv('KUDA_API_KEY', '')
KUDA_CLIENT_ID = os.getenv('KUDA_CLIENT_ID', '')
KUDA_CLIENT_SECRET = os.getenv('KUDA_CLIENT_SECRET', '')
KUDA_WEBHOOK_SECRET = os.getenv('KUDA_WEBHOOK_SECRET', '')
KUDA_TRANSFER_ENDPOINT = os.getenv('KUDA_TRANSFER_ENDPOINT', '/transfers')
KUDA_TRANSACTION_VERIFY_ENDPOINT = os.getenv('KUDA_TRANSACTION_VERIFY_ENDPOINT', '/transactions/{reference}')
KUDA_VIRTUAL_ACCOUNT_ENDPOINT = os.getenv('KUDA_VIRTUAL_ACCOUNT_ENDPOINT', '/virtual-accounts')
KUDA_COLLECTION_ACCOUNT_NUMBER = os.getenv('KUDA_COLLECTION_ACCOUNT_NUMBER', '')
KUDA_COLLECTION_ACCOUNT_NAME = os.getenv('KUDA_COLLECTION_ACCOUNT_NAME', 'SchoolDom')
KUDA_COLLECTION_BANK_NAME = os.getenv('KUDA_COLLECTION_BANK_NAME', 'Kuda Microfinance Bank')
KUDA_REQUEST_TIMEOUT = env_int('KUDA_REQUEST_TIMEOUT', 25)
WHATSAPP_BUSINESS_PHONE_NUMBER_ID = os.getenv('WHATSAPP_BUSINESS_PHONE_NUMBER_ID', '1765487408026869')
WHATSAPP_BUSINESS_ACCESS_TOKEN = os.getenv('WHATSAPP_BUSINESS_ACCESS_TOKEN', '')
WHATSAPP_BUSINESS_VERIFY_TOKEN = os.getenv('WHATSAPP_BUSINESS_VERIFY_TOKEN', '')
WHATSAPP_BUSINESS_APP_SECRET = os.getenv('WHATSAPP_BUSINESS_APP_SECRET', '')
# Bahasha WhatsApp (https://developers.bahasha.app). When BAHASHA_API_KEY and
# BAHASHA_PHONE_NUMBER_ID are both set, send_whatsapp_message uses it instead
# of Termii. Use a bh_test_ key for the sandbox (simulated sends, no webhooks).
BAHASHA_API_KEY = os.getenv('BAHASHA_API_KEY', '')
BAHASHA_API_BASE = os.getenv('BAHASHA_API_BASE', 'https://api.bahasha.app')
BAHASHA_PHONE_NUMBER_ID = os.getenv('BAHASHA_PHONE_NUMBER_ID', '')
# Approved quick-reply menu template (buttons: Fee balance / Attendance / Results).
# Blank = send the plain-text menu instead.
BAHASHA_MENU_TEMPLATE = os.getenv('BAHASHA_MENU_TEMPLATE', '')
BAHASHA_MENU_TEMPLATE_LANGUAGE = os.getenv('BAHASHA_MENU_TEMPLATE_LANGUAGE', 'en_US')
# WhatsApp assistant: answers a recognised parent's free-text question through
# OpenRouter (needs OPENROUTER_API_KEY; independent of AI_PROVIDER). Off by default.
WHATSAPP_AI_ENABLED = os.getenv('WHATSAPP_AI_ENABLED', 'false').lower() == 'true'
WHATSAPP_AI_MODEL = os.getenv('WHATSAPP_AI_MODEL', '')  # blank = OPENROUTER_DEFAULT_MODEL
WHATSAPP_AI_HOURLY_LIMIT = int(os.getenv('WHATSAPP_AI_HOURLY_LIMIT', '10'))
# Also send each report card as a PDF document after the results reply. Off by
# default: it needs headless Chromium on the server and /r/<code>.pdf publicly
# reachable over HTTPS (Bahasha fetches the file from that URL).
WHATSAPP_REPORT_CARD_PDF = os.getenv('WHATSAPP_REPORT_CARD_PDF', 'false').lower() == 'true'
# Name of the body variable holding the school name in the menu template (blank = none).
BAHASHA_MENU_TEMPLATE_SCHOOL_PARAM = os.getenv('BAHASHA_MENU_TEMPLATE_SCHOOL_PARAM', '')
# Guardian "hasn't been seen at school" nudge SMS (users.app_views.
# send_automatic_inactivity_follow_up_sms) - on by default. Set to 'false'
# during a school break so the whole-term absence doesn't text every
# guardian; flip back to 'true' (or unset) when schools resume.
INACTIVITY_FOLLOW_UP_SMS_ENABLED = os.getenv('INACTIVITY_FOLLOW_UP_SMS_ENABLED', 'true').lower() == 'true'
# Approved template for the daily WhatsApp attendance report (core.tasks.
# send_daily_attendance_report) - a business-initiated message sent on a
# schedule, so it always needs a template regardless of whether the admin's
# 24-hour window happens to be open. One body variable carries the whole
# report text, so the report's own formatting can keep changing without ever
# needing re-approval from Meta. Blank = send as plain free-form text instead
# (only reaches an admin whose window is currently open).
# How the daily attendance report reaches admins: "sms" (default; WhatsApp
# needs an approved template) or "whatsapp".
DAILY_ATTENDANCE_REPORT_CHANNEL = os.getenv('DAILY_ATTENDANCE_REPORT_CHANNEL', 'sms')
BAHASHA_DAILY_REPORT_TEMPLATE = os.getenv('BAHASHA_DAILY_REPORT_TEMPLATE', '')
BAHASHA_DAILY_REPORT_TEMPLATE_LANGUAGE = os.getenv('BAHASHA_DAILY_REPORT_TEMPLATE_LANGUAGE', 'en_US')
BAHASHA_WEBHOOK_VERIFY_TOKEN = os.getenv('BAHASHA_WEBHOOK_VERIFY_TOKEN', '')
# Bahasha documents no webhook signature, so this shared secret (sent as
# ?token= on the registered webhook URL) is the only authenticity gate.
BAHASHA_WEBHOOK_SECRET = os.getenv('BAHASHA_WEBHOOK_SECRET', '')
SCHOOLDOM_BANK_WEBHOOK_SECRET = os.getenv('SCHOOLDOM_BANK_WEBHOOK_SECRET', '')
SCHOOLDOM_PAY_BASE_URL = os.getenv('SCHOOLDOM_PAY_BASE_URL', 'https://pay.schoolom.ng')

# KudiSMS bulk SMS configuration. Schools may also set a Custom SMSConfiguration
# in admin; that tenant-level configuration takes priority over these defaults.
KUDISMS_TOKEN = os.getenv('KUDISMS_TOKEN', '')
KUDISMS_SENDER_ID = os.getenv('KUDISMS_SENDER_ID', 'XCEL')
KUDISMS_GATEWAY = os.getenv('KUDISMS_GATEWAY', '2')

# Sendchamp (SMS only — WhatsApp is handled by Twilio)
SENDCHAMP_API_KEY = os.getenv('SENDCHAMP_API_KEY', '')
SENDCHAMP_SENDER_ID = os.getenv('SENDCHAMP_SENDER_ID', 'Sendchamp')
SENDCHAMP_ROUTE = os.getenv('SENDCHAMP_ROUTE', 'dnd')

# Termii (WhatsApp)
TERMII_API_KEY = os.getenv('TERMII_API_KEY', '')
TERMII_WHATSAPP_FROM = os.getenv('TERMII_WHATSAPP_FROM', '')
TERMII_BASE_URL = os.getenv('TERMII_BASE_URL', 'https://api.ng.termii.com')

# eBulkSMS - the fallback for payment receipts, fee reminders, bulk messages
# and Kids Monitor alerts (see SMS_PROVIDER below) when SMS_PROVIDER is set
# back to 'ebulksms'.
EBULKSMS_USERNAME = os.getenv('EBULKSMS_USERNAME', '')
EBULKSMS_APIKEY = os.getenv('EBULKSMS_APIKEY', '')

# KudiSMS - SchoolGate product only (rfid_attendance app's gate clock-in/out
# SMS, on-demand fee reminder, and weekly digest). Docs:
# https://documenter.getpostman.com/view/44181644/2sB2cd3HUd
KUDISMS_API_KEY = os.getenv('KUDISMS_API_KEY', '')
# Which KudiSMS endpoint SchoolGate's SMS is sent to first: 'corporate'
# (POST /api/corporate, for an approved *corporate* sender ID) or 'bulk'
# (POST /api/sms, for an approved *promotional* one). A sender ID is approved for
# one type only, so the wrong endpoint reports it as error 106 "sender ID does
# not exist". If the first is rejected with 106 the other is tried once.
KUDISMS_ROUTE = os.getenv('KUDISMS_ROUTE', 'corporate')
# The sender name SchoolGate's texts (gate clock-in/out, fee reminder, weekly
# digest) arrive under. It has to be approved on KudiSMS as a sender ID of the
# type the route above accepts (a corporate one for 'corporate'): to show
# "SchoolDom" instead, get that name approved there first, then set
# SCHOOLGATE_SMS_SENDER=SchoolDom in the environment and restart. At most 11
# characters. Other texts (receipts etc.) go via eBulkSMS as "SchoolDom".
SCHOOLGATE_SMS_SENDER = os.getenv('SCHOOLGATE_SMS_SENDER', 'XCEL')

# Which provider SchoolGate's own SMS (gate clock-in/out, on-demand fee
# reminder, weekly digest) goes out through - 'kudisms' with the "XCEL" sender
# ID. It was temporarily forced to 'ebulksms' while KudiSMS had not yet
# approved that sender ID (it silently rejected every SchoolGate SMS); set
# SCHOOLGATE_SMS_PROVIDER=ebulksms in the environment to fall back again
# without a code change. Needs KUDISMS_API_KEY - without it every SchoolGate
# SMS is skipped (see finance.services.send_kudisms).
SCHOOLGATE_SMS_PROVIDER = os.getenv('SCHOOLGATE_SMS_PROVIDER', 'kudisms')

# Which provider every OTHER SMS in the platform (payment receipts, fee
# reminders, bulk messages, broadsheets, Kids Monitor alerts) goes out
# through - see finance.services.send_wallet_sms and
# users.app_views._send_attendance_sms_batch's Kids Monitor call site. Sent
# as SCHOOLGATE_SMS_SENDER ("XCEL"), the same identity as SchoolGate's own
# SMS - "SchoolDom" is not an approved KudiSMS sender ID and would be
# rejected with error 106. Set SMS_PROVIDER=ebulksms to fall back to
# eBulkSMS's "SchoolDom" sender without a code change.
SMS_PROVIDER = os.getenv('SMS_PROVIDER', 'kudisms')

if PAYMENT_PROVIDER == 'flutterwave' and not FLUTTERWAVE_SECRET_KEY:
    missing = [
        name for name, value in (
            ('FLUTTERWAVE_SECRET_KEY', FLUTTERWAVE_SECRET_KEY),
        )
        if not value
    ]
    raise ValueError(f"Missing required Flutterwave env vars: {', '.join(missing)}")
FLUTTERWAVE_PUBLIC_KEY = FLUTTERWAVE_PUBLIC_KEY or ''

# CORS Settings
# Wide open only in local development (DEBUG=True), so phones/other devices on
# the LAN and arbitrary dev ports can reach the API without friction.
# Production (DEBUG=False) relies solely on the explicit CORS_ALLOWED_ORIGINS
# allowlist below - it was previously bypassed by this being unconditionally
# True, which let any origin make credentialed cross-origin requests.
CORS_ALLOW_ALL_ORIGINS = DEBUG
CORS_ALLOW_CREDENTIALS = True
# This allowlist used to be dead code (CORS_ALLOW_ALL_ORIGINS was always True,
# so it never mattered what was in here) - now that it's live in production,
# its *default* must not include the local dev origins below, or a VPS whose
# .env doesn't set CORS_ALLOWED_ORIGINS explicitly would trust localhost.
CORS_ALLOWED_ORIGINS = env_list(
    'CORS_ALLOWED_ORIGINS',
    "http://localhost:5173,http://127.0.0.1:5173,https://schooldom.academy" if DEBUG
    else "https://schooldom.academy"
)

# File Uploads
MEDIA_URL = '/media/'
MEDIA_ROOT = BASE_DIR / 'media'

STATIC_URL = 'static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'
STATICFILES_DIRS = [BASE_DIR / 'backend' / 'config' / 'static']

# Internationalization
LANGUAGE_CODE = 'en-us'
# The school platform's users are in Nigeria (WAT, UTC+1). Everything is
# still stored internally as UTC-aware (USE_TZ=True); this only controls
# what timezone.localtime() converts to for display (SMS text, admin,
# templates) - was wrongly 'UTC', showing every local time exactly 1 hour
# behind actual Nigerian wall-clock time (e.g. gate attendance SMS).
TIME_ZONE = 'Africa/Lagos'
USE_I18N = True
USE_TZ = True

# Custom settings
MAX_UPLOAD_SIZE = env_int('MAX_UPLOAD_SIZE', 52428800)  # 50MB
DATA_UPLOAD_MAX_MEMORY_SIZE = MAX_UPLOAD_SIZE
FILE_UPLOAD_MAX_MEMORY_SIZE = env_int('FILE_UPLOAD_MAX_MEMORY_SIZE', 2621440)
OFFLINE_EXAM_EXPIRY_DAYS = 30
FRONTEND_BASE_URL = os.getenv('FRONTEND_BASE_URL', 'https://schooldom.academy')
FRONTEND_DEV_PORT = os.getenv('FRONTEND_DEV_PORT', '5173')
NGROK_PUBLIC_URL = os.getenv('NGROK_PUBLIC_URL', '')

# core.background runs short best-effort jobs (payment receipts, parent virtual
# accounts) on in-process threads instead of Celery. Off only under the test
# runner, where work runs inline so it can see the test's uncommitted rows.
BACKGROUND_TASKS_ASYNC = env_bool('BACKGROUND_TASKS_ASYNC', 'test' not in sys.argv)

# Celery / Redis
CELERY_BROKER_URL = os.getenv('CELERY_BROKER_URL', 'redis://localhost:6379/0')
CELERY_RESULT_BACKEND = os.getenv('CELERY_RESULT_BACKEND', CELERY_BROKER_URL)
CELERY_TIMEZONE = TIME_ZONE
CELERY_TASK_TRACK_STARTED = True
CELERY_TASK_TIME_LIMIT = env_int('CELERY_TASK_TIME_LIMIT', 30 * 60)
CELERY_BEAT_SCHEDULE = {
    'schooldom-daily-fee-settlement': {
        'task': 'fee_collections.tasks.run_collection_settlement_cycle',
        'schedule': 60 * 60 * 24,
    },
    'schooldom-daily-license-expiry-sweep': {
        'task': 'licensing.tasks.sweep_expired_licenses',
        'schedule': 60 * 60 * 24,
    },
    'schooldom-daily-term-advance-sweep': {
        'task': 'academic.tasks.advance_terms',
        'schedule': 60 * 60 * 24,
    },
}

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "simple": {
            "format": "[{levelname}] {name}: {message}",
            "style": "{",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "simple",
        },
    },
    "loggers": {
        "finance": {
            "handlers": ["console"],
            "level": "INFO",
            "propagate": False,
        },
        "django": {
            "handlers": ["console"],
            "level": "WARNING",
            "propagate": False,
        },
    },
}
