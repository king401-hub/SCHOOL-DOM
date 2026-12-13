import hashlib
import json
import time

from django.core.cache import cache
from django.http import JsonResponse

from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.tokens import AccessToken

IDEMPOTENCY_TTL = 10  # seconds — window in which identical requests are deduplicated
SKIP_METHODS = {"GET", "HEAD", "OPTIONS"}
SKIP_PREFIXES = ("/admin/", "/static/", "/media/")

# Endpoints that record a real-world event rather than create a resource. Here a
# repeated identical request is a *distinct* event, not a double-submit: a gate
# scanner sends byte-identical bodies for a student's arrival and departure, so
# replaying the first response would swallow the clock-out entirely and report
# the arrival back a second time.
SKIP_PATHS = frozenset(
    {
        "/api/app/id-cards/scan-attendance/",
        "/api/app/attendance/teacher-mark/",
        "/api/app/attendance/student-qr-mark/",
        "/api/app/attendance/mark/",
        # Checks a spreadsheet and saves nothing. Its answer depends on who is
        # already in the school, so replaying an earlier answer would show a
        # class list as importable right after it was imported.
        "/api/app/students/import/preview/",
        # The face-gate terminal's one device-facing poll/heartbeat/report
        # endpoint (facegate.urls' device_api/, cmd/ret-dispatched) - an
        # unattended device hits it with a byte-identical body every cycle
        # (it has no per-poll nonce to vary it with). checklive is the one
        # that actually matters for safety: it pops a one-shot admin command
        # (e.g. open the door) and clears the DB flag in the same request,
        # so a cached replay of that response within the TTL would tell the
        # device to fire the command again seconds later even though the
        # flag was already cleared - every other cmd/ret on this same path
        # would just see stale data for up to IDEMPOTENCY_TTL seconds, not
        # an actively wrong repeated action, but is skipped too since they
        # all share one URL.
        "/api/facegate/device_api/",
        # The FK-protocol terminals' endpoint. Same problem, and worse: the
        # routing (request_code, dev_id, trans_id) is in headers that are not
        # part of this fingerprint, so two terminals sending the same poll
        # body would be answered with each other's cached replies, and a
        # command queued a moment after a "no command" poll would stay hidden
        # until the TTL expired.
        "/api/facegate/fk/",
        # dev_portal's own bearer tokens (a developer's session token, or a
        # DeveloperApiKey) are not JWTs - _requester_fingerprint can't parse
        # them, so every caller here falls back to the same ("anon", None)
        # bucket regardless of which account/school is actually calling.
        # Two different schools posting the same-shaped body (e.g. the same
        # {"units": 100} SMS top-up, or two API keys created with the same
        # default label) within the TTL would otherwise be handed each
        # other's cached response - a genuine cross-tenant leak, not just a
        # replay-safety nuance.
        "/api/dev-portal/api-keys/",
        "/api/dev-portal/sms-wallet/purchase/",
        "/api/dev-portal/partner/devices/register/",
        "/api/dev-portal/partner/people/",
        "/api/dev-portal/partner/people/remove/",
    }
)

# Same reasoning, for endpoints whose path carries a record id. These are
# toggles: publishing a result, unpublishing it, then publishing again is three
# distinct decisions, and the third has a byte-identical body to the first. With
# it cached the admin gets the first response back and the result silently stays
# unpublished.
SKIP_SUFFIXES = (
    "/publish-result/",
    "/unpublish-result/",
)


# A request body this large is a file upload, not a double-submitted form.
# `request.body` reads the WHOLE body into memory - and once it exceeds
# DATA_UPLOAD_MAX_MEMORY_SIZE Django raises RequestDataTooBig, which the user
# sees as a bare "Bad Request (400)" (an APK upload to the Control Panel hit
# exactly this) - so slicing it afterwards caps nothing. Such requests are
# passed straight through without being read.
MAX_FINGERPRINT_BODY = 1024 * 1024  # 1 MB


def _too_big_to_fingerprint(request):
    try:
        return int(request.META.get("CONTENT_LENGTH") or 0) > MAX_FINGERPRINT_BODY
    except (TypeError, ValueError):
        return False


def _requester_fingerprint(request):
    """(user_id, active_tenant) for the request's own JWT, read directly
    from the Authorization header - at this point in the middleware chain
    (before DRF's own authentication runs inside the view) request.user is
    still Django's session-based lazy user, which is anonymous for every
    bearer-token API call this app actually makes, so it can't tell two
    different signed-in admins (or two branches of the same admin) apart.
    Falls back to ("anon", None) for anything that isn't a valid access
    token - never raises, since this is only ever used for cache-key
    uniqueness, not authorization."""
    header = request.META.get("HTTP_AUTHORIZATION", "")
    if not header.startswith("Bearer "):
        return "anon", None
    try:
        token = AccessToken(header[len("Bearer "):])
    except TokenError:
        return "anon", None
    return token.get("user_id", "anon"), token.get("active_tenant")


def _fingerprint(request):
    user_id, active_tenant = _requester_fingerprint(request)
    body = request.body[:4096]  # only the first 4 KB is hashed (the caller has ruled out huge bodies)
    # active_tenant is included so a branch-switching admin posting the same
    # body to the same path from two different branches within the TTL gets
    # each branch's own response, never the other branch's cached one.
    raw = f"{user_id}:{active_tenant}:{request.method}:{request.path}:{body!r}"
    return "idem:" + hashlib.sha256(raw.encode()).hexdigest()


class IdempotencyMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.method in SKIP_METHODS:
            return self.get_response(request)
        if any(request.path.startswith(p) for p in SKIP_PREFIXES):
            return self.get_response(request)
        if request.path in SKIP_PATHS:
            return self.get_response(request)
        if request.path.endswith(SKIP_SUFFIXES):
            return self.get_response(request)
        if _too_big_to_fingerprint(request):
            return self.get_response(request)

        key = _fingerprint(request)
        cached = cache.get(key)

        if cached is not None:
            return JsonResponse(cached["data"], status=cached["status"], safe=False)

        response = self.get_response(request)

        # Only cache successful mutation responses with JSON bodies
        if 200 <= response.status_code < 300:
            try:
                data = json.loads(response.content)
                cache.set(key, {"data": data, "status": response.status_code}, IDEMPOTENCY_TTL)
            except (ValueError, AttributeError):
                pass

        return response
