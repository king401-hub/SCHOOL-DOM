"""Service helpers for wallet operations and Flutterwave integration."""
from decimal import Decimal
from datetime import date, timedelta
from typing import Optional
import uuid
import re
import logging
from urllib.parse import quote

logger = logging.getLogger(__name__)

import requests
from dateutil.relativedelta import relativedelta
from django.conf import settings
from django.db import OperationalError, ProgrammingError
from django.db import transaction
from django.db.models import Count, F, Q, Sum
from django.utils import timezone

from core.background import run_in_background as _run_in_background
from core.background import run_in_background_later as _run_in_background_later
from finance.models import (
    ActivationCreditPool,
    ActivationCreditTransaction,
    AdminWallet,
    BankLink,
    BankPayment,
    Bill,
    BillItem,
    ClassFee,
    DocumentGenerationCreditTransaction,
    ExpenseRecord,
    FeeAllocation,
    FinanceLedgerLog,
    OneTimeBillingCharge,
    ParentVirtualAccount,
    PaymentReceiptLink,
    RecurringBillingPlan,
    SchoolFee,
    SmsBundle,
    SmsMessageLog,
    SmsWallet,
    SmsWalletTransaction,
    StudentActivationCredit,
    StudentBillingSubscription,
    StudentOneTimeChargeApplication,
    StudentPaymentReference,
    Transaction,
    Wallet,
)


K12_ACTIVATION_CREDIT_PRICE = Decimal("500.00")
NON_K12_ACTIVATION_CREDIT_PRICE = Decimal("200.00")
ACTIVATION_CREDIT_PRICE = NON_K12_ACTIVATION_CREDIT_PRICE
ACTIVATION_CREDIT_BONUS_INTERVAL = 100
ACTIVATION_CREDIT_BONUS_AMOUNT = 10
K12_TOKEN_DURATION_MONTHS = 3
K12_TOKEN_DURATION_DAYS = 15
NON_K12_TOKEN_DURATION_MONTHS = 1
NON_K12_TOKEN_DURATION_DAYS = 0
SCHOOLDOM_PAY_BASE_URL = "https://pay.schoolom.ng"
DEFAULT_BANK_LINK_TEMPLATES = {
    "gtbank": "gtbank://pay?account={{account_number}}&amount={{amount}}&narration={{narration}}",
    "guaranty trust bank": "gtbank://pay?account={{account_number}}&amount={{amount}}&narration={{narration}}",
    "zenith": "zenith://transfer?to={{account_number}}&amt={{amount}}&desc={{student_name}}",
    "zenith bank": "zenith://transfer?to={{account_number}}&amt={{amount}}&desc={{student_name}}",
    "uba": "uba://payment?acct={{account_number}}&amt={{amount}}&ref={{student_ref}}",
    "united bank for africa": "uba://payment?acct={{account_number}}&amt={{amount}}&ref={{student_ref}}",
    "access": "access://transfer?to={{account_number}}&amt={{amount}}&ref={{student_ref}}",
    "access bank": "access://transfer?to={{account_number}}&amt={{amount}}&ref={{student_ref}}",
    "firstbank": "firstbank://transfer?account={{account_number}}&amount={{amount}}&narration={{narration}}",
    "first bank": "firstbank://transfer?account={{account_number}}&amount={{amount}}&narration={{narration}}",
}


def _as_decimal(value: object) -> Decimal:
    try:
        return Decimal(str(value)).quantize(Decimal("0.01"))
    except Exception:
        raise ValueError("Amount must be a number with up to two decimal places.")


def _digits(value: object) -> str:
    return re.sub(r"\D+", "", str(value or ""))


def normalize_phone_number(value: object) -> str:
    digits = _digits(value)
    if digits.startswith("00"):
        digits = digits[2:]
    if len(digits) == 11 and digits.startswith("0"):
        return "234" + digits[1:]
    if len(digits) == 10:
        return "234" + digits
    # A guardian phone typed as "0801..." into a field that already had "+234"
    # prepended (or vice versa) stores as e.g. "2340801234567" (234 + a local
    # number that still has its leading 0) - 14 digits, always invalid, since
    # a real 234-prefixed MSISDN is exactly 13. Left alone, this used to pass
    # the "234" prefix check in send_ebulksms and get "sent" to a number that
    # was never a real subscriber - a silent non-delivery the caller has no
    # way to detect. Strip the stray 0 rather than reject it outright.
    if len(digits) == 14 and digits.startswith("2340"):
        return "234" + digits[4:]
    return digits


def _money_for_link(amount: Decimal) -> str:
    amount = _as_decimal(amount)
    if amount == amount.to_integral_value():
        return str(int(amount))
    return format(amount, "f")


def _format_naira(amount: Decimal) -> str:
    amount = _as_decimal(amount)
    return f"NGN {amount:,.2f}"


def generate_reference(prefix: str = "EDU") -> str:
    return f"{prefix}{uuid.uuid4().hex[:24]}".upper()


def activation_credit_bonus_for_purchase(credits: int) -> int:
    """Return free activation tokens earned for a paid token purchase."""
    credits = int(credits or 0)
    if credits <= 0:
        return 0
    return (credits // ACTIVATION_CREDIT_BONUS_INTERVAL) * ACTIVATION_CREDIT_BONUS_AMOUNT


def generate_student_payment_code(student_profile) -> str:
    student_code = "".join(ch for ch in (student_profile.student_id or student_profile.admission_number or "") if ch.isalnum()).upper()
    if not student_code:
        student_code = uuid.uuid4().hex[:6].upper()
    base = student_code[:24]
    code = base
    suffix = 1
    while StudentPaymentReference.objects.filter(code=code).exclude(student=student_profile).exists():
        suffix += 1
        suffix_text = str(suffix)
        code = f"{base[:24 - len(suffix_text)]}{suffix_text}"
    return code


def get_or_create_student_payment_reference(student_profile) -> StudentPaymentReference:
    reference, created = StudentPaymentReference.objects.get_or_create(
        student=student_profile,
        defaults={
            "tenant": getattr(student_profile.user, "tenant", None),
            "code": generate_student_payment_code(student_profile),
        },
    )
    if not created and not reference.tenant_id and getattr(student_profile.user, "tenant", None):
        reference.tenant = student_profile.user.tenant
        reference.save(update_fields=["tenant", "updated_at"])
    expected_code = generate_student_payment_code(student_profile)
    if not created and reference.code != expected_code:
        reference.code = expected_code
        reference.save(update_fields=["code", "updated_at"])
    return reference


def bulk_get_or_create_payment_references(students):
    """Batched equivalent of get_or_create_student_payment_reference for every
    student in `students`, including the "repair a stale tenant/code" check -
    one SELECT plus one bulk INSERT/UPDATE instead of several queries per
    student. Returns {student_id: StudentPaymentReference}."""
    students = list(students)
    if not students:
        return {}

    students_by_id = {student.id: student for student in students}
    student_ids = list(students_by_id.keys())
    existing = {
        reference.student_id: reference
        for reference in StudentPaymentReference.objects.filter(student_id__in=student_ids)
    }

    to_create = [
        StudentPaymentReference(
            student=student,
            tenant=getattr(student.user, "tenant", None),
            code=generate_student_payment_code(student),
        )
        for student in students
        if student.id not in existing
    ]
    if to_create:
        StudentPaymentReference.objects.bulk_create(to_create, ignore_conflicts=True)
        created_student_ids = [ref.student_id for ref in to_create]
        for reference in StudentPaymentReference.objects.filter(student_id__in=created_student_ids):
            existing[reference.student_id] = reference

    now = timezone.now()
    to_update = []
    for student_id, reference in existing.items():
        student = students_by_id.get(student_id)
        if not student:
            continue
        changed = False
        if not reference.tenant_id and getattr(student.user, "tenant", None):
            reference.tenant = student.user.tenant
            changed = True
        expected_code = generate_student_payment_code(student)
        if reference.code != expected_code:
            reference.code = expected_code
            changed = True
        if changed:
            reference.updated_at = now
            to_update.append(reference)

    if to_update:
        StudentPaymentReference.objects.bulk_update(to_update, ["tenant", "code", "updated_at"])

    return existing


# ============================================================
# NEW: PAYSTACK SPLIT PAYMENT INTEGRATION
# ============================================================

def _paystack_headers():
    """Get Paystack API headers."""
    secret = getattr(settings, "PAYSTACK_SECRET_KEY", "")
    if not secret:
        raise RuntimeError("PAYSTACK_SECRET_KEY is not configured.")
    return {
        "Authorization": f"Bearer {secret}",
        "Content-Type": "application/json",
    }


def _paystack_base_url():
    """Get Paystack base URL."""
    return getattr(settings, "PAYSTACK_BASE_URL", "https://api.paystack.co").rstrip("/")


def _paystack_json(response):
    """Parse Paystack JSON response."""
    try:
        return response.json()
    except ValueError:
        response.raise_for_status()
        return {}


def create_paystack_split_code(school_subaccount_code: str, school_name: str) -> str:
    """
    Create a split code for a school in Paystack.
    
    Args:
        school_subaccount_code: Paystack subaccount code for the school
        school_name: Name of the school
        
    Returns:
        str: Split code (SPL_xxx)
    """
    url = f"{_paystack_base_url()}/split"
    payload = {
        "name": f"Schooldom Split - {school_name}",
        "type": "flat",
        "currency": "NGN",
        "subaccounts": [
            {
                "subaccount": school_subaccount_code,
                "share": 5000000  # ₦50,000 in kobo
            },
            {
                "subaccount": getattr(settings, "PAYSTACK_SCHOOLDOM_SUBACCOUNT", ""),
                "share": 10000  # ₦100 in kobo
            }
        ],
        "bearer_type": "subaccount",  # School bears Paystack fee
        "main_account_share": 0
    }
    
    response = requests.post(url, json=payload, headers=_paystack_headers(), timeout=30)
    data = _paystack_json(response)
    
    if response.status_code not in (200, 201) or data.get("status") is not True:
        raise RuntimeError(data.get("message", "Failed to create split code"))
    
    return data["data"]["split_code"]


def list_paystack_banks() -> list:
    """Fetch the list of Nigerian banks (name + settlement code) Paystack supports for subaccounts."""
    url = f"{_paystack_base_url()}/bank"
    response = requests.get(
        url,
        params={"country": "nigeria", "currency": "NGN", "perPage": 100},
        headers=_paystack_headers(),
        timeout=30,
    )
    data = _paystack_json(response)
    if response.status_code != 200 or data.get("status") is not True:
        raise RuntimeError(data.get("message", "Failed to load bank list"))
    return [{"name": bank["name"], "code": bank["code"]} for bank in data.get("data", [])]


def resolve_paystack_account(account_number: str, bank_code: str) -> dict:
    """Resolve a Nigerian bank account number to its registered name via Paystack."""
    url = f"{_paystack_base_url()}/bank/resolve"
    response = requests.get(
        url,
        params={"account_number": account_number, "bank_code": bank_code},
        headers=_paystack_headers(),
        timeout=20,
    )
    data = _paystack_json(response)
    if response.status_code != 200 or data.get("status") is not True:
        raise RuntimeError(data.get("message", "Could not resolve account number"))
    return {
        "account_number": data["data"]["account_number"],
        "account_name": data["data"]["account_name"],
    }


def create_paystack_subaccount(
    business_name: str,
    bank_code: str,
    account_number: str,
    percentage_charge: Decimal = Decimal("0.00")
) -> dict:
    """
    Create a subaccount for a school in Paystack.
    
    Args:
        business_name: Name of the school/business
        bank_code: Bank code (e.g., "058" for GTBank)
        account_number: Bank account number
        percentage_charge: Percentage charge (default 0)
        
    Returns:
        dict: Subaccount data including subaccount_code
    """
    url = f"{_paystack_base_url()}/subaccount"
    payload = {
        "business_name": business_name,
        "settlement_bank": bank_code,
        "account_number": account_number,
        "percentage_charge": float(percentage_charge)
    }
    
    response = requests.post(url, json=payload, headers=_paystack_headers(), timeout=30)
    data = _paystack_json(response)
    
    if response.status_code not in (200, 201) or data.get("status") is not True:
        raise RuntimeError(data.get("message", "Failed to create subaccount"))
    
    return data["data"]


def update_paystack_subaccount(subaccount_code: str, bank_code: str, account_number: str) -> dict:
    """
    Point an existing Paystack subaccount at a different settlement bank
    account - this is what actually moves where a school's split payments
    pay out to; create_paystack_subaccount above only runs once, the first
    time a school sets up split payments.
    """
    url = f"{_paystack_base_url()}/subaccount/{subaccount_code}"
    payload = {"settlement_bank": bank_code, "account_number": account_number}

    response = requests.put(url, json=payload, headers=_paystack_headers(), timeout=30)
    data = _paystack_json(response)

    if response.status_code not in (200, 201) or data.get("status") is not True:
        raise RuntimeError(data.get("message", "Failed to update subaccount"))

    return data["data"]


def verify_paystack_subaccount(subaccount_code: str):
    """
    Check whether a subaccount still exists (and is active) on Paystack.

    Returns:
        True  - subaccount exists and is active
        False - Paystack reports it deleted/not found/inactive
        None  - could not reach Paystack (unknown; do not clear anything)
    """
    if not subaccount_code:
        return False
    url = f"{_paystack_base_url()}/subaccount/{subaccount_code}"
    try:
        response = requests.get(url, headers=_paystack_headers(), timeout=20)
    except requests.RequestException:
        return None
    data = _paystack_json(response)
    if response.status_code == 200 and data.get("status") is True:
        return bool(data.get("data", {}).get("active", True))
    if response.status_code in (400, 404):
        return False
    return None


def sync_school_subaccount_with_paystack(school) -> dict:
    """
    If the school's Paystack subaccount was deleted or deactivated on the
    Paystack dashboard, clear the stale subaccount/split codes locally so
    split setup can run again with fresh bank details.
    """
    wallet = get_or_create_admin_wallet(school)
    if not wallet.subaccount_code:
        return {"cleared": False, "verified": False}
    exists = verify_paystack_subaccount(wallet.subaccount_code)
    if exists is False:
        old_code = wallet.subaccount_code
        wallet.subaccount_code = ""
        wallet.split_code = ""
        wallet.dva_split_code = ""
        wallet.save(update_fields=["subaccount_code", "split_code", "dva_split_code", "updated_at"])
        return {"cleared": True, "verified": True, "old_code": old_code}
    return {"cleared": False, "verified": exists is True}


def create_paystack_customer(email: str, first_name: str, last_name: str, phone: str = "") -> dict:
    """Get or create a Paystack customer for a parent. Returns customer data including customer_code."""
    url = f"{_paystack_base_url()}/customer"
    payload = {
        "email": email,
        "first_name": first_name or "Parent",
        "last_name": last_name or "Guardian",
    }
    if phone:
        payload["phone"] = phone

    response = requests.post(url, json=payload, headers=_paystack_headers(), timeout=30)
    data = _paystack_json(response)
    if response.status_code in (200, 201) and data.get("status"):
        return data["data"]

    # Customer may already exist for this email — look it up instead of failing.
    lookup = requests.get(f"{url}/{email}", headers=_paystack_headers(), timeout=30)
    lookup_data = _paystack_json(lookup)
    if lookup.status_code == 200 and lookup_data.get("status"):
        return lookup_data["data"]

    raise RuntimeError(data.get("message", "Failed to create Paystack customer"))


DVA_SCHOOLDOM_SHARE_PERCENT = Decimal("0.25")  # Schooldom's cut of bank-transfer (DVA) payments, in percent


def get_or_create_paystack_dva_split_code(tenant) -> str:
    """
    Get or create a percentage-type Paystack split code for a school's dedicated virtual accounts.

    Unlike the flat split used at checkout (exact kobo amounts per fee), a DVA must use one fixed
    split rule applied to every incoming transfer, so this uses a percentage split instead:
    the school's subaccount gets (100 - DVA_SCHOOLDOM_SHARE_PERCENT)%, Schooldom gets the rest.
    The school's subaccount bears the Paystack transfer fee, consistent with the checkout flow.
    """
    wallet = AdminWallet.objects.get(tenant=tenant)
    if wallet.dva_split_code:
        return wallet.dva_split_code
    if not wallet.subaccount_code:
        raise RuntimeError("This school has no Paystack subaccount configured yet.")

    school_share = Decimal("100") - DVA_SCHOOLDOM_SHARE_PERCENT
    url = f"{_paystack_base_url()}/split"
    payload = {
        "name": f"Schooldom DVA Split - {tenant.name}",
        "type": "percentage",
        "currency": "NGN",
        "subaccounts": [
            {"subaccount": wallet.subaccount_code, "share": float(school_share)},
            {"subaccount": getattr(settings, "PAYSTACK_SCHOOLDOM_SUBACCOUNT", ""), "share": float(DVA_SCHOOLDOM_SHARE_PERCENT)},
        ],
        "bearer_type": "subaccount",
        "bearer_subaccount": wallet.subaccount_code,
    }

    response = requests.post(url, json=payload, headers=_paystack_headers(), timeout=30)
    data = _paystack_json(response)
    if response.status_code not in (200, 201) or data.get("status") is not True:
        raise RuntimeError(data.get("message", "Failed to create DVA split code"))

    split_code = data["data"]["split_code"]
    wallet.dva_split_code = split_code
    wallet.save(update_fields=["dva_split_code"])
    return split_code


def create_paystack_dedicated_account(customer_code: str, split_code: str = "", preferred_bank: str = "wema-bank") -> dict:
    """Create a dedicated virtual account (NUBAN) for a Paystack customer, optionally with a split applied."""
    url = f"{_paystack_base_url()}/dedicated_account"
    payload = {
        "customer": customer_code,
        "preferred_bank": preferred_bank,
    }
    if split_code:
        payload["split_code"] = split_code

    response = requests.post(url, json=payload, headers=_paystack_headers(), timeout=30)
    data = _paystack_json(response)
    if response.status_code not in (200, 201) or data.get("status") is not True:
        raise RuntimeError(data.get("message", "Failed to create dedicated virtual account"))

    return data["data"]


PLACEHOLDER_PARENT_EMAIL_SUFFIX = "@schooldom.local"


def paystack_customer_email(email: str) -> str:
    """The address to register a parent under at Paystack.

    A parent added without a guardian email is stored under a made-up address
    ending @schooldom.local (users.app_views._sync_guardian_parent). Paystack's
    customer API refuses that domain - '"email" must be a valid email' - so
    every virtual account for such a parent failed, however often it was
    retried. The same made-up local part on a domain that is ours keeps it
    unique per parent and lets Paystack accept it; a real guardian email is
    passed through untouched. Override the domain with
    PAYSTACK_PLACEHOLDER_EMAIL_DOMAIN.
    """
    email = str(email or "").strip()
    if email.lower().endswith(PLACEHOLDER_PARENT_EMAIL_SUFFIX):
        domain = getattr(settings, "PAYSTACK_PLACEHOLDER_EMAIL_DOMAIN", "") or "schooldom.academy"
        return f"{email[:-len(PLACEHOLDER_PARENT_EMAIL_SUFFIX)]}@{domain}"
    return email


def provision_parent_virtual_account(parent_user, actor=None):
    """
    Auto-provision a real Paystack dedicated virtual account for a parent, replacing the need
    to manually type in account details. The account is split so the school's share settles
    automatically to their existing subaccount on every bank transfer.

    Returns (ParentVirtualAccount, created: bool).
    """
    from finance.models import ParentVirtualAccount

    tenant = getattr(parent_user, "tenant", None)
    if not tenant:
        raise ValueError("Parent has no school/tenant assigned.")

    school_name = (getattr(tenant, "name", "") or "").strip()
    full_name = (parent_user.get_full_name() or parent_user.email or "").strip()
    first_name, _, last_name = full_name.partition(" ")
    # Append school name to last_name so the DVA account reads "Parent Name - School Name"
    last_name_field = f"{last_name} - {school_name}"[:50] if school_name else (last_name or "Guardian")
    customer = create_paystack_customer(
        email=paystack_customer_email(parent_user.email),
        first_name=first_name or "Parent",
        last_name=last_name_field,
        phone=getattr(parent_user, "phone", "") or "",
    )
    customer_code = customer["customer_code"]

    split_code = get_or_create_paystack_dva_split_code(tenant)
    dva = create_paystack_dedicated_account(customer_code, split_code=split_code)

    account_number = dva.get("account_number", "")
    bank_name = (dva.get("bank") or {}).get("name", "")
    account_name = dva.get("account_name", "")

    vac, created = ParentVirtualAccount.objects.update_or_create(
        parent=parent_user,
        defaults={
            "tenant": tenant,
            "account_number": account_number,
            "bank_name": bank_name,
            "account_name": account_name,
            "provider": "paystack",
            "paystack_reference": customer_code,
            "is_active": True,
            "assigned_by": actor,
        },
    )
    return vac, created


def virtual_account_sms_text(school_name, vac, student_names=None):
    """The text sent to a parent once their dedicated virtual account is
    ready. Named students turn it into a welcome ("X has been enrolled...") -
    provision_parent_dva passes every child already linked to this parent;
    omitted it reads as a plain account-ready notice, used when no child is
    known yet (an admin backfilling old parents via the provision_parent_dva
    management command, say)."""
    account_line = f"{vac.account_number} ({vac.bank_name}), {vac.account_name}"
    school_name = school_name or "Your school"
    if student_names:
        if len(student_names) == 1:
            who, verb = student_names[0], "has"
        else:
            who, verb = f"{', '.join(student_names[:-1])} and {student_names[-1]}", "have"
        return (
            f"{school_name}: Welcome! {who} {verb} been enrolled. Pay school fees anytime "
            f"via your virtual account {account_line}."
        )
    return f"{school_name}: Your virtual account is ready. Pay school fees anytime via {account_line}."


def send_parent_virtual_account_sms(vac, student_names=None, actor=None):
    """Text the parent behind `vac` their newly (re)provisioned virtual
    account - see virtual_account_sms_text. Never billed to the school's SMS
    wallet (same reasoning as send_payment_receipt_sms's unbilled branch:
    this is the account the parent needs in order to pay fees, not a message
    the school chose to send), but still blocked like any other message if
    the wallet is dry or locked - see send_wallet_sms. Never raises - a
    failed text must not undo a successful provisioning."""
    parent_user = vac.parent
    phone = (getattr(parent_user, "phone", "") or "").strip()
    if not phone:
        return {"sent": False, "skipped": True, "reason": "No parent phone on file."}

    message = virtual_account_sms_text(getattr(vac.tenant, "name", ""), vac, student_names=student_names)
    try:
        log = send_wallet_sms(
            vac.tenant,
            phone,
            message,
            category=SmsMessageLog.OTHER,
            actor=actor,
            narration="Virtual account provisioned",
            charge_wallet=False,
        )
    except (InsufficientSmsCreditsError, SmsWalletLockedError) as exc:
        return {"sent": False, "skipped": True, "reason": str(exc)}
    except Exception:
        logger.exception("Virtual account SMS failed for parent %s", parent_user.email)
        return {"sent": False, "reason": "Virtual account SMS could not be sent."}

    sent = log.delivery_status in (SmsMessageLog.SENT, SmsMessageLog.DELIVERED)
    return {"sent": sent, "phone": phone, "reason": "" if sent else sms_failure_reason(log)}


def provision_parent_dva(parent_user_id):
    """Give a parent a Paystack dedicated virtual account - called one at a
    time by an admin (the Finance page's single/bulk "Provision Account"
    actions) or by the provision_parent_dva management command, never
    automatically on parent/student creation any more.

    Returns a status dict when there is nothing to do (the parent is gone, has
    an account already, has no school, or the school is not set up for Paystack
    yet - an admin has to do that first). Raises for anything worth surfacing
    to whoever clicked the button, such as Paystack being unavailable.
    """
    from users.models import User

    try:
        parent_user = User.objects.select_related("tenant").get(id=parent_user_id, role="parent")
    except User.DoesNotExist:
        logger.warning("provision_parent_dva: user %s not found or not a parent", parent_user_id)
        return {"status": "skipped", "reason": "user_not_found"}

    if ParentVirtualAccount.objects.filter(parent=parent_user, is_active=True).exists():
        return {"status": "skipped", "reason": "already_has_dva"}

    if not getattr(parent_user, "tenant", None):
        logger.warning("provision_parent_dva: parent %s has no tenant", parent_user_id)
        return {"status": "skipped", "reason": "no_tenant"}

    try:
        vac, created = provision_parent_virtual_account(parent_user, actor=None)
    except RuntimeError as exc:
        message = str(exc)
        if "no Paystack subaccount" in message or "PAYSTACK_SECRET_KEY" in message:
            logger.info("provision_parent_dva: skipped for %s - %s", parent_user.email, message)
            return {"status": "skipped", "reason": message}
        raise

    logger.info(
        "provision_parent_dva: %s DVA %s for parent %s",
        "created" if created else "found",
        vac.account_number,
        parent_user.email,
    )

    if created:
        from users.models import ParentProfile

        parent_profile = ParentProfile.objects.filter(user=parent_user).first()
        student_names = (
            [child.user.get_full_name() or child.user.email for child in parent_profile.children.all()]
            if parent_profile
            else []
        )
        try:
            send_parent_virtual_account_sms(vac, student_names=student_names)
        except Exception:
            logger.exception("Virtual account SMS failed to send for parent %s", parent_user.email)

    return {"status": "ok", "created": created, "account_number": vac.account_number}


SCHOOLDOM_RATE = Decimal("0.003")          # 0.3% of each fee's tuition amount
PAYSTACK_FLAT_FEE = Decimal("300.00")      # ₦300 flat per transaction (charged to parent)


def schooldom_fee_for(tuition: Decimal) -> Decimal:
    """Return Schooldom's 0.3% cut for a given tuition amount, rounded to kobo."""
    return (tuition * SCHOOLDOM_RATE).quantize(Decimal("0.01"))


def initialize_paystack_split_payment(
    email: str,
    amount: Decimal,
    subaccount_code: str,
    transaction_charge: Decimal = Decimal("0.00"),
    metadata: dict = None,
    callback_url: str = ""
) -> dict:
    """
    Initialize a Paystack split payment.

    Money flow:
    - `amount` (naira): total the parent pays = tuitions + 0.3% Schooldom fees + ₦300 Paystack fee
    - `transaction_charge` (naira): amount kept by Schooldom main account
                                    = sum(0.3% × each_tuition) + ₦300
    - School subaccount receives: amount − transaction_charge = exact tuition total
    - `bearer = "account"`: Schooldom main account bears Paystack's actual processing fee
      (the ₦300 in transaction_charge is the parent's contribution toward that)

    Example — parent paying one ₦50,000 fee:
      amount             = ₦50,450  (₦50,000 + ₦150 Schooldom 0.3% + ₦300 Paystack)
      transaction_charge = ₦450     → stays in Schooldom main account
      school subaccount  = ₦50,000  → school receives full tuition, nothing deducted
    """
    url = f"{_paystack_base_url()}/transaction/initialize"

    payload = {
        "email": email,
        "amount": int(amount * 100),                    # total in kobo
        "subaccount": subaccount_code,                  # school's subaccount (receives remainder)
        "transaction_charge": int(transaction_charge * 100),  # kobo → stays in main account
        "bearer": "account",                            # Schooldom main account pays Paystack fee
        "metadata": metadata or {},
        "callback_url": callback_url or getattr(settings, "PAYSTACK_CALLBACK_URL", ""),
    }

    response = requests.post(url, json=payload, headers=_paystack_headers(), timeout=30)
    data = _paystack_json(response)

    if not data.get("status"):
        raise RuntimeError(data.get("message", "Failed to initialize payment"))

    return data["data"]


def initialize_paystack_direct_payment(email: str, amount: Decimal, reference: str, metadata: dict = None, callback_url: str = "") -> dict:
    """
    Initialize a plain Paystack transaction paid entirely into Schooldom's
    own account - no subaccount/split. For purchases that are pure Schooldom
    revenue (activation tokens, wallet top-ups), as opposed to school fees
    (initialize_paystack_school_fee_payment), which must split with the
    school's own subaccount. Passing our own `reference` explicitly (rather
    than letting Paystack generate one) is what lets the caller later verify
    with that same reference via verify_paystack_transaction.
    """
    url = f"{_paystack_base_url()}/transaction/initialize"
    payload = {
        "email": email,
        "amount": int(_as_decimal(amount) * 100),
        "reference": reference,
        "metadata": metadata or {},
        "callback_url": callback_url or getattr(settings, "PAYSTACK_CALLBACK_URL", ""),
    }
    response = requests.post(url, json=payload, headers=_paystack_headers(), timeout=30)
    data = _paystack_json(response)
    if not data.get("status"):
        raise RuntimeError(data.get("message", "Failed to initialize payment"))
    return data["data"]


def verify_paystack_transaction(reference: str) -> dict:
    """
    Verify a Paystack transaction.
    
    Args:
        reference: Paystack transaction reference
        
    Returns:
        dict: Transaction data
    """
    url = f"{_paystack_base_url()}/transaction/verify/{reference}"
    
    response = requests.get(url, headers=_paystack_headers(), timeout=30)
    data = _paystack_json(response)
    
    if response.status_code not in (200, 201) or data.get("status") is not True:
        raise RuntimeError(data.get("message", "Failed to verify transaction"))
    
    return data["data"]


def verify_paystack_webhook_signature(signature: str, payload: bytes) -> bool:
    """
    Verify Paystack webhook signature.
    
    Args:
        signature: x-paystack-signature header value
        payload: Raw request body
        
    Returns:
        bool: True if signature is valid
    """
    import hmac
    import hashlib
    
    secret = getattr(settings, "PAYSTACK_SECRET_KEY", "")
    if not secret:
        return False
    
    expected_signature = hmac.new(
        secret.encode('utf-8'),
        payload,
        hashlib.sha512
    ).hexdigest()
    
    return hmac.compare_digest(signature, expected_signature)


def get_fee_payment_breakdown(fee_ids: list, student_ids: list) -> dict:
    """
    Get payment breakdown for a list of fees including Schooldom and Paystack fees.

    Args:
        fee_ids: List of SchoolFee IDs
        student_ids: List of StudentProfile IDs the caller is allowed to see fees for
            (e.g. a parent's own children) - fee_ids not among these are silently
            excluded rather than returned, so a guessed/foreign fee id can't leak
            another family's student name/class/amount.

    Returns:
        dict: Payment breakdown with totals
    """
    fees = SchoolFee.objects.filter(id__in=fee_ids, student_id__in=student_ids).select_related('student', 'student__user')

    if not fees.exists():
        raise ValueError("No fees found")

    items = []
    total_tuition = Decimal("0.00")
    total_schooldom = Decimal("0.00")

    for fee in fees:
        tuition = _as_decimal(fee.amount)
        s_fee = schooldom_fee_for(tuition)   # 0.3% of tuition
        total_tuition += tuition
        total_schooldom += s_fee

        student_name = fee.student.user.get_full_name() or fee.student.user.email
        class_name = getattr(fee.student, 'current_class', None)
        class_name = class_name.name if class_name else ""

        items.append({
            'fee_id': str(fee.id),
            'student_id': str(fee.student.id),
            'student_name': student_name,
            'class': class_name,
            'tuition': float(tuition),
            'schooldom_fee': float(s_fee),        # 0.3% of this fee
            'subtotal': float(tuition + s_fee),   # per-item cost before Paystack
            'due_date': fee.due_date.strftime('%Y-%m-%d'),
            'status': fee.status,
        })

    # ₦300 Paystack flat fee is per transaction (not per fee item), paid by parent
    paystack_fee = PAYSTACK_FLAT_FEE
    transaction_charge = total_schooldom + paystack_fee  # goes to Schooldom main account

    return {
        'items': items,
        'subtotal': float(total_tuition),              # total tuition (what school receives)
        'schooldom_fee_total': float(total_schooldom), # 0.3% of all tuitions
        'paystack_fee': float(paystack_fee),           # ₦300 flat per transaction
        'transaction_charge': float(transaction_charge),  # schooldom% + ₦300
        'grand_total': float(total_tuition + transaction_charge),
        'fee_count': len(items),
    }


def _sendchamp_headers() -> dict:
    api_key = getattr(settings, "SENDCHAMP_API_KEY", "")
    if not api_key:
        raise RuntimeError("SENDCHAMP_API_KEY is not configured.")
    return {
        "Authorization": f"Bearer {api_key}",
        "Accept": "application/json",
        "Content-Type": "application/json",
    }


def send_sendchamp_sms(to_phone: str, message: str) -> dict:
    """Send SMS via Sendchamp. Logs the full request and response for debugging."""
    try:
        headers = _sendchamp_headers()
    except RuntimeError as exc:
        logger.error("Sendchamp SMS skipped: %s", exc)
        return {"status": "skipped", "reason": str(exc)}

    normalized = normalize_phone_number(to_phone)
    sender_id = getattr(settings, "SENDCHAMP_SENDER_ID", "Sendchamp")
    route = getattr(settings, "SENDCHAMP_ROUTE", "non_dnd")

    payload = {
        "to": [normalized],
        "message": message,
        "sender_name": sender_id,
        "route": route,
    }
    logger.info(
        "Sendchamp SMS → to=%s sender=%s route=%s message_len=%d",
        normalized, sender_id, route, len(message),
    )
    try:
        response = requests.post(
            "https://api.sendchamp.com/api/v1/sms/send",
            json=payload,
            headers=headers,
            timeout=15,
        )
        data = response.json()
        logger.info("Sendchamp SMS response [HTTP %s]: %s", response.status_code, data)
        return data
    except Exception as exc:
        logger.error("Sendchamp SMS request failed: %s", exc)
        return {"status": "error", "reason": str(exc)}


_SMS_CHAR_MAP = {
    "₦": "NGN ",   # ₦ naira sign
    "‘": "'", "’": "'",
    "“": '"', "”": '"',
    "–": "-", "—": "-",
    "…": "...",
    "•": "-",
    " ": " ",
}


def _sms_safe_text(text: str) -> str:
    """Transliterate/strip characters GSM handsets can't render (avoids '?' and mojibake in SMS)."""
    out = str(text or "")
    for bad, good in _SMS_CHAR_MAP.items():
        out = out.replace(bad, good)
    out = out.encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[ \t]{2,}", " ", out).strip()


SMS_CHAR_LIMIT = 160


def send_ebulksms(to_phone: str, message: str, sender: str = "SchoolDom") -> dict:
    """Send SMS via eBulkSMS JSON API. Hard-caps every message at SMS_CHAR_LIMIT
    chars (single-segment SMS) regardless of which caller composed it."""
    message = _sms_safe_text(message)
    if len(message) > SMS_CHAR_LIMIT:
        logger.warning("eBulkSMS message truncated from %d to %d chars", len(message), SMS_CHAR_LIMIT)
        message = message[: SMS_CHAR_LIMIT - 3].rstrip() + "..."
    username = getattr(settings, "EBULKSMS_USERNAME", "")
    apikey = getattr(settings, "EBULKSMS_APIKEY", "")
    if not username or not apikey:
        logger.error("eBulkSMS credentials not configured.")
        return {"status": "skipped", "reason": "eBulkSMS credentials not configured."}

    normalized = normalize_phone_number(to_phone)
    # eBulkSMS requires the number to start with country code digits, no + sign
    if not normalized.startswith("234"):
        logger.error("eBulkSMS: phone %s could not be normalized to Nigerian format (got %s)", to_phone, normalized)
        return {"status": "error", "reason": f"Invalid phone format: {normalized}"}

    msg_id = uuid.uuid4().hex
    payload = {
        "SMS": {
            "auth": {"username": username, "apikey": apikey},
            "message": {"sender": sender[:11], "messagetext": message, "flash": "0"},
            "recipients": {"gsm": [{"msidn": normalized, "msgid": msg_id}]},
            "dndsender": 1,
        }
    }
    # Logged without the credentials: this line goes to the journal / log files
    # for every SMS sent, and used to print the account's API key with it.
    loggable_payload = {"SMS": {**payload["SMS"], "auth": {"username": "***", "apikey": "***"}}}
    logger.info("eBulkSMS → to=%s sender=%s chars=%d payload=%s", normalized, sender, len(message), loggable_payload)
    try:
        response = requests.post(
            "https://api.ebulksms.com/sendsms.json",
            json=payload,
            timeout=15,
        )
        data = response.json()
        # Log full response so delivery failures are visible in Django logs
        logger.info("eBulkSMS response [HTTP %s]: %s", response.status_code, data)
        if response.status_code != 200:
            logger.error("eBulkSMS non-200 HTTP status %s: %s", response.status_code, data)
        return data
    except Exception as exc:
        logger.error("eBulkSMS request failed: %s", exc)
        return {"status": "error", "reason": str(exc)}


def _ebulksms_accepted(result: dict):
    """Parses eBulkSMS's actual response shape - nested under "response", e.g.
    {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}} - to decide
    whether a message was genuinely accepted for delivery. This is deliberately
    an allowlist, not a blocklist: only an explicit SUCCESS with at least one
    recipient sent counts as accepted. This module's own "error"/"skipped"
    sentinels, an unrecognized provider status, or a malformed/missing response
    are all treated as failure - a school must never be charged for a message
    the provider didn't confirm. Returns (accepted: bool, reason: str)."""
    if not isinstance(result, dict):
        return False, "SMS provider returned an unexpected response."

    if result.get("status") in ("error", "skipped"):
        return False, str(result.get("reason") or "SMS provider request failed.")

    response = result.get("response")
    if isinstance(response, dict):
        provider_status = str(response.get("status") or "").upper()
        total_sent = response.get("totalsent")
        try:
            sent_ok = total_sent is None or int(total_sent) >= 1
        except (TypeError, ValueError):
            sent_ok = False
        if provider_status == "SUCCESS" and sent_ok:
            return True, ""
        if provider_status:
            return False, f"SMS provider reported: {response.get('status')}."

    return False, "SMS provider did not confirm delivery."


# KudiSMS has one endpoint per kind of SMS, and a sender ID is approved for one
# kind only: /sms takes promotional sender IDs, /corporate takes corporate ones
# (https://kudisms.net/docs/sms/). Sending an approved sender ID down the wrong
# endpoint is reported as error 106, "The sender ID used does not exist".
KUDISMS_ENDPOINTS = {
    "corporate": "https://my.kudisms.net/api/corporate",
    "bulk": "https://my.kudisms.net/api/sms",
}
# The route that last delivered, remembered for the life of the process so a
# sender ID registered on the non-default route does not pay for a rejected
# request on every message.
_kudisms_route_hint = {"route": None}


def send_kudisms(to_phone: str, message: str, sender: str = "") -> dict:
    """Send SMS via KudiSMS's JSON API. Originally used only for the
    SchoolGate product's own SMS (gate clock-in/out, on-demand fee reminder,
    weekly digest - see rfid_attendance/views.py and rfid_attendance/tasks.py);
    since settings.SMS_PROVIDER it is also the default for every other SMS in
    the platform (payment receipts, fee reminders, bulk parent messages,
    broadsheets, Kids Monitor alerts - see send_wallet_sms and
    users.app_views._send_attendance_sms_batch). SMS_PROVIDER/
    SCHOOLGATE_SMS_PROVIDER=ebulksms falls back to send_ebulksms without a
    code change.

    API docs: https://kudisms.net/docs/sms/ (also
    https://documenter.getpostman.com/view/44181644/2sB2cd3HUd)
    error_code "000" = sent; anything else is a provider-side rejection
    (invalid token, unapproved sender ID, insufficient balance, etc - see the
    code table in the docs).

    Goes out on the route named by settings.KUDISMS_ROUTE ("corporate" by
    default, "bulk" for the promotional /sms endpoint). If KudiSMS answers 106
    ("sender ID does not exist") the other route is tried once, since the same
    sender ID is only ever registered for one of them, and whichever delivers is
    remembered. The returned dict carries the route used.

    `sender` is the name the text arrives under; left blank it is
    settings.SCHOOLGATE_SMS_SENDER ("XCEL" unless changed)."""
    sender = (sender or getattr(settings, "SCHOOLGATE_SMS_SENDER", "") or "XCEL").strip()
    message = _sms_safe_text(message)
    if len(message) > SMS_CHAR_LIMIT:
        logger.warning("KudiSMS message truncated from %d to %d chars", len(message), SMS_CHAR_LIMIT)
        message = message[: SMS_CHAR_LIMIT - 3].rstrip() + "..."

    token = getattr(settings, "KUDISMS_API_KEY", "")
    if not token:
        logger.error("KudiSMS credentials not configured.")
        return {"status": "skipped", "reason": "KudiSMS credentials not configured."}

    normalized = normalize_phone_number(to_phone)
    if not normalized.startswith("234"):
        logger.error("KudiSMS: phone %s could not be normalized to Nigerian format (got %s)", to_phone, normalized)
        return {"status": "error", "reason": f"Invalid phone format: {normalized}"}

    configured = str(getattr(settings, "KUDISMS_ROUTE", "corporate") or "corporate").strip().lower()
    if configured not in KUDISMS_ENDPOINTS:
        configured = "corporate"
    first = _kudisms_route_hint["route"] or configured
    routes = [first, "bulk" if first == "corporate" else "corporate"]

    logger.info("KudiSMS → to=%s sender=%s chars=%d", normalized, sender, len(message))
    data = None
    for route in routes:
        payload = {
            "token": token,
            "senderID": sender[:11],
            "recipients": normalized,
            "message": message,
        }
        if route == "bulk":
            # 2 = refunds the charge for a DND-blocked number rather than
            # pretending it delivered - matches the documented sample requests.
            # (The corporate endpoint takes no gateway field.)
            payload["gateway"] = "2"
        try:
            response = requests.post(KUDISMS_ENDPOINTS[route], json=payload, timeout=15)
            data = response.json()
        except Exception as exc:
            logger.error("KudiSMS request failed (%s route): %s", route, exc)
            return {"status": "error", "reason": str(exc)}
        logger.info("KudiSMS response [%s route, HTTP %s]: %s", route, response.status_code, data)
        if response.status_code != 200:
            logger.error("KudiSMS non-200 HTTP status %s: %s", response.status_code, data)
        if not isinstance(data, dict):
            return data

        if str(data.get("error_code")) == "106" and route != routes[-1]:
            # "The sender ID used does not exist": each endpoint only accepts
            # the sender IDs approved for its own type (promotional for /sms,
            # corporate for /corporate), so a real sender ID is reported as
            # missing when it is sent down the wrong one. Try the other once.
            logger.warning(
                "KudiSMS: sender %s is not registered for the %s route; trying the other route", sender, route,
            )
            continue

        data["route"] = route
        if _kudisms_accepted(data)[0]:
            _kudisms_route_hint["route"] = route
        return data
    return data


def _kudisms_accepted(result: dict):
    """Parses KudiSMS's response shape - {"status": "success", "error_code":
    "000", ...} - deliberately an allowlist like _ebulksms_accepted above:
    only status=="success" with error_code=="000" counts as accepted.
    Returns (accepted: bool, reason: str)."""
    if not isinstance(result, dict):
        return False, "SMS provider returned an unexpected response."
    if result.get("status") in ("error", "skipped"):
        return False, str(result.get("reason") or "SMS provider request failed.")
    if result.get("status") == "success" and str(result.get("error_code")) == "000":
        return True, ""
    return False, str(result.get("msg") or f"KudiSMS error code {result.get('error_code')}.")


def _sms_accepted(result: dict):
    """_ebulksms_accepted/_kudisms_accepted, whichever actually applies -
    send_wallet_sms's provider is a runtime setting (SMS_PROVIDER), so its
    result could be either shape regardless of what the setting currently
    says (an in-flight message sent before a provider switch, say). KudiSMS's
    real responses always carry "error_code"; both providers' own early-exit
    sentinels ({"status": "error"/"skipped", "reason": ...}) are shaped
    identically and are caught by _ebulksms_accepted's first check either way."""
    if isinstance(result, dict) and "error_code" in result:
        return _kudisms_accepted(result)
    return _ebulksms_accepted(result)


def _dispatch_wallet_sms(phone: str, message: str, sender: str) -> dict:
    """The one place send_wallet_sms's provider choice is made, so a test only
    interested in wallet-charging/logging behaviour can mock this single call
    instead of knowing or caring which underlying provider is configured.
    KudiSMS ignores `sender` (an eBulkSMS identity like "SchoolDom" is not an
    approved KudiSMS sender ID - see SMS_PROVIDER) and uses its own
    SCHOOLGATE_SMS_SENDER ("XCEL") default instead."""
    if str(getattr(settings, "SMS_PROVIDER", "kudisms")).lower() == "kudisms":
        return send_kudisms(phone, message)
    return send_ebulksms(phone, message, sender=sender)


# KudiSMS's corporate/OTP route enforces its own ~30-second account-wide
# throttle ("Please wait 30 seconds before resending OTP/Corporate SMS",
# error_code "429") - not a real delivery failure, just "try again shortly".
# Hit constantly by anything that fires two wallet-billed SMS close together
# (two siblings tapping the gate seconds apart, a short queue of students),
# where every send after the first in that window used to just fail silently
# and never reach the parent. Delays are picked to clear the provider's own
# window with a safety margin, same shape as RECEIPT_AUTO_RETRY_DELAYS above.
SMS_RATE_LIMIT_RETRY_DELAYS = (35, 90)


def _is_sms_rate_limited(result: dict) -> bool:
    return isinstance(result, dict) and str(result.get("error_code")) == "429"


def _schedule_sms_rate_limit_retry(
    tenant, phone, message, category, actor, narration, metadata, sender,
    charge_wallet, require_balance, retry_attempt,
):
    tenant_id = tenant.id
    actor_id = actor.id if actor else None

    def _retry():
        from core.models import SchoolTenant
        from django.contrib.auth import get_user_model

        fresh_tenant = SchoolTenant.objects.get(id=tenant_id)
        fresh_actor = get_user_model().objects.filter(id=actor_id).first() if actor_id else None
        send_wallet_sms(
            fresh_tenant, phone, message, category,
            actor=fresh_actor, narration=narration, metadata=metadata, sender=sender,
            charge_wallet=charge_wallet, require_balance=require_balance,
            _retry_attempt=retry_attempt + 1,
        )

    _run_in_background_later(
        SMS_RATE_LIMIT_RETRY_DELAYS[retry_attempt],
        _retry,
        name=f"sms-rate-limit-retry-{phone}",
        pool="sms-retries",
    )


def sms_failure_reason(log: "SmsMessageLog") -> str:
    """Human-readable reason an SmsMessageLog failed, re-derived from its stored
    provider_response using the same logic send_wallet_sms used to decide not to
    charge for it - so callers can show admins exactly why a send didn't go out."""
    _, reason = _sms_accepted(log.provider_response or {})
    return reason or "SMS delivery failed."


def send_wallet_sms(
    tenant,
    phone: str,
    message: str,
    category: str,
    actor=None,
    narration: str = "",
    metadata=None,
    sender: str = "SchoolDom",
    charge_wallet: bool = True,
    require_balance: bool = True,
    _retry_attempt: int = 0,
) -> "SmsMessageLog":
    """
    Send via eBulkSMS, then charge the school's SMS wallet (SMS_CREDITS_PER_MESSAGE
    credits) ONLY once the provider has genuinely confirmed acceptance (see
    _ebulksms_accepted). A failed/unconfirmed send is never charged, so there's
    nothing to refund.

    A rejection that is just the SMS provider's own short-lived rate limit (see
    _is_sms_rate_limited) schedules its own automatic retry a little later
    instead of leaving this one message silently lost - this is what used to
    make a second SMS fired moments after the first (two siblings scanned in
    one after another, say) simply never arrive, with nothing on the school's
    side that looked like a failure.

    Raises InsufficientSmsCreditsError / SmsWalletLockedError *before* the provider
    is ever called if the wallet can't cover the message - callers must catch these
    so one recipient's empty wallet never breaks a whole batch.

    Only for school-initiated messages billed to the school's own wallet (fee
    reminders, bulk messages, guardian SMS, report cards, broadsheets) - Kids
    Monitor attendance alerts are funded by the parent's own subscription and
    must never call this.

    `charge_wallet=False` sends and logs without debiting anything, but the
    balance/lock pre-flight still applies regardless - a wallet that's dry or
    locked blocks every message billed to it, with no exceptions, including
    a payment receipt or a new virtual-account number: the school must top up
    before anything texts out again. The SmsMessageLog row is still written
    (credits_charged=0) so delivery is auditable exactly like a billed send.

    `require_balance=False` is the one further exception, for a message this
    wallet was never meant to gate at all - a premium SchoolGate school's
    attendance text, funded by their termly subscription fee rather than this
    per-message credit pool, where the wallet's balance is simply not the
    relevant funding source. Not for "essential but free" messages like a
    receipt; those still go through the balance/lock check above.

    Sent synchronously rather than via Celery: this codebase has no confirmed Celery
    worker running in production (users/signals.py falls back to sync for the same
    reason), so queuing SMS there risks messages silently never sending.
    """
    wallet = get_or_create_sms_wallet(tenant)
    if require_balance:
        if wallet.is_locked:
            raise SmsWalletLockedError("This school's SMS wallet is locked.")
        if wallet.balance < SMS_CREDITS_PER_MESSAGE:
            raise InsufficientSmsCreditsError(
                f"Insufficient SMS credits: need {SMS_CREDITS_PER_MESSAGE}, have {wallet.balance}."
            )

    log = SmsMessageLog.objects.create(
        tenant=tenant,
        wallet=wallet,
        category=category,
        recipient_phone=phone,
        message=message,
        credits_charged=0,
        created_by=actor,
    )

    try:
        result = _dispatch_wallet_sms(phone, message, sender=sender)
    except Exception as exc:
        result = {"status": "error", "reason": str(exc)}

    accepted, _reason = _sms_accepted(result)
    log.provider_response = result

    if not accepted:
        log.delivery_status = SmsMessageLog.FAILED
        log.save(update_fields=["delivery_status", "provider_response"])
        if _is_sms_rate_limited(result) and _retry_attempt < len(SMS_RATE_LIMIT_RETRY_DELAYS):
            _schedule_sms_rate_limit_retry(
                tenant, phone, message, category, actor, narration, metadata, sender,
                charge_wallet, require_balance, _retry_attempt,
            )
        return log

    if not charge_wallet:
        log.delivery_status = SmsMessageLog.SENT
        log.sent_at = timezone.now()
        log.save(update_fields=["delivery_status", "provider_response", "sent_at"])
        return log

    try:
        debit_tx = charge_sms_wallet(tenant, SMS_CREDITS_PER_MESSAGE, category, narration=narration, actor=actor, metadata=metadata)
    except (InsufficientSmsCreditsError, SmsWalletLockedError):
        # The message already went out and can't be un-sent - a concurrent send
        # exhausted/locked the wallet between the pre-flight check above and this
        # debit. Log it as sent-but-unbilled rather than falsely reporting a
        # failed send that the recipient actually received.
        log.delivery_status = SmsMessageLog.SENT
        log.sent_at = timezone.now()
        log.save(update_fields=["delivery_status", "provider_response", "sent_at"])
        return log

    debit_tx.related_message_log = log
    debit_tx.save(update_fields=["related_message_log"])
    log.wallet = debit_tx.wallet
    log.credits_charged = SMS_CREDITS_PER_MESSAGE
    log.delivery_status = SmsMessageLog.SENT
    log.sent_at = timezone.now()
    log.save(update_fields=["wallet", "credits_charged", "delivery_status", "provider_response", "sent_at"])
    return log


def send_termii_whatsapp(to_phone: str, message: str) -> dict:
    """Send WhatsApp message via Termii."""
    api_key = getattr(settings, "TERMII_API_KEY", "")
    sender = getattr(settings, "TERMII_WHATSAPP_FROM", "")
    if not api_key or not sender:
        return {"status": "skipped", "reason": "Termii credentials not configured."}

    base_url = getattr(settings, "TERMII_BASE_URL", "https://api.ng.termii.com").rstrip("/")
    payload = {
        "api_key": api_key,
        "to": normalize_phone_number(to_phone),
        "from": sender,
        "sms": message,
        "type": "plain",
        "channel": "whatsapp",
    }
    try:
        response = requests.post(
            f"{base_url}/api/sms/send",
            json=payload,
            headers={"Content-Type": "application/json"},
            timeout=15,
        )
        data = response.json()
        if data.get("code") == "ok":
            return {"status": "success", "message_id": data.get("message_id", "")}
        return {"status": "error", "reason": data.get("message", str(response.status_code))}
    except Exception as exc:
        return {"status": "error", "reason": str(exc)}


def _bahasha_post(path: str, payload: dict) -> dict:
    """POST one message to Bahasha's WhatsApp API.

    Returns the same shape as the other senders: {"status": "success",
    "message_id": ...}, {"status": "skipped", ...} when Bahasha is not
    configured, or {"status": "error", "reason": ...}. A closed 24-hour
    customer-service window (free-form text to someone who has not messaged us
    recently) is flagged with "window_closed" so callers can switch to a
    template. Success only means Bahasha accepted the request; delivery comes
    back on the webhook.
    """
    api_key = getattr(settings, "BAHASHA_API_KEY", "")
    phone_number_id = getattr(settings, "BAHASHA_PHONE_NUMBER_ID", "")
    if not api_key or not phone_number_id:
        return {"status": "skipped", "reason": "Bahasha credentials not configured."}

    base_url = getattr(settings, "BAHASHA_API_BASE", "https://api.bahasha.app").rstrip("/")
    try:
        response = requests.post(
            f"{base_url}{path}",
            json={**payload, "phone_number_id": phone_number_id},
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            timeout=15,
        )
        try:
            data = response.json()
        except ValueError:
            data = {}
        if response.ok and (data.get("success") or data.get("sandbox")):
            return {"status": "success", "message_id": data.get("message_id", "")}
        reason = data.get("message") or f"HTTP {response.status_code}"
        result = {"status": "error", "reason": str(reason)}
        if response.status_code == 400 and "customer service window" in str(reason).lower():
            result["window_closed"] = True
        return result
    except Exception as exc:
        return {"status": "error", "reason": str(exc)}


def send_bahasha_whatsapp_document(to_phone: str, media_url: str, filename: str, caption: str = "") -> dict:
    """A PDF as a WhatsApp document via Bahasha (POST /v1/whatsapp/send/media).

    `media_url` must be a public, direct HTTPS link to the file: this endpoint takes
    no upload and no media id. Like free-form text it only works inside the 24-hour
    window the parent's own message opened."""
    payload = {
        "to": "+" + normalize_phone_number(to_phone),
        "media_type": "document",
        "media_url": media_url,
        "filename": filename,
    }
    if caption:
        payload["caption"] = caption
    return _bahasha_post("/v1/whatsapp/send/media", payload)


def send_bahasha_whatsapp(to_phone: str, message: str) -> dict:
    """Free-form WhatsApp text via Bahasha. Only works inside the 24-hour
    window that opens when the parent messages us."""
    return _bahasha_post(
        "/v1/whatsapp/send/text",
        {"to": "+" + normalize_phone_number(to_phone), "text": message},
    )


def send_bahasha_whatsapp_template(to_phone: str, template_name: str, language_code: str = "en_US", variables: Optional[dict] = None) -> dict:
    """Approved-template WhatsApp message via Bahasha. Required for anything we
    start (fee reminders, notices); `variables` is Bahasha's
    {"body": {"param_name": "value"}} shape and is omitted when empty."""
    payload = {
        "to": "+" + normalize_phone_number(to_phone),
        "template_name": template_name,
        "language_code": language_code,
    }
    if variables:
        payload["variables"] = variables
    return _bahasha_post("/v1/whatsapp/send", payload)


# Public-page types stamped with the current term. Not stamped: payslips (by pay
# period), the class broadsheet and the report card (each carries the term its
# own results belong to, which can differ from the current one).
_TERM_STAMPED_LINK_TYPES = {"receipt", "bill", "invoice"}


def _stamp_current_term(data: dict, tenant, receipt_type: str) -> dict:
    """Return `data` with the school's active term filled in for the public
    receipt/bill page, unless the document already names a term (an invoice
    knows its bill's).

    So a payment receipt says which term it was issued in even though a
    payment has no term of its own, and an invoice for a bill created before
    any term was set no longer shows a blank."""
    if tenant is None or receipt_type not in _TERM_STAMPED_LINK_TYPES:
        return data
    if data.get("term_name") or (receipt_type == "invoice" and data.get("term")):
        return data

    from academic.models import Term

    term = (
        Term.objects.select_related("academic_year")
        .filter(tenant__slug__iexact=tenant.schema_name, is_active=True)
        .order_by("-start_date")
        .first()
    )
    if not term:
        return data
    year_name = term.academic_year.name if term.academic_year_id else ""
    stamped = {**data, "term_name": term.name, "academic_year_name": year_name}
    if receipt_type == "invoice":
        # The invoice page reads these two keys rather than term_name.
        stamped["term"] = term.name
        stamped["academic_year"] = data.get("academic_year") or year_name
    return stamped


def create_receipt_link(
    data: dict,
    tenant=None,
    receipt_type: str = "receipt",
    phone: str = "",
) -> str:
    """Persist receipt/bill data and return a public URL the parent can open."""
    data = _stamp_current_term(data, tenant, receipt_type)
    link = PaymentReceiptLink.objects.create(
        data=data,
        tenant=tenant,
        receipt_type=receipt_type,
        phone=phone,
        expires_at=timezone.now() + timedelta(days=90),
    )
    base_url = getattr(settings, "FRONTEND_BASE_URL", "https://schooldom.academy").rstrip("/")
    return f"{base_url}/r/{link.short_code}"


def sms_compact_url(url: str) -> str:
    """Strip the scheme but keep a 'www.' prefix for compact SMS display,
    e.g. 'www.schooldom.academy/r/0c439bc8'.

    A bare domain with no scheme and no 'www.' is not reliably auto-detected
    as a tappable link by phone SMS apps (confirmed not to linkify on iOS
    Messages) - 'www.' is short but still reliably recognized.
    """
    stripped = re.sub(r"^https?://", "", url)
    if not stripped.startswith("www."):
        stripped = f"www.{stripped}"
    return stripped


def _sms_message_with_receipt_link(message: str, receipt_url: str) -> str:
    """Append the (shortened) receipt link, trimming the descriptive text -
    never the link - if the combined string would otherwise exceed the SMS
    character limit and get the link silently truncated off by send_ebulksms.
    """
    suffix = f" Receipt: {sms_compact_url(receipt_url)}"
    budget = SMS_CHAR_LIMIT - len(suffix)
    if budget > 3 and len(message) > budget:
        message = message[: budget - 3].rstrip() + "..."
    return f"{message}{suffix}"


def receipt_email_subject(receipt_type: str, data: dict = None) -> str:
    """Subject line of a receipt / bill / invoice email."""
    d = data or {}
    school_name = d.get("school_name") or "School"
    if receipt_type == "bill":
        return f"Fee Statement — {school_name}"
    if receipt_type == "invoice":
        return f"Invoice {d.get('invoice_number', '')} — {d.get('bill_title', 'School Fees')} — {school_name}"
    status_label = "Fully Paid" if d.get("payment_status") == "paid" else "Partial Payment"
    return f"Payment Receipt ({status_label}) — {school_name}"


def receipt_email_plain_body(message: str, receipt_url: str = "") -> str:
    """Plain-text part of a receipt email (the HTML receipt is sent alongside it)."""
    plain_body = message
    if receipt_url:
        plain_body += f"\nView online: {receipt_url}"
    plain_body += "\n\nPowered by Schooldom — https://schooldom.academy"
    return plain_body


def send_payment_receipt(
    to_email: str,
    message: str,
    receipt_url: str = "",
    data: dict = None,
    receipt_type: str = "receipt",
) -> dict:
    """Send payment receipt/bill as an HTML email with the receipt attached as receipt.html."""
    if not to_email:
        return {"sent": False, "channel": "none", "error": "No email address"}
    try:
        from django.core.mail import EmailMultiAlternatives
        from django.template.loader import render_to_string

        d = data or {}
        subject = receipt_email_subject(receipt_type, d)

        class _Link:
            pass

        link_obj = _Link()
        link_obj.receipt_type = receipt_type
        link_obj.created_at = timezone.now()
        link_obj.expires_at = timezone.now() + timedelta(days=90)

        html_body = render_to_string("finance/receipt.html", {"link": link_obj, "data": d})

        plain_body = receipt_email_plain_body(message, receipt_url)

        em = EmailMultiAlternatives(
            subject=subject,
            body=plain_body,
            from_email=None,
            to=[to_email],
        )
        em.attach_alternative(html_body, "text/html")
        em.attach("receipt.html", html_body, "text/html")
        em.send()

        logger.info("Receipt email sent to %s (type=%s)", to_email, receipt_type)
        return {"sent": True, "channel": "email"}
    except Exception as exc:
        logger.error("Receipt email to %s failed: %s", to_email, exc)
        return {"sent": False, "channel": "none", "email_error": str(exc)}


def send_payslip_email(to_email: str, data: dict, receipt_url: str = "") -> dict:
    """Send a payslip as an HTML email, same shape as send_payment_receipt but
    for receipt_type='payslip' - reuses finance/receipt.html's payslip branch
    rather than a second template/pipeline."""
    if not to_email:
        return {"sent": False, "channel": "none", "email_error": "No email address"}
    try:
        from django.core.mail import EmailMultiAlternatives
        from django.template.loader import render_to_string

        d = data or {}
        school_name = d.get("school_name") or "School"
        staff_name = d.get("staff_name") or "Employee"
        period = d.get("period") or ""
        subject = f"Payslip ({period}) — {school_name}"

        class _Link:
            pass

        link_obj = _Link()
        link_obj.receipt_type = "payslip"
        link_obj.created_at = timezone.now()
        link_obj.expires_at = timezone.now() + timedelta(days=90)

        html_body = render_to_string("finance/receipt.html", {"link": link_obj, "data": d})

        plain_body = f"{school_name}: payslip for {staff_name} ({period}). Net pay: {_format_naira(Decimal(str(d.get('net_salary') or '0')))}."
        if receipt_url:
            plain_body += f"\nView online: {receipt_url}"
        plain_body += "\n\nPowered by Schooldom — https://schooldom.academy"

        em = EmailMultiAlternatives(subject=subject, body=plain_body, from_email=None, to=[to_email])
        em.attach_alternative(html_body, "text/html")
        em.attach("payslip.html", html_body, "text/html")
        em.send()

        logger.info("Payslip email sent to %s (period=%s)", to_email, period)
        return {"sent": True, "channel": "email"}
    except Exception as exc:
        logger.error("Payslip email to %s failed: %s", to_email, exc)
        return {"sent": False, "channel": "none", "email_error": str(exc)}


def _plain_amount(value) -> str:
    """Format an amount without a currency symbol or decorative decimals.

    Keeps SMS receipts short - the ₦ sign is non-ASCII and gets stripped by
    _sms_safe_text anyway, so writing plain numbers avoids relying on that.
    """
    d = Decimal(str(value))
    if d == d.to_integral_value():
        return f"{d:,.0f}"
    return f"{d:,.2f}"


def build_paystack_receipt_message(
    student_name: str,
    class_name: str,
    amount_paid: Decimal,
    fee_total: Decimal,
    payment_status: str,
    school_name: str = "",
    balance_remaining: Decimal = None,
) -> str:
    """Build a compact SMS/WhatsApp receipt for a Paystack payment (kept short to fit
    within the 160-char SMS limit alongside the receipt link).

    `amount_paid` is what was received in *this* transaction (used for the
    "X received" text). `balance_remaining` is the fee's true outstanding
    balance *after* this payment - pass it explicitly whenever the fee had a
    prior balance, since `fee_total - amount_paid` only equals the true
    remaining balance for a fee's very first payment.
    """
    prefix = school_name if school_name else "School"
    class_tag = f" ({class_name})" if class_name else ""
    if payment_status == "paid":
        return f"{prefix}: {_plain_amount(amount_paid)} received for {student_name}{class_tag}. Fees FULLY PAID."
    remaining = (
        Decimal(str(balance_remaining))
        if balance_remaining is not None
        else Decimal(str(fee_total)) - Decimal(str(amount_paid))
    )
    return f"{prefix}: {_plain_amount(amount_paid)} received for {student_name}{class_tag}. Outstanding: {_plain_amount(remaining)}."


def allocate_split_payment(
    parent_id,
    amount_paid: Decimal,
    paystack_ref: str,
    transaction_id: str,
) -> dict:
    """
    Allocate a Paystack split payment across the parent's children's fees.

    `amount_paid` is what Paystack reports (total the parent paid).
    We consume fees in order (oldest-due first):
      - per fee cost to parent = tuition + 0.3% (schooldom_fee_for(tuition))
      - after all fees, ≈₦300 Paystack flat fee remains — that is NOT overpayment
      - any amount beyond that is credited to the parent's wallet

    Rules:
    - remaining >= tuition + 0.3%  → full payment (status=paid)
    - remaining > 0.3%             → partial (apply what's left minus 0.3%)
    - remaining <= 0.3%            → stop
    """
    from users.models import ParentProfile, User

    amount_paid = _as_decimal(amount_paid)

    try:
        parent_profile = ParentProfile.objects.select_related("user").get(user_id=parent_id)
        students = parent_profile.children.all()
    except ParentProfile.DoesNotExist:
        students = []

    parent_email = (parent_profile.user.email if parent_profile and parent_profile.user else "") or ""

    remaining = amount_paid
    allocations = []
    last_student = None

    # Locked for the same reason apply_bank_payment_to_student locks its fee
    # queryset: two distinct Paystack payments for the same parent/fee landing
    # within milliseconds of each other (a double-tap, or two webhook
    # deliveries racing) must not both read the fee as "still fully owed" and
    # each conclude they fully paid it - that double-books the same fee and
    # leaves the second payment's money with no record of where it went.
    # of=("self",) locks only the SchoolFee row - without it, Postgres raises
    # "FOR UPDATE cannot be applied to the nullable side of an outer join"
    # for every single row, because student__current_class is a SET_NULL (so
    # nullable) FK and select_related() joins it as a LEFT OUTER JOIN, which
    # Postgres refuses to lock. This made every online fee payment raise here
    # and get turned into an HTTP 400 - sqlite silently no-ops
    # select_for_update() instead of enforcing this, which is why it never
    # showed up in a local/test run.
    with transaction.atomic():
        unpaid_fees = list(
            SchoolFee.objects.select_for_update(of=("self",))
            .filter(
                student__in=students,
                status__in=[SchoolFee.STATUS_PENDING, SchoolFee.STATUS_OVERDUE, SchoolFee.STATUS_PARTIAL],
            )
            .select_related("student", "student__user", "student__user__tenant", "student__current_class")
            .order_by("due_date", "created_at")
        )

        # What each fee has already received, from the ledger rather than the
        # amount_paid column. This decides how much the parent is charged online:
        # reading the column missed cash and bank-transfer payments entirely, so a
        # parent who had part-paid at the front desk was billed for the whole fee
        # again and the school over-collected.
        prior_paid = bulk_fee_paid_amounts(unpaid_fees)

        for fee in unpaid_fees:
            if remaining <= 0:
                break

            already_paid = prior_paid.get(fee.id, Decimal("0.00"))
            tuition_left = fee.amount - already_paid
            if tuition_left <= 0:
                continue

            # Per-fee cost to parent = tuition + 0.3% Schooldom fee
            s_fee = schooldom_fee_for(tuition_left)
            total_due = tuition_left + s_fee

            student = fee.student
            student_name = student.user.get_full_name() if student and student.user else ""
            class_obj = getattr(student, "current_class", None)
            class_name = class_obj.name if class_obj else ""
            school_name = getattr(getattr(student, "user", None), "tenant", None)
            school_name = getattr(school_name, "name", "") if school_name else ""

            if remaining >= total_due:
                fee.amount_paid = already_paid + tuition_left
                fee.status = SchoolFee.STATUS_PAID
                fee.payment_date = timezone.now()
                fee.last_payment_date = timezone.now()
                fee.paystack_ref = paystack_ref
                fee.save(update_fields=["amount_paid", "status", "payment_date", "last_payment_date", "paystack_ref", "updated_at"])

                FeeAllocation.objects.create(
                    fee=fee,
                    transaction_id=transaction_id,
                    amount_allocated=tuition_left,
                    paystack_fee_paid=Decimal("0.00"),
                    schooldom_fee_paid=s_fee,
                    status=FeeAllocation.STATUS_PAID,
                )
                allocations.append({
                    "fee_id": str(fee.id),
                    "student_name": student_name,
                    "class": class_name,
                    "tuition_paid": float(tuition_left),
                    "status": "paid",
                    "remaining_balance": 0,
                })
                remaining -= total_due
                last_student = student

                if parent_email:
                    tenant_obj = getattr(getattr(student, "user", None), "tenant", None)
                    receipt_data = {
                        "type": "receipt",
                        "school_name": school_name,
                        "student_name": student_name,
                        "class_name": class_name,
                        "amount_paid": str(tuition_left),
                        "fee_total": str(fee.amount),
                        "balance_remaining": "0.00",
                        "payment_status": "paid",
                        "payment_date": timezone.now().strftime("%d %b %Y"),
                        "reference": paystack_ref,
                    }
                    receipt_url = create_receipt_link(receipt_data, tenant=tenant_obj)
                    send_payment_receipt(
                        parent_email,
                        build_paystack_receipt_message(student_name, class_name, tuition_left, fee.amount, "paid", school_name),
                        receipt_url=receipt_url,
                        data=receipt_data,
                        receipt_type="receipt",
                    )

            elif remaining > s_fee:
                allocated = remaining - s_fee
                fee.amount_paid = already_paid + allocated
                fee.status = SchoolFee.STATUS_PARTIAL
                fee.last_payment_date = timezone.now()
                fee.paystack_ref = paystack_ref
                fee.save(update_fields=["amount_paid", "status", "last_payment_date", "paystack_ref", "updated_at"])

                FeeAllocation.objects.create(
                    fee=fee,
                    transaction_id=transaction_id,
                    amount_allocated=allocated,
                    paystack_fee_paid=Decimal("0.00"),
                    schooldom_fee_paid=s_fee,
                    status=FeeAllocation.STATUS_PARTIAL,
                )
                balance_left = tuition_left - allocated
                allocations.append({
                    "fee_id": str(fee.id),
                    "student_name": student_name,
                    "class": class_name,
                    "tuition_paid": float(allocated),
                    "status": "partial",
                    "remaining_balance": float(balance_left + schooldom_fee_for(balance_left)),
                })
                remaining = Decimal("0.00")
                last_student = student

                if parent_email:
                    tenant_obj = getattr(getattr(student, "user", None), "tenant", None)
                    balance_remaining = tuition_left - allocated
                    receipt_data = {
                        "type": "receipt",
                        "school_name": school_name,
                        "student_name": student_name,
                        "class_name": class_name,
                        "amount_paid": str(allocated),
                        "fee_total": str(fee.amount),
                        "balance_remaining": str(balance_remaining),
                        "payment_status": "partial",
                        "payment_date": timezone.now().strftime("%d %b %Y"),
                        "reference": paystack_ref,
                    }
                    receipt_url = create_receipt_link(receipt_data, tenant=tenant_obj)
                    send_payment_receipt(
                        parent_email,
                        build_paystack_receipt_message(
                            student_name, class_name, allocated, fee.amount, "partial", school_name,
                            balance_remaining=balance_remaining,
                        ),
                        receipt_url=receipt_url,
                        data=receipt_data,
                        receipt_type="receipt",
                    )
            else:
                # Too little left to even cover this fee's Schooldom markup for a
                # partial payment - stop allocating, but do NOT zero `remaining`
                # here. Whatever's left is real leftover money and must flow into
                # the overpayment/credit-balance check below rather than being
                # silently discarded.
                break

    # After allocating all fees, ≈₦300 Paystack flat fee remains in `remaining`.
    # That is NOT overpayment — it was charged to parent to cover Paystack's processing.
    # Only credit to wallet if there's genuine surplus beyond the Paystack flat fee.
    overpayment = Decimal("0.00")
    surplus = remaining - PAYSTACK_FLAT_FEE
    if surplus > Decimal("0.50"):   # 50 kobo threshold to avoid floating-point noise
        overpayment = surplus
        # Wallets are student-only (ensure_student_wallet rejects any other
        # role) - a parent's payment can span several children, so credit the
        # last student whose fee actually received part of this payment. If
        # no fee was touched at all (every child was already fully paid, so
        # this was pure prepayment), fall back to the parent's first child.
        credit_student = last_student
        if credit_student is None and students:
            credit_student = students[0] if not hasattr(students, "first") else students.first()
        if credit_student is not None:
            try:
                wallet = ensure_student_wallet(credit_student.user)
                credit_wallet(
                    wallet,
                    overpayment,
                    Transaction.ADJUSTMENT_CREDIT,
                    generate_reference("OVP"),
                    f"Overpayment carried to credit balance - Paystack {paystack_ref}",
                    metadata={
                        "paystack_ref": paystack_ref,
                        "source": "paystack_split",
                        "student_id": str(credit_student.id),
                    },
                )
            except Exception:
                logger.exception(
                    "Failed to credit overpayment of %s to student %s for Paystack ref %s.",
                    overpayment, credit_student.id, paystack_ref,
                )
                record_finance_activity(
                    getattr(parent_profile.user, "tenant", None) if parent_profile else None,
                    None,
                    "overpayment_uncredited",
                    f"Could not credit overpayment for Paystack transaction {paystack_ref}.",
                    amount=overpayment,
                    reference=paystack_ref,
                    metadata={"parent_id": str(parent_id), "student_id": str(credit_student.id)},
                )
        else:
            logger.warning(
                "Overpayment of %s on Paystack ref %s has no resolvable student to credit (parent_id=%s).",
                overpayment, paystack_ref, parent_id,
            )
            record_finance_activity(
                getattr(parent_profile.user, "tenant", None) if parent_profile else None,
                None,
                "overpayment_uncredited",
                f"Overpayment on Paystack transaction {paystack_ref} has no student to credit.",
                amount=overpayment,
                reference=paystack_ref,
                metadata={"parent_id": str(parent_id)},
            )

    if allocations:
        record_finance_activity(
            getattr(parent_profile.user, "tenant", None),
            None,
            "paystack_split_payment",
            f"Paystack payment {paystack_ref}: {len(allocations)} fee(s) allocated",
            amount=amount_paid - overpayment,
            reference=paystack_ref,
            metadata={"transaction_id": str(transaction_id), "allocations": allocations},
        )

    return {
        "allocations": allocations,
        "overpayment": float(overpayment),
        "total_allocated": float(amount_paid - overpayment),
        "allocated_count": len([a for a in allocations if a["status"] in ("paid", "partial")]),
    }


def process_paystack_webhook(data: dict) -> dict:
    """
    Process a Paystack webhook event for split payments.
    
    Args:
        data: Webhook payload data
        
    Returns:
        dict: Processing result
    """
    event = data.get('event')

    if event not in ('charge.success', 'charge.failed'):
        return {'status': 'ignored', 'event': event}

    transaction_data = data.get('data', {})
    reference = transaction_data.get('reference')
    channel = transaction_data.get('channel', '')
    metadata = transaction_data.get('metadata') or {}

    if event == 'charge.failed':
        # Only the SMS bundle purchase flow reacts automatically to a reported failure
        # today - every other payment type (fees, Kids Monitor, DVA) only ever reacted to
        # charge.success before this change and continues to do so, to avoid altering
        # behavior this feature wasn't asked to touch.
        if metadata.get('type') == 'sms_bundle' or str(reference or '').startswith('SMSW'):
            try:
                mark_sms_wallet_purchase_failed(reference, verification=transaction_data)
                return {'status': 'success', 'type': 'sms_bundle', 'reference': reference}
            except Exception as exc:
                logger.warning("SMS bundle charge.failed webhook %s: %s", reference, exc)
                return {'status': 'ignored', 'type': 'sms_bundle', 'reference': reference}
        return {'status': 'ignored', 'event': event}

    # Kids/Child Monitor subscription payment — activate even if the browser
    # popup callback never fired (closed tab, network drop, etc.)
    if metadata.get('type') == 'kids_monitor' or str(reference or '').startswith('km-'):
        from users.models import KidsMonitorSubscription
        sub = KidsMonitorSubscription.objects.filter(paystack_ref=reference).first()
        if not sub and metadata.get('parent_id'):
            from users.models import ParentProfile
            parent = ParentProfile.objects.filter(id=metadata['parent_id']).first()
            if parent:
                sub = KidsMonitorSubscription.objects.filter(parent=parent).first()
        if sub:
            if not sub.is_currently_active:
                activate_kids_monitor_subscription(sub.parent, sub.school, reference=reference or sub.paystack_ref)
                logger.info("Kids Monitor activated via webhook: ref=%s parent=%s", reference, sub.parent_id)
            return {'status': 'success', 'type': 'kids_monitor', 'reference': reference}
        logger.warning("Kids Monitor webhook %s: no matching subscription", reference)
        return {'status': 'ignored', 'type': 'kids_monitor', 'reference': reference}

    # SMS bundle purchase — credit the school's SMS wallet even if the browser
    # popup callback never fired.
    if metadata.get('type') == 'sms_bundle' or str(reference or '').startswith('SMSW'):
        try:
            credit_sms_wallet_from_purchase(reference, verification=transaction_data)
            return {'status': 'success', 'type': 'sms_bundle', 'reference': reference}
        except Exception as exc:
            logger.warning("SMS bundle webhook %s failed: %s", reference, exc)
            return {'status': 'ignored', 'type': 'sms_bundle', 'reference': reference}

    # Activation token (credit) purchase — credit the school's pool even if
    # the browser popup callback never fired, same fallback pattern as SMS
    # bundles and Kids Monitor above. Catching it here matters for a second
    # reason too: every charge.success webhook whose reference matches
    # nothing above falls through to the generic "unknown reference ->
    # create a Transaction" branch further down, which has no idea this
    # reference belongs to ActivationCreditTransaction instead. Without this
    # check, every activation-credit webhook landed there and left a stray,
    # permanently ALLOCATION_PENDING Transaction behind for money that the
    # browser-triggered verify call had already credited correctly.
    if metadata.get('purpose') == 'activation_tokens' or str(reference or '').startswith('CRP'):
        try:
            verify_activation_credit_purchase(reference, verification=transaction_data)
            return {'status': 'success', 'type': 'activation_tokens', 'reference': reference}
        except ActivationCreditTransaction.DoesNotExist:
            logger.warning("Activation token webhook %s: no matching purchase record", reference)
            return {'status': 'ignored', 'type': 'activation_tokens', 'reference': reference}
        except Exception as exc:
            logger.warning("Activation token webhook %s failed: %s", reference, exc)
            return {'status': 'ignored', 'type': 'activation_tokens', 'reference': reference}

    # Dedicated virtual account payment (DVA / dedicated_nuban)
    if channel == 'dedicated_nuban':
        # Paystack returns these keys with a null value (not omitted) when a charge
        # has none - e.g. a pure inbound bank transfer never goes through our own
        # /paystack/initialize/ flow, so it carries no metadata at all. dict.get(key, {})
        # only applies that default when the key is missing, not when its value is
        # None, so this used to raise AttributeError on every single DVA webhook call
        # and get turned into an HTTP 400 by the view - no payment via bank transfer
        # ever got credited.
        account_number = (
            (transaction_data.get('authorization') or {}).get('receiver_bank_account_number')
            or (transaction_data.get('dedicated_account') or {}).get('account_number')
            or ''
        )
        amount_kobo = transaction_data.get('amount', 0)
        amount_naira = Decimal(str(amount_kobo)) / 100

        from core.models import SchoolTenant
        # Attempt to identify tenant from metadata (reuse the already null-safe
        # `metadata` computed above rather than re-reading transaction_data).
        tenant = None
        meta_tenant_id = metadata.get('school_id')
        if meta_tenant_id:
            try:
                tenant = SchoolTenant.objects.get(id=meta_tenant_id)
            except SchoolTenant.DoesNotExist:
                pass

        return process_virtual_account_payment(
            tenant=tenant,
            account_number=account_number,
            amount_naira=amount_naira,
            paystack_reference=reference or f"DVA-{account_number}-{amount_kobo}",
            metadata={'webhook_data': transaction_data},
        )
    
    if not reference:
        raise ValueError("No transaction reference in webhook")
    
    # Find the transaction record
    try:
        tx = Transaction.objects.get(paystack_ref=reference)
    except Transaction.DoesNotExist:
        # Create a new transaction if not found
        # This handles webhook arriving before our callback
        tx = Transaction.objects.create(
            paystack_ref=reference,
            amount=_as_decimal(transaction_data.get('amount', 0)) / 100,
            tx_type=Transaction.SPLIT_PAYMENT,
            status=Transaction.STATUS_PENDING,
            reference=generate_reference('SPL'),
            provider='paystack',
            metadata={'webhook_data': transaction_data}
        )
    
    if tx.status == Transaction.STATUS_SUCCESS:
        return {'status': 'already_processed', 'reference': reference}

    # Verify the transaction (network call - deliberately done before the
    # row lock below, so a slow Paystack API call never holds a DB lock).
    try:
        verification = verify_paystack_transaction(reference)
    except Exception as e:
        return {'status': 'error', 'message': str(e)}

    # Check if successful
    if verification.get('status') != 'success':
        tx.status = Transaction.STATUS_FAILED
        tx.metadata = {**tx.metadata, 'verification': verification}
        tx.save()
        return {'status': 'failed', 'reference': reference}

    amount_paid = Decimal(str(verification.get('amount', 0))) / 100

    # Row-locked check-and-flip: Paystack retries webhooks on timeout, and a
    # client-side "verify" poll can race the webhook for the same reference.
    # Whichever request gets here first while status is still non-SUCCESS is
    # the sole winner that proceeds to allocate_split_payment below; any
    # concurrent request that finds status already SUCCESS (because it lost
    # the race and blocked on select_for_update until the winner committed)
    # must return without re-allocating the same payment a second time.
    with transaction.atomic():
        locked_tx = Transaction.objects.select_for_update().get(pk=tx.pk)
        already_processed = locked_tx.status == Transaction.STATUS_SUCCESS
        if not already_processed:
            locked_tx.status = Transaction.STATUS_SUCCESS
            locked_tx.amount = amount_paid
            locked_tx.metadata = {**locked_tx.metadata, 'verification': verification}
            locked_tx.save()
        tx = locked_tx

    if already_processed:
        return {'status': 'already_processed', 'reference': reference}

    # Allocate payment
    parent_id = tx.metadata.get('parent_id') or tx.parent_id
    if not parent_id:
        return {'status': 'error', 'message': 'No parent ID found'}

    allocation_result = allocate_split_payment(
        parent_id=parent_id,
        amount_paid=amount_paid,
        paystack_ref=reference,
        transaction_id=tx.id
    )

    # Update transaction allocation status
    if allocation_result['overpayment'] > 0:
        tx.allocation_status = Transaction.ALLOCATION_OVERPAID
    elif any(a['status'] == 'partial' for a in allocation_result['allocations']):
        tx.allocation_status = Transaction.ALLOCATION_PARTIAL
    else:
        tx.allocation_status = Transaction.ALLOCATION_ALLOCATED

    tx.fee_ids = [a['fee_id'] for a in allocation_result['allocations'] if a.get('fee_id')]
    tx.save()

    return {
        'status': 'success',
        'reference': reference,
        'allocation': allocation_result
    }


def initialize_paystack_school_fee_payment(
    parent_user,
    fee_ids: list,
    callback_url: str = ""
) -> dict:
    """
    Initialize a Paystack split payment for school fees.
    
    Args:
        parent_user: Parent user object
        fee_ids: List of SchoolFee IDs to pay
        callback_url: Optional callback URL
        
    Returns:
        dict: Payment initialization result
    """
    # Get payment breakdown
    breakdown = get_fee_payment_breakdown(fee_ids)
    
    # Get school from fees
    fees = SchoolFee.objects.filter(id__in=fee_ids)
    if not fees.exists():
        raise ValueError("No valid fees found")
    
    # Get first fee's school (assuming all fees are for same school)
    first_fee = fees.first()
    school = first_fee.student.user.tenant if first_fee.student else None
    
    if not school:
        raise ValueError("School not found for fees")
    
    # Get or create admin wallet — ensure school subaccount exists
    admin_wallet = get_or_create_admin_wallet(school)

    # Clear a subaccount that was deleted on the Paystack dashboard so a
    # fresh one is recreated below instead of failing the payment.
    if admin_wallet.subaccount_code:
        sync = sync_school_subaccount_with_paystack(school)
        if sync.get("cleared"):
            admin_wallet.refresh_from_db()

    if not admin_wallet.subaccount_code:
        if not admin_wallet.bank_account_number or not admin_wallet.bank_code:
            raise ValueError("School bank account not configured. Set up the school's bank details first.")
        subaccount = create_paystack_subaccount(
            business_name=school.name,
            bank_code=admin_wallet.bank_code,
            account_number=admin_wallet.bank_account_number,
        )
        admin_wallet.subaccount_code = subaccount['subaccount_code']
        admin_wallet.save(update_fields=['subaccount_code', 'updated_at'])

    # Create pending transaction record
    reference = generate_reference('PAY')
    fee_ids_str = [str(f) for f in fee_ids]
    tx = Transaction.objects.create(
        parent_id=parent_user.id,
        school_id=school.id,
        amount=Decimal(str(breakdown['grand_total'])),
        tuition_amount=Decimal(str(breakdown['subtotal'])),
        schooldom_markup=Decimal(str(breakdown['schooldom_fee_total'])),
        paystack_fee_amount=Decimal(str(breakdown['paystack_fee'])),
        tx_type=Transaction.SPLIT_PAYMENT,
        status=Transaction.STATUS_PENDING,
        reference=reference,
        provider='paystack',
        fee_ids=fee_ids_str,
        metadata={
            'fee_ids': fee_ids_str,
            'parent_id': str(parent_user.id),
            'breakdown': breakdown,
        },
    )

    # Initialize Paystack split payment
    # transaction_charge = 0.3% schooldom fees + ₦300 Paystack flat → all goes to main account
    # bearer = "account" → Schooldom main account pays Paystack's actual processing fee
    # school subaccount receives: grand_total − transaction_charge = exact tuition total
    payment_data = initialize_paystack_split_payment(
        email=parent_user.email,
        amount=Decimal(str(breakdown['grand_total'])),
        subaccount_code=admin_wallet.subaccount_code,
        transaction_charge=Decimal(str(breakdown['transaction_charge'])),
        metadata={
            'parent_id': str(parent_user.id),
            'transaction_id': str(tx.id),
            'fee_ids': fee_ids_str,
            'school_id': str(school.id),
        },
        callback_url=callback_url,
    )
    
    # Update transaction with Paystack reference
    tx.paystack_ref = payment_data['reference']
    tx.save()
    
    return {
        'authorization_url': payment_data['authorization_url'],
        'reference': payment_data['reference'],
        'transaction_id': str(tx.id),
        'breakdown': breakdown,
        'access_code': payment_data.get('access_code', ''),
        'amount': breakdown['grand_total']
    }


def get_school_payment_split_status(school) -> dict:
    """
    Get payment split configuration status for a school.
    
    Args:
        school: School tenant object
        
    Returns:
        dict: Split configuration status
    """
    admin_wallet = get_or_create_admin_wallet(school)

    # If the subaccount was deleted on the Paystack dashboard, clear it locally
    # so the setup screen offers a fresh setup instead of a dead code.
    sync = {"cleared": False}
    if admin_wallet.subaccount_code:
        sync = sync_school_subaccount_with_paystack(school)
        if sync.get("cleared"):
            admin_wallet.refresh_from_db()

    return {
        'school_name': school.name,
        'subaccount_cleared': sync.get('cleared', False),
        'has_subaccount': bool(admin_wallet.subaccount_code),
        'has_split': bool(admin_wallet.split_code),
        'subaccount_code': admin_wallet.subaccount_code,
        'split_code': admin_wallet.split_code,
        'has_bank_details': bool(
            admin_wallet.bank_account_number and 
            admin_wallet.bank_code and 
            admin_wallet.bank_account_name
        ),
        'bank_name': admin_wallet.bank_code,
        'account_name': admin_wallet.bank_account_name,
        'account_number': admin_wallet.bank_account_number[:4] + '****' if admin_wallet.bank_account_number else ''
    }


# ============================================================
# END OF PAYSTACK SPLIT PAYMENT INTEGRATION
# ============================================================


def _flutterwave_headers():
    secret = getattr(settings, "FLUTTERWAVE_SECRET_KEY", "")
    if not secret:
        raise RuntimeError("FLUTTERWAVE_SECRET_KEY is not configured.")
    return {
        "Authorization": f"Bearer {secret}",
        "Content-Type": "application/json",
    }


def _flutterwave_base_url():
    return getattr(settings, "FLUTTERWAVE_BASE_URL", "https://api.flutterwave.com/v3").rstrip("/")


def _flutterwave_json(response):
    try:
        return response.json()
    except ValueError:
        response.raise_for_status()
        return {}


def active_payment_provider():
    provider = str(getattr(settings, "PAYMENT_PROVIDER", "flutterwave") or "flutterwave").strip().lower()
    return provider if provider in {"flutterwave", "kuda", "paystack"} else "flutterwave"


def _provider_success_status(value):
    return str(value or "").strip().lower() in {"success", "successful", "completed", "complete", "paid"}


def _kuda_headers():
    headers = {"Content-Type": "application/json"}
    api_key = getattr(settings, "KUDA_API_KEY", "")
    client_id = getattr(settings, "KUDA_CLIENT_ID", "")
    client_secret = getattr(settings, "KUDA_CLIENT_SECRET", "")
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    if client_id:
        headers["X-Client-Id"] = client_id
    if client_secret:
        headers["X-Client-Secret"] = client_secret
    return headers


def _kuda_base_url():
    base_url = getattr(settings, "KUDA_BASE_URL", "")
    if not base_url:
        raise RuntimeError("KUDA_BASE_URL is not configured.")
    return base_url.rstrip("/")


def _kuda_json(response):
    try:
        data = response.json()
    except ValueError:
        response.raise_for_status()
        return {}
    if response.status_code >= 400:
        raise RuntimeError(data.get("message") or data.get("error") or "Kuda request failed.")
    return data


def _kuda_collection_account():
    account_number = getattr(settings, "KUDA_COLLECTION_ACCOUNT_NUMBER", "")
    if not account_number:
        raise RuntimeError("KUDA_COLLECTION_ACCOUNT_NUMBER is not configured.")
    return {
        "bank_name": getattr(settings, "KUDA_COLLECTION_BANK_NAME", "Kuda Microfinance Bank"),
        "account_name": getattr(settings, "KUDA_COLLECTION_ACCOUNT_NAME", "SchoolDom"),
        "account_number": account_number,
    }


def _kuda_account_from_response(data):
    payload = data.get("data") if isinstance(data.get("data"), dict) else data
    return {
        "account_number": str(
            payload.get("account_number")
            or payload.get("accountNumber")
            or payload.get("virtualAccountNumber")
            or payload.get("nuban")
            or ""
        ).strip(),
        "account_name": str(
            payload.get("account_name")
            or payload.get("accountName")
            or payload.get("virtualAccountName")
            or payload.get("name")
            or ""
        ).strip(),
        "bank_name": str(
            payload.get("bank_name")
            or payload.get("bankName")
            or payload.get("bank")
            or getattr(settings, "KUDA_COLLECTION_BANK_NAME", "Kuda Microfinance Bank")
        ).strip(),
        "reference": str(
            payload.get("reference")
            or payload.get("trackingReference")
            or payload.get("accountReference")
            or payload.get("id")
            or ""
        ).strip(),
        "status": str(payload.get("status") or payload.get("state") or "active").strip(),
        "raw": payload,
    }


def provision_kuda_admin_virtual_account(admin_wallet: AdminWallet, actor=None):
    """Create or return the Kuda virtual account assigned to a school admin wallet."""
    if admin_wallet.kuda_virtual_account_number:
        return admin_wallet
    if not admin_wallet.tenant_id:
        raise ValueError("A school tenant is required before creating a Kuda virtual account.")

    tenant = admin_wallet.tenant
    reference = f"SCH-{tenant.schema_name}-{admin_wallet.id}".upper()
    payload = {
        "reference": reference,
        "account_name": f"{tenant.name} Fees",
        "customer": {
            "name": tenant.name,
            "email": tenant.email or "",
            "phone": tenant.phone or "",
        },
        "metadata": {
            "tenant_id": str(tenant.id),
            "school_code": tenant.schema_name,
            "purpose": "school_fee_collection",
        },
    }
    response = requests.post(
        f"{_kuda_base_url()}/{getattr(settings, 'KUDA_VIRTUAL_ACCOUNT_ENDPOINT', '/virtual-accounts').lstrip('/')}",
        json=payload,
        headers=_kuda_headers(),
        timeout=getattr(settings, "KUDA_REQUEST_TIMEOUT", 25),
    )
    data = _kuda_json(response)
    account = _kuda_account_from_response(data)
    if not account["account_number"]:
        raise RuntimeError("Kuda did not return a virtual account number.")

    admin_wallet.kuda_virtual_account_number = account["account_number"]
    admin_wallet.kuda_virtual_account_name = account["account_name"] or payload["account_name"]
    admin_wallet.kuda_virtual_account_bank_name = account["bank_name"]
    admin_wallet.kuda_virtual_account_reference = account["reference"] or reference
    admin_wallet.kuda_virtual_account_status = account["status"]
    admin_wallet.kuda_virtual_account_metadata = account["raw"]
    admin_wallet.bank_account_number = admin_wallet.kuda_virtual_account_number
    admin_wallet.bank_account_name = admin_wallet.kuda_virtual_account_name
    admin_wallet.bank_code = admin_wallet.kuda_virtual_account_bank_name
    admin_wallet.save(
        update_fields=[
            "kuda_virtual_account_number",
            "kuda_virtual_account_name",
            "kuda_virtual_account_bank_name",
            "kuda_virtual_account_reference",
            "kuda_virtual_account_status",
            "kuda_virtual_account_metadata",
            "bank_account_number",
            "bank_account_name",
            "bank_code",
            "updated_at",
        ]
    )
    record_finance_activity(
        tenant,
        actor,
        "kuda_virtual_account_created",
        "Created Kuda school fee collection account.",
        reference=admin_wallet.kuda_virtual_account_reference,
        metadata={"account_number": admin_wallet.kuda_virtual_account_number},
    )
    return admin_wallet


def get_or_create_admin_wallet(tenant=None) -> AdminWallet:
    wallet, _ = AdminWallet.objects.get_or_create(tenant=tenant)
    return wallet


def record_finance_activity(tenant, actor, action, description, amount=Decimal("0.00"), currency="NGN", reference="", metadata=None):
    """Append an immutable finance audit record."""
    try:
        amount = Decimal(str(amount or "0.00")).quantize(Decimal("0.01"))
    except Exception:
        amount = Decimal("0.00")
    try:
        return FinanceLedgerLog.objects.create(
            tenant=tenant,
            actor=actor,
            action=str(action or "finance_activity")[:80],
            description=str(description or "Financial activity recorded.")[:255],
            amount=amount,
            currency=str(currency or "NGN")[:5],
            reference=str(reference or "")[:100],
            metadata=metadata or {},
        )
    except (OperationalError, ProgrammingError):
        return None


def get_or_create_activation_credit_pool(tenant=None) -> ActivationCreditPool:
    price = activation_credit_price_for_tenant(tenant)
    pool, _ = ActivationCreditPool.objects.get_or_create(
        tenant=tenant,
        defaults={"price_per_credit": price},
    )
    return pool


def extend_token_allocation(actor, allocation, new_expires_at, additional_credits: int = 0):
    """Extend, renew, or top up an existing TokenAllocation in place - never
    creates a new allocation row. If the allocation had already expired
    (revoked_at set) and the new expiry is in the future or open-ended, its
    original credits are re-credited to the pool, since renewing is expected
    to restore what expired. additional_credits (if any) is added on top,
    immediately. Either way, all three notification-sent flags are cleared so
    the 7-day/1-day/expired reminders can fire again against the new date."""
    from .models import TokenAllocation, ActivationCreditPool

    was_revoked = allocation.revoked_at is not None
    credited = 0
    old_expiry = allocation.expires_at

    with transaction.atomic():
        pool = ActivationCreditPool.objects.select_for_update().get(pk=allocation.pool_id)
        locked_allocation = TokenAllocation.objects.select_for_update().get(pk=allocation.pk)

        if was_revoked and (new_expires_at is None or new_expires_at >= timezone.localdate()):
            pool.balance += locked_allocation.credits
            credited += locked_allocation.credits
            locked_allocation.revoked_at = None

        if additional_credits > 0:
            pool.balance += additional_credits
            credited += additional_credits

        if credited:
            pool.save(update_fields=["balance", "updated_at"])

        locked_allocation.expires_at = new_expires_at
        locked_allocation.credits += additional_credits
        locked_allocation.notified_7d_at = None
        locked_allocation.notified_1d_at = None
        locked_allocation.notified_expired_at = None
        locked_allocation.save(update_fields=[
            "expires_at", "credits", "revoked_at",
            "notified_7d_at", "notified_1d_at", "notified_expired_at", "updated_at",
        ])
        allocation = locked_allocation

    record_finance_activity(
        allocation.tenant, actor, "token_allocation_extended",
        (
            f"Extended token allocation from {old_expiry or 'no expiry'} to {new_expires_at or 'no expiry'}"
            + (f", added {additional_credits} tokens" if additional_credits else "")
            + (f", re-credited {allocation.credits - additional_credits} previously-expired tokens" if credited and credited != additional_credits else "")
            + "."
        ),
        reference=str(allocation.id),
        metadata={"old_expiry": str(old_expiry), "new_expiry": str(new_expires_at), "additional_credits": additional_credits, "re_credited": credited - additional_credits if credited else 0},
    )
    return allocation


def is_non_k12_tenant(tenant) -> bool:
    return bool(tenant and (getattr(tenant, "school_type", "k12") or "k12") == "non_k12")


def activation_credit_price_for_tenant(tenant) -> Decimal:
    return NON_K12_ACTIVATION_CREDIT_PRICE if is_non_k12_tenant(tenant) else K12_ACTIVATION_CREDIT_PRICE


def activation_credit_duration_for_tenant(tenant):
    if is_non_k12_tenant(tenant):
        return NON_K12_TOKEN_DURATION_MONTHS, NON_K12_TOKEN_DURATION_DAYS
    return K12_TOKEN_DURATION_MONTHS, K12_TOKEN_DURATION_DAYS


def grant_school_registration_credits(tenant, credits=50, actor=None):
    """Gift activation tokens to a newly registered school."""
    credits = int(credits or 0)
    if credits <= 0:
        raise ValueError("tokens must be a positive number.")

    pool = get_or_create_activation_credit_pool(tenant)
    with transaction.atomic():
        locked_pool = ActivationCreditPool.objects.select_for_update().get(pk=pool.pk)
        locked_pool.balance += credits
        locked_pool.save(update_fields=["balance", "updated_at"])
        ActivationCreditTransaction.objects.create(
            pool=locked_pool,
            tx_type=ActivationCreditTransaction.ADJUSTMENT,
            status=ActivationCreditTransaction.STATUS_SUCCESS,
            credits=credits,
            price_per_credit=locked_pool.price_per_credit,
            amount=Decimal("0.00"),
            reference=generate_reference("GFT"),
            narration="New school registration bonus",
            provider="system",
            metadata={"bonus": "school_registration", "tenant_id": str(tenant.id) if tenant else ""},
            created_by=actor,
        )
    pool.refresh_from_db()
    return pool


def schoolgate_activate_full(tenant, actor=None):
    """Self-serve upgrade from SchoolGate to full School Management. The 50
    free registration credits a full sign-up gets were deliberately skipped
    at SchoolGate sign-up time (see users.views.create_school) - granted
    retroactively here, at the moment of activation, instead."""
    from core.tenant import SchoolTenant

    if tenant.product != SchoolTenant.PRODUCT_SCHOOLGATE:
        raise ValueError("This school is already on full School Management.")
    tenant.product = SchoolTenant.PRODUCT_FULL
    tenant.save(update_fields=["product"])
    return grant_school_registration_credits(tenant, credits=50, actor=actor)


def schoolgate_pricing(tenant):
    """Current SchoolGate billing figures for `tenant`: the flat one-time
    device fee, and the recurring per-student total for the plan on record
    (SchoolTenant.subscription_tier), based on today's active student
    count - not a term snapshot, since this is what the Attendance page
    shows before any payment for the term has been made."""
    from core.schoolgate import SCHOOLGATE_DEVICE_FEE, SCHOOLGATE_PLAN_PRICES
    from users.models import StudentProfile

    plan = tenant.subscription_tier if tenant.subscription_tier in SCHOOLGATE_PLAN_PRICES else "basic"
    student_count = StudentProfile.objects.filter(user__tenant=tenant, user__is_active=True).count()
    per_student_price = SCHOOLGATE_PLAN_PRICES[plan]
    return {
        "plan": plan,
        "student_count": student_count,
        "per_student_price": per_student_price,
        "recurring_total": Decimal(per_student_price * student_count),
        "device_fee": Decimal(SCHOOLGATE_DEVICE_FEE),
    }


def initialize_schoolgate_device_payment(tenant, actor):
    """One-time device fee - same amount on both plans, payable once ever."""
    from core.schoolgate import SchoolGatePayment, schoolgate_device_paid

    if schoolgate_device_paid(tenant):
        raise ValueError("The device fee has already been paid.")

    pricing = schoolgate_pricing(tenant)
    amount = pricing["device_fee"]
    reference = generate_reference("SGD")
    SchoolGatePayment.objects.create(
        tenant=tenant,
        payment_type=SchoolGatePayment.TYPE_DEVICE,
        amount=amount,
        reference=reference,
    )
    init_payload = initialize_payment_transaction(
        user=actor,
        amount=amount,
        reference=reference,
        metadata={"purpose": "schoolgate_device", "tenant_id": str(tenant.id)},
    )
    return {"reference": reference, "amount": amount, "provider": active_payment_provider(), **init_payload}


def initialize_schoolgate_termly_payment(tenant, actor):
    """Recurring per-student subscription for the school's CURRENT term -
    amount is a snapshot of today's plan price x active student count, so a
    later enrolment change never rewrites what this specific payment covers."""
    from core.schoolgate import SchoolGatePayment, schoolgate_current_term, schoolgate_term_paid

    term = schoolgate_current_term(tenant)
    if not term:
        raise ValueError("No active term found for this school yet.")
    if schoolgate_term_paid(tenant, term):
        raise ValueError("This term's subscription has already been paid.")

    pricing = schoolgate_pricing(tenant)
    if pricing["student_count"] <= 0:
        raise ValueError("Add students before paying the termly subscription.")

    amount = pricing["recurring_total"]
    reference = generate_reference("SGT")
    SchoolGatePayment.objects.create(
        tenant=tenant,
        payment_type=SchoolGatePayment.TYPE_TERMLY,
        term=term,
        plan=pricing["plan"],
        student_count=pricing["student_count"],
        per_student_price=pricing["per_student_price"],
        amount=amount,
        reference=reference,
    )
    init_payload = initialize_payment_transaction(
        user=actor,
        amount=amount,
        reference=reference,
        metadata={
            "purpose": "schoolgate_termly",
            "tenant_id": str(tenant.id),
            "term_id": term.id,
            "student_count": pricing["student_count"],
            "plan": pricing["plan"],
        },
    )
    return {"reference": reference, "amount": amount, "provider": active_payment_provider(), **init_payload}


def _bundle_kids_monitor_for_schoolgate_premium(tenant):
    """Premium SchoolGate includes Child Monitor for every parent at the
    school for free, bundled into the termly per-student price rather than
    billed to parents separately - activated the moment the termly payment
    for a premium school clears."""
    from users.models import ParentProfile

    parents = ParentProfile.objects.filter(children__user__tenant=tenant).distinct()
    for parent in parents:
        activate_kids_monitor_subscription(parent, tenant)


def verify_schoolgate_payment(reference, actor=None, verification: Optional[dict] = None):
    from core.schoolgate import SchoolGatePayment

    payment = SchoolGatePayment.objects.select_related("tenant", "term").get(reference=reference)
    if payment.status == SchoolGatePayment.STATUS_SUCCESSFUL:
        return payment

    verification = verification or verify_payment_transaction(reference)
    status_value = str(verification.get("status") or "").lower()
    amount_major = Decimal(str(verification.get("amount") or 0))
    # Flutterwave's transaction-level status is "successful"; Paystack's is
    # "success" - this dispatches to whichever provider actually processed
    # the payment (verify_payment_transaction), so checking only one left
    # every Paystack-routed payment here permanently marked FAILED - real
    # money received, token/payment never credited - regardless of whether
    # Paystack genuinely approved it.
    if status_value not in ("successful", "success"):
        payment.status = SchoolGatePayment.STATUS_FAILED
        payment.save(update_fields=["status"])
        raise ValueError("Payment not successful.")
    if amount_major < payment.amount:
        payment.status = SchoolGatePayment.STATUS_FAILED
        payment.save(update_fields=["status"])
        raise ValueError("Payment amount mismatch.")

    with transaction.atomic():
        locked = SchoolGatePayment.objects.select_for_update().get(pk=payment.pk)
        if locked.status != SchoolGatePayment.STATUS_SUCCESSFUL:
            locked.status = SchoolGatePayment.STATUS_SUCCESSFUL
            locked.paid_at = timezone.now()
            locked.save(update_fields=["status", "paid_at"])
            if locked.payment_type == SchoolGatePayment.TYPE_TERMLY and locked.plan == "premium":
                _bundle_kids_monitor_for_schoolgate_premium(locked.tenant)
        payment = locked
    return payment


def mark_schoolgate_payment_paid(payment, actor=None):
    """Superadmin manual override for a SchoolGatePayment paid outside
    Paystack (bank transfer, cash) - skips provider verification entirely,
    unlike verify_schoolgate_payment, but applies the same completion
    side-effect (a premium termly payment still bundles Child Monitor)."""
    from core.schoolgate import SchoolGatePayment

    if payment.status == SchoolGatePayment.STATUS_SUCCESSFUL:
        return payment
    with transaction.atomic():
        locked = SchoolGatePayment.objects.select_for_update().get(pk=payment.pk)
        if locked.status != SchoolGatePayment.STATUS_SUCCESSFUL:
            locked.status = SchoolGatePayment.STATUS_SUCCESSFUL
            locked.paid_at = timezone.now()
            locked.save(update_fields=["status", "paid_at"])
            if locked.payment_type == SchoolGatePayment.TYPE_TERMLY and locked.plan == "premium":
                _bundle_kids_monitor_for_schoolgate_premium(locked.tenant)
        payment = locked
    return payment


def schoolgate_admin_activate(tenant, payment_type, actor=None):
    """Get-or-create the relevant SchoolGatePayment row and mark it paid -
    for staff activating a school that paid offline and never went through
    the Paystack init flow at all (so there may be no existing row yet)."""
    from core.schoolgate import SchoolGatePayment, schoolgate_current_term, schoolgate_device_paid, schoolgate_term_paid

    if payment_type == SchoolGatePayment.TYPE_DEVICE:
        if schoolgate_device_paid(tenant):
            raise ValueError("The device fee is already marked paid.")
        pricing = schoolgate_pricing(tenant)
        payment = (
            SchoolGatePayment.objects.filter(
                tenant=tenant, payment_type=SchoolGatePayment.TYPE_DEVICE, status=SchoolGatePayment.STATUS_PENDING,
            )
            .order_by("-created_at")
            .first()
        )
        if not payment:
            payment = SchoolGatePayment.objects.create(
                tenant=tenant,
                payment_type=SchoolGatePayment.TYPE_DEVICE,
                amount=pricing["device_fee"],
                reference=generate_reference("SGD-ADM"),
            )
    elif payment_type == SchoolGatePayment.TYPE_TERMLY:
        term = schoolgate_current_term(tenant)
        if not term:
            raise ValueError("No active term found for this school yet.")
        if schoolgate_term_paid(tenant, term):
            raise ValueError("This term's subscription is already marked paid.")
        pricing = schoolgate_pricing(tenant)
        payment = (
            SchoolGatePayment.objects.filter(
                tenant=tenant, payment_type=SchoolGatePayment.TYPE_TERMLY, term=term, status=SchoolGatePayment.STATUS_PENDING,
            )
            .order_by("-created_at")
            .first()
        )
        if not payment:
            payment = SchoolGatePayment.objects.create(
                tenant=tenant,
                payment_type=SchoolGatePayment.TYPE_TERMLY,
                term=term,
                plan=pricing["plan"],
                student_count=pricing["student_count"],
                per_student_price=pricing["per_student_price"],
                amount=pricing["recurring_total"],
                reference=generate_reference("SGT-ADM"),
            )
    else:
        raise ValueError("Unknown SchoolGate payment type.")

    return mark_schoolgate_payment_paid(payment, actor=actor)


def get_or_create_student_activation_credit(student_profile) -> StudentActivationCredit:
    credit, _ = StudentActivationCredit.objects.get_or_create(student=student_profile)
    return credit


def bulk_get_or_create_activation_credits(students):
    """Batched equivalent of calling get_or_create_student_activation_credit
    for every student in `students` - one SELECT plus one bulk INSERT instead
    of up to 2 queries per student. Returns {student_id: StudentActivationCredit}."""
    students = list(students)
    if not students:
        return {}

    student_ids = [student.id for student in students]
    existing = {
        credit.student_id: credit
        for credit in StudentActivationCredit.objects.filter(student_id__in=student_ids)
    }
    missing_ids = [sid for sid in student_ids if sid not in existing]
    if missing_ids:
        StudentActivationCredit.objects.bulk_create(
            [StudentActivationCredit(student_id=sid) for sid in missing_ids],
            ignore_conflicts=True,
        )
        # Re-fetch rather than trust the just-built instances: with
        # ignore_conflicts=True a concurrent request could have already
        # created one of these (student is a OneToOneField, unique at the DB
        # level), so only a fresh read reflects which row actually won.
        for credit in StudentActivationCredit.objects.filter(student_id__in=missing_ids):
            existing[credit.student_id] = credit
    return existing


def ensure_student_wallet(user) -> Wallet:
    if getattr(user, "role", "") != "student":
        raise ValueError("Wallets can only be created for student accounts.")
    wallet, created = Wallet.objects.get_or_create(user=user)
    return wallet


def add_activation_credits_to_pool(tenant, credits, actor=None):
    credits = int(credits or 0)
    if credits <= 0:
        raise ValueError("tokens must be a positive number.")
    pool = get_or_create_activation_credit_pool(tenant)
    bonus_credits = activation_credit_bonus_for_purchase(credits)
    total_credits = credits + bonus_credits
    amount = pool.price_per_credit * credits
    with transaction.atomic():
        locked = ActivationCreditPool.objects.select_for_update().get(pk=pool.pk)
        locked.balance += total_credits
        amount = locked.price_per_credit * credits
        locked.save(update_fields=["balance", "updated_at"])
        ActivationCreditTransaction.objects.create(
            pool=locked,
            tx_type=ActivationCreditTransaction.PURCHASE,
            credits=credits,
            price_per_credit=locked.price_per_credit,
            amount=amount,
            reference=generate_reference("CRP"),
            narration="Activation token purchase",
            status=ActivationCreditTransaction.STATUS_SUCCESS,
            metadata={
                "purchased_credits": credits,
                "bonus_credits": bonus_credits,
                "total_credits": total_credits,
                "bonus_rule": f"{ACTIVATION_CREDIT_BONUS_AMOUNT} free per {ACTIVATION_CREDIT_BONUS_INTERVAL} purchased",
            },
            created_by=actor,
        )
    pool.refresh_from_db()
    return pool


def adjust_activation_credit_pool(tenant, credits, actor=None, narration="Super admin token adjustment"):
    credits = int(credits or 0)
    if credits == 0:
        raise ValueError("tokens must not be zero.")

    pool = get_or_create_activation_credit_pool(tenant)
    with transaction.atomic():
        locked = ActivationCreditPool.objects.select_for_update().get(pk=pool.pk)
        next_balance = locked.balance + credits
        if next_balance < 0:
            raise ValueError(f"Insufficient activation tokens. Available: {locked.balance}.")
        locked.balance = next_balance
        locked.save(update_fields=["balance", "updated_at"])
        ActivationCreditTransaction.objects.create(
            pool=locked,
            tx_type=ActivationCreditTransaction.ADJUSTMENT,
            status=ActivationCreditTransaction.STATUS_SUCCESS,
            credits=credits,
            price_per_credit=locked.price_per_credit,
            amount=Decimal("0.00"),
            reference=generate_reference("ADJ"),
            narration=narration,
            provider="system",
            metadata={"manual_adjustment": True, "tenant_id": str(tenant.id) if tenant else ""},
            created_by=actor,
        )
    pool.refresh_from_db()
    return pool


def initialize_flutterwave_transaction(user, amount: Decimal, reference: str, metadata=None, callback_url=""):
    user_name = user.email
    if hasattr(user, "get_full_name") and callable(user.get_full_name):
        user_name = user.get_full_name() or user.email

    payload = {
        "tx_ref": reference,
        "amount": str(_as_decimal(amount)),
        "currency": "NGN",
        "redirect_url": callback_url or getattr(settings, "FLUTTERWAVE_CALLBACK_URL", "") or "https://your-domain.com/verify-payment",
        "customer": {
            "email": user.email,
            "name": user_name,
        },
        "customizations": {
            "title": "EduConnect",
            "description": f"Payment - {reference}",
        },
        "metadata": {
            **(metadata or {}),
            "customer_name": user_name,
        },
    }

    response = requests.post(
        f"{_flutterwave_base_url()}/payments",
        json=payload,
        headers=_flutterwave_headers(),
        timeout=25,
    )
    data = _flutterwave_json(response)
    if data.get("status") != "success":
        raise RuntimeError(data.get("message") or "Unable to initialize Flutterwave payment.")
    payment_data = data.get("data") or {}
    checkout_link = payment_data.get("link") or payment_data.get("authorization_url")
    return {
        **payment_data,
        "link": checkout_link,
        "authorization_url": checkout_link,
    }


def verify_flutterwave_transaction(reference: str):
    response = requests.get(
        f"{_flutterwave_base_url()}/transactions/verify_by_reference?tx_ref={reference}",
        headers=_flutterwave_headers(),
        timeout=25,
    )
    data = _flutterwave_json(response)
    if data.get("status") != "success":
        raise RuntimeError(data.get("message") or "Unable to verify Flutterwave payment.")
    transaction_data = data.get("data") or {}
    if transaction_data.get("status") != "successful":
        raise RuntimeError("Payment was not successful.")
    return transaction_data


def _kuda_school_collection_account(user, actor=None):
    admin_wallet = get_or_create_admin_wallet(getattr(user, "tenant", None))
    if admin_wallet.kuda_virtual_account_number:
        return {
            "bank_name": admin_wallet.kuda_virtual_account_bank_name or "Kuda Microfinance Bank",
            "account_name": admin_wallet.kuda_virtual_account_name,
            "account_number": admin_wallet.kuda_virtual_account_number,
        }
    if active_payment_provider() == "kuda" and getattr(settings, "KUDA_BASE_URL", ""):
        admin_wallet = provision_kuda_admin_virtual_account(admin_wallet, actor=actor or user)
        return {
            "bank_name": admin_wallet.kuda_virtual_account_bank_name or "Kuda Microfinance Bank",
            "account_name": admin_wallet.kuda_virtual_account_name,
            "account_number": admin_wallet.kuda_virtual_account_number,
        }
    if admin_wallet.bank_account_number:
        return {
            "bank_name": admin_wallet.bank_code or "School bank",
            "account_name": admin_wallet.bank_account_name,
            "account_number": admin_wallet.bank_account_number,
        }
    return _kuda_collection_account()


def initialize_kuda_transaction(user, amount: Decimal, reference: str, metadata=None, callback_url=""):
    user_name = user.email
    if hasattr(user, "get_full_name") and callable(user.get_full_name):
        user_name = user.get_full_name() or user.email
    account = _kuda_school_collection_account(user, actor=user)
    amount = _as_decimal(amount)
    narration = f"SCH/KUDA/{reference}"
    return {
        "provider": "kuda",
        "status": "pending_bank_transfer",
        "reference": reference,
        "authorization_url": "",
        "link": "",
        "access_code": "",
        "amount": str(amount),
        "currency": "NGN",
        "customer": {"email": user.email, "name": user_name},
        "metadata": metadata or {},
        "bank_transfer": {
            **account,
            "amount": str(amount),
            "narration": narration,
            "reference": reference,
            "instructions": "Transfer the exact amount to this Kuda collection account and use the narration/reference shown.",
        },
    }


def verify_kuda_transaction(reference: str):
    endpoint = getattr(settings, "KUDA_TRANSACTION_VERIFY_ENDPOINT", "/transactions/{reference}")
    endpoint = endpoint.replace("{reference}", quote(str(reference), safe=""))
    response = requests.get(
        f"{_kuda_base_url()}/{endpoint.lstrip('/')}",
        headers=_kuda_headers(),
        timeout=getattr(settings, "KUDA_REQUEST_TIMEOUT", 25),
    )
    data = _kuda_json(response)
    transaction_data = data.get("data") if isinstance(data.get("data"), dict) else data
    status_value = transaction_data.get("status") or transaction_data.get("transactionStatus") or transaction_data.get("state")
    if not _provider_success_status(status_value):
        raise RuntimeError("Kuda payment was not successful.")
    return {
        **transaction_data,
        "status": "successful",
        "amount": transaction_data.get("amount") or transaction_data.get("Amount") or transaction_data.get("paid_amount") or 0,
        "provider": "kuda",
    }


def _payment_provider_for_reference(reference):
    reference = str(reference or "").strip()
    tx = Transaction.objects.filter(reference=reference).only("provider").first()
    if tx:
        return tx.provider or active_payment_provider()
    credit_tx = ActivationCreditTransaction.objects.filter(reference=reference).only("provider").first()
    if credit_tx:
        return credit_tx.provider or active_payment_provider()
    return active_payment_provider()


def initialize_payment_transaction(user, amount: Decimal, reference: str, metadata=None, callback_url=""):
    provider = active_payment_provider()
    if provider == "paystack":
        # This dispatcher is only ever used for pure Schooldom-revenue
        # purchases (activation tokens, wallet top-ups) - never school fees,
        # which always go through initialize_paystack_school_fee_payment's
        # subaccount-split flow instead. A plain, non-split Paystack payment
        # is the correct match here, same as SMS credits (see
        # initialize_sms_credit_purchase).
        return initialize_paystack_direct_payment(user.email, amount, reference, metadata=metadata, callback_url=callback_url)
    if provider == "kuda":
        return initialize_kuda_transaction(user, amount, reference, metadata=metadata, callback_url=callback_url)
    return initialize_flutterwave_transaction(user, amount, reference, metadata=metadata, callback_url=callback_url)


def verify_payment_transaction(reference: str):
    provider = _payment_provider_for_reference(reference)
    if provider == "paystack":
        return verify_paystack_transaction(reference)
    if provider == "kuda":
        return verify_kuda_transaction(reference)
    return verify_flutterwave_transaction(reference)


def initialize_activation_credit_purchase(tenant, credits, actor):
    credits = int(credits or 0)
    if credits <= 0:
        raise ValueError("tokens must be a positive number.")
    pool = get_or_create_activation_credit_pool(tenant)
    bonus_credits = activation_credit_bonus_for_purchase(credits)
    total_credits = credits + bonus_credits
    amount = pool.price_per_credit * credits
    reference = generate_reference("CRP")
    ActivationCreditTransaction.objects.create(
        pool=pool,
        tx_type=ActivationCreditTransaction.PURCHASE,
        status=ActivationCreditTransaction.STATUS_PENDING,
        credits=credits,
        price_per_credit=pool.price_per_credit,
        amount=amount,
        reference=reference,
        narration=f"Activation token purchase via {active_payment_provider().title()}",
        provider=active_payment_provider(),
        metadata={
            "tenant_id": str(tenant.id) if tenant else "",
            "credits": credits,
            "purchased_credits": credits,
            "bonus_credits": bonus_credits,
            "total_credits": total_credits,
            "bonus_rule": f"{ACTIVATION_CREDIT_BONUS_AMOUNT} free per {ACTIVATION_CREDIT_BONUS_INTERVAL} purchased",
        },
        created_by=actor,
    )
    init_payload = initialize_payment_transaction(
        user=actor,
        amount=amount,
        reference=reference,
        metadata={
            "purpose": "activation_tokens",
            "credits": credits,
            "purchased_credits": credits,
            "bonus_credits": bonus_credits,
            "total_credits": total_credits,
            "tenant_id": str(tenant.id) if tenant else "",
        },
    )
    ActivationCreditTransaction.objects.filter(reference=reference).update(
        metadata={
            "tenant_id": str(tenant.id) if tenant else "",
            "credits": credits,
            "purchased_credits": credits,
            "bonus_credits": bonus_credits,
            "total_credits": total_credits,
            "bonus_rule": f"{ACTIVATION_CREDIT_BONUS_AMOUNT} free per {ACTIVATION_CREDIT_BONUS_INTERVAL} purchased",
            "authorization_url": init_payload.get("authorization_url"),
            "access_code": init_payload.get("access_code"),
        }
    )
    return {"pool": pool, "reference": reference, "amount": amount, "provider": active_payment_provider(), **init_payload}


def verify_activation_credit_purchase(reference, actor=None, verification: Optional[dict] = None):
    tx = ActivationCreditTransaction.objects.select_related("pool").get(reference=reference)
    if tx.tx_type != ActivationCreditTransaction.PURCHASE:
        raise ValueError("Invalid activation token purchase reference.")
    if tx.status == ActivationCreditTransaction.STATUS_SUCCESS:
        return tx.pool

    verification = verification or verify_payment_transaction(reference)
    status_value = str(verification.get("status") or "").lower()
    # Paystack reports `amount` in kobo; Flutterwave and Kuda (verify_kuda_transaction,
    # verify_flutterwave_transaction) already report it in Naira. Treating every
    # provider's figure as kobo divided the Paystack case correctly but left a
    # genuine, full Flutterwave/Kuda payment looking 100x short of tx.amount below,
    # tripping the "amount_mismatch" failure on a payment that actually cleared.
    provider = _payment_provider_for_reference(reference)
    raw_amount = Decimal(str(verification.get("amount") or 0))
    amount_major = raw_amount / Decimal("100") if provider == "paystack" else raw_amount
    # Flutterwave's transaction-level status is "successful"; Paystack's is
    # "success" - this dispatches to whichever provider actually processed
    # the payment (verify_payment_transaction), so checking only one left
    # every Paystack-routed purchase here permanently marked FAILED - the
    # school's money received, tokens never credited - regardless of
    # whether Paystack genuinely approved it. This is the exact bug behind
    # "I paid, Paystack shows it went through, but the purchase shows
    # failed and no tokens arrived."
    if status_value not in ("successful", "success"):
        tx.status = ActivationCreditTransaction.STATUS_FAILED
        tx.metadata = {**tx.metadata, "verification": verification}
        tx.save(update_fields=["status", "metadata"])
        raise ValueError("Payment not successful.")
    if amount_major < tx.amount:
        tx.status = ActivationCreditTransaction.STATUS_FAILED
        tx.metadata = {**tx.metadata, "verification": verification, "reason": "amount_mismatch"}
        tx.save(update_fields=["status", "metadata"])
        raise ValueError("Payment amount mismatch.")

    with transaction.atomic():
        locked_pool = ActivationCreditPool.objects.select_for_update().get(pk=tx.pool_id)
        locked_tx = ActivationCreditTransaction.objects.select_for_update().get(pk=tx.pk)
        if locked_tx.status != ActivationCreditTransaction.STATUS_SUCCESS:
            bonus_credits = int((locked_tx.metadata or {}).get("bonus_credits") or activation_credit_bonus_for_purchase(locked_tx.credits))
            total_credits = int((locked_tx.metadata or {}).get("total_credits") or (locked_tx.credits + bonus_credits))
            locked_pool.balance += total_credits
            locked_pool.save(update_fields=["balance", "updated_at"])
            locked_tx.status = ActivationCreditTransaction.STATUS_SUCCESS
            locked_tx.metadata = {
                **locked_tx.metadata,
                "purchased_credits": int((locked_tx.metadata or {}).get("purchased_credits") or locked_tx.credits),
                "bonus_credits": bonus_credits,
                "total_credits": total_credits,
                "bonus_rule": f"{ACTIVATION_CREDIT_BONUS_AMOUNT} free per {ACTIVATION_CREDIT_BONUS_INTERVAL} purchased",
                "verification": verification,
            }
            locked_tx.save(update_fields=["status", "metadata"])
    tx.pool.refresh_from_db()
    return tx.pool


# ============================================================
# SMS WALLET ENGINE
#
# SchoolDom uses one shared eBulkSMS account/API key for every school; these
# functions meter each school's own usage against a prepaid credit balance
# funded via Paystack. Mirrors the ActivationCreditPool/ActivationCreditTransaction
# pattern above, with balance_before/balance_after added to every ledger row.
# ============================================================

# Credits are sold in blocks of 100 at a fixed rate - no partial blocks.
SMS_UNIT_BLOCK_SIZE = 100
SMS_UNIT_BLOCK_PRICE = Decimal("1000.00")
SMS_UNIT_CURRENCY = "NGN"
# Every school's SMS wallet starts with this many free credits.
SMS_WELCOME_CREDITS = 100
# Each outbound SMS costs this many wallet credits.
SMS_CREDITS_PER_MESSAGE = 1


class InsufficientSmsCreditsError(Exception):
    """Raised when a school's SMS wallet doesn't have enough credits for a send."""


class SmsWalletLockedError(Exception):
    """Raised when a school's SMS wallet has been locked (kill switch)."""


def get_or_create_sms_wallet(tenant) -> SmsWallet:
    wallet, created = SmsWallet.objects.get_or_create(tenant=tenant, defaults={"balance": SMS_WELCOME_CREDITS})
    if created and SMS_WELCOME_CREDITS:
        SmsWalletTransaction.objects.create(
            wallet=wallet,
            tx_type=SmsWalletTransaction.ADMIN_CREDIT,
            status=SmsWalletTransaction.STATUS_SUCCESS,
            credits=SMS_WELCOME_CREDITS,
            balance_before=0,
            balance_after=wallet.balance,
            reference=generate_reference("SMSF"),
            narration="Welcome credit - free SMS units for new schools",
        )
    return wallet


def sms_wallet_is_dry(tenant) -> bool:
    """True once a school's own SMS wallet can no longer afford even one
    more message. A deliberate carve-out from this codebase's usual "never
    let billing block the thing itself" rule (see send_wallet_sms's own
    callers, which just let the SMS silently not go out): for a gate/kiosk
    attendance scan specifically, the product decision is that a dry
    wallet should refuse the scan outright and say so on the terminal,
    rather than recording attendance while the parent notification quietly
    stops arriving with nobody noticing. Callers are responsible for
    exempting whatever doesn't draw from this wallet at all (e.g. a
    premium SchoolGate school's free-via-KudiSMS gate texts)."""
    wallet = get_or_create_sms_wallet(tenant)
    return wallet.balance < SMS_CREDITS_PER_MESSAGE


def initialize_sms_credit_purchase(tenant, units: int, actor) -> dict:
    """Start a Paystack-funded SMS credit purchase. Credits are sold in fixed blocks of
    SMS_UNIT_BLOCK_SIZE at SMS_UNIT_BLOCK_PRICE each - no partial blocks, no per-school
    pricing. Paystack-only (like Child Monitor), not routed through the multi-provider
    initialize_payment_transaction dispatcher."""
    units = int(units or 0)
    if units < SMS_UNIT_BLOCK_SIZE or units % SMS_UNIT_BLOCK_SIZE != 0:
        raise ValueError(f"SMS credits must be purchased in blocks of {SMS_UNIT_BLOCK_SIZE}, minimum {SMS_UNIT_BLOCK_SIZE}.")

    wallet = get_or_create_sms_wallet(tenant)
    amount = (Decimal(units) / SMS_UNIT_BLOCK_SIZE) * SMS_UNIT_BLOCK_PRICE
    reference = generate_reference("SMSW")

    tx = SmsWalletTransaction.objects.create(
        wallet=wallet,
        tx_type=SmsWalletTransaction.PURCHASE,
        status=SmsWalletTransaction.STATUS_PENDING,
        credits=units,
        amount=amount,
        reference=reference,
        narration=f"SMS credit purchase: {units} units",
        provider="paystack",
        metadata={
            "tenant_id": str(tenant.id) if tenant else "",
            "units": units,
        },
        created_by=actor,
    )

    # Do NOT also call Paystack's /transaction/initialize here - the frontend
    # opens this reference itself via PaystackPop.setup({ref, ...}), which
    # performs its own initialize/charge using the public key. Initializing
    # the same reference twice (once here with the secret key, again from
    # the browser) is rejected by Paystack as "Duplicate transaction
    # reference", so the popup never opens. This reference only needs to be
    # unique on our side; Paystack first sees it when the widget opens.
    return {
        "reference": reference,
        "authorization_url": "",
        "access_code": "",
        "amount": amount,
        "credits": units,
    }


def credit_sms_wallet_from_purchase(reference, verification: Optional[dict] = None) -> SmsWalletTransaction:
    """Verify a Paystack SMS bundle payment and credit the wallet. Idempotent - safe to
    call from both the webhook and the client-side verify request for the same payment."""
    tx = SmsWalletTransaction.objects.select_related("wallet", "wallet__tenant").get(reference=reference)
    if tx.tx_type != SmsWalletTransaction.PURCHASE:
        raise ValueError("Invalid SMS bundle purchase reference.")
    if tx.status == SmsWalletTransaction.STATUS_SUCCESS:
        return tx

    verification = verification or verify_paystack_transaction(reference)
    status_value = str(verification.get("status") or "").lower()
    # Paystack reports amount in kobo; tx.amount is stored in Naira.
    amount_major = Decimal(str(verification.get("amount") or 0)) / Decimal("100")
    if status_value != "success":
        tx.status = SmsWalletTransaction.STATUS_FAILED
        tx.metadata = {**tx.metadata, "verification": verification}
        tx.save(update_fields=["status", "metadata"])
        raise ValueError("Payment not successful.")
    if amount_major < tx.amount:
        tx.status = SmsWalletTransaction.STATUS_FAILED
        tx.metadata = {**tx.metadata, "verification": verification, "reason": "amount_mismatch"}
        tx.save(update_fields=["status", "metadata"])
        raise ValueError("Payment amount mismatch.")

    with transaction.atomic():
        locked_wallet = SmsWallet.objects.select_for_update().get(pk=tx.wallet_id)
        locked_tx = SmsWalletTransaction.objects.select_for_update().get(pk=tx.pk)
        if locked_tx.status != SmsWalletTransaction.STATUS_SUCCESS:
            balance_before = locked_wallet.balance
            locked_wallet.balance += locked_tx.credits
            locked_wallet.save(update_fields=["balance", "updated_at"])
            locked_tx.status = SmsWalletTransaction.STATUS_SUCCESS
            locked_tx.balance_before = balance_before
            locked_tx.balance_after = locked_wallet.balance
            locked_tx.metadata = {**locked_tx.metadata, "verification": verification}
            locked_tx.save(update_fields=["status", "balance_before", "balance_after", "metadata"])

    record_finance_activity(
        tx.wallet.tenant,
        None,
        "sms_wallet_credited",
        f"SMS wallet credited with {tx.credits} credits ({reference}).",
        amount=tx.amount,
        reference=reference,
    )
    tx.refresh_from_db()
    return tx


def cancel_sms_wallet_purchase(reference, tenant=None) -> SmsWalletTransaction:
    """Mark a pending SMS bundle purchase as cancelled (admin closed the Paystack popup
    without paying). Only ever transitions pending -> cancelled; a no-op if the payment
    already resolved to successful/failed/cancelled via the verify call or the webhook."""
    tx = SmsWalletTransaction.objects.select_related("wallet").get(reference=reference)
    if tx.tx_type != SmsWalletTransaction.PURCHASE:
        raise ValueError("Invalid SMS bundle purchase reference.")
    if tenant is not None and tx.wallet.tenant_id != getattr(tenant, "id", tenant):
        raise ValueError("Purchase reference not found.")

    with transaction.atomic():
        locked_tx = SmsWalletTransaction.objects.select_for_update().get(pk=tx.pk)
        if locked_tx.status == SmsWalletTransaction.STATUS_PENDING:
            locked_tx.status = SmsWalletTransaction.STATUS_CANCELLED
            locked_tx.save(update_fields=["status"])
    tx.refresh_from_db()
    return tx


def mark_sms_wallet_purchase_failed(reference, verification: Optional[dict] = None) -> SmsWalletTransaction:
    """Mark a pending SMS bundle purchase as failed (Paystack reported the charge did not
    succeed). Only ever transitions pending -> failed; a no-op if the payment already
    resolved some other way."""
    tx = SmsWalletTransaction.objects.select_related("wallet").get(reference=reference)
    if tx.tx_type != SmsWalletTransaction.PURCHASE:
        raise ValueError("Invalid SMS bundle purchase reference.")

    with transaction.atomic():
        locked_tx = SmsWalletTransaction.objects.select_for_update().get(pk=tx.pk)
        if locked_tx.status == SmsWalletTransaction.STATUS_PENDING:
            locked_tx.status = SmsWalletTransaction.STATUS_FAILED
            locked_tx.metadata = {**locked_tx.metadata, "verification": verification or {}}
            locked_tx.save(update_fields=["status", "metadata"])
    tx.refresh_from_db()
    return tx


def charge_sms_wallet(tenant, credits_needed: int, category: str, narration: str = "", actor=None, metadata=None) -> SmsWalletTransaction:
    """Debit a school's SMS wallet before sending. Raises InsufficientSmsCreditsError /
    SmsWalletLockedError instead of ever letting the balance go negative."""
    credits_needed = int(credits_needed or 0)
    if credits_needed <= 0:
        raise ValueError("credits_needed must be a positive number.")

    with transaction.atomic():
        wallet = get_or_create_sms_wallet(tenant)
        locked_wallet = SmsWallet.objects.select_for_update().get(pk=wallet.pk)
        if locked_wallet.is_locked:
            raise SmsWalletLockedError("This school's SMS wallet is locked.")
        if locked_wallet.balance < credits_needed:
            raise InsufficientSmsCreditsError(
                f"Insufficient SMS credits: need {credits_needed}, have {locked_wallet.balance}."
            )
        balance_before = locked_wallet.balance
        locked_wallet.balance -= credits_needed
        locked_wallet.save(update_fields=["balance", "updated_at"])

        tx = SmsWalletTransaction.objects.create(
            wallet=locked_wallet,
            tx_type=SmsWalletTransaction.DEBIT,
            status=SmsWalletTransaction.STATUS_SUCCESS,
            credits=-credits_needed,
            balance_before=balance_before,
            balance_after=locked_wallet.balance,
            reference=generate_reference("SMSD"),
            narration=narration,
            metadata={"category": category, **(metadata or {})},
            created_by=actor,
        )

    # Outside the transaction above (it makes its own outbound SMS call, via
    # send_kudisms rather than this wallet - see the helper's docstring) so a
    # slow notification send never holds the wallet row locked.
    _notify_admins_if_sms_wallet_crossed_threshold(tenant, locked_wallet, balance_before)
    return tx


def refund_sms_wallet(original_debit_tx: SmsWalletTransaction, reason: str = "") -> SmsWalletTransaction:
    """Reverse a charge_sms_wallet() debit (e.g. permanent provider delivery failure)."""
    credits_to_restore = abs(original_debit_tx.credits)
    with transaction.atomic():
        locked_wallet = SmsWallet.objects.select_for_update().get(pk=original_debit_tx.wallet_id)
        balance_before = locked_wallet.balance
        locked_wallet.balance += credits_to_restore
        locked_wallet.save(update_fields=["balance", "updated_at"])

        tx = SmsWalletTransaction.objects.create(
            wallet=locked_wallet,
            tx_type=SmsWalletTransaction.REFUND,
            status=SmsWalletTransaction.STATUS_SUCCESS,
            credits=credits_to_restore,
            balance_before=balance_before,
            balance_after=locked_wallet.balance,
            reference=generate_reference("SMSR"),
            narration=f"Refund of {original_debit_tx.reference}: {reason}".strip(": "),
            metadata={"refund_of": str(original_debit_tx.id), "reason": reason},
        )
    return tx


def adjust_sms_wallet(tenant, credits_delta: int, reason: str, actor=None) -> SmsWalletTransaction:
    """Manual staff credit/debit adjustment to a school's SMS wallet."""
    credits_delta = int(credits_delta or 0)
    if credits_delta == 0:
        raise ValueError("credits_delta must be non-zero.")

    with transaction.atomic():
        wallet = get_or_create_sms_wallet(tenant)
        locked_wallet = SmsWallet.objects.select_for_update().get(pk=wallet.pk)
        if credits_delta < 0 and locked_wallet.balance < abs(credits_delta):
            raise InsufficientSmsCreditsError(
                f"Cannot deduct {abs(credits_delta)} credits: wallet only has {locked_wallet.balance}."
            )
        balance_before = locked_wallet.balance
        locked_wallet.balance += credits_delta
        locked_wallet.save(update_fields=["balance", "updated_at"])

        tx = SmsWalletTransaction.objects.create(
            wallet=locked_wallet,
            tx_type=SmsWalletTransaction.ADJUSTMENT,
            status=SmsWalletTransaction.STATUS_SUCCESS,
            credits=credits_delta,
            balance_before=balance_before,
            balance_after=locked_wallet.balance,
            reference=generate_reference("SMSA"),
            narration=reason,
            created_by=actor,
        )
    record_finance_activity(
        tenant,
        actor,
        "sms_wallet_adjusted",
        f"SMS wallet adjusted by {credits_delta:+d} credits: {reason}",
        reference=tx.reference,
    )
    _notify_admins_if_sms_wallet_crossed_threshold(tenant, locked_wallet, balance_before)
    return tx


SMS_WALLET_ALERT_ADMIN_ROLES = ("school_admin", "principal", "super_admin")


def _notify_admins_if_sms_wallet_crossed_threshold(tenant, wallet, balance_before: int):
    """Fires at most once per dip: compares where the balance was before this
    debit to where it ended up, and only texts admins on the debit that
    actually crosses low_balance_threshold (or, more urgently, empties the
    wallet outright) - not on every debit that happens to still be below it.
    A later top-up that pushes the balance back above a threshold naturally
    re-arms it, since the next debit's balance_before will be above that
    threshold again. Never raises - a notification failure must not break
    whatever real SMS send or adjustment triggered the charge."""
    try:
        was_dry = balance_before < SMS_CREDITS_PER_MESSAGE
        now_dry = wallet.balance < SMS_CREDITS_PER_MESSAGE
        was_low = balance_before <= wallet.low_balance_threshold
        now_low = wallet.balance <= wallet.low_balance_threshold
        if now_dry and not was_dry:
            _notify_admins_of_sms_wallet_balance(tenant, wallet, is_dry=True)
        elif now_low and not was_low:
            _notify_admins_of_sms_wallet_balance(tenant, wallet, is_dry=False)
    except Exception:
        logger.exception("Low SMS wallet balance admin notification failed for tenant %s", tenant)


def _notify_admins_of_sms_wallet_balance(tenant, wallet, *, is_dry):
    """Texts the school's own admins directly via send_kudisms - billed to
    SchoolDom's own platform KudiSMS account (same as the daily attendance
    report in core/tasks.py), NOT this same wallet - so the warning about an
    empty/low wallet doesn't itself depend on that wallet having credits
    left to send it."""
    from users.models import User

    school_name = getattr(tenant, "name", "your school")
    if is_dry:
        message = (
            f"{school_name}: your SMS wallet is empty. SMS to parents/guardians "
            f"will stop sending until you top up."
        )
    else:
        message = (
            f"{school_name}: your SMS wallet has {wallet.balance} credit(s) left. "
            f"Top up soon to avoid interrupted SMS to parents/guardians."
        )

    admins = User.objects.filter(tenant=tenant, role__in=SMS_WALLET_ALERT_ADMIN_ROLES, is_active=True)
    for admin in admins:
        phone = (admin.phone or "").strip()
        if not phone:
            continue
        try:
            send_kudisms(phone, message)
        except Exception:
            logger.exception("SMS wallet balance notification send failed for tenant %s, admin %s", tenant, admin.id)


def _sweep_student_wallet_to_admin(wallet: Wallet, actor=None, source_reference: str = ""):
    """Move any remaining student wallet balance into the school admin wallet."""
    with transaction.atomic():
        wallet_locked = Wallet.objects.select_for_update().select_related("user").get(pk=wallet.pk)
        sweep_amount = _as_decimal(wallet_locked.balance)
        if sweep_amount <= 0:
            return wallet_locked

        admin_locked = AdminWallet.objects.select_for_update().get(
            pk=get_or_create_admin_wallet(wallet_locked.user.tenant).pk
        )
        wallet_locked.balance -= sweep_amount
        admin_locked.balance += sweep_amount
        wallet_locked.save(update_fields=["balance", "updated_at"])
        admin_locked.save(update_fields=["balance", "updated_at"])
        sweep_reference = generate_reference("SWP")
        metadata = {
            "source_reference": source_reference,
            "student_id": str(wallet_locked.user_id),
            "purpose": "flutterwave_admin_wallet_sweep",
        }
        Transaction.objects.create(
            wallet=wallet_locked,
            amount=sweep_amount,
            currency=wallet_locked.currency,
            tx_type=Transaction.FEE_DEBIT,
            status=Transaction.STATUS_SUCCESS,
            reference=sweep_reference,
            narration="Flutterwave payment moved to school wallet",
            metadata=metadata,
            created_by=actor,
        )
        Transaction.objects.create(
            admin_wallet=admin_locked,
            amount=sweep_amount,
            currency=admin_locked.currency,
            tx_type=Transaction.FEE_CREDIT,
            status=Transaction.STATUS_SUCCESS,
            reference=generate_reference("ADM"),
            narration=f"Flutterwave payment received from {wallet_locked.user.email}",
            metadata={**metadata, "student_wallet_debit_reference": sweep_reference},
            created_by=actor,
        )
        wallet_locked.refresh_from_db()
    return wallet_locked


def _apply_flutterwave_payment_to_admin_and_fees(tx: Transaction, actor=None):
    """Allocate a verified Flutterwave student payment directly into the admin wallet and apply it to school fees."""
    if tx.tx_type != Transaction.FUNDING:
        raise ValueError("Invalid school fee payment reference.")
    wallet = tx.wallet
    if not wallet or not wallet.user:
        raise ValueError("Invalid student wallet transaction.")

    student_profile = getattr(wallet.user, "student_profile", None)
    admin_wallet = get_or_create_admin_wallet(wallet.user.tenant)
    remaining_amount = _as_decimal(tx.amount)
    payment_reference = get_or_create_student_payment_reference(student_profile) if student_profile else None

    with transaction.atomic():
        admin_locked = AdminWallet.objects.select_for_update().get(pk=admin_wallet.pk)
        if student_profile:
            sync_student_class_fees(student_profile, actor=actor or wallet.user)

        fees = []
        if student_profile:
            fees = list(
                SchoolFee.objects.select_for_update()
                .filter(student=student_profile)
                .exclude(status=SchoolFee.STATUS_PAID)
                .order_by("due_date", "created_at")
            )

        for fee in fees:
            if remaining_amount <= 0:
                break
            fee_balance = max(fee.amount - fee_paid_amount(fee), Decimal("0.00"))
            if fee_balance <= 0:
                fee.status = SchoolFee.STATUS_PAID
                fee.save(update_fields=["status", "updated_at"])
                continue

            allocated = min(remaining_amount, fee_balance)
            remaining_amount -= allocated
            admin_locked.balance += allocated
            Transaction.objects.create(
                admin_wallet=admin_locked,
                amount=allocated,
                currency=admin_locked.currency,
                tx_type=Transaction.FEE_CREDIT,
                status=Transaction.STATUS_SUCCESS,
                reference=generate_reference("ADM"),
                narration=f"Flutterwave payment applied to fee • {fee.title}",
                metadata={
                    "fee_id": str(fee.id),
                    "bank_payment_id": tx.reference,
                    "student_id": str(student_profile.id) if student_profile else "",
                    "payment_reference": payment_reference.code if payment_reference else "",
                },
                created_by=actor,
            )
            if allocated >= fee_balance:
                fee.status = SchoolFee.STATUS_PAID
                fee.last_attempted_at = timezone.now()
                fee.save(update_fields=["status", "last_attempted_at", "updated_at"])

        if remaining_amount > 0:
            admin_locked.balance += remaining_amount
            Transaction.objects.create(
                admin_wallet=admin_locked,
                amount=remaining_amount,
                currency=admin_locked.currency,
                tx_type=Transaction.FEE_CREDIT,
                status=Transaction.STATUS_SUCCESS,
                reference=generate_reference("ADM"),
                narration=f"Flutterwave payment received from {wallet.user.email}",
                metadata={
                    "source_reference": tx.reference,
                    "student_id": str(student_profile.id) if student_profile else "",
                },
                created_by=actor,
            )

        if tx.amount > 0:
            admin_locked.save(update_fields=["balance", "updated_at"])

    return admin_wallet


def _admin_wallet_bank_payload(admin_wallet: AdminWallet) -> dict:
    return {
        "account_number": (admin_wallet.bank_account_number or "").strip(),
        "bank_code": (admin_wallet.bank_code or "").strip(),
        "account_name": (admin_wallet.bank_account_name or "").strip(),
    }


def _has_complete_admin_bank_account(admin_wallet: AdminWallet) -> bool:
    bank_payload = _admin_wallet_bank_payload(admin_wallet)
    return all(bank_payload.values())


def settle_flutterwave_school_fee_payment(tx: Transaction, actor=None):
    """Transfer a verified checkout school-fee payment to the school's saved bank account."""
    if not getattr(settings, "FLUTTERWAVE_AUTO_SETTLE_SCHOOL_FEES", True):
        return None
    if tx.tx_type != Transaction.FUNDING or tx.status != Transaction.STATUS_SUCCESS:
        return None

    metadata = tx.metadata or {}
    settlement = metadata.get("admin_bank_settlement") or {}
    if settlement.get("status") == Transaction.STATUS_SUCCESS:
        return settlement

    wallet = tx.wallet
    if not wallet or not wallet.user:
        raise ValueError("Invalid student wallet transaction.")

    admin_wallet = get_or_create_admin_wallet(wallet.user.tenant)
    if not _has_complete_admin_bank_account(admin_wallet):
        settlement = {
            "status": Transaction.STATUS_FAILED,
            "reason": "admin_bank_account_not_configured",
            "message": "School receiving account is not fully configured.",
        }
        tx.metadata = {**metadata, "admin_bank_settlement": settlement}
        tx.save(update_fields=["metadata", "updated_at"])
        return settlement

    reference = generate_reference("SET")
    bank_payload = _admin_wallet_bank_payload(admin_wallet)
    tx.metadata = {
        **metadata,
        "admin_bank_settlement": {
            "status": Transaction.STATUS_PENDING,
            "reference": reference,
            "amount": str(_as_decimal(tx.amount)),
            "bank": bank_payload,
        },
    }
    tx.save(update_fields=["metadata", "updated_at"])

    try:
        initiate_admin_withdrawal(
            admin_wallet,
            tx.amount,
            reference,
            bank_payload=bank_payload,
            actor=actor or wallet.user,
        )
    except Exception as exc:
        tx.refresh_from_db()
        tx.metadata = {
            **(tx.metadata or {}),
            "admin_bank_settlement": {
                "status": Transaction.STATUS_FAILED,
                "reference": reference,
                "amount": str(_as_decimal(tx.amount)),
                "bank": bank_payload,
                "error": str(exc),
            },
        }
        tx.save(update_fields=["metadata", "updated_at"])
        return tx.metadata["admin_bank_settlement"]

    tx.refresh_from_db()
    settlement = {
        "status": Transaction.STATUS_SUCCESS,
        "reference": reference,
        "amount": str(_as_decimal(tx.amount)),
        "bank": bank_payload,
    }
    tx.metadata = {**(tx.metadata or {}), "admin_bank_settlement": settlement}
    tx.save(update_fields=["metadata", "updated_at"])
    admin_wallet.last_settled_at = timezone.now()
    admin_wallet.save(update_fields=["last_settled_at", "updated_at"])
    return settlement


def complete_wallet_funding(reference: str, actor=None, verification: Optional[dict] = None):
    """Verify student payment and move funds to the admin wallet once."""
    tx = Transaction.objects.select_related("wallet", "wallet__user").get(reference=reference)
    if tx.tx_type != Transaction.FUNDING:
        raise ValueError("Invalid school fee payment reference.")
    if tx.status == Transaction.STATUS_SUCCESS:
        settlement = (tx.metadata or {}).get("admin_bank_settlement") or {}
        if settlement.get("status") in {Transaction.STATUS_PENDING, Transaction.STATUS_FAILED}:
            settle_flutterwave_school_fee_payment(tx, actor=actor or tx.wallet.user)
        return tx.wallet

    verification = verification or verify_payment_transaction(reference)
    status_value = str(verification.get("status") or "").lower()
    amount_major = Decimal(str(verification.get("amount") or 0))
    # Flutterwave's transaction-level status is "successful"; Paystack's is
    # "success" - this dispatches to whichever provider actually processed
    # the payment (verify_payment_transaction), so checking only one left
    # every Paystack-routed funding here permanently marked FAILED - money
    # received, wallet never credited - regardless of whether Paystack
    # genuinely approved it.
    if status_value not in ("successful", "success"):
        tx.status = Transaction.STATUS_FAILED
        tx.metadata = {**tx.metadata, "verification": verification}
        tx.save(update_fields=["status", "metadata", "updated_at"])
        raise ValueError("Payment not successful.")
    if amount_major < tx.amount:
        tx.status = Transaction.STATUS_FAILED
        tx.metadata = {**tx.metadata, "verification": verification, "reason": "amount_mismatch"}
        tx.save(update_fields=["status", "metadata", "updated_at"])
        raise ValueError("Payment amount mismatch.")

    with transaction.atomic():
        # of=("self",): Transaction.wallet is nullable (split-payment rows have
        # no wallet at all), so select_related() joins it as a LEFT OUTER JOIN -
        # locking it too makes Postgres raise "FOR UPDATE cannot be applied to
        # the nullable side of an outer join" on every call, same as the DVA bug.
        locked_tx = Transaction.objects.select_for_update(of=("self",)).select_related("wallet", "wallet__user").get(pk=tx.pk)
        # The row lock makes this the single source of truth for "did I win
        # the race to apply this payment" - a concurrent caller (webhook +
        # client-side verify poll, or a doubled webhook delivery) blocks on
        # select_for_update() until the winner's transaction commits, then
        # sees status already SUCCESS and must NOT re-apply the credit.
        already_applied = locked_tx.status == Transaction.STATUS_SUCCESS
        if not already_applied:
            locked_tx.status = Transaction.STATUS_SUCCESS
            locked_tx.metadata = {**locked_tx.metadata, "verification": verification}
            locked_tx.save(update_fields=["status", "metadata", "updated_at"])

    tx.refresh_from_db()
    if not already_applied:
        _apply_flutterwave_payment_to_admin_and_fees(tx, actor=actor or tx.wallet.user)
        settle_flutterwave_school_fee_payment(tx, actor=actor or tx.wallet.user)
    if tx.wallet:
        tx.wallet.refresh_from_db()
    return tx.wallet


def complete_flutterwave_reference(reference: str):
    """Complete any known Flutterwave payment reference from a trusted webhook."""
    return complete_payment_reference(reference)


def complete_payment_reference(reference: str, verification: Optional[dict] = None):
    """Complete any known payment reference from a trusted provider webhook."""
    reference = str(reference or "").strip()
    if not reference:
        raise ValueError("reference is required.")

    verification = verification or verify_payment_transaction(reference)
    if Transaction.objects.filter(reference=reference).exists():
        wallet = complete_wallet_funding(reference, verification=verification)
        return {"kind": "wallet", "wallet_id": str(wallet.id)}
    if ActivationCreditTransaction.objects.filter(reference=reference).exists():
        pool = verify_activation_credit_purchase(reference, verification=verification)
        return {"kind": "activation_credits", "pool_id": str(pool.id)}
    from core.schoolgate import SchoolGatePayment
    if SchoolGatePayment.objects.filter(reference=reference).exists():
        payment = verify_schoolgate_payment(reference, verification=verification)
        return {"kind": "schoolgate", "payment_id": str(payment.id), "payment_type": payment.payment_type}
    raise ValueError("Unknown payment reference.")


def _add_months(source_date, months):
    month = source_date.month - 1 + months
    year = source_date.year + month // 12
    month = month % 12 + 1
    day = min(source_date.day, 28)
    return source_date.replace(year=year, month=month, day=day)


def _add_activation_token_duration(source_date, tenant, token_units):
    token_units = int(token_units or 1)
    duration_months, duration_days = activation_credit_duration_for_tenant(tenant)
    next_date = _add_months(source_date, duration_months * token_units)
    if duration_days:
        next_date += timedelta(days=duration_days * token_units)
    return next_date


def kids_monitor_expiry_for_tenant(tenant, from_dt=None):
    """Non-K12 Child Monitor subscriptions renew monthly, like activation credits.
    K12 stays indefinite (manual deactivation only) — returns None there."""
    if not is_non_k12_tenant(tenant):
        return None
    return _add_months(from_dt or timezone.now(), 1)


def activate_kids_monitor_subscription(parent_profile, tenant, reference=None):
    """Activate (or renew) a parent's Child Monitor subscription for the given school."""
    from users.models import KidsMonitorSubscription

    now = timezone.now()
    defaults = {
        "school": tenant,
        "is_active": True,
        "activated_at": now,
        "expires_at": kids_monitor_expiry_for_tenant(tenant, now),
    }
    if reference:
        defaults["paystack_ref"] = reference
    sub, _ = KidsMonitorSubscription.objects.update_or_create(parent=parent_profile, defaults=defaults)
    return sub


def _student_paid_ratio(student_profile):
    fees = SchoolFee.objects.filter(student=student_profile)
    expected = fees.aggregate(total=Sum("amount"))["total"] or Decimal("0.00")
    if expected <= 0:
        return Decimal("0.00")
    paid = fees.filter(status=SchoolFee.STATUS_PAID).aggregate(total=Sum("amount"))["total"] or Decimal("0.00")
    return paid / expected


def _bulk_student_paid_ratios(students):
    """Batched equivalent of _student_paid_ratio for every student in
    `students` - one pair of grouped aggregate queries instead of 2 per
    student. Returns {student_id: Decimal ratio}."""
    students = list(students)
    if not students:
        return {}
    student_ids = [student.id for student in students]
    expected_by_student = {
        row["student_id"]: row["total"]
        for row in SchoolFee.objects.filter(student_id__in=student_ids).values("student_id").annotate(total=Sum("amount"))
    }
    paid_by_student = {
        row["student_id"]: row["total"]
        for row in SchoolFee.objects.filter(student_id__in=student_ids, status=SchoolFee.STATUS_PAID)
        .values("student_id").annotate(total=Sum("amount"))
    }
    ratios = {}
    for student_id in student_ids:
        expected = expected_by_student.get(student_id) or Decimal("0.00")
        if expected <= 0:
            ratios[student_id] = Decimal("0.00")
            continue
        ratios[student_id] = (paid_by_student.get(student_id) or Decimal("0.00")) / expected
    return ratios


def eligible_students_for_activation_credits(tenant, scope="all", include_excluded=False, credits_by_student_id=None):
    from users.models import StudentProfile

    students = list(
        StudentProfile.objects.select_related("user", "current_class")
        .filter(user__tenant=tenant, user__role="student")
        .order_by("user__last_name", "user__first_name", "created_at")
    )
    if credits_by_student_id is None:
        credits_by_student_id = bulk_get_or_create_activation_credits(students)
    ratios = _bulk_student_paid_ratios(students) if scope == "paid_50" else {}

    eligible = []
    for student in students:
        credit = credits_by_student_id.get(student.id) or get_or_create_student_activation_credit(student)
        if credit.is_excluded_from_auto_deductions and not include_excluded:
            continue
        if credit.has_login_credit:
            continue
        if scope == "paid_50" and ratios.get(student.id, Decimal("0.00")) < Decimal("0.50"):
            continue
        eligible.append(student)
    return eligible


def assign_monthly_activation_credits(tenant, scope="all", months=1, actor=None, auto=False, student_id=None):
    token_units = int(months or 1)
    if token_units <= 0:
        raise ValueError("tokens must be a positive number.")
    if scope not in {"all", "paid_50", "student"}:
        raise ValueError("scope must be 'all', 'paid_50', or 'student'.")

    pool = get_or_create_activation_credit_pool(tenant)
    if scope == "student":
        from users.models import StudentProfile

        if not student_id:
            raise ValueError("Select an inactive student to assign credits.")
        try:
            student = StudentProfile.objects.select_related("user", "current_class").get(
                id=student_id,
                user__tenant=tenant,
                user__role="student",
            )
        except StudentProfile.DoesNotExist:
            raise ValueError("Selected student was not found for this school.")
        credit = get_or_create_student_activation_credit(student)
        if credit.is_excluded_from_auto_deductions:
            raise ValueError("Selected student is excluded from activation credit assignment.")
        if credit.has_login_credit:
            raise ValueError("Selected student already has active login credits.")
        students = [student]
    else:
        students = eligible_students_for_activation_credits(tenant, scope=scope, include_excluded=False)
    credits_needed = len(students) * token_units
    if credits_needed <= 0:
        return {"assigned": 0, "skipped": 0, "pool": pool}
    if pool.balance < credits_needed:
        raise ValueError(f"Insufficient activation tokens. Need {credits_needed}, available {pool.balance}.")

    today = timezone.localdate()
    tx_type = ActivationCreditTransaction.AUTO_ASSIGNMENT if auto else ActivationCreditTransaction.ASSIGNMENT
    with transaction.atomic():
        locked_pool = ActivationCreditPool.objects.select_for_update().get(pk=pool.pk)
        locked_pool.balance -= credits_needed
        if auto:
            locked_pool.last_auto_assigned_month = today.strftime("%Y-%m")
        locked_pool.save(update_fields=["balance", "last_auto_assigned_month", "updated_at"])

        for student in students:
            credit = get_or_create_student_activation_credit(student)
            current_until = credit.active_until if credit.active_until and credit.active_until >= today else today
            credit.active_until = _add_activation_token_duration(current_until, tenant, token_units)
            credit.credits_assigned += token_units
            credit.last_credit_assigned_at = timezone.now()
            credit.inactive_since = None
            credit.inactive_flagged_at = None
            credit.is_excluded_from_auto_deductions = False
            credit.save(
                update_fields=[
                    "active_until",
                    "credits_assigned",
                    "last_credit_assigned_at",
                    "inactive_since",
                    "inactive_flagged_at",
                    "is_excluded_from_auto_deductions",
                    "updated_at",
                ]
            )
            ActivationCreditTransaction.objects.create(
                pool=locked_pool,
                student_credit=credit,
                tx_type=tx_type,
                credits=-token_units,
                price_per_credit=locked_pool.price_per_credit,
                amount=locked_pool.price_per_credit * token_units,
                reference=generate_reference("CRA"),
                narration="Monthly student account activation",
                metadata={
                    "scope": scope,
                    "months": token_units,
                    "token_units": token_units,
                    "duration_months_per_token": activation_credit_duration_for_tenant(tenant)[0],
                    "duration_days_per_token": activation_credit_duration_for_tenant(tenant)[1],
                    "student_id": str(student.id),
                },
                created_by=actor,
            )

    pool.refresh_from_db()
    return {"assigned": len(students), "skipped": 0, "pool": pool}


def include_student_in_activation_credits(tenant, student_id, actor=None):
    """Manually clear a student's auto-exclusion (see
    update_student_activation_alerts: a student with no active login
    credit gets excluded after 15 days inactive, with no other way back in
    - assign_monthly_activation_credits refuses them one at a time, and
    eligible_students_for_activation_credits leaves them out of "all"/
    "paid_50" too, so without this they can never be assigned a token
    again). Resets inactive_since/inactive_flagged_at along with the
    exclusion flag, the same reset a successful assignment already does,
    so the student gets a fresh 15-day window rather than being
    re-excluded the moment update_student_activation_alerts next runs."""
    from users.models import StudentProfile

    if not student_id:
        raise ValueError("Select an excluded student to include back.")
    try:
        student = StudentProfile.objects.select_related("user").get(
            id=student_id,
            user__tenant=tenant,
            user__role="student",
        )
    except StudentProfile.DoesNotExist:
        raise ValueError("Selected student was not found for this school.")
    credit = get_or_create_student_activation_credit(student)
    if not credit.is_excluded_from_auto_deductions:
        raise ValueError("Selected student is not excluded from activation credit assignment.")
    credit.is_excluded_from_auto_deductions = False
    credit.inactive_since = None
    credit.inactive_flagged_at = None
    credit.save(update_fields=["is_excluded_from_auto_deductions", "inactive_since", "inactive_flagged_at", "updated_at"])
    return credit


def update_student_activation_alerts(tenant, credits_by_student_id=None):
    from notifications.models import Notification
    from users.models import StudentProfile
    from users.models import User

    today = timezone.localdate()
    flagged = 0
    admins = list(User.objects.filter(
        tenant=tenant,
        role__in=["school_admin", "principal", "super_admin"],
        is_active=True,
    ))
    students = list(StudentProfile.objects.select_related("user").filter(user__tenant=tenant, user__role="student"))
    if credits_by_student_id is None:
        credits_by_student_id = bulk_get_or_create_activation_credits(students)

    for student in students:
        credit = credits_by_student_id.get(student.id) or get_or_create_student_activation_credit(student)
        # Only write back when something actually changes below - this used
        # to save() unconditionally for every non-activated student on every
        # call (i.e. on every Finance/Expense Tracker page load), which is a
        # needless DB write per student, every request.
        original_state = (credit.inactive_since, credit.inactive_flagged_at, credit.is_excluded_from_auto_deductions)
        if credit.has_login_credit:
            if credit.inactive_since or credit.inactive_flagged_at or credit.is_excluded_from_auto_deductions:
                credit.inactive_since = None
                credit.inactive_flagged_at = None
                credit.is_excluded_from_auto_deductions = False
                credit.save(update_fields=["inactive_since", "inactive_flagged_at", "is_excluded_from_auto_deductions", "updated_at"])
            continue
        inactive_since = credit.inactive_since or (credit.active_until + timedelta(days=1) if credit.active_until else today)
        days_inactive = (today - inactive_since).days
        if not credit.inactive_since:
            credit.inactive_since = inactive_since
        if days_inactive >= 15 and not credit.is_excluded_from_auto_deductions:
            credit.is_excluded_from_auto_deductions = True
            credit.inactive_flagged_at = timezone.now()
            flagged += 1
            for admin in admins:
                Notification.objects.create(
                    tenant=tenant,
                    user=admin,
                    title="Inactive student token alert",
                    message=f"{student.user.get_full_name() or student.user.email} has been inactive for 15 days and is now excluded from automatic activation token deductions.",
                    notification_type="alert",
                    priority=4,
                    channel="in_app",
                    event_type="activation_credit_inactive_student",
                    reference_id=credit.id,
                    reference_model="finance.StudentActivationCredit",
                    action_text="Open Finance",
                    deep_link="/finance",
                    is_delivered=True,
                    delivered_at=timezone.now(),
                )
        new_state = (credit.inactive_since, credit.inactive_flagged_at, credit.is_excluded_from_auto_deductions)
        if new_state != original_state:
            credit.save(update_fields=["inactive_since", "inactive_flagged_at", "is_excluded_from_auto_deductions", "updated_at"])
    return flagged


def ensure_monthly_credit_reminder(tenant):
    today = timezone.localdate()
    if today.day < 25 or not tenant:
        return False
    pool = get_or_create_activation_credit_pool(tenant)
    month_key = today.strftime("%Y-%m")
    if pool.last_reminder_month == month_key:
        return False

    from notifications.models import Notification
    from users.models import User

    admins = User.objects.filter(
        tenant=tenant,
        role__in=["school_admin", "principal", "super_admin"],
        is_active=True,
    )
    for admin in admins:
        Notification.objects.create(
            tenant=tenant,
            user=admin,
            title="Activation tokens due soon",
                message="Purchase or assign student activation tokens for next month. Each token costs N200 and controls student login access only.",
            notification_type="reminder",
            priority=3,
            channel="in_app",
            event_type="activation_credit_reminder",
            action_text="Open Finance",
            deep_link="/finance",
            is_delivered=True,
            delivered_at=timezone.now(),
        )
    pool.last_reminder_month = month_key
    pool.save(update_fields=["last_reminder_month", "updated_at"])
    return True


def run_configured_monthly_auto_assignment(tenant, actor=None):
    pool = get_or_create_activation_credit_pool(tenant)
    month_key = timezone.localdate().strftime("%Y-%m")
    if not pool.auto_assign_enabled or pool.last_auto_assigned_month == month_key:
        return {"assigned": 0, "pool": pool, "ran": False}
    result = assign_monthly_activation_credits(
        tenant,
        scope=pool.auto_assign_scope,
        months=1,
        actor=actor,
        auto=True,
    )
    result["ran"] = True
    return result


def student_has_login_credit(user):
    if getattr(user, "role", "") != "student":
        return True
    profile = getattr(user, "student_profile", None)
    if not profile:
        return False
    credit = get_or_create_student_activation_credit(profile)
    return credit.has_login_credit


def sync_class_fee_for_student(student_profile, class_fee, actor=None):
    """Create or update the per-student fee generated from a class fee."""
    if not student_profile or not class_fee or not class_fee.is_active:
        return None
    if student_profile.current_class_id != class_fee.school_class_id:
        return None

    fee, created = SchoolFee.objects.get_or_create(
        student=student_profile,
        class_fee=class_fee,
        defaults={
            "title": class_fee.title,
            "amount": class_fee.amount,
            "currency": class_fee.currency,
            "due_date": class_fee.due_date,
            "auto_deduct": True,
            "term": class_fee.term,
            "created_by": actor or class_fee.created_by,
        },
    )
    # Ledger-based, like sync_bill_invoices - status != PAID alone misses a
    # PARTIAL invoice (and any other payment recorded without flipping
    # status), so editing the ClassFee used to silently overwrite the
    # amount/title/due_date of a fee a parent had already part-paid,
    # retroactively over/under-charging them relative to what was collected.
    if not created and not fee.is_customized and fee_paid_amount(fee) <= Decimal("0.00"):
        update_fields = []
        for field, value in {
            "title": class_fee.title,
            "amount": class_fee.amount,
            "currency": class_fee.currency,
            "due_date": class_fee.due_date,
            "auto_deduct": True,
            "term": class_fee.term,
        }.items():
            if getattr(fee, field) != value:
                setattr(fee, field, value)
                update_fields.append(field)
        if update_fields:
            update_fields.append("updated_at")
            fee.save(update_fields=update_fields)
    return fee


def notify_students_of_class_fee(class_fee, fees):
    """Notify students that a class bill is available on their fees page."""
    if not class_fee or not fees:
        return 0

    from notifications.models import Notification
    from notifications.push import push_for_notifications

    now = timezone.now()
    notifications = []
    seen_users = set()
    for fee in fees:
        student_user = getattr(getattr(fee, "student", None), "user", None)
        if not student_user or not getattr(student_user, "tenant_id", None) or student_user.id in seen_users:
            continue
        seen_users.add(student_user.id)
        notifications.append(
            Notification(
                tenant=student_user.tenant,
                user=student_user,
                title="New school bill",
                message=f"{class_fee.title} has been added to your school fees.",
                notification_type="info",
                priority=3,
                channel="in_app",
                event_type="fee_due",
                reference_id=fee.id,
                reference_model="finance.SchoolFee",
                action_text="Open Fees",
                deep_link="/fees",
                is_delivered=True,
                delivered_at=now,
            )
        )
    if notifications:
        Notification.objects.bulk_create(notifications)
        push_for_notifications(notifications)
    return len(notifications)


def sync_class_fee_assignments(class_fee, actor=None, notify_students=False):
    """Ensure every student currently in a class has the active class fee."""
    if not class_fee or not class_fee.is_active:
        return 0
    from users.models import StudentProfile

    students = StudentProfile.objects.select_related("user").filter(
        user__tenant=class_fee.created_by.tenant if class_fee.created_by_id else None,
        current_class=class_fee.school_class,
    )
    if not class_fee.created_by_id:
        students = StudentProfile.objects.select_related("user").filter(current_class=class_fee.school_class)
    count = 0
    synced_fees = []
    for student in students:
        fee = sync_class_fee_for_student(student, class_fee, actor=actor)
        if fee:
            synced_fees.append(fee)
            count += 1
    if notify_students:
        notify_students_of_class_fee(class_fee, synced_fees)
    return count


def sync_student_class_fees(student_profile, actor=None):
    """Ensure a student's generated class fees match their current class.

    Excludes any class fee due before this student's own admission_date -
    they cannot owe a fee for a period before they joined the school. Without
    this, a non-K12 school's months-old ClassFee rows (K-12 schools get
    these retired automatically when their term closes - see
    close_term_finance - but a non-K12 school has no mid-session term
    boundary to do that, so an admin re-creating the same fee by hand every
    month leaves every past month's row sitting is_active=True forever) all
    land on a brand-new student the moment they're assigned to the class,
    backbilling them for months they were never enrolled."""
    if not student_profile or not student_profile.current_class_id:
        return 0

    class_fees = ClassFee.objects.filter(
        school_class=student_profile.current_class,
        is_active=True,
        due_date__gte=student_profile.admission_date,
    )
    count = 0
    for class_fee in class_fees:
        sync_class_fee_for_student(student_profile, class_fee, actor=actor)
        count += 1
    return count


def drop_stale_fees_for_class_change(student_profile, actor=None):
    """Remove a moved student's unpaid fee from the class they just left.

    Called right after an admin changes a student's class (the deliberate
    action, not a raw DB edit - see OutstandingBillLabelTests for what still
    happens when a class change bypasses this, e.g. a bulk import: the old
    invoice is kept and merely labelled "Outstanding bill" rather than
    dropped, because nothing has confirmed it is safe to forget). Here, at
    the moment the admin acts, a fee nobody has paid anything toward and the
    admin never hand-edited is just noise - the student now carries both
    the old class's bill and the new one's for no reason. Anything with a
    payment or is_customized=True is left exactly alone; that money/edit is
    real and must never silently disappear.
    """
    if not student_profile:
        return 0

    current_class_id = student_profile.current_class_id
    candidates = (
        SchoolFee.objects.filter(student=student_profile, is_customized=False)
        .filter(Q(bill__isnull=False) | Q(class_fee__isnull=False))
        .select_related("class_fee")
        .prefetch_related("bill__classes")
    )

    stale_ids = []
    for fee in candidates:
        if fee.bill_id:
            if current_class_id and current_class_id in {c.id for c in fee.bill.classes.all()}:
                continue
        elif fee.class_fee_id:
            if fee.class_fee.school_class_id == current_class_id:
                continue
        if fee_paid_amount(fee) <= Decimal("0.00"):
            stale_ids.append(fee.id)

    if stale_ids:
        SchoolFee.objects.filter(id__in=stale_ids).delete()
    return len(stale_ids)


def sync_tenant_class_fees(tenant, actor=None):
    """Refresh generated school fees for active class fees in a tenant.

    Batched equivalent of calling sync_class_fee_for_student(student,
    class_fee) for every (student, class_fee) pair - one query to load every
    existing SchoolFee for those pairs, one bulk_create for missing rows, and
    one bulk_update for rows that actually need a field changed, instead of
    up to a few queries per pair. Applies the exact same per-row rules as
    sync_class_fee_for_student (never touches a fee with any ledger payment
    recorded against it, or an is_customized one), just evaluated in bulk.
    sync_class_fee_for_student itself is untouched - still used by
    sync_class_fee_assignments (the create/edit-class-fee path)."""
    from users.models import StudentProfile

    class_fees = list(ClassFee.objects.filter(is_active=True).select_related("school_class", "created_by"))
    if tenant:
        class_ids = set(
            StudentProfile.objects.filter(user__tenant=tenant, current_class__isnull=False)
            .values_list("current_class_id", flat=True)
            .distinct()
        )
        class_fees = [cf for cf in class_fees if cf.school_class_id in class_ids]
    if not class_fees:
        return 0

    class_fee_ids = [cf.id for cf in class_fees]
    class_ids = list({cf.school_class_id for cf in class_fees})
    students_qs = StudentProfile.objects.filter(current_class_id__in=class_ids).select_related("user")
    if tenant:
        students_qs = students_qs.filter(user__tenant=tenant)
    students_by_class = {}
    for student in students_qs:
        students_by_class.setdefault(student.current_class_id, []).append(student)

    # Same admission_date guard as sync_student_class_fees above (that
    # function's docstring explains why it exists): without it, this
    # batched path - triggered on every Finance dashboard load via
    # _admin_finance_snapshot, not just at student creation - backbills a
    # brand-new student for every still-active ClassFee ever created for
    # their class, no matter how old. admission_date is never null (every
    # student-creation path defaults it to the platform date the moment
    # they're created - see _ensure_student_profile_for_tenant), so this
    # comparison is always well-defined.
    pairs = [
        (student, class_fee)
        for class_fee in class_fees
        for student in students_by_class.get(class_fee.school_class_id, [])
        if class_fee.due_date >= student.admission_date
    ]
    if not pairs:
        return 0

    student_ids = list({student.id for student, _ in pairs})
    existing_by_pair = {
        (fee.student_id, fee.class_fee_id): fee
        for fee in SchoolFee.objects.filter(class_fee_id__in=class_fee_ids, student_id__in=student_ids)
    }
    # Ledger-based, matching sync_class_fee_for_student's guard exactly -
    # status == PAID alone misses a PARTIAL invoice (e.g. a DVA/split
    # payment that only ever updates FeeAllocation/amount_paid, not status
    # necessarily reaching PAID), so a routine ClassFee edit could otherwise
    # overwrite the amount of a fee a parent had already part-paid here
    # while the per-student path (used by the student dashboard) correctly
    # refused to touch it - the two sides would then disagree about whether
    # the fee is fully paid.
    paid_amounts = bulk_fee_paid_amounts(existing_by_pair.values())

    to_create = []
    to_update = []
    for student, class_fee in pairs:
        fee = existing_by_pair.get((student.id, class_fee.id))
        if fee is None:
            to_create.append(
                SchoolFee(
                    student=student,
                    class_fee=class_fee,
                    title=class_fee.title,
                    amount=class_fee.amount,
                    currency=class_fee.currency,
                    due_date=class_fee.due_date,
                    auto_deduct=True,
                    term=class_fee.term,
                    created_by=actor or class_fee.created_by,
                )
            )
            continue
        if fee.is_customized or paid_amounts.get(fee.id, Decimal("0.00")) > 0:
            continue
        changed = False
        for field, value in {
            "title": class_fee.title,
            "amount": class_fee.amount,
            "currency": class_fee.currency,
            "due_date": class_fee.due_date,
            "auto_deduct": True,
            "term": class_fee.term,
        }.items():
            if getattr(fee, field) != value:
                setattr(fee, field, value)
                changed = True
        if changed:
            to_update.append(fee)

    if to_create:
        SchoolFee.objects.bulk_create(to_create)
    if to_update:
        now = timezone.now()
        for fee in to_update:
            fee.updated_at = now
        # bulk_update doesn't trigger auto_now, so updated_at is set explicitly above.
        SchoolFee.objects.bulk_update(to_update, ["title", "amount", "currency", "due_date", "auto_deduct", "term", "updated_at"])

    return len(to_create) + len(to_update)


def fee_recorded_paid_amount(fee):
    """Return successful ledger-backed payment amount booked for a fee."""
    wallet_debits = (
        Transaction.objects.filter(
            tx_type=Transaction.FEE_DEBIT,
            status=Transaction.STATUS_SUCCESS,
            metadata__fee_id=str(fee.id),
        ).aggregate(total=Sum("amount"))["total"]
        or Decimal("0.00")
    )
    bank_credits = (
        Transaction.objects.filter(
            tx_type=Transaction.FEE_CREDIT,
            status=Transaction.STATUS_SUCCESS,
            metadata__fee_id=str(fee.id),
            metadata__bank_payment_id__isnull=False,
        ).aggregate(total=Sum("amount"))["total"]
        or Decimal("0.00")
    )
    # Paystack split/DVA payments never create FEE_DEBIT/FEE_CREDIT rows - they
    # record a FeeAllocation against the SPLIT_PAYMENT transaction instead.
    split_payment_credits = (
        FeeAllocation.objects.filter(
            fee=fee,
            status__in=[FeeAllocation.STATUS_PAID, FeeAllocation.STATUS_PARTIAL],
            transaction__status=Transaction.STATUS_SUCCESS,
        ).aggregate(total=Sum("amount_allocated"))["total"]
        or Decimal("0.00")
    )
    total = wallet_debits + bank_credits + split_payment_credits
    return min(total, fee.amount)


def _amount_paid_column_floor(fee):
    """The amount_paid column, clamped, as a floor under the ledger total.

    Money is normally proven by ledger rows, but a fee part-paid before
    FeeAllocation existed has nothing but this column to show for it - and this
    function already trusts status == PAID as evidence on the same grounds, so
    ignoring a non-zero amount_paid was an asymmetry, not a safeguard. Taking
    the larger of the two never loses a payment either source can prove.
    """
    return min(max(_as_decimal(fee.amount_paid), Decimal("0.00")), _as_decimal(fee.amount))


def fee_paid_amount(fee):
    """Return successful payment amount already booked for a fee."""
    recorded_total = max(fee_recorded_paid_amount(fee), _amount_paid_column_floor(fee))
    if recorded_total > 0:
        return recorded_total
    if fee.status == SchoolFee.STATUS_PAID:
        return fee.amount
    return Decimal("0.00")


def fee_outstanding_amount(fee, paid_amounts=None):
    """What is still owed on a single fee.

    Always derive a balance from fee_paid_amount, never from
    SchoolFee.amount_paid. The offline payment path (cash, POS, cheque, matched
    bank transfer) books what it received as Transaction/FeeAllocation rows and
    never writes the amount_paid column, so subtracting that column reports a
    parent who has part-paid as still owing the entire fee.

    Pass `paid_amounts` (from bulk_fee_paid_amounts) when working through a list
    of fees, so a reminder run costs three queries instead of three per fee.
    """
    if paid_amounts is not None and fee.id in paid_amounts:
        paid = paid_amounts[fee.id]
    else:
        paid = fee_paid_amount(fee)
    return max(_as_decimal(fee.amount) - _as_decimal(paid), Decimal("0.00"))


def total_outstanding_for_fees(fees, paid_amounts=None):
    """Sum of fee_outstanding_amount across `fees`, batching the paid lookup."""
    fees = list(fees)
    if not fees:
        return Decimal("0.00")
    if paid_amounts is None:
        paid_amounts = bulk_fee_paid_amounts(fees)
    return sum((fee_outstanding_amount(fee, paid_amounts) for fee in fees), Decimal("0.00"))


def bulk_fee_paid_amounts(fees):
    """Batched equivalent of calling fee_paid_amount(fee) for every fee in
    `fees`. Replaces N x 3 aggregate queries (one call per fee) with 3 total,
    regardless of how many fees are passed in - used by hot paths like
    _admin_finance_snapshot that would otherwise recompute this per fee,
    sometimes multiple times over for the same fee."""
    fees = list(fees)
    if not fees:
        return {}

    fee_ids = [fee.id for fee in fees]
    fee_id_strs = [str(fid) for fid in fee_ids]

    wallet_debit_totals = {
        row["metadata__fee_id"]: row["total"]
        for row in Transaction.objects.filter(
            tx_type=Transaction.FEE_DEBIT,
            status=Transaction.STATUS_SUCCESS,
            metadata__fee_id__in=fee_id_strs,
        ).values("metadata__fee_id").annotate(total=Sum("amount"))
    }
    bank_credit_totals = {
        row["metadata__fee_id"]: row["total"]
        for row in Transaction.objects.filter(
            tx_type=Transaction.FEE_CREDIT,
            status=Transaction.STATUS_SUCCESS,
            metadata__fee_id__in=fee_id_strs,
            metadata__bank_payment_id__isnull=False,
        ).values("metadata__fee_id").annotate(total=Sum("amount"))
    }
    split_payment_totals = {
        row["fee_id"]: row["total"]
        for row in FeeAllocation.objects.filter(
            fee_id__in=fee_ids,
            status__in=[FeeAllocation.STATUS_PAID, FeeAllocation.STATUS_PARTIAL],
            transaction__status=Transaction.STATUS_SUCCESS,
        ).values("fee_id").annotate(total=Sum("amount_allocated"))
    }

    result = {}
    for fee in fees:
        fee_id_str = str(fee.id)
        recorded_total = (
            (wallet_debit_totals.get(fee_id_str) or Decimal("0.00"))
            + (bank_credit_totals.get(fee_id_str) or Decimal("0.00"))
            + (split_payment_totals.get(fee.id) or Decimal("0.00"))
        )
        # Same floor as fee_paid_amount - the batched path must not disagree
        # with the per-fee one about how much a parent has paid.
        recorded_total = max(min(recorded_total, fee.amount), _amount_paid_column_floor(fee))
        if recorded_total > 0:
            result[fee.id] = recorded_total
        elif fee.status == SchoolFee.STATUS_PAID:
            result[fee.id] = fee.amount
        else:
            result[fee.id] = Decimal("0.00")
    return result


def bill_invoice_number(bill, student):
    """Deterministic, collision-free invoice number - one Bill x student pair
    is unique by construction, so this needs no shared counter/extra query
    and can't race under concurrent or bulk publishes."""
    student_code = student.student_id or student.admission_number or str(student.id)[:8]
    return f"INV-{bill.id.hex[:6].upper()}-{student_code}"


def bill_class_map(bill_ids):
    """{bill_id: [(class_id, "JSS - 1"), ...]} - the classes each bill was
    published to, for any number of bills in one query."""
    from academic.models import Class

    result = {}
    ids = [bill_id for bill_id in set(bill_ids) if bill_id]
    if not ids:
        return result
    rows = Class.objects.filter(bills__id__in=ids).values_list("bills__id", "id", "name", "section")
    for bill_id, class_id, name, section in rows:
        label = f"{name} - {section}" if section else name
        result.setdefault(bill_id, []).append((class_id, label))
    return result


def outstanding_bill_origin(current_class_id, bill_classes):
    """Whether an unpaid bill invoice is an "outstanding bill", and where from.

    Returns None when it is not: the student is in a class the bill covers, or
    has no class at all. Otherwise it is one - the invoice is left over from a
    class the student has since left - and the return value is the class(es) it
    was issued for, or "" when the bill lists no class any more (its class was
    removed or renamed), so nothing can be said about where it came from.

    An unpaid invoice does not go away when a student changes class: it stays on
    their account and counts in what they owe. This is what lets the screens
    call it an "Outstanding bill" instead of leaving it looking like a second,
    duplicate bill next to the new class's own."""
    if not current_class_id:
        return None
    if not bill_classes:
        return ""
    if any(class_id == current_class_id for class_id, _label in bill_classes):
        return None
    return ", ".join(label for _class_id, label in bill_classes)


def find_duplicate_bill(tenant, title, academic_year, term, classes):
    """The first existing non-cancelled Bill with the same title/term/year
    targeting any of `classes`, or None. Shared by admin_bills' create-time
    guard and the AI Secretary's create_bill tool, so neither path can
    reintroduce the duplicate-bill-creation bug those guards exist to
    prevent (see the create_bill tool's own docstring for what that bug
    actually did to students' invoices)."""
    return (
        Bill.objects.filter(
            tenant=tenant, title__iexact=title, academic_year=academic_year, term=term, classes__in=classes,
        )
        .exclude(status=Bill.STATUS_CANCELLED)
        .distinct()
        .first()
    )


def sync_bill_invoices(bill, actor=None):
    """Fan out a Bill to one SchoolFee invoice per student across bill.classes,
    mirroring sync_tenant_class_fees's bulk create/update-only-if-unpaid
    pattern. Calling this again after editing the bill's items/classes is
    exactly "regenerate/resync" - no separate endpoint needed. Never touches
    a row where amount_paid > 0, and never overwrites an invoice an admin has
    edited by hand (is_customized) - the same rule the class-fee syncs follow.
    Without that rule an edited invoice quietly reverted to the bill's amount the
    next time anyone in the class made a payment, since recording a payment
    re-syncs every published bill of the student's class."""
    from users.models import StudentProfile

    class_ids = list(bill.classes.values_list("id", flat=True))
    if not class_ids:
        return 0

    students = list(
        StudentProfile.objects.select_related("user").filter(current_class_id__in=class_ids)
    )
    if not students:
        return 0

    total = bill.total
    student_ids = [s.id for s in students]
    existing_by_student = {
        fee.student_id: fee for fee in SchoolFee.objects.filter(bill=bill, student_id__in=student_ids)
    }
    # A student can already have an invoice for this exact fee that's been
    # orphaned (bill=NULL) by an earlier bill being deleted - deleting a bill
    # only ever leaves behind invoices that were genuinely paid against (see
    # admin_bill_detail's DELETE branch, which removes an untouched one
    # outright), so any orphan found here always carries real payment
    # history. Re-link it instead of creating a second invoice for the same
    # fee: without this, the payment stayed stranded on the orphan while a
    # fresh, unpaid invoice appeared alongside it - the same fee duplicated
    # on every finance screen, with the money nowhere to be seen against it.
    orphans_by_student = {
        fee.student_id: fee
        for fee in SchoolFee.objects.filter(
            bill__isnull=True, student_id__in=student_ids, title__iexact=bill.title,
        )
        if fee.student_id not in existing_by_student
    }
    paid_amounts = bulk_fee_paid_amounts([*existing_by_student.values(), *orphans_by_student.values()])

    to_create = []
    to_update = []
    to_relink = []
    for student in students:
        fee = existing_by_student.get(student.id)
        if fee is None:
            orphan = orphans_by_student.get(student.id)
            if orphan is not None:
                orphan.bill = bill
                orphan.term = bill.term
                if not orphan.is_customized:
                    orphan.title = bill.title
                    orphan.amount = total
                    orphan.due_date = bill.due_date or orphan.due_date
                orphan.updated_at = timezone.now()
                to_relink.append(orphan)
                continue
            to_create.append(
                SchoolFee(
                    student=student,
                    bill=bill,
                    title=bill.title,
                    amount=total,
                    currency="NGN",
                    due_date=bill.due_date or timezone.now().date(),
                    auto_deduct=False,
                    term=bill.term,
                    invoice_number=bill_invoice_number(bill, student),
                    created_by=actor,
                )
            )
            continue
        if (paid_amounts.get(fee.id) or Decimal("0.00")) > 0:
            continue
        if fee.is_customized:
            continue
        changed = False
        for field, value in {
            "title": bill.title,
            "amount": total,
            "due_date": bill.due_date or fee.due_date,
            "term": bill.term,
        }.items():
            if getattr(fee, field) != value:
                setattr(fee, field, value)
                changed = True
        if changed:
            fee.updated_at = timezone.now()
            to_update.append(fee)

    if to_create:
        SchoolFee.objects.bulk_create(to_create)
    if to_update:
        SchoolFee.objects.bulk_update(to_update, ["title", "amount", "due_date", "term", "updated_at"])
    if to_relink:
        SchoolFee.objects.bulk_update(to_relink, ["bill", "term", "title", "amount", "due_date", "updated_at"])

    return len(to_create) + len(to_update) + len(to_relink)


def bill_invoice_status(fee, paid_amount):
    """Per-invoice computed status - never stored, always derived, matching
    this codebase's "compute don't duplicate" convention. First match wins."""
    if paid_amount >= fee.amount:
        return "paid"
    is_overdue = fee.due_date and fee.due_date < timezone.now().date()
    if is_overdue and paid_amount < fee.amount:
        return "overdue"
    if paid_amount > 0:
        return "partial"
    if fee.viewed_at:
        return "viewed"
    if fee.sent_at:
        return "sent"
    return "published"


_BILL_STATUS_RANK = {"overdue": 6, "partial": 5, "viewed": 4, "sent": 3, "published": 2, "paid": 1}


def bulk_bill_status_counts(bills):
    """Batched per-bill rollup: one aggregate pass across every SchoolFee row
    for the given bills, producing per-status counts plus a single "worst
    status wins" rollup label per bill (Overdue > Partial > Viewed > Sent >
    Published; Paid only if every row is Paid) - so a mixed-payment class
    bill isn't misread as fully one thing."""
    bills = list(bills)
    if not bills:
        return {}

    bill_ids = [b.id for b in bills]
    fees = list(SchoolFee.objects.filter(bill_id__in=bill_ids))
    paid_amounts = bulk_fee_paid_amounts(fees)

    counts_by_bill = {b.id: {} for b in bills}
    for fee in fees:
        invoice_status = bill_invoice_status(fee, paid_amounts.get(fee.id) or Decimal("0.00"))
        bucket = counts_by_bill.setdefault(fee.bill_id, {})
        bucket[invoice_status] = bucket.get(invoice_status, 0) + 1

    result = {}
    for bill in bills:
        counts = counts_by_bill.get(bill.id, {})
        if bill.status == Bill.STATUS_DRAFT:
            rollup = "draft"
        elif bill.status == Bill.STATUS_CANCELLED:
            rollup = "cancelled"
        elif not counts:
            rollup = "published"
        elif sum(counts.values()) == counts.get("paid", 0):
            rollup = "paid"
        else:
            worst = max((s for s in counts if s != "paid"), key=lambda s: _BILL_STATUS_RANK[s], default="published")
            rollup = worst
        result[bill.id] = {"status": rollup, "counts": counts, "invoice_count": sum(counts.values())}
    return result


def send_bill_invoices(bill, parent_ids, channels, actor, school=None):
    """Send a Bill's invoices to selected parents, one PaymentReceiptLink +
    message per (parent, student-invoice) pair - mirrors send_class_broadsheet
    point-for-point. Auto-provisions a ParentVirtualAccount for any recipient
    who doesn't have one yet, wrapped in its own try/except so one parent's
    Paystack failure can't sink the batch; the invoice is still sent even if
    provisioning fails.

    `school` is the view-layer-resolved branding payload (name/logo/address/
    phone/email, with an absolute logo URL built from the request) - falls
    back to bare tenant fields (no logo) if not supplied, e.g. from a
    non-HTTP call site."""
    from users.models import ParentProfile

    class_ids = list(bill.classes.values_list("id", flat=True))
    fees = list(
        SchoolFee.objects.filter(bill=bill, student__current_class_id__in=class_ids)
        .select_related("student__user", "student__current_class")
    )
    fees_by_student_id = {fee.student_id: fee for fee in fees}

    parents = (
        ParentProfile.objects.filter(user_id__in=parent_ids, children__current_class_id__in=class_ids, user__tenant=bill.tenant)
        .distinct()
        .select_related("user")
        .prefetch_related("children")
    )

    school = school or {}
    school_name = school.get("name") or (bill.tenant.name if bill.tenant else "")
    school_address = school.get("address") or (bill.tenant.address if bill.tenant else "")
    school_phone = school.get("phone") or (bill.tenant.phone if bill.tenant else "")
    school_email = school.get("email") or (bill.tenant.email if bill.tenant else "")
    school_logo = school.get("logo") or ""
    school_signature = school.get("signature") or ""
    portal_url = getattr(settings, "FRONTEND_BASE_URL", "https://schooldom.academy")
    items = [{"description": item.description, "amount": str(item.amount)} for item in bill.items.all()]

    sent, failed, skipped, provisioned, provisioning_failed = 0, 0, 0, 0, 0
    errors = []

    for parent in parents:
        my_children = [child for child in parent.children.all() if child.current_class_id in class_ids]
        for student in my_children:
            fee = fees_by_student_id.get(student.id)
            if not fee:
                continue

            vac = ParentVirtualAccount.objects.filter(parent=parent.user, is_active=True).first()
            if not vac:
                try:
                    vac, _created = provision_parent_virtual_account(parent.user, actor=actor)
                    provisioned += 1
                except Exception as exc:
                    provisioning_failed += 1
                    logger.error("Auto-provision virtual account for %s failed: %s", parent.user.email, exc)

            paid = fee_paid_amount(fee)
            link_data = {
                "school_name": school_name,
                "school_address": school_address,
                "school_phone": school_phone,
                "school_email": school_email,
                "school_logo": school_logo,
                "school_signature": school_signature,
                "accent_color": bill.accent_color,
                "portal_url": portal_url,
                "invoice_number": fee.invoice_number,
                "invoice_date": fee.created_at.strftime("%d %b %Y") if fee.created_at else "",
                "due_date": fee.due_date.strftime("%d %b %Y") if fee.due_date else "",
                "bill_title": bill.title,
                "student_name": student.user.get_full_name(),
                "student_id": student.student_id or student.admission_number,
                "class_name": student.current_class.name if student.current_class else "",
                "academic_year": bill.academic_year.name if bill.academic_year else "",
                "term": bill.term.name if bill.term else "",
                "items": items,
                "subtotal": str(bill.subtotal),
                "discount_amount": str(bill.discount_amount),
                "tax_amount": str(bill.tax_amount),
                "total": str(bill.total),
                "amount_paid": str(paid),
                "balance": str(max(bill.total - paid, Decimal("0.00"))),
                "payment_status": bill_invoice_status(fee, paid),
                "payment_instructions": bill.payment_instructions,
                "footer_note": bill.footer_note,
                "parent_name": parent.user.get_full_name(),
                "virtual_account": (
                    {"number": vac.account_number, "bank": vac.bank_name, "name": vac.account_name} if vac else None
                ),
                "fee_id": str(fee.id),
                "bill_id": str(bill.id),
            }

            phone = parent.user.phone or ""
            email = parent.user.email or ""
            channel_sent = False

            receipt_url = create_receipt_link(link_data, tenant=bill.tenant, phone=phone, receipt_type=PaymentReceiptLink.INVOICE)
            link_data["view_url"] = receipt_url

            if "sms" in channels and phone:
                sms_body = (
                    f"{school_name} Invoice: {bill.title} for {student.user.get_full_name()}. "
                    f"Total due: NGN {bill.total}. View: {sms_compact_url(receipt_url)}"
                )
                try:
                    log = send_wallet_sms(bill.tenant, phone, sms_body, category=SmsMessageLog.BULK, actor=actor, narration="Bill invoice")
                    if log.delivery_status in (SmsMessageLog.SENT, SmsMessageLog.DELIVERED):
                        channel_sent = True
                    else:
                        errors.append(f"{parent.user.get_full_name()} (SMS): {sms_failure_reason(log)}")
                except (InsufficientSmsCreditsError, SmsWalletLockedError) as exc:
                    errors.append(f"{parent.user.get_full_name()} (SMS): {exc}")

            if "email" in channels and email:
                email_message = f"Please find attached your invoice for {bill.title}. Total due: NGN {bill.total}."
                result = send_payment_receipt(email, email_message, receipt_url=receipt_url, data=link_data, receipt_type=PaymentReceiptLink.INVOICE)
                if result.get("sent"):
                    channel_sent = True
                elif result.get("email_error"):
                    errors.append(f"{parent.user.get_full_name()} (Email): {result['email_error']}")

            if channel_sent:
                sent += 1
                if not fee.sent_at:
                    fee.sent_at = timezone.now()
                    fee.save(update_fields=["sent_at"])
            elif not phone and not email:
                skipped += 1
            else:
                failed += 1

    return {
        "sent": sent,
        "failed": failed,
        "skipped": skipped,
        "provisioned": provisioned,
        "provisioning_failed": provisioning_failed,
        "errors": errors[:10],
    }


def fee_totals_by_student(students, class_ids):
    """Single source of truth for per-student (expected, paid) fee totals.

    Used by both `_admin_finance_snapshot` (to build class_fee_rows /
    student rows) and `compute_finance_summary` (for the Expected
    Fees / Fees Collected grand totals) so the two can never silently
    diverge - they read the exact same per-student numbers instead of
    running two separate calculations that happen to agree today.

    Returns (per_student, fee_data):
      per_student: {student.id: (expected_amount, paid_amount)}
      fee_data: {"class_fees", "generated_fees", "manual_fees", "paid_amounts"}
                the raw collections used to derive the totals, exposed so
                callers that also need row-level detail (e.g. class_fee_rows)
                don't have to re-run the same queries.
    """
    class_fees = list(
        ClassFee.objects.select_related("school_class")
        .filter(is_active=True, school_class_id__in=class_ids)
        .order_by("school_class__name", "school_class__section", "due_date", "title")
    )
    fees_by_class = {}
    for class_fee in class_fees:
        fees_by_class.setdefault(class_fee.school_class_id, []).append(class_fee)

    generated_fees = list(
        SchoolFee.objects.filter(student__in=students, class_fee__in=class_fees)
        .select_related("student", "student__user", "student__current_class", "class_fee")
    )
    fee_by_student_and_class_fee = {
        (fee.student_id, fee.class_fee_id): fee for fee in generated_fees
    }
    manual_fees = list(
        # closed_at__isnull=True: a manual/bill fee whose remaining balance
        # was rolled forward into a newer arrears fee by close_term_finance
        # is excluded here, or that same balance would count twice - once on
        # this closed fee, once on the arrears fee it became.
        SchoolFee.objects.filter(student__in=students, class_fee__isnull=True, closed_at__isnull=True)
        .select_related("student", "student__user", "student__current_class")
        .order_by("due_date", "title")
    )
    manual_fees_by_student = {}
    for fee in manual_fees:
        manual_fees_by_student.setdefault(fee.student_id, []).append(fee)

    paid_amounts = bulk_fee_paid_amounts([*generated_fees, *manual_fees])

    per_student = {}
    for student in students:
        expected_for_student = Decimal("0.00")
        paid_for_student = Decimal("0.00")
        for class_fee in fees_by_class.get(student.current_class_id, []):
            fee = fee_by_student_and_class_fee.get((student.id, class_fee.id))
            if fee:
                expected_for_student += fee.amount
                paid_for_student += paid_amounts.get(fee.id, Decimal("0.00"))
            else:
                expected_for_student += class_fee.amount
        for fee in manual_fees_by_student.get(student.id, []):
            expected_for_student += fee.amount
            paid_for_student += paid_amounts.get(fee.id, Decimal("0.00"))
        per_student[student.id] = (expected_for_student, paid_for_student)

    return per_student, {
        "class_fees": class_fees,
        "generated_fees": generated_fees,
        "manual_fees": manual_fees,
        "paid_amounts": paid_amounts,
    }


def _billing_template_applies_to_class(template, class_id):
    """Shared by RecurringBillingPlan and OneTimeBillingCharge: whether a
    template covers a given class. An empty `classes` M2M never silently
    means "every class" - applies_to_all_classes is the explicit opt-in for
    that, closing the exact ambiguity Bill.classes already has."""
    if not class_id:
        return False
    if template.applies_to_all_classes:
        return True
    return template.classes.filter(id=class_id).exists()


def _subscription_invoice_number(subscription, cycle_number):
    return f"SUB-{subscription.id.hex[:6].upper()}-{cycle_number:03d}"


def _one_time_charge_invoice_number(charge, student):
    student_code = student.student_id or student.admission_number or str(student.id)[:8]
    return f"OTC-{charge.id.hex[:6].upper()}-{student_code}"


def _generate_subscription_invoice(subscription, cycle_number, due_date, actor=None):
    """Create (or return the already-existing) SchoolFee for one billing
    cycle of a subscription. get_or_create on (subscription, due_date) is
    the real "exactly once per cycle" guarantee - backed at the database
    level by SchoolFee's unique_subscription_invoice_per_cycle constraint,
    so a duplicate/concurrent job run can't double-bill a cycle even if the
    Python-level check were somehow bypassed.

    `term` is deliberately left None - that's what keeps this invoice
    permanently outside close_term_finance's `term=closing_term` sweep,
    isolating it from the K12/annual term-close machinery by construction.
    The amount is captured from the plan's CURRENT amount at generation
    time and never rewritten later, so a template amount change only ever
    affects cycles not yet generated."""
    return SchoolFee.objects.get_or_create(
        subscription=subscription,
        due_date=due_date,
        defaults={
            "student": subscription.student,
            "title": subscription.plan.title,
            "amount": subscription.plan.amount,
            "currency": subscription.plan.currency,
            "auto_deduct": True,
            "term": None,
            "invoice_number": _subscription_invoice_number(subscription, cycle_number),
            "created_by": actor,
        },
    )


def enroll_student_in_recurring_plan(student_profile, plan, commencement_date=None, actor=None):
    """Start a student's own anniversary billing schedule for `plan`.
    `billing_anchor_date` is immutable from here on - every future due date
    is computed directly from it (see generate_due_subscription_invoices),
    never by chaining off a previous cycle's date, so a student anchored on
    the 31st returns to the 31st every time a long month allows it instead
    of drifting down to the 28th within a few cycles.

    The first invoice is generated immediately, in full, for the anchor
    date itself - never prorated. Idempotent: enrolling an already-enrolled
    student just returns their existing subscription untouched."""
    if plan.frequency != RecurringBillingPlan.FREQUENCY_MONTHLY:
        raise NotImplementedError(f"Unsupported billing frequency: {plan.frequency}")

    anchor = commencement_date or student_profile.admission_date
    subscription, created = StudentBillingSubscription.objects.get_or_create(
        plan=plan,
        student=student_profile,
        defaults={
            "billing_anchor_date": anchor,
            "next_billing_date": anchor,
            "cycles_billed": 0,
        },
    )
    if not created:
        return subscription

    _generate_subscription_invoice(subscription, cycle_number=1, due_date=anchor, actor=actor)
    subscription.cycles_billed = 1
    subscription.next_billing_date = subscription.billing_anchor_date + relativedelta(months=1)
    subscription.save(update_fields=["cycles_billed", "next_billing_date", "updated_at"])
    return subscription


def generate_due_subscription_invoices(today=None, dry_run=False, actor=None, tenant=None):
    """The daily scheduled job (see the generate_due_subscription_invoices
    management command - run via real OS cron, no Celery worker is
    confirmed in production), also called opportunistically (scoped to the
    viewing admin's own tenant via `tenant`) from the finance dashboard's
    hot path, the same dual-trigger pattern
    academic.models.check_and_advance_term_transition already uses for the
    same reason. Tolerates duplicate/concurrent runs: locks each
    subscription row individually with select_for_update(of=("self",)) -
    never a bare select_for_update() when select_related crosses a
    nullable FK like student.user.tenant, or Postgres raises "FOR UPDATE
    cannot be applied to the nullable side of an outer join" while SQLite
    silently no-ops it - and re-checks the subscription is still due AFTER
    acquiring the lock, so two overlapping runs can never both generate the
    same cycle (also enforced at the DB level by
    unique_subscription_invoice_per_cycle).

    A student withdrawn since their last cycle (student.user.is_active is
    False - the same flag graduate_student_to_alumni sets) gets no further
    invoice; their subscription is cancelled outright rather than silently
    piling up invoices nobody will ever pay.

    Same treatment once the next cycle's due date would land after the
    plan's effective_end_date: the subscription is cancelled outright
    instead of generating that (or any later) invoice, so setting an end
    date on a plan actually stops future billing rather than being quietly
    ignored forever.

    Returns {"generated": [...ids], "cancelled": [...ids]} (dry_run reports
    what would be generated without writing anything).
    """
    today = today or timezone.localdate()
    candidates = StudentBillingSubscription.objects.filter(
        status=StudentBillingSubscription.STATUS_ACTIVE,
        next_billing_date__lte=today,
    )
    if tenant is not None:
        candidates = candidates.filter(student__user__tenant=tenant)
    candidate_ids = list(candidates.values_list("id", flat=True))

    generated = []
    cancelled = []
    touched_tenants = {}

    for subscription_id in candidate_ids:
        if dry_run:
            generated.append(subscription_id)
            continue
        with transaction.atomic():
            try:
                subscription = (
                    StudentBillingSubscription.objects.select_for_update(of=("self",))
                    .select_related("plan", "student", "student__user", "student__user__tenant")
                    .get(id=subscription_id)
                )
            except StudentBillingSubscription.DoesNotExist:
                continue
            if subscription.status != StudentBillingSubscription.STATUS_ACTIVE:
                continue
            if subscription.next_billing_date > today:
                continue

            if not subscription.student.user.is_active:
                subscription.status = StudentBillingSubscription.STATUS_CANCELLED
                subscription.cancelled_at = timezone.now()
                subscription.save(update_fields=["status", "cancelled_at", "updated_at"])
                cancelled.append(subscription.id)
                continue

            cycle_number = subscription.cycles_billed + 1
            due_date = subscription.billing_anchor_date + relativedelta(months=subscription.cycles_billed)

            plan_end_date = subscription.plan.effective_end_date
            if plan_end_date and due_date > plan_end_date:
                subscription.status = StudentBillingSubscription.STATUS_CANCELLED
                subscription.cancelled_at = timezone.now()
                subscription.save(update_fields=["status", "cancelled_at", "updated_at"])
                cancelled.append(subscription.id)
                continue

            _fee, fee_created = _generate_subscription_invoice(
                subscription, cycle_number=cycle_number, due_date=due_date, actor=actor,
            )
            subscription.cycles_billed = cycle_number
            subscription.next_billing_date = subscription.billing_anchor_date + relativedelta(months=cycle_number)
            subscription.save(update_fields=["cycles_billed", "next_billing_date", "updated_at"])
            if fee_created:
                generated.append(subscription.id)
                tenant = getattr(subscription.student.user, "tenant", None)
                if tenant is not None:
                    touched_tenants[tenant.id] = tenant

    if not dry_run:
        for tenant in touched_tenants.values():
            record_finance_activity(
                tenant=tenant,
                actor=actor,
                action="recurring_invoices_generated",
                description="Daily recurring subscription invoices generated.",
                metadata={"count": len(generated)},
            )

    return {"generated": generated, "cancelled": cancelled}


def apply_one_time_charge_to_student(charge, student_profile, actor=None):
    """Apply `charge` to `student_profile`, exactly once, no matter how many
    times this is called (a duplicate scheduled-job run, a retried API
    request, two concurrent requests) -
    StudentOneTimeChargeApplication.unique_together=[["charge", "student"]]
    is the actual guarantee; this is just the get_or_create that relies on
    it. Returns (application, created_invoice_or_None) - None means the
    charge was already applied and nothing new was created."""
    application, created = StudentOneTimeChargeApplication.objects.get_or_create(
        charge=charge,
        student=student_profile,
        defaults={"applied_by": actor},
    )
    if not created:
        return application, None

    due_date = timezone.localdate() + timedelta(days=charge.due_in_days)
    fee = SchoolFee.objects.create(
        student=student_profile,
        one_time_charge=charge,
        title=charge.title,
        amount=charge.amount,
        currency=charge.currency,
        due_date=due_date,
        auto_deduct=True,
        term=None,
        invoice_number=_one_time_charge_invoice_number(charge, student_profile),
        created_by=actor,
    )
    application.school_fee = fee
    application.save(update_fields=["school_fee"])
    return application, fee


def apply_eligible_recurring_plans_for_new_student(student_profile, actor=None):
    """Auto-enroll a brand-new student into every active, auto-apply
    recurring plan that covers their class - called only from
    _sync_student_finance_for_class's new-student branch, never on an
    ordinary save of an existing student (see
    apply_eligible_one_time_charges_for_new_student for why that
    distinction is a hard requirement, not a nice-to-have: without it,
    creating a new plan today would silently bill every existing student
    the next time anyone edited their profile for an unrelated reason).

    effective_start_date <= admission_date is the backbilling guard: a plan
    created today must never retroactively bill a student who enrolled
    before the plan existed. effective_end_date, when set, is the mirror
    guard: a plan retired before this student even enrolled must never
    enroll them either - see generate_due_subscription_invoices for the
    matching check once a subscription is already running.

    tenant=student_profile.user.tenant is the cross-school guard: without
    it, a plan with applies_to_all_classes=True (an empty `classes` M2M,
    so _billing_template_applies_to_class never checks class membership
    at all) matches every school's new students platform-wide, not just
    its own."""
    if not student_profile or not student_profile.current_class_id:
        return []
    plans = RecurringBillingPlan.objects.filter(
        tenant=student_profile.user.tenant,
        status=RecurringBillingPlan.STATUS_ACTIVE,
        auto_apply_to_new_students=True,
        effective_start_date__lte=student_profile.admission_date,
    ).filter(
        Q(effective_end_date__isnull=True) | Q(effective_end_date__gte=student_profile.admission_date)
    ).prefetch_related("classes")
    enrolled = []
    for plan in plans:
        if not _billing_template_applies_to_class(plan, student_profile.current_class_id):
            continue
        enrolled.append(enroll_student_in_recurring_plan(student_profile, plan, actor=actor))
    return enrolled


def apply_eligible_one_time_charges_for_new_student(student_profile, actor=None):
    """Auto-apply every active, auto-apply one-time charge that covers a
    brand-new student's class - same admission_date/class-eligibility guard,
    cross-school guard, and new-student-only calling convention as
    apply_eligible_recurring_plans_for_new_student."""
    if not student_profile or not student_profile.current_class_id:
        return []
    today = timezone.localdate()
    charges = (
        OneTimeBillingCharge.objects.filter(
            tenant=student_profile.user.tenant,
            status=OneTimeBillingCharge.STATUS_ACTIVE,
            auto_apply_to_new_students=True,
            effective_start_date__lte=student_profile.admission_date,
        )
        .filter(Q(expiry_date__isnull=True) | Q(expiry_date__gte=today))
        .prefetch_related("classes")
    )
    applied = []
    for charge in charges:
        if not _billing_template_applies_to_class(charge, student_profile.current_class_id):
            continue
        _application, fee = apply_one_time_charge_to_student(charge, student_profile, actor=actor)
        if fee is not None:
            applied.append(fee)
    return applied


def close_term_finance(closing_term, new_term, school=None, actor=None, dry_run=False):
    """Closes out one term's finance and carries any unpaid balance forward
    into the next term as a single arrears fee per student - the finance
    counterpart to academic.models.check_and_advance_term_transition, which
    calls this right after it flips the active term. Two things happen:

    1. Every ClassFee tagged to `closing_term` is deactivated (is_active=
       False) - the same action admin_class_fee_detail's DELETE already does
       by hand - so it stops generating new SchoolFee rows and drops out of
       fee_totals_by_student's "expected" total. This is the "start afresh"
       half: a school creating next term's class fees as usual
       (admin_class_fee_create, which defaults a new ClassFee's term to
       whichever term is now active) gets a clean slate with none of last
       term's fees mixed in.

    2. For every student who still owes something on `closing_term` - summed
       with fee_outstanding_amount across every SchoolFee tagged to that
       term, class-fee-sourced and bill-sourced alike - one new "Arrears
       carried from <closing_term.name>" fee is created, dated into
       `new_term` (due_date=new_term.start_date) with auto_deduct=True, so
       any existing wallet credit sweeps it first: process_due_fees pays
       oldest-due-first, and an arrears fee is always the oldest thing due
       in the new term. The original unpaid fees are left exactly as they
       were - status untouched, nothing deleted, for audit history - except
       each gets closed_at stamped so fee_totals_by_student's manual_fees
       sum (the one of its two sums with no is_active lever to pull) stops
       counting it alongside the new arrears fee it became.

    `school` (core.SchoolTenant), when given, is only used to log one
    FinanceLedgerLog entry via record_finance_activity, so the admin's
    finance activity feed shows the term actually closed.

    dry_run computes and returns the same breakdown without writing
    anything - no ClassFee deactivated, no arrears fee created, no SchoolFee
    closed. Naturally idempotent otherwise: a fee's closed_at, once set,
    removes it from the next call's own query, and
    check_and_advance_term_transition only ever calls this once per term
    (closing_term.is_active only ever flips False once in its lifetime).

    Returns {"students_with_arrears": int, "total_arrears": Decimal,
    "class_fees_deactivated": int, "rows": [{"profile", "amount"}, ...]}.
    """
    outstanding_fees = list(
        SchoolFee.objects.filter(term=closing_term, closed_at__isnull=True)
        .exclude(status=SchoolFee.STATUS_PAID)
        .select_related("student", "student__user")
    )
    paid_amounts = bulk_fee_paid_amounts(outstanding_fees)

    by_student = {}
    for fee in outstanding_fees:
        outstanding = fee_outstanding_amount(fee, paid_amounts)
        if outstanding <= 0:
            continue
        entry = by_student.setdefault(
            fee.student_id, {"profile": fee.student, "amount": Decimal("0.00"), "fee_ids": []}
        )
        entry["amount"] += outstanding
        entry["fee_ids"].append(fee.id)

    rows = [{"profile": info["profile"], "amount": info["amount"]} for info in by_student.values()]
    class_fees_to_deactivate = ClassFee.objects.filter(term=closing_term, is_active=True)
    class_fee_count = class_fees_to_deactivate.count()
    total_arrears = sum((info["amount"] for info in by_student.values()), Decimal("0.00"))

    if not dry_run:
        with transaction.atomic():
            now = timezone.now()
            for info in by_student.values():
                SchoolFee.objects.create(
                    student=info["profile"],
                    title=f"Arrears carried from {closing_term.name}",
                    amount=info["amount"],
                    currency="NGN",
                    due_date=new_term.start_date,
                    term=new_term,
                    auto_deduct=True,
                    created_by=actor,
                )
                SchoolFee.objects.filter(id__in=info["fee_ids"]).update(closed_at=now)
            class_fees_to_deactivate.update(is_active=False)

        if school is not None and by_student:
            record_finance_activity(
                school,
                actor,
                "term_closed",
                f"Closed {closing_term.name}: {len(by_student)} student(s) carried a total of "
                f"₦{total_arrears:,.2f} in arrears into {new_term.name}.",
                amount=total_arrears,
                reference=str(closing_term.id),
            )

    return {
        "students_with_arrears": len(by_student),
        "total_arrears": total_arrears,
        "class_fees_deactivated": class_fee_count,
        "rows": rows,
    }


def compute_expense_totals(tenant):
    """(settled_outflow, unsettled_payments) across a tenant's expense records.

    Settled == ExpenseRecord.STATUS_PAID; Unsettled == pending/due. There is
    no separate settled/unsettled model field - it maps onto the existing
    `status` values so this stays consistent with what admin_expense_records
    already exposes per record.
    """
    totals = ExpenseRecord.objects.filter(tenant=tenant).aggregate(
        settled=Sum("amount", filter=Q(status=ExpenseRecord.STATUS_PAID)),
        unsettled=Sum(
            "amount",
            filter=Q(status__in=[ExpenseRecord.STATUS_PENDING, ExpenseRecord.STATUS_DUE]),
        ),
    )
    settled_outflow = totals["settled"] or Decimal("0.00")
    unsettled_payments = totals["unsettled"] or Decimal("0.00")
    return settled_outflow, unsettled_payments


def compute_finance_summary(user, per_student_fee_totals=None):
    """The single backend source of truth for all finance summary figures.

    Both the Finance Dashboard and the Expenses page embed this same
    computed dict in their API responses instead of deriving these
    numbers independently (previously the Expenses page recomputed its
    own, inconsistent versions of Total Outflow / Balance / Spending %
    client-side).

    Balance is deliberately Fees Collected minus Settled Outflow only -
    never Expected Fees / Expected Income - per spec.

    Pass `per_student_fee_totals` (the first element returned by
    fee_totals_by_student) when the caller already computed it - e.g.
    _admin_finance_snapshot - so this doesn't re-run the same
    student/fee queries a second time in the same request.
    """
    if per_student_fee_totals is None:
        from users.models import StudentProfile

        students = list(
            StudentProfile.objects.select_related("current_class").filter(user__tenant=user.tenant)
        )
        class_ids = [student.current_class_id for student in students if student.current_class_id]
        per_student_fee_totals, _fee_data = fee_totals_by_student(students, class_ids)

    expected_fees = sum((expected for expected, _paid in per_student_fee_totals.values()), Decimal("0.00"))
    fees_collected = sum((paid for _expected, paid in per_student_fee_totals.values()), Decimal("0.00"))
    outstanding = max(expected_fees - fees_collected, Decimal("0.00"))

    settled_outflow, unsettled_payments = compute_expense_totals(user.tenant)
    total_outflow = settled_outflow
    balance = fees_collected - settled_outflow

    if fees_collected > 0:
        spending_percentage = (total_outflow / fees_collected) * Decimal("100")
    elif total_outflow > 0:
        spending_percentage = Decimal("100.00")
    else:
        spending_percentage = Decimal("0.00")

    return {
        "expected_fees": expected_fees,
        "fees_collected": fees_collected,
        "outstanding": outstanding,
        "total_outflow": total_outflow,
        "settled_outflow": settled_outflow,
        "unsettled_payments": unsettled_payments,
        "balance": balance,
        "spending_percentage": spending_percentage,
    }


def reconcile_fee_status(fee):
    """Keep a fee status aligned with ledger-backed payments after manual edits."""
    recorded_paid = fee_recorded_paid_amount(fee)
    if recorded_paid <= 0:
        return fee

    if recorded_paid >= fee.amount:
        next_status = SchoolFee.STATUS_PAID
    elif fee.due_date < timezone.localdate():
        next_status = SchoolFee.STATUS_OVERDUE
    else:
        next_status = SchoolFee.STATUS_PENDING

    if fee.status != next_status:
        fee.status = next_status
        fee.save(update_fields=["status", "updated_at"])
    return fee


def outstanding_amount_for_student(student_profile):
    sync_student_class_fees(student_profile, actor=student_profile.user)
    fees = SchoolFee.objects.filter(student=student_profile)
    expected = fees.aggregate(total=Sum("amount"))["total"] or Decimal("0.00")
    paid = Decimal("0.00")
    for fee in fees:
        paid += fee_paid_amount(fee)
    return max(expected - paid, Decimal("0.00"))


def school_payment_context(student_profile, amount=None):
    tenant = getattr(student_profile.user, "tenant", None)
    admin_wallet = get_or_create_admin_wallet(tenant)
    payment_ref = get_or_create_student_payment_reference(student_profile)
    balance = _as_decimal(amount if amount is not None else outstanding_amount_for_student(student_profile))
    class_obj = getattr(student_profile, "current_class", None)
    class_name = getattr(class_obj, "name", "") or ""
    school_code = getattr(tenant, "schema_name", "") or "SCHOOLDOM"
    student_name = student_profile.user.get_full_name() or student_profile.user.email
    narration = f"SCH/{school_code.upper()}/{payment_ref.code}"
    return {
        "tenant": tenant,
        "admin_wallet": admin_wallet,
        "student_ref": payment_ref.code,
        "student_name": student_name,
        "class": class_name,
        "school_name": getattr(tenant, "name", "") or "SchoolDom",
        "school_code": school_code.upper(),
        "account_number": admin_wallet.bank_account_number or "",
        "account_name": admin_wallet.bank_account_name or "",
        "bank_name": admin_wallet.bank_code or "",
        "amount": balance,
        "amount_for_link": _money_for_link(balance),
        "amount_display": _format_naira(balance),
        "narration": narration,
    }


def _template_value(context, key):
    value = context.get(key, "")
    if isinstance(value, Decimal):
        value = _money_for_link(value)
    return quote(str(value), safe="")


def _render_bank_template(template, context):
    rendered = str(template or "")
    replacements = {
        "account_number": context["account_number"],
        "amount": context["amount_for_link"],
        "balance": context["amount_for_link"],
        "narration": context["narration"],
        "school_code": context["school_code"],
        "student_ref": context["student_ref"],
        "student_name": context["student_name"],
        "class": context["class"],
        "account_name": context["account_name"],
        "school_name": context["school_name"],
    }
    for key in replacements:
        rendered = rendered.replace("{{" + key + "}}", _template_value(replacements, key))
        rendered = rendered.replace("{{ " + key + " }}", _template_value(replacements, key))
    return rendered


def bank_link_template_for(bank_name):
    normalized = str(bank_name or "").strip().lower()
    if not normalized:
        return ""
    configured = BankLink.objects.filter(bank_name__iexact=bank_name, is_active=True).first()
    if configured:
        return configured.deep_link_template
    return DEFAULT_BANK_LINK_TEMPLATES.get(normalized, "")


def pay_fallback_url(student_ref):
    base_url = getattr(settings, "SCHOOLDOM_PAY_BASE_URL", SCHOOLDOM_PAY_BASE_URL).rstrip("/")
    return f"{base_url}/{quote(str(student_ref), safe='')}"


def generate_bank_links(school, student_profile, amount=None, extra_banks=None):
    context = school_payment_context(student_profile, amount=amount)
    primary_bank = context["bank_name"]
    bank_names = []
    if primary_bank:
        bank_names.append(primary_bank)
    bank_names.extend(extra_banks or ["GTBank", "Zenith", "Access"])

    links = []
    seen = set()
    for bank_name in bank_names:
        key = str(bank_name or "").strip().lower()
        if not key or key in seen:
            continue
        seen.add(key)
        template = bank_link_template_for(bank_name)
        if not template:
            continue
        links.append(
            {
                "bank_name": str(bank_name).strip(),
                "label": f"Pay with {str(bank_name).strip()}",
                "url": _render_bank_template(template, context),
            }
        )

    links.append(
        {
            "bank_name": "All Banks",
            "label": "Other banks",
            "url": pay_fallback_url(context["student_ref"]),
        }
    )
    return {
        "student": student_profile,
        "school": school,
        "context": context,
        "links": links,
    }


def students_for_parent_phone(parent_phone):
    from users.models import StudentProfile

    normalized = normalize_phone_number(parent_phone)
    if not normalized:
        return StudentProfile.objects.none()
    candidates = {normalized}
    if normalized.startswith("234") and len(normalized) > 3:
        candidates.add("0" + normalized[3:])
        candidates.add("+" + normalized)
    return (
        StudentProfile.objects.select_related("user", "user__tenant", "current_class")
        .filter(
            Q(guardian_phone__in=candidates)
            | Q(second_guardian_phone__in=candidates)
            | Q(user__phone__in=candidates)
        )
        .order_by("user__tenant__name", "user__last_name", "user__first_name")
    )


def parent_balance_payload(parent_phone):
    rows = []
    for student in students_for_parent_phone(parent_phone):
        balance = outstanding_amount_for_student(student)
        if balance <= 0:
            continue
        payment = generate_bank_links(getattr(student.user, "tenant", None), student, amount=balance)
        rows.append(
            {
                "student_id": str(student.id),
                "student_ref": payment["context"]["student_ref"],
                "student_name": payment["context"]["student_name"],
                "school_name": payment["context"]["school_name"],
                "class": payment["context"]["class"],
                "balance": payment["context"]["amount"],
                "balance_display": payment["context"]["amount_display"],
                "account_number": payment["context"]["account_number"],
                "account_name": payment["context"]["account_name"],
                "school_bank": payment["context"]["bank_name"],
                "narration": payment["context"]["narration"],
                "links": payment["links"],
            }
        )
    return rows


def send_whatsapp_message(to_phone, text, template=None):
    """Send a WhatsApp message: via Bahasha when it is configured, otherwise Termii.

    `template` is an optional {"name", "language", "variables"} dict. Pass it for
    messages we start; Bahasha rejects free-form text outside the 24-hour window,
    and that surfaces as a RuntimeError the caller already has to handle.
    """
    if getattr(settings, "BAHASHA_API_KEY", "") and getattr(settings, "BAHASHA_PHONE_NUMBER_ID", ""):
        if template:
            result = send_bahasha_whatsapp_template(
                to_phone, template["name"], template.get("language", "en_US"), template.get("variables"),
            )
        else:
            result = send_bahasha_whatsapp(to_phone, text)
        if result.get("status") == "error":
            raise RuntimeError(result.get("reason", "Bahasha WhatsApp delivery failed."))
        return result

    result = send_termii_whatsapp(to_phone, text)
    if result.get("status") == "error":
        raise RuntimeError(result.get("reason", "Termii WhatsApp delivery failed."))
    return result


def build_balance_message(row):
    link_lines = [f"{link['label']}: {link['url']}" for link in row["links"][:4]]
    return "\n".join(
        [
            f"{row['student_name']} - {row['school_name']}: {row['balance_display']} due",
            f"Account: {row['account_name']} {row['account_number']}",
            f"Narration: {row['narration']}",
            "Tap your bank to pay:",
            *link_lines,
        ]
    )


def send_parent_balance_response(parent_phone):
    rows = parent_balance_payload(parent_phone)
    if not rows:
        send_whatsapp_message(parent_phone, "SchoolDom: no unpaid school fee balance found for this WhatsApp number.")
        return rows
    for row in rows:
        send_whatsapp_message(parent_phone, build_balance_message(row))
    return rows


# ── Parent WhatsApp menu ─────────────────────────────────────────────────────
# A parent messages the school's number; the phone number alone says which
# school(s) and children they belong to (guardian phone on the student). They
# pick a topic by tapping a quick-reply button on the menu template (or by
# typing the word) and get a text reply. Fee replies carry no payment links;
# receipts carry the official receipt link.

PARENT_HELP_TEXT = (
    "SchoolDom: reply FEES, STATEMENT, ATTENDANCE, RESULTS or RECEIPT to see your "
    "children's information, or HELP to reach your school."
)
PARENT_NOT_LINKED_TEXT = (
    "SchoolDom: this number isn't linked to a student. Please ask your school "
    "to confirm the parent phone number they have on file."
)
_PARENT_TOPIC_HEADINGS = {
    "fees": "Fee balance",
    "statement": "Fee statement",
    "receipts": "Recent payments",
    "attendance": "Attendance (last 30 days)",
    "results": "Latest results",
}


def parent_topic_from_message(message) -> Optional[str]:
    """Which menu choice an inbound WhatsApp message is: "fees", "attendance",
    "results", "contact", "stop", or None (send the menu).

    A tapped quick-reply arrives as type "button" (button.text) or
    "interactive" (button_reply / list_reply title); typed words work too."""
    kind = message.get("type")
    if kind == "button":
        button = message.get("button") or {}
        raw = button.get("text") or button.get("payload") or ""
    elif kind == "interactive":
        interactive = message.get("interactive") or {}
        reply = interactive.get("button_reply") or interactive.get("list_reply") or {}
        raw = reply.get("title") or reply.get("id") or ""
    else:
        raw = (message.get("text") or {}).get("body") or ""
    text = str(raw).strip().lower()
    if text == "stop":
        return "stop"
    words = set(re.findall(r"[a-z]+", text))
    tapped = kind in ("button", "interactive")
    # A longer typed sentence is a question, not a menu word ("what time does
    # school close?" must not turn into the contact reply).
    if not tapped and len(text.split()) > 4:
        return None
    # Checked before "fee": a "Fee statement" tap is the full term record, while a
    # typed "fees" or "balance" stays the quick balance.
    if words & {"statement", "statements"}:
        return "statement"
    if words & {"balance", "bal", "fee", "fees"}:
        return "fees"
    if any(word.startswith("attend") for word in words):
        return "attendance"
    if words & {"result", "results", "report", "reportcard"}:
        return "results"
    if words & {"receipt", "receipts", "reciept", "reciepts", "payment", "payments"}:
        return "receipts"
    if words & {"help", "contact", "school"} and (tapped or len(text.split()) <= 2):
        return "contact"
    return None


def _school_contact_line(tenant) -> str:
    name = getattr(tenant, "name", "") or "Your school"
    details = [str(getattr(tenant, field, "") or "").strip() for field in ("phone", "email")]
    details = [d for d in details if d]
    return f"{name}: {' | '.join(details)}" if details else f"{name}: please contact the school office."


def _parent_student_label(student) -> str:
    name = student.user.get_full_name() or student.user.email
    class_name = getattr(getattr(student, "current_class", None), "name", "") or ""
    return f"{name} ({class_name})" if class_name else name


def _parent_report_card_url(student, report, phone="") -> str:
    """Mint the public report-card page link (/r/<code>), the same page the school's
    report-card SMS opens. "" if it cannot be made, so the results line still shows."""
    try:
        from users.app_views import _report_card_link_data

        school = getattr(student.user, "tenant", None)
        return create_receipt_link(
            _report_card_link_data(report, school), tenant=school, phone=str(phone or ""),
            receipt_type="report_card",
        )
    except Exception:
        logger.exception("WhatsApp report card link could not be made for student %s", student.pk)
        return ""


def _parent_topic_line(topic: str, student, report_cards=None, phone="") -> str:
    label = _parent_student_label(student)
    if topic == "receipts":
        return _parent_receipt_line(student)
    if topic == "fees":
        owed = outstanding_amount_for_student(student)
        return f"{label}: {_format_naira(owed)} outstanding" if owed > 0 else f"{label}: fees fully paid"

    if topic == "attendance":
        from academic.models import AttendanceRecord

        since = timezone.localdate() - timedelta(days=30)
        counts = dict(
            AttendanceRecord.objects.filter(student=student.user, date__gte=since)
            .values_list("status").annotate(n=Count("id"))
        )
        if not counts:
            return f"{label}: no attendance recorded"
        parts = [f"{counts[s]} {s}" for s in ("present", "late", "absent", "excused") if counts.get(s)]
        return f"{label}: {', '.join(parts)}"

    from academic.models import ResultBatch, StudentSubjectScore
    from users.app_views import _student_result_report

    latest = (
        StudentSubjectScore.objects.select_related("term", "class_group")
        .filter(student=student, approval_status=ResultBatch.PUBLISHED)
        .order_by(F("term__start_date").desc(nulls_last=True), "-updated_at")
        .first()
    )
    if latest is None:
        return f"{label}: no results published yet"
    report = _student_result_report(student, class_group=latest.class_group, term=latest.term)
    parts = [f"average {report.get('average_score') or 0}"]
    if report.get("class_position"):
        parts.append(f"position {report['class_position']}/{report.get('class_size') or 0}")
    term_name = latest.term.name if latest.term else "latest term"
    line = f"{label}: {term_name}, {', '.join(parts)}"
    url = _parent_report_card_url(student, report, phone)
    if url:
        line += f"\n  Report card: {url}"
        if report_cards is not None:
            report_cards.append({"label": student.user.get_full_name() or "Student", "url": url})
    return line


def split_whatsapp_text(text: str, limit: int = 3500) -> list:
    """Cut a long reply into parts that each fit one WhatsApp text (the hard cap is
    4096 characters; this leaves headroom). Breaks at a blank line (between schools)
    when it can, else at a line break, and only cuts mid-line for a single line
    longer than the limit."""
    text = str(text or "")
    if len(text) <= limit:
        return [text]
    parts, current = [], ""
    for block in text.split("\n\n"):
        candidate = f"{current}\n\n{block}" if current else block
        if len(candidate) <= limit:
            current = candidate
            continue
        if current:
            parts.append(current)
            current = ""
        if len(block) <= limit:
            current = block
            continue
        for line in block.split("\n"):  # one block longer than the limit: break by line
            candidate = f"{current}\n{line}" if current else line
            if len(candidate) <= limit:
                current = candidate
                continue
            if current:
                parts.append(current)
            while len(line) > limit:  # a single enormous line: hard cut
                parts.append(line[:limit])
                line = line[limit:]
            current = line
    if current:
        parts.append(current)
    return parts


def _parent_fee_lines(student) -> tuple:
    """(owed, lines): the child's balance line, then what makes it up. Text only,
    no links."""
    label = _parent_student_label(student)
    owed = outstanding_amount_for_student(student)
    if owed <= 0:
        return owed, [f"{label}: fees fully paid"]
    lines = [f"{label}: {_format_naira(owed)} outstanding"]
    unpaid = list(SchoolFee.objects.filter(
        student=student,
        status__in=[SchoolFee.STATUS_PENDING, SchoolFee.STATUS_PARTIAL, SchoolFee.STATUS_OVERDUE],
    ))
    paid_amounts = bulk_fee_paid_amounts(unpaid)
    for fee in unpaid[:6]:
        remaining = fee_outstanding_amount(fee, paid_amounts)
        if remaining > 0:
            lines.append(f"  - {fee.title}: {_format_naira(remaining)}")
    return owed, lines


# AdminWallet.bank_code is the CBN bank code used for transfers. Parents need the
# bank's name, so the common ones are mapped; a value that is not all digits is
# already a name, and an unmapped code is left out rather than shown as a number.
_CBN_BANK_NAMES = {
    "044": "Access Bank", "058": "GTBank", "057": "Zenith Bank", "011": "First Bank",
    "033": "UBA", "070": "Fidelity Bank", "050": "Ecobank", "214": "FCMB",
    "232": "Sterling Bank", "035": "Wema Bank", "032": "Union Bank",
    "221": "Stanbic IBTC", "068": "Standard Chartered", "076": "Polaris Bank",
    "301": "Jaiz Bank", "082": "Keystone Bank", "215": "Unity Bank", "101": "Providus Bank",
}


def _bank_display_name(bank_code) -> str:
    value = str(bank_code or "").strip()
    if value.isdigit():
        return _CBN_BANK_NAMES.get(value.zfill(3), "")
    return value


def _bank_payment_receipt_url(payment) -> str:
    """The public /r/<code> receipt page for a recorded payment: the link already
    minted for it (SMS/email), else a new one, saved on the payment so asking
    twice does not mint two. "" if it cannot be made, so the line still shows."""
    if payment.receipt_link_url:
        return payment.receipt_link_url
    try:
        tenant = getattr(payment, "tenant", None) or getattr(payment.student.user, "tenant", None)
        url = create_receipt_link(build_payment_receipt_data(payment), tenant=tenant)
        payment.receipt_link_url = url
        payment.save(update_fields=["receipt_link_url", "updated_at"])
        return url
    except Exception:
        logger.exception("WhatsApp receipt link could not be made for payment %s", payment.pk)
        return ""


_PAYMENT_METHOD_SHORT = {"bank_transfer": "Bank transfer", "cash": "Cash", "pos": "POS", "cheque": "Cheque"}


def _student_payment_records(student, date_from=None, date_to=None, bank_limit=None) -> list:
    """Every successful payment on a child's account, newest first, as dicts with
    when, amount, what, reference, method and (for a recorded `BankPayment`) the
    payment itself, which has an official receipt page.

    Payments live in three places: recorded payments (cash, POS, cheque, bank
    transfer: `BankPayment`), wallet debits, and split or virtual-account
    allocations. Bank credits on the ledger are read from BankPayment only, so
    they are not listed twice. `date_from`/`date_to` keep one term's payments."""
    from finance.models import BankPayment

    def in_range(when):
        day = timezone.localtime(when).date()
        return not ((date_from and day < date_from) or (date_to and day > date_to))

    fees = {str(f.id): f.title for f in SchoolFee.objects.filter(student=student)}
    records = []
    recorded = BankPayment.objects.filter(
        student=student, status__in=[BankPayment.STATUS_CONFIRMED, BankPayment.STATUS_PARTIAL],
    ).select_related("tenant", "student__user", "student__current_class").order_by("-created_at")
    for payment in recorded:
        when = payment.matched_at or payment.created_at
        if not in_range(when):
            continue
        method = _payment_method_of(payment)
        records.append({
            "when": when, "amount": payment.applied_amount or payment.amount,
            "what": payment.narration or "School fees",
            "reference": payment.receipt_number or payment.bank_reference,
            "method": _PAYMENT_METHOD_SHORT.get(method, method.replace("_", " ").title()),
            "payment": payment,
        })
        if bank_limit and len(records) >= bank_limit:
            break
    if fees:
        for tx in Transaction.objects.filter(
            tx_type=Transaction.FEE_DEBIT, status=Transaction.STATUS_SUCCESS, metadata__fee_id__in=list(fees),
        ):
            if in_range(tx.created_at):
                records.append({
                    "when": tx.created_at, "amount": tx.amount,
                    "what": fees.get(str(tx.metadata.get("fee_id")), "Fee"),
                    "reference": tx.reference, "method": "Wallet", "payment": None,
                })
        for allocation in FeeAllocation.objects.filter(
            fee__student=student,
            status__in=[FeeAllocation.STATUS_PAID, FeeAllocation.STATUS_PARTIAL],
            transaction__status=Transaction.STATUS_SUCCESS,
        ).select_related("fee", "transaction"):
            if in_range(allocation.transaction.created_at):
                records.append({
                    "when": allocation.transaction.created_at, "amount": allocation.amount_allocated,
                    "what": allocation.fee.title, "reference": allocation.transaction.reference,
                    "method": "Online", "payment": None,
                })
    records.sort(key=lambda r: r["when"], reverse=True)
    return records


def _parent_receipt_line(student, limit=5) -> str:
    """The child's most recent successful payments as text: date, amount, what it
    was for, reference, and the official receipt link where one exists (recorded
    payments have a receipt page; wallet and online payments do not)."""
    label = _parent_student_label(student)
    records = _student_payment_records(student, bank_limit=limit)
    if not records:
        return f"{label}: no payments recorded"
    lines = [f"{label}:"]
    for record in records[:limit]:
        lines.append(
            f"  - {timezone.localtime(record['when']):%d %b %Y}: {_format_naira(record['amount'])} "
            f"({record['what']}), ref {record['reference']}"
        )
        url = _bank_payment_receipt_url(record["payment"]) if record["payment"] is not None else ""
        if url:
            lines.append(f"    Receipt: {url}")
    return "\n".join(lines)


def _parent_statement_lines(student) -> tuple:
    """(amount_due, lines): the child's full fee statement for the current term.

    What was billed (fee by fee, including any arrears carried in from an earlier
    term), what was paid, any authorised waiver, what is still outstanding, and
    the payment records for the term. Text only, no links; RECEIPT gives receipt
    links. Mirrors the admin statement's arithmetic: amount due is billed minus
    paid minus authorised waivers, and a fee already rolled into a later term's
    arrears fee (`closed_at`) is left out so nothing is counted twice."""
    from academic.models import Term
    from finance.models import FeeWaiver

    sync_student_class_fees(student, actor=student.user)
    label = _parent_student_label(student)
    tenant = getattr(student.user, "tenant", None)
    term = None
    if tenant is not None:
        term = (
            Term.objects.select_related("academic_year")
            .filter(tenant__slug__iexact=tenant.schema_name, is_active=True)
            .order_by("-start_date").first()
        )

    def in_term(fee):
        if term is None:
            return True
        if fee.term_id:
            return fee.term_id == term.id
        return bool(term.start_date and term.end_date and term.start_date <= fee.due_date <= term.end_date)

    fees = list(SchoolFee.objects.filter(student=student, closed_at__isnull=True).order_by("due_date"))
    paid_amounts = bulk_fee_paid_amounts(fees)
    scope = [(fee, fee_outstanding_amount(fee, paid_amounts)) for fee in fees]
    # A fee from this term, or anything still unpaid from before it.
    scope = [(fee, left) for fee, left in scope if in_term(fee) or left > 0]

    heading = label
    if term is not None:
        year = getattr(getattr(term, "academic_year", None), "name", "")
        heading = f"{label} - {term.name}{' ' + year if year else ''}"
    lines = [heading]
    if not scope:
        lines.append("No fees billed this term.")
    else:
        lines.append("Fees:")
        for fee, left in scope:
            paid = _as_decimal(fee.amount) - left
            earlier = "" if in_term(fee) else " (earlier term)"
            lines.append(
                f"  - {fee.title}{earlier}: {_format_naira(fee.amount)} billed, "
                f"{_format_naira(paid)} paid, {_format_naira(left)} left"
            )

    billed = sum((_as_decimal(fee.amount) for fee, _ in scope), Decimal("0.00"))
    left_total = sum((left for _, left in scope), Decimal("0.00"))
    scope_ids = {fee.id for fee, _ in scope}
    waivers = [
        w for w in FeeWaiver.objects.filter(student=student, status=FeeWaiver.STATUS_AUTHORIZED)
        if (w.fee_id in scope_ids)
        or (w.fee_id is None and (term is None or not term.start_date or not term.end_date
                                   or term.start_date <= timezone.localtime(w.granted_at).date() <= term.end_date))
    ]
    waived = sum((_as_decimal(w.amount) for w in waivers), Decimal("0.00"))
    due = max(left_total - waived, Decimal("0.00"))
    lines.append(f"Total billed: {_format_naira(billed)}")
    lines.append(f"Total paid: {_format_naira(billed - left_total)}")
    for waiver in waivers:
        lines.append(f"Waiver - {waiver.title}: {_format_naira(waiver.amount)}")
    lines.append(f"Amount outstanding: {_format_naira(due)}" if due > 0 else "Amount outstanding: nil, fees fully paid")

    date_from = term.start_date if term is not None and term.start_date else None
    date_to = term.end_date if term is not None and term.end_date else None
    records = _student_payment_records(student, date_from=date_from, date_to=date_to)
    if records:
        lines.append("Payments this term:" if term is not None else "Payments:")
        for record in records[:10]:
            lines.append(
                f"  - {timezone.localtime(record['when']):%d %b %Y}: {_format_naira(record['amount'])} "
                f"({record['method']}), ref {record['reference']}"
            )
        if len(records) > 10:
            lines.append(f"  ...and {len(records) - 10} earlier payments")
        lines.append("Reply RECEIPT for receipt links.")
    else:
        lines.append("No payments recorded this term." if term is not None else "No payments recorded.")
    return due, lines


def _parent_payment_lines(tenant, owing_kids) -> list:
    """Where to pay. The parent's own virtual account when they have one, else the
    school's bank account (account name, number and bank), with a narration."""
    from finance.models import AdminWallet, ParentVirtualAccount
    from users.models import ParentProfile

    for kid in owing_kids:
        parent_ids = ParentProfile.objects.filter(children=kid).values_list("user_id", flat=True)
        virtual = ParentVirtualAccount.objects.filter(parent_id__in=list(parent_ids), is_active=True).first()
        if virtual:
            return [
                "Pay to your virtual account:",
                f"Account number: {virtual.account_number}",
                f"Bank: {virtual.bank_name}",
                f"Account name: {virtual.account_name}",
                "Payments are matched automatically.",
            ]

    wallet = AdminWallet.objects.filter(tenant=tenant).first() if tenant is not None else None
    if wallet is None or not wallet.bank_account_number:
        return ["For payment details, please contact the school office."]
    lines = [
        "Pay to the school account:",
        f"Account name: {wallet.bank_account_name}",
        f"Account number: {wallet.bank_account_number}",
    ]
    bank = _bank_display_name(wallet.bank_code)
    if bank:
        lines.append(f"Bank: {bank}")
    for kid in owing_kids:
        try:
            narration = school_payment_context(kid)["narration"]
        except Exception:
            logger.exception("WhatsApp narration lookup failed for student %s", kid.pk)
            continue
        lines.append(f"Narration for {kid.user.first_name or 'your child'}: {narration}")
    return lines


def parent_topic_reply(parent_phone, topic: str, report_cards=None) -> str:
    """The text reply for one menu topic, grouped by school then child.

    `report_cards`, when a list is passed, receives one {"label", "url"} per report
    card link a results reply contains, so the caller can also send each as a PDF."""
    name, students = parent_identity(parent_phone)
    if not students:
        return PARENT_NOT_LINKED_TEXT
    by_school = {}
    for student in students:
        by_school.setdefault(getattr(student.user, "tenant", None), []).append(student)
    sections = []
    for tenant, kids in by_school.items():
        lines = [f"*{getattr(tenant, 'name', '') or 'School'}* - {_PARENT_TOPIC_HEADINGS[topic]}"]
        owing = []
        for kid in kids:
            try:
                if topic in ("fees", "statement"):
                    owed, kid_lines = (_parent_fee_lines if topic == "fees" else _parent_statement_lines)(kid)
                    lines.extend(kid_lines)
                    if owed > 0:
                        owing.append(kid)
                else:
                    lines.append(_parent_topic_line(topic, kid, report_cards=report_cards, phone=parent_phone))
            except Exception:
                logger.exception("WhatsApp %s lookup failed for student %s", topic, kid.pk)
                lines.append(f"{_parent_student_label(kid)}: unavailable right now")
        if owing:
            try:
                lines.append("")
                lines.extend(_parent_payment_lines(tenant, owing))
            except Exception:
                logger.exception("WhatsApp payment details lookup failed")
                lines.append("For payment details, please contact the school office.")
        lines.append(_school_contact_line(tenant))
        sections.append("\n".join(lines))
    return (f"Hello {name},\n\n" if name else "") + "\n\n".join(sections)


def send_report_card_pdfs(parent_phone, cards) -> None:
    """Follow a results reply with each report card as a PDF document.

    Runs in the background, after the text reply (which already carries the link),
    so a slow render never delays the answer. Off unless WHATSAPP_REPORT_CARD_PDF is
    true. The PDF is fetched from our own /r/<code>.pdf first: that renders it and
    caches it, so WhatsApp's own fetch of the same URL moments later is instant. Any
    failure is logged and skipped: the parent already has the link."""
    if not getattr(settings, "WHATSAPP_REPORT_CARD_PDF", False):
        return
    for card in cards:
        pdf_url = f"{card['url']}.pdf"
        label = card.get("label") or "Student"
        try:
            warm = requests.get(pdf_url, timeout=90)
            if warm.status_code != 200 or "pdf" not in warm.headers.get("content-type", ""):
                logger.warning("Report card PDF not ready for %s: HTTP %s", label, warm.status_code)
                continue
            result = send_bahasha_whatsapp_document(
                parent_phone, pdf_url, filename=f"Report Card - {label}.pdf", caption=f"Report card: {label}",
            )
            if result.get("status") == "error":
                logger.warning("Report card PDF to %s failed: %s", parent_phone, result.get("reason"))
        except Exception:
            logger.exception("Report card PDF for %s could not be sent", label)


def parent_contact_reply(parent_phone) -> str:
    students = list(students_for_parent_phone(parent_phone))
    if not students:
        return PARENT_NOT_LINKED_TEXT
    tenants = []
    for student in students:
        tenant = getattr(student.user, "tenant", None)
        if tenant not in tenants:
            tenants.append(tenant)
    return "\n".join(_school_contact_line(t) for t in tenants)


def parent_question_from_message(message) -> Optional[str]:
    """The text of a typed message that reads like a question for the assistant
    (a "?" or four-plus words), else None - greetings and one-word messages get
    the menu instead."""
    if message.get("type", "text") != "text":
        return None
    body = str((message.get("text") or {}).get("body") or "").strip()
    if body and ("?" in body or len(body.split()) >= 4):
        return body[:500]
    return None


PARENT_AI_INTENTS = ("fees", "statement", "attendance", "results", "receipts", "contact")

_PARENT_AI_SYSTEM = (
    "You are the WhatsApp assistant for the school(s) below. A parent has sent a message. "
    "Reply with ONLY a JSON object {\"intent\": ..., \"answer\": ...} and nothing else.\n"
    "Pick \"intent\" by what the parent wants, even if the message has typos or is worded loosely:\n"
    "- \"fees\": a quick answer on their own child's fee balance or what they owe.\n"
    "- \"statement\": their own child's full fee statement or account record for the term: "
    "what was billed, paid and is outstanding, with the payment records.\n"
    "- \"attendance\": their own child's attendance.\n"
    "- \"results\": their own child's results, scores, grades, position or report card.\n"
    "- \"receipts\": a receipt or proof of a payment they made, or their payment history.\n"
    "- \"contact\": they want to reach or speak to the school.\n"
    "- \"question\": anything else, such as general information about the school (closing time, "
    "resumption, uniform, rules, location).\n"
    "For the first six, set \"answer\" to \"\": the system sends the data itself, so never "
    "tell the parent to type a keyword. For \"question\", write \"answer\" using ONLY the school "
    "information below. If it is not there, say you are not sure and give the school's phone or "
    "email. Never invent fees, dates, names or policies, and never state any child's fees, "
    "attendance, results or payments yourself. If several schools are listed and the question "
    "could be about either, ask which school. The answer is plain text (no markdown), friendly, "
    "under 120 words."
)


def _parent_ai_context(tenants) -> str:
    blocks = []
    for tenant in tenants:
        parts = [f"School: {getattr(tenant, 'name', '') or 'School'}", _school_contact_line(tenant)]
        for label, field in (("Address", "address"), ("Motto", "motto"), ("School information", "parent_faq")):
            value = str(getattr(tenant, field, "") or "").strip()
            if value:
                parts.append(f"{label}: {value[:3000]}")
        blocks.append("\n".join(parts))
    return "\n\n".join(blocks)


def _parse_parent_ai_output(content: str) -> dict:
    """The model's JSON ({"intent", "answer"}), tolerating code fences or stray text
    around it. Anything that is not usable JSON is treated as a plain answer, so a
    model that ignores the format still helps the parent."""
    import json

    text = (content or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", text).strip()
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if match:
        try:
            data = json.loads(match.group(0))
        except ValueError:
            data = None
        if isinstance(data, dict):
            intent = str(data.get("intent") or "question").strip().lower()
            intent = intent if intent in PARENT_AI_INTENTS else "question"
            answer = "" if intent != "question" else str(data.get("answer") or "").strip()[:900]
            return {"intent": intent, "answer": answer}
    return {"intent": "question", "answer": text[:900]}


def parent_ai_understand(parent_phone, question: str) -> Optional[dict]:
    """Ask OpenRouter what a recognised parent's free-text message wants.

    Returns {"intent": one of PARENT_AI_INTENTS, "answer": ""} when they want their
    own child's data (the caller sends it), or {"intent": "question", "answer": text}
    for general school information, grounded in the school's contacts, address and
    `parent_faq`. None when the assistant is off, the parent is over their hourly
    limit, or the model call fails, so the caller falls back to the menu."""
    if not getattr(settings, "WHATSAPP_AI_ENABLED", False) or not getattr(settings, "OPENROUTER_API_KEY", ""):
        return None

    from django.core.cache import cache

    limit = int(getattr(settings, "WHATSAPP_AI_HOURLY_LIMIT", 10))
    key = f"wa-ai:{normalize_phone_number(parent_phone)}:{timezone.now():%Y%m%d%H}"
    cache.add(key, 0, 3600)
    try:
        used = cache.incr(key)
    except ValueError:
        used = 1
    if used > limit:
        return None

    parent_name, students = parent_identity(parent_phone)
    tenants = []
    for student in students:
        tenant = getattr(student.user, "tenant", None)
        if tenant is not None and tenant not in tenants:
            tenants.append(tenant)
    if not tenants:
        return None
    who = f"The parent writing is {parent_name}. Address them by that name.\n\n" if parent_name else ""

    from ai_chat.services.openrouter_client import OpenRouterClient, OpenRouterError, OpenRouterTimeout

    try:
        client = OpenRouterClient(
            model=getattr(settings, "WHATSAPP_AI_MODEL", "") or None, timeout=20, max_retries=1,
        )
        result = client.chat(
            [
                {"role": "system", "content": _PARENT_AI_SYSTEM + "\n\n" + who + _parent_ai_context(tenants)},
                {"role": "user", "content": question},
            ],
            max_tokens=300,
            temperature=0,
        )
    except (OpenRouterError, OpenRouterTimeout):
        logger.exception("WhatsApp AI answer failed")
        return None
    parsed = _parse_parent_ai_output(result.get("content") or "")
    if parsed["intent"] == "question" and not parsed["answer"]:
        return None
    return parsed


def parent_ai_reply(parent_phone, question: str) -> Optional[str]:
    """Just the text answer for a general question (None when the message is a
    request for the child's own data, or the assistant is unavailable)."""
    understood = parent_ai_understand(parent_phone, question)
    if understood and understood["intent"] == "question":
        return understood["answer"] or None
    return None


# Values schools type into the guardian name when they do not have one: not a name.
_PLACEHOLDER_GUARDIAN_NAMES = {
    "guardian", "parent", "parents", "father", "mother", "mum", "dad", "n/a", "na", "nil", "none",
    "unknown", "null", "-", "--", "test", "tbd",
}


def parent_identity(parent_phone):
    """(name, students): who is writing, and their children. The name is the
    guardian name on file for the number that matched (first or second guardian),
    exactly as the school entered it, so "Mr Adeniyi" stays "Mr Adeniyi"; "" when
    the number only matched a student's own phone, or the school left a
    placeholder such as "Guardian" instead of a name."""
    students = list(students_for_parent_phone(parent_phone))
    sender = normalize_phone_number(parent_phone)
    for student in students:
        for phone, name in (
            (student.guardian_phone, student.guardian_name),
            (student.second_guardian_phone, student.second_guardian_name),
        ):
            name = str(name or "").strip()
            if not (phone and name) or normalize_phone_number(phone) != sender:
                continue
            # A placeholder is not a name, but a sibling's record may carry the real one.
            if name.lower().strip(".") not in _PLACEHOLDER_GUARDIAN_NAMES:
                return name, students
    return "", students


def parent_greeting(parent_phone) -> str:
    """A personal welcome: the parent's name and their child or children, by school."""
    name, students = parent_identity(parent_phone)
    by_school = {}
    for student in students:
        by_school.setdefault(getattr(student.user, "tenant", None), []).append(student)
    lines = [f"Hello {name}," if name else "Hello,"]
    for tenant, kids in by_school.items():
        school = getattr(tenant, "name", "") or "your school"
        if len(kids) == 1:
            lines.append(f"Welcome to {school}. Your child: {_parent_student_label(kids[0])}")
        else:
            lines.append(f"Welcome to {school}. Your children:")
            lines.extend(f"- {_parent_student_label(kid)}" for kid in kids)
    return "\n".join(lines)


def send_parent_menu(parent_phone):
    """Greet the parent by name with their children, then offer the menu: the
    quick-reply template when one is configured and approved, else (or if sending
    it fails) a plain-text prompt. The greeting is free text, which works because
    the parent's own message just opened the 24-hour window."""
    try:
        greeting = parent_greeting(parent_phone)
    except Exception:
        logger.exception("WhatsApp greeting could not be built for %s", parent_phone)
        greeting = ""

    template_name = getattr(settings, "BAHASHA_MENU_TEMPLATE", "")
    if template_name:
        if greeting:
            try:
                send_whatsapp_message(parent_phone, greeting)
            except RuntimeError:
                logger.exception("WhatsApp greeting to %s failed", parent_phone)
        template = {
            "name": template_name,
            "language": getattr(settings, "BAHASHA_MENU_TEMPLATE_LANGUAGE", "en_US"),
        }
        # Optional: a body variable that carries the school name(s), so the
        # template can read "...about your child at {{school}}?".
        school_param = getattr(settings, "BAHASHA_MENU_TEMPLATE_SCHOOL_PARAM", "")
        if school_param:
            names = []
            for student in students_for_parent_phone(parent_phone):
                name = getattr(getattr(student.user, "tenant", None), "name", "")
                if name and name not in names:
                    names.append(name)
            template["variables"] = {"body": {school_param: " and ".join(names) or "school"}}
        try:
            return send_whatsapp_message(parent_phone, PARENT_HELP_TEXT, template=template)
        except RuntimeError:
            logger.exception("WhatsApp menu template %s failed; sending text instead", template_name)
        return send_whatsapp_message(parent_phone, PARENT_HELP_TEXT)
    return send_whatsapp_message(parent_phone, (greeting + "\n\n" if greeting else "") + PARENT_HELP_TEXT)


def send_parent_virtual_account_fee_reminder(parent_user) -> dict:
    """
    Send a fee reminder to a parent via their preferred contact channel (SMS, WhatsApp, or email).
    """
    from finance.models import ParentVirtualAccount
    from users.models import ParentProfile

    # Get parent profile and preferred channel
    parent_profile = None
    students = []
    preferred = "email"
    try:
        parent_profile = ParentProfile.objects.prefetch_related("children").get(user=parent_user)
        students = list(parent_profile.children.select_related("user").all())
        preferred = (parent_profile.preferred_contact or "email").strip().lower()
    except ParentProfile.DoesNotExist:
        pass

    # Get virtual account
    virtual_account = None
    try:
        vac = ParentVirtualAccount.objects.get(parent=parent_user, is_active=True)
        virtual_account = vac
    except ParentVirtualAccount.DoesNotExist:
        pass

    school_name = getattr(getattr(parent_user, "tenant", None), "name", "") or "School"
    lines = [f"{school_name} Fee Reminder — {parent_user.get_full_name() or parent_user.email}"]

    if not students:
        lines.append("No children linked to your account yet.")
    else:
        for student in students:
            unpaid_fees = list(SchoolFee.objects.filter(
                student=student,
                status__in=[SchoolFee.STATUS_PENDING, SchoolFee.STATUS_PARTIAL, SchoolFee.STATUS_OVERDUE],
            ))
            paid_amounts = bulk_fee_paid_amounts(unpaid_fees)
            total_outstanding = total_outstanding_for_fees(unpaid_fees, paid_amounts)
            if total_outstanding > 0:
                student_name = student.user.get_full_name() if student.user else "Child"
                lines.append(f"\n{student_name}: {_format_naira(total_outstanding)} outstanding")
                for fee in unpaid_fees[:4]:
                    remaining = fee_outstanding_amount(fee, paid_amounts)
                    lines.append(f"  • {fee.title}: {_format_naira(remaining)}")

    if virtual_account:
        lines.append(f"\nPay to:\nAccount: {virtual_account.account_number}")
        lines.append(f"Bank: {virtual_account.bank_name}")
        lines.append(f"Name: {virtual_account.account_name}")
        lines.append("Payments are matched automatically.")
    else:
        lines.append("\nContact school office for payment details.")

    message = "\n".join(lines)

    tenant = getattr(parent_user, "tenant", None)

    # Built once up front - the secure bill link is shared by SMS, the SMS
    # fallback for WhatsApp, and email, not just email.
    bill_students = []
    if students:
        for student in students:
            unpaid_fees = list(SchoolFee.objects.filter(
                student=student,
                status__in=[SchoolFee.STATUS_PENDING, SchoolFee.STATUS_PARTIAL, SchoolFee.STATUS_OVERDUE],
            ))
            paid_amounts = bulk_fee_paid_amounts(unpaid_fees)
            student_total = total_outstanding_for_fees(unpaid_fees, paid_amounts)
            if student_total > 0:
                bill_students.append({
                    "name": student.user.get_full_name() if student.user else "Child",
                    "class": getattr(getattr(student, "current_class", None), "name", ""),
                    "fees": [
                        {
                            "title": f.title,
                            "amount": str(f.amount),
                            "paid": str(paid_amounts.get(f.id, Decimal("0.00"))),
                            "balance": str(fee_outstanding_amount(f, paid_amounts)),
                        }
                        for f in unpaid_fees
                    ],
                    "total_outstanding": str(student_total),
                })

    total_all = sum((Decimal(s["total_outstanding"]) for s in bill_students), Decimal("0"))
    bill_data = {
        "type": "bill",
        "school_name": school_name,
        "parent_name": parent_user.get_full_name() or parent_user.email,
        "students": bill_students,
        "virtual_account": {
            "number": virtual_account.account_number if virtual_account else "",
            "bank": virtual_account.bank_name if virtual_account else "",
            "name": virtual_account.account_name if virtual_account else "",
        } if virtual_account else None,
        "total_outstanding": str(total_all),
        "generated_at": timezone.now().strftime("%d %b %Y"),
    }
    receipt_url = create_receipt_link(bill_data, tenant=tenant, receipt_type="bill")

    # ── Route by preferred contact ────────────────────────────
    if preferred == "sms":
        phone = (parent_user.phone or "").strip()
        if not phone:
            return {"success": False, "message": "Parent has no phone number on file."}
        try:
            log = send_wallet_sms(
                tenant, phone, _sms_message_with_receipt_link(message, receipt_url),
                category=SmsMessageLog.FEE_REMINDER, narration="Fee reminder",
            )
        except (InsufficientSmsCreditsError, SmsWalletLockedError) as exc:
            return {"success": False, "message": str(exc)}
        ok = log.delivery_status in (SmsMessageLog.SENT, SmsMessageLog.DELIVERED)
        return {"success": ok, "message": "SMS reminder sent." if ok else sms_failure_reason(log)}

    if preferred == "whatsapp":
        phone = (parent_user.phone or "").strip()
        if not phone:
            return {"success": False, "message": "Parent has no phone number on file."}
        wa_result = send_termii_whatsapp(phone, message)
        if wa_result.get("status") == "success":
            return {"success": True, "message": "WhatsApp reminder sent."}
        try:
            log = send_wallet_sms(
                tenant, phone, _sms_message_with_receipt_link(message, receipt_url),
                category=SmsMessageLog.FEE_REMINDER, narration="Fee reminder (WhatsApp fallback)",
            )
        except (InsufficientSmsCreditsError, SmsWalletLockedError) as exc:
            return {"success": False, "message": f"WhatsApp failed, and SMS fallback failed: {exc}"}
        ok = log.delivery_status in (SmsMessageLog.SENT, SmsMessageLog.DELIVERED)
        return {"success": ok, "message": "SMS reminder sent (WhatsApp unavailable)." if ok else f"WhatsApp and SMS both failed: {sms_failure_reason(log)}"}

    # ── Email (default) ───────────────────────────────────────
    email = (parent_user.email or "").strip()
    if not email:
        return {"success": False, "message": "Parent has no email address."}

    try:
        send_result = send_payment_receipt(email, message, receipt_url=receipt_url, data=bill_data, receipt_type="bill")
        if send_result.get("sent"):
            return {"success": True, "message": "Email reminder sent.", "email": email, "channel": send_result.get("channel")}
        err = send_result.get("email_error", "")
        return {"success": False, "message": f"Email delivery failed: {err}"}
    except Exception as exc:
        return {"success": False, "message": str(exc)}


def _build_personalized_fee_reminder(parent_user, channel: str, mode: str = "fee_reminder"):
    """
    Build a fee reminder (or itemized bill) personalized with this parent's
    linked children's outstanding balances and their virtual account (if
    provisioned). Same underlying data either way - mode only changes the
    wording emphasis ("please pay" vs "here is your bill").
    Returns (message, has_outstanding). SMS is kept within the 160-char limit;
    WhatsApp/email have no such constraint so get the fuller per-child breakdown.
    Every channel gets a link to the full itemized bill, not just SMS - a
    parent reading this by email deserves the same per-fee breakdown as one
    reading it by text.
    """
    from finance.models import ParentVirtualAccount
    from users.models import ParentProfile

    school_name = getattr(getattr(parent_user, "tenant", None), "name", "") or "School"

    students = []
    try:
        parent_profile = ParentProfile.objects.prefetch_related("children__user").get(user=parent_user)
        students = list(parent_profile.children.all())
    except ParentProfile.DoesNotExist:
        pass

    per_child = []
    bill_students = []
    total_outstanding = Decimal("0")
    for student in students:
        unpaid = SchoolFee.objects.filter(
            student=student,
            status__in=[SchoolFee.STATUS_PENDING, SchoolFee.STATUS_PARTIAL, SchoolFee.STATUS_OVERDUE],
        )
        unpaid = list(unpaid)
        paid_amounts = bulk_fee_paid_amounts(unpaid)
        balance = total_outstanding_for_fees(unpaid, paid_amounts)
        if balance > 0:
            child_name = student.user.get_full_name() if student.user else "Child"
            per_child.append((child_name, balance))
            total_outstanding += balance
            bill_students.append({
                "name": child_name,
                "class": getattr(getattr(student, "current_class", None), "name", ""),
                "fees": [
                    {
                        "title": f.title,
                        "amount": str(f.amount),
                        "paid": str(paid_amounts.get(f.id, Decimal("0.00"))),
                        "balance": str(fee_outstanding_amount(f, paid_amounts)),
                    }
                    for f in unpaid
                ],
                "total_outstanding": str(balance),
            })

    if not per_child:
        return "", False

    virtual_account = ParentVirtualAccount.objects.filter(parent=parent_user, is_active=True).first()
    is_bill = mode == "bill"

    bill_data = {
        "type": "bill",
        "school_name": school_name,
        "parent_name": parent_user.get_full_name() or parent_user.email,
        "students": bill_students,
        "virtual_account": {
            "number": virtual_account.account_number,
            "bank": virtual_account.bank_name,
            "name": virtual_account.account_name,
        } if virtual_account else None,
        "total_outstanding": str(total_outstanding),
        "generated_at": timezone.now().strftime("%d %b %Y"),
    }
    receipt_url = create_receipt_link(bill_data, tenant=getattr(parent_user, "tenant", None), receipt_type="bill")

    if channel == "sms":
        child_part = per_child[0][0] if len(per_child) == 1 else (
            f"{per_child[0][0]} & {len(per_child) - 1} other{'s' if len(per_child) > 2 else ''}"
        )
        lead = "fees:" if is_bill else "fees outstanding:"
        parts = [f"{school_name}: {child_part} {lead} {_plain_amount(total_outstanding)}."]
        if virtual_account:
            parts.append(f"Pay {virtual_account.account_number} {virtual_account.bank_name}.")
        else:
            parts.append("Contact school office to pay.")
        message = " ".join(parts)
        return _sms_message_with_receipt_link(message, receipt_url), True

    lines = [f"{school_name} {'Fee Bill' if is_bill else 'Fee Reminder'}"]
    for child_name, balance in per_child:
        lines.append(f"{child_name}: {_format_naira(balance)} outstanding")
    if virtual_account:
        lines.append(f"\nPay to: {virtual_account.account_number} ({virtual_account.bank_name}), {virtual_account.account_name}")
        lines.append("Payments are matched automatically.")
    else:
        lines.append("\nContact school office for payment details.")
    lines.append(f"\nFull itemized {'bill' if is_bill else 'statement'}: {receipt_url}")
    return "\n".join(lines), True


def send_bulk_message_to_parents(
    tenant, parent_user_ids: list, channel: str, message: str, personalize: bool = False, personalize_mode: str = "fee_reminder",
) -> dict:
    """
    Send bulk SMS / WhatsApp / Email to a list of parents (User UUIDs).
    channel: "sms" | "whatsapp" | "email"
    personalize: when True (fee-reminder or bill bulk sends), ignores `message` and builds a
    per-parent message from their own children's balances + virtual account instead.
    personalize_mode: "fee_reminder" (a nudge to pay) or "bill" (an itemized statement,
    same underlying data, different wording/emphasis) - only meaningful when personalize=True.
    Parents with no outstanding balance are skipped rather than sent a blank reminder/bill.
    Returns: {"sent": int, "failed": int, "skipped": int, "errors": list[str]}
    """
    from django.conf import settings
    from django.core.mail import send_mail
    from users.models import User

    results: dict = {"sent": 0, "failed": 0, "skipped": 0, "errors": []}
    school_name = getattr(tenant, "name", "School") if tenant else "School"
    from_email = getattr(settings, "DEFAULT_FROM_EMAIL", "noreply@schooldom.academy")

    parents = list(User.objects.filter(id__in=parent_user_ids, role="parent", tenant=tenant))

    for parent in parents:
        raw_phone = getattr(parent, "phone", "") or ""
        phone = normalize_phone_number(raw_phone) if raw_phone else ""
        email = getattr(parent, "email", "") or ""
        name = parent.get_full_name() or email

        if personalize:
            outgoing_message, has_outstanding = _build_personalized_fee_reminder(parent, channel, mode=personalize_mode)
            if not has_outstanding:
                results["skipped"] += 1
                continue
        else:
            outgoing_message = message

        if channel == "email":
            if not email or "@schooldom.local" in email:
                results["failed"] += 1
                results["errors"].append(f"{name}: no valid email")
                continue
            try:
                send_mail(
                    subject=f"Message from {school_name}",
                    message=outgoing_message,
                    from_email=from_email,
                    recipient_list=[email],
                    fail_silently=False,
                )
                results["sent"] += 1
            except Exception as exc:
                results["failed"] += 1
                results["errors"].append(f"{name}: {str(exc)[:100]}")

        elif channel == "whatsapp":
            if not phone:
                results["failed"] += 1
                results["errors"].append(f"{name}: no phone number")
                continue
            wa_result = send_termii_whatsapp(phone, outgoing_message)
            wa_ok = wa_result.get("status") == "success"
            if wa_ok:
                results["sent"] += 1
            else:
                # Fallback to eBulkSMS
                try:
                    log = send_wallet_sms(tenant, phone, outgoing_message, category=SmsMessageLog.BULK, narration="Bulk message (WhatsApp fallback)")
                    sms_ok = log.delivery_status in (SmsMessageLog.SENT, SmsMessageLog.DELIVERED)
                except (InsufficientSmsCreditsError, SmsWalletLockedError) as exc:
                    log = None
                    sms_ok = False
                if sms_ok:
                    results["sent"] += 1
                else:
                    results["failed"] += 1
                    reason = sms_failure_reason(log) if log else str(exc)
                    results["errors"].append(f"{name}: WhatsApp and SMS both failed ({reason})")

        elif channel == "sms":
            if not phone:
                results["failed"] += 1
                results["errors"].append(f"{name}: no phone number")
                continue
            try:
                log = send_wallet_sms(tenant, phone, outgoing_message, category=SmsMessageLog.BULK, narration="Bulk message")
            except (InsufficientSmsCreditsError, SmsWalletLockedError) as exc:
                results["failed"] += 1
                results["errors"].append(f"{name}: {exc}")
                continue
            sms_ok = log.delivery_status in (SmsMessageLog.SENT, SmsMessageLog.DELIVERED)
            if sms_ok:
                results["sent"] += 1
            else:
                results["failed"] += 1
                results["errors"].append(f"{name}: {sms_failure_reason(log)}")

    return results


def send_fee_reminders(limit=None):
    fees = (
        SchoolFee.objects.select_related("student", "student__user", "student__user__tenant", "student__current_class")
        .exclude(status=SchoolFee.STATUS_PAID)
        # A graduated/withdrawn student's unpaid fee never gets cleaned up
        # (that money may still legitimately be owed), but their guardian
        # must not keep getting dunned forever for a student who has left -
        # graduate_student_to_alumni deactivates the user precisely to mark this.
        .filter(student__user__is_active=True)
        .order_by("due_date", "created_at")
    )
    if limit:
        fees = fees[: int(limit)]
    sent = []
    seen_students = set()
    for fee in fees:
        student = fee.student
        if student.id in seen_students:
            continue
        seen_students.add(student.id)

        guardian_email = (getattr(student, "guardian_email", "") or getattr(student, "second_guardian_email", "") or "").strip()
        if not guardian_email:
            continue

        school_name = getattr(getattr(student.user, "tenant", None), "name", "") or "School"
        student_name = student.user.get_full_name() if student.user else "Student"
        class_obj = getattr(student, "current_class", None)
        class_name = class_obj.name if class_obj else ""

        unpaid_fees = list(SchoolFee.objects.filter(
            student=student,
            status__in=[SchoolFee.STATUS_PENDING, SchoolFee.STATUS_PARTIAL, SchoolFee.STATUS_OVERDUE],
        ).order_by("due_date", "created_at"))

        paid_amounts = bulk_fee_paid_amounts(unpaid_fees)
        total_balance = total_outstanding_for_fees(unpaid_fees, paid_amounts)
        if total_balance <= 0:
            continue

        fee_lines = []
        for f in unpaid_fees[:6]:
            remaining = fee_outstanding_amount(f, paid_amounts)
            if remaining > 0:
                fee_lines.append(f"  • {f.title}: {_format_naira(remaining)}")

        lines = [
            f"{school_name} Fee Reminder",
            f"{student_name}" + (f" ({class_name})" if class_name else ""),
            "",
            "Outstanding fees:",
        ] + fee_lines + [
            f"Total: {_format_naira(total_balance)}",
            "\nReply STOP to opt out.",
        ]
        message = "\n".join(lines)

        try:
            tenant_obj = getattr(getattr(student.user, "tenant", None), "__class__", None) and getattr(student.user, "tenant", None)
            bill_data = {
                "type": "bill",
                "school_name": school_name,
                "student_name": student_name,
                "class_name": class_name,
                "fees": [
                    {
                        "title": f.title,
                        "amount": str(f.amount),
                        "paid": str(paid_amounts.get(f.id, Decimal("0.00"))),
                        "balance": str(fee_outstanding_amount(f, paid_amounts)),
                    }
                    for f in unpaid_fees if fee_outstanding_amount(f, paid_amounts) > 0
                ],
                "total_outstanding": str(total_balance),
                "generated_at": timezone.now().strftime("%d %b %Y"),
            }
            receipt_url = create_receipt_link(bill_data, tenant=tenant_obj, receipt_type="bill")
            send_payment_receipt(guardian_email, message, receipt_url=receipt_url, data=bill_data, receipt_type="bill")
        except Exception:
            pass
        sent.append({
            "student_id": str(student.id),
            "student_name": student_name,
            "school_name": school_name,
            "email": guardian_email,
            "total_balance": float(total_balance),
        })
    return sent


FEE_INSIGHT_ADMIN_ROLES = ("school_admin", "principal", "accountant", "school_superadmin", "super_admin")
FEE_INSIGHT_EVENT_TYPE = "ai_fee_insight"
FEE_INSIGHT_RENOTIFY_AFTER = timedelta(days=7)


def generate_fee_insight_notifications():
    """Per-school: if there are students with fees past their due date,
    notify that school's admins with a short AI-phrased heads-up (falling
    back to a plain templated sentence if OpenRouter is unavailable) - shown
    via the existing GlobalNotificationBell everywhere in the app, not just
    inside the AI chat widget. Deduped per school so an unresolved backlog
    doesn't renotify every single day it stays open.

    Intended to run daily via cron (same pattern as send_fee_reminders) -
    see finance/management/commands/generate_fee_insights.py. Returns the
    number of Notification rows created.
    """
    from core.ai_insights import generate_ai_opinion
    from core.tenant import SchoolTenant
    from notifications.models import Notification
    from notifications.push import push_for_notifications
    from users.models import User

    today = timezone.now().date()
    created = 0

    for school in SchoolTenant.objects.filter(is_active=True):
        overdue_fees = list(
            SchoolFee.objects.select_related("student")
            .filter(
                student__user__tenant=school,
                student__user__is_active=True,
                due_date__lt=today,
            )
            .exclude(status=SchoolFee.STATUS_PAID)
        )
        if not overdue_fees:
            continue

        paid_amounts = bulk_fee_paid_amounts(overdue_fees)
        total_outstanding = total_outstanding_for_fees(overdue_fees, paid_amounts)
        if total_outstanding <= 0:
            continue

        recent_cutoff = timezone.now() - FEE_INSIGHT_RENOTIFY_AFTER
        already_notified = Notification.objects.filter(
            tenant=school, event_type=FEE_INSIGHT_EVENT_TYPE, created_at__gte=recent_cutoff,
        ).exists()
        if already_notified:
            continue

        student_count = len({fee.student_id for fee in overdue_fees})
        amount_text = _format_naira(total_outstanding)

        prompt = (
            f"You are an assistant surfacing one short alert on a school admin's dashboard. "
            f"{school.name} currently has {student_count} student(s) with school fees past their due "
            f"date, totalling {amount_text} outstanding. "
            "Write exactly one short, professional sentence (max 30 words) flagging this to the admin "
            "with a brief, concrete suggestion for what to do next. Plain text only, no markdown, no greeting."
        )
        message = generate_ai_opinion(prompt) or (
            f"{student_count} student(s) have fees past their due date, totalling {amount_text} outstanding. "
            "Consider sending a reminder or following up with their guardians."
        )

        admins = User.objects.filter(tenant=school, role__in=FEE_INSIGHT_ADMIN_ROLES, is_active=True)
        notifications = [
            Notification(
                tenant=school,
                user=admin,
                title="Overdue fees need attention",
                message=message,
                notification_type="alert",
                priority=3,
                channel="in_app",
                event_type=FEE_INSIGHT_EVENT_TYPE,
                is_delivered=True,
                delivered_at=timezone.now(),
            )
            for admin in admins
        ]
        if notifications:
            Notification.objects.bulk_create(notifications)
            push_for_notifications(notifications)
            created += len(notifications)

    return created


PAYMENT_METHOD_LABELS = {
    "cash": "Cash payment received at school",
    "pos": "POS payment received at school",
    "cheque": "Cheque payment received at school",
}


def _payment_method_of(payment) -> str:
    metadata = getattr(payment, "metadata", None) or {}
    return str(metadata.get("payment_method") or "bank_transfer").strip().lower()


def _payment_outstanding_balance(student) -> Decimal:
    """What the student still owes across every unsettled fee, after this
    payment has been applied.

    Reads what was actually banked against each fee (fee_paid_amount) rather
    than SchoolFee.amount_paid: the offline payment path books allocations as
    Transaction rows and never writes amount_paid, so trusting that column
    reports a partial payer as still owing the full fee on their own receipt.
    """
    outstanding = Decimal("0.00")
    for fee in SchoolFee.objects.filter(student=student).exclude(status=SchoolFee.STATUS_PAID):
        outstanding += max(_as_decimal(fee.amount) - _as_decimal(fee_paid_amount(fee)), Decimal("0.00"))
    return outstanding


def guardian_contacts_for_student(student):
    """Best phone and email for the parent of a student, as a (phone, email) pair.

    Falls back from the first guardian to the second, then - for email only -
    to a linked parent account, which is often the only address on file when
    the guardian fields were left blank at enrolment.
    """
    if student is None:
        return "", ""

    phone = (student.guardian_phone or student.second_guardian_phone or "").strip()
    email = (student.guardian_email or student.second_guardian_email or "").strip()
    if not email:
        parent = student.parents.select_related("user").first()
        email = (getattr(getattr(parent, "user", None), "email", "") or "").strip()
    return phone, email


def _school_branding_for_receipt(tenant) -> dict:
    """School identity for the receipt document, from bare tenant fields.

    Receipts are minted from webhooks and Celery tasks as often as from a
    request, so there is no request here to build an absolute logo URL from -
    FRONTEND_BASE_URL serves /media on the same host.
    """
    if not tenant:
        return {"school_name": "School", "school_address": "", "school_phone": "", "school_email": "", "school_logo": "", "school_signature": ""}

    base_url = getattr(settings, "FRONTEND_BASE_URL", "https://schooldom.academy").rstrip("/")

    logo = ""
    try:
        if getattr(tenant, "logo", None):
            logo = f"{base_url}{tenant.logo.url}"
    except Exception:
        logo = ""

    signature = ""
    try:
        from django.db.models import Q

        from users.models import User

        no_signature = Q(director_signature="") | Q(director_signature__isnull=True)
        signer = (
            User.objects.filter(tenant=tenant, role="school_superadmin").exclude(no_signature).first()
            or User.objects.filter(tenant=tenant).exclude(no_signature).first()
        )
        if signer and signer.director_signature:
            signature = f"{base_url}{signer.director_signature.url}"
    except Exception:
        signature = ""

    return {
        "school_name": tenant.name or "School",
        "school_address": tenant.address or "",
        "school_phone": tenant.phone or "",
        "school_email": tenant.email or "",
        "school_logo": logo,
        "school_signature": signature,
    }


def build_payment_receipt_data(payment) -> dict:
    """The official receipt payload for a recorded payment.

    One builder for every offline channel - cash, POS, cheque, bank transfer -
    so a cash receipt is the same document, rendered by the same
    finance/receipt.html, as an auto-reconciled one.
    """
    student = payment.student
    tenant = getattr(payment, "tenant", None) or getattr(student.user, "tenant", None)
    amount_paid = _as_decimal(payment.applied_amount or payment.amount)
    outstanding = _payment_outstanding_balance(student)
    paid_at = payment.matched_at or payment.created_at or timezone.now()
    received_on = (payment.metadata or {}).get("received_on")
    try:
        payment_date = date.fromisoformat(str(received_on)).strftime("%d %b %Y")
    except (TypeError, ValueError):
        payment_date = timezone.localtime(paid_at).strftime("%d %b %Y")

    data = {
        "type": "receipt",
        "student_name": student.user.get_full_name() or student.user.email,
        "student_id": student.student_id or student.admission_number or "",
        "class_name": getattr(student.current_class, "name", "") or "",
        "parent_name": student.guardian_name or "",
        "amount_paid": str(amount_paid),
        "balance_remaining": str(outstanding),
        "payment_status": "paid" if outstanding <= 0 else "partial",
        "payment_date": payment_date,
        "payment_method": _payment_method_of(payment).replace("_", " ").title(),
        "description": payment.narration or "",
        "reference": payment.receipt_number or payment.bank_reference or "",
        "bank_payment_id": str(payment.id),
    }
    data.update(_school_branding_for_receipt(tenant))
    return data


def receipt_message_for_payment(payment):
    student = payment.student
    school = payment.tenant
    student_name = student.user.get_full_name() or student.user.email if student else "student"
    school_name = getattr(school, "name", "") or "School"
    method_key = _payment_method_of(payment)
    metadata = getattr(payment, "metadata", None) or {}
    if metadata.get("recorded_by"):
        # Recorded in person via the admin payment form - describe the method
        # actually selected rather than the "auto-matched" wording meant for
        # webhook-reconciled transfers (both default to method_key
        # "bank_transfer" when unset, so they'd otherwise be indistinguishable).
        method = PAYMENT_METHOD_LABELS.get(method_key) or f"{method_key.replace('_', ' ').title()} payment received at school"
    else:
        method = PAYMENT_METHOD_LABELS.get(method_key, "Auto-matched via bank transfer")
    return (
        f"{school_name}: Payment confirmed! {_format_naira(payment.applied_amount or payment.amount)} received for "
        f"{student_name}. {method}."
    )


def send_payment_receipt_sms(payment, receipt_data=None, receipt_url="") -> dict:
    """Text a guardian their receipt link after a payment.

    Billed to the school's SMS wallet for a payment an admin recorded in
    person (cash, POS, cheque, a bank transfer typed into the payment form -
    see record_cash_payment's "recorded_by" metadata): the school chose to
    also text a receipt for money it already has independent proof of
    (it was standing at the till), so this is an ordinary billed message like
    any other, and can fail on an empty or locked wallet exactly like one.

    Free (charge_wallet=False) for a payment nobody at the school touched -
    an incoming bank transfer or DVA/Paystack payment reconciled automatically
    by webhook - where the SMS is the only thing that carries the receipt link
    to a parent who paid offline and may have no email on file or never open
    the portal. Never billed for that case, but still blocked like any other
    message if the wallet is dry or locked - see send_wallet_sms.

    Pass an already-built `receipt_data`/`receipt_url` to text and email the
    *same* receipt; called bare it mints its own.

    Returns a small result dict rather than raising; a receipt that fails to
    send must never roll back or obscure a payment that succeeded.
    """
    student = getattr(payment, "student", None)
    if student is None:
        return {"sent": False, "skipped": True, "reason": "Payment is not matched to a student."}

    phone, _email = guardian_contacts_for_student(student)
    if not phone:
        return {"sent": False, "skipped": True, "reason": "No guardian phone on file."}

    tenant = getattr(payment, "tenant", None) or getattr(student.user, "tenant", None)
    recorded_in_person = bool((getattr(payment, "metadata", None) or {}).get("recorded_by"))
    try:
        if not receipt_url:
            receipt_data = receipt_data or build_payment_receipt_data(payment)
            receipt_url = create_receipt_link(receipt_data, tenant=tenant, phone=phone)
        log = send_wallet_sms(
            tenant,
            phone,
            _sms_message_with_receipt_link(receipt_message_for_payment(payment), receipt_url),
            category=SmsMessageLog.RECEIPT,
            narration="Payment receipt" if recorded_in_person else "Payment receipt (not billed)",
            charge_wallet=recorded_in_person,
        )
    except (InsufficientSmsCreditsError, SmsWalletLockedError) as exc:
        return {"sent": False, "skipped": True, "reason": str(exc)}
    except Exception as exc:
        logger.exception("Payment receipt SMS failed for payment %s", getattr(payment, "id", "?"))
        return {"sent": False, "reason": f"Receipt SMS could not be sent: {exc}"}

    sent = log.delivery_status in (SmsMessageLog.SENT, SmsMessageLog.DELIVERED)
    return {
        "sent": sent,
        "phone": phone,
        "receipt_url": receipt_url,
        # send_wallet_sms swallows provider errors into a failed log rather than
        # raising, so re-derive why - "SMS provider returned failed" tells an
        # admin nothing they can act on.
        "reason": "" if sent else sms_failure_reason(log),
    }


def send_payment_receipt_email_for_payment(payment, receipt_data=None, receipt_url="") -> dict:
    """Email the same receipt document to the parent's registered address."""
    student = getattr(payment, "student", None)
    if student is None:
        return {"sent": False, "skipped": True, "reason": "Payment is not matched to a student."}

    _phone, email = guardian_contacts_for_student(student)
    if not email:
        return {"sent": False, "skipped": True, "reason": "No guardian email on file."}

    tenant = getattr(payment, "tenant", None) or getattr(student.user, "tenant", None)
    try:
        receipt_data = receipt_data or build_payment_receipt_data(payment)
        if not receipt_url:
            receipt_url = create_receipt_link(receipt_data, tenant=tenant)
        result = send_payment_receipt(
            email,
            receipt_message_for_payment(payment),
            receipt_url=receipt_url,
            data=receipt_data,
            receipt_type="receipt",
        )
    except Exception as exc:
        logger.exception("Payment receipt email failed for payment %s", getattr(payment, "id", "?"))
        return {"sent": False, "reason": f"Receipt email could not be sent: {exc}"}

    return {
        "sent": bool(result.get("sent")),
        "email": email,
        "receipt_url": receipt_url,
        "reason": result.get("email_error") or result.get("error") or "",
    }


# What one delivery reads and writes on the payment. The lock in
# send_payment_receipt_notifications re-reads these from the database so a
# stale copy (a second click, a retry timer) can never re-send a channel that
# another delivery has just completed.
_RECEIPT_STATE_FIELDS = (
    "receipt_sms_status",
    "receipt_email_status",
    "receipt_link_url",
    "receipt_notification_attempts",
    "receipt_notification_error",
    "receipt_notified_at",
)

# A channel that fails (gateway hiccup, mail server busy) is tried again on its
# own after these many seconds, so a blip costs neither the parent their
# receipt nor the admin a Resend click - three attempts in all. The timers live
# in this process; anything they miss stays "failed" on the payment for the
# retry sweep or the Resend button.
RECEIPT_AUTO_RETRY_DELAYS = (20, 120)


def send_payment_receipt_notifications(payment, force=False) -> dict:
    """Generate the official receipt and deliver it to the parent by SMS and email.

    This is the single notification path for every recorded payment - cash,
    POS, cheque, bank transfer, webhook-reconciled - so a walk-in cash payment
    produces exactly the same receipt, through exactly the same channels, as an
    auto-reconciled one. Both channels share one PaymentReceiptLink, so the
    parent sees the same document whichever message they open first.

    Delivery outcome is written back to the payment per channel, which is what
    the admin table reads and what the retry sweep queries. Nothing here
    raises: the money is already banked, and a messaging failure must never
    reverse, duplicate, or obscure a payment that succeeded. A channel that
    already succeeded is never re-sent, so retrying can't double-text a parent.

    The payment row is locked for the length of the send (SKIP LOCKED), so two
    deliveries racing - the automatic one and an admin's Resend click, a retry
    timer and the sweep - cannot both text the parent. The loser returns at
    once with ``in_progress`` set and changes nothing.
    """
    student = getattr(payment, "student", None)
    if student is None:
        return {"sent": False, "reason": "Payment is not matched to a student.", "sms": {}, "email": {}}

    with transaction.atomic():
        claimed = BankPayment.objects.select_for_update(skip_locked=True).filter(id=payment.id).first()
        if claimed is None:
            payment.refresh_from_db()
            return {
                "sent": payment.receipt_notification_status == BankPayment.NOTIFY_SENT,
                "status": payment.receipt_notification_status,
                "receipt_url": payment.receipt_link_url,
                "reason": "Another delivery of this receipt is already in progress.",
                "in_progress": True,
                "sms": {},
                "email": {},
            }
        # The caller's copy may be older than another delivery's result.
        for field in _RECEIPT_STATE_FIELDS:
            setattr(payment, field, getattr(claimed, field))

        try:
            # A savepoint, so a database error part-way through cannot poison the
            # surrounding transaction and stop the failure being recorded below.
            with transaction.atomic():
                return _deliver_payment_receipt(payment, student, force)
        except Exception as exc:
            logger.exception("Payment receipt could not be prepared for payment %s", payment.id)
            reason = f"Receipt could not be prepared: {exc}"[:1000]
            for field in ("receipt_sms_status", "receipt_email_status"):
                if getattr(payment, field) != BankPayment.NOTIFY_SENT:
                    setattr(payment, field, BankPayment.NOTIFY_FAILED)
            payment.receipt_notification_attempts = (payment.receipt_notification_attempts or 0) + 1
            payment.receipt_notification_error = reason
            payment.save(update_fields=[*_RECEIPT_STATE_FIELDS, "updated_at"])
            return {
                "sent": False,
                "status": payment.receipt_notification_status,
                "receipt_url": payment.receipt_link_url,
                "reason": reason,
                "sms": {},
                "email": {},
            }


def _deliver_payment_receipt(payment, student, force) -> dict:
    """The send itself; runs with the payment row locked (see the caller)."""
    sms_done = payment.receipt_sms_status == BankPayment.NOTIFY_SENT
    email_done = payment.receipt_email_status == BankPayment.NOTIFY_SENT
    if sms_done and email_done and not force:
        return {
            "sent": True,
            "status": payment.receipt_notification_status,
            "receipt_url": payment.receipt_link_url,
            "reason": "Receipt already delivered.",
            "sms": {},
            "email": {},
        }

    receipt_data = build_payment_receipt_data(payment)
    tenant = getattr(payment, "tenant", None) or getattr(student.user, "tenant", None)
    phone, _email = guardian_contacts_for_student(student)
    try:
        receipt_url = payment.receipt_link_url or create_receipt_link(receipt_data, tenant=tenant, phone=phone)
    except Exception as exc:
        logger.exception("Receipt link could not be minted for payment %s", payment.id)
        receipt_url, link_error = "", f"Receipt link could not be created: {exc}"
    else:
        link_error = ""

    sms_result = {} if (sms_done and not force) else send_payment_receipt_sms(payment, receipt_data, receipt_url)
    email_result = {} if (email_done and not force) else send_payment_receipt_email_for_payment(payment, receipt_data, receipt_url)

    def _status_for(result, previous):
        if not result:
            return previous
        if result.get("sent"):
            return BankPayment.NOTIFY_SENT
        if result.get("skipped"):
            return BankPayment.NOTIFY_SKIPPED
        return BankPayment.NOTIFY_FAILED

    payment.receipt_sms_status = _status_for(sms_result, payment.receipt_sms_status)
    payment.receipt_email_status = _status_for(email_result, payment.receipt_email_status)
    payment.receipt_link_url = receipt_url or payment.receipt_link_url
    payment.receipt_notification_attempts = (payment.receipt_notification_attempts or 0) + 1
    # Only genuine failures. A channel skipped for a missing phone or email is
    # already shown as such on the row - recording it here would light up the
    # admin's error text for a parent who simply has one contact method.
    payment.receipt_notification_error = " | ".join(
        reason
        for reason in (
            link_error,
            "" if sms_result.get("skipped") else sms_result.get("reason", ""),
            "" if email_result.get("skipped") else email_result.get("reason", ""),
        )
        if reason
    )[:1000]
    if BankPayment.NOTIFY_SENT in (payment.receipt_sms_status, payment.receipt_email_status):
        payment.receipt_notified_at = payment.receipt_notified_at or timezone.now()
    payment.save(update_fields=[*_RECEIPT_STATE_FIELDS, "updated_at"])

    if payment.receipt_notification_error:
        logger.warning(
            "Payment receipt for %s finished with sms=%s email=%s: %s",
            payment.bank_reference,
            payment.receipt_sms_status,
            payment.receipt_email_status,
            payment.receipt_notification_error,
        )

    return {
        "sent": payment.receipt_notification_status == BankPayment.NOTIFY_SENT,
        "status": payment.receipt_notification_status,
        "receipt_url": payment.receipt_link_url,
        "sms": sms_result,
        "email": email_result,
    }


def build_payment_receipt_preview(payment) -> dict:
    """What "Resend" would send for this payment, without sending anything.

    Built from the same helpers the real send uses (the SMS composer, the SMS
    character clean-up and length cap, the email subject and body builders), so
    the admin sees the message the parent will get, not an approximation.
    Read-only: it never mints a receipt link, touches the delivery state, or
    calls a provider. A payment whose link has not been created yet previews
    with a placeholder link; the real one is created at send time.

    Each channel also says whether Resend would actually send it: one that
    already delivered is never sent twice, and one with no phone number or
    email address on file has nothing to send to.
    """
    student = payment.student
    phone, email = guardian_contacts_for_student(student)
    receipt_url = payment.receipt_link_url or ""
    link_pending = not receipt_url
    base_url = getattr(settings, "FRONTEND_BASE_URL", "https://schooldom.academy").rstrip("/")
    shown_url = receipt_url or f"{base_url}/r/{'x' * 8}"  # real codes are 8 hex characters

    message = receipt_message_for_payment(payment)
    sms_text = _sms_safe_text(_sms_message_with_receipt_link(message, shown_url))
    if len(sms_text) > SMS_CHAR_LIMIT:
        sms_text = sms_text[: SMS_CHAR_LIMIT - 3].rstrip() + "..."
    receipt_data = build_payment_receipt_data(payment)

    def _plan(status, contact, missing_reason):
        if status == BankPayment.NOTIFY_SENT:
            return {"will_send": False, "reason": "Already delivered, so it will not be sent again."}
        if not contact:
            return {"will_send": False, "reason": missing_reason}
        return {"will_send": True, "reason": ""}

    return {
        "receipt_url": receipt_url,
        "link_pending": link_pending,
        "sms": {
            "status": payment.receipt_sms_status,
            "to": phone,
            "message": sms_text,
            "characters": len(sms_text),
            "character_limit": SMS_CHAR_LIMIT,
            **_plan(payment.receipt_sms_status, phone, "No guardian phone number on file."),
        },
        "email": {
            "status": payment.receipt_email_status,
            "to": email,
            "subject": receipt_email_subject("receipt", receipt_data),
            "body": receipt_email_plain_body(message, shown_url),
            **_plan(payment.receipt_email_status, email, "No guardian email address on file."),
        },
    }


def deliver_payment_receipt(payment, retry_attempt=0) -> dict:
    """Deliver the receipt now, in the calling thread, and follow up on failures.

    This is what makes a receipt go out on the first click: the admin views
    call it right after the payment commits and show the real outcome, and the
    background path (webhooks, bulk imports) calls it from a pool thread. If a
    channel failed it schedules another attempt a little later instead of
    leaving the parent to wait for a person or a sweep. Never raises.
    """
    result = send_payment_receipt_notifications(payment)
    if not result.get("in_progress"):
        _schedule_receipt_retry(payment, retry_attempt)
    return result


def _schedule_receipt_retry(payment, retry_attempt):
    if retry_attempt >= len(RECEIPT_AUTO_RETRY_DELAYS):
        return
    if BankPayment.NOTIFY_FAILED not in (payment.receipt_sms_status, payment.receipt_email_status):
        return
    payment_id = str(payment.id)

    def _retry():
        fresh = BankPayment.objects.select_related("student__user", "tenant").get(id=payment_id)
        deliver_payment_receipt(fresh, retry_attempt + 1)

    _run_in_background_later(
        RECEIPT_AUTO_RETRY_DELAYS[retry_attempt],
        _retry,
        name=f"payment-receipt-retry-{payment_id}",
        pool="receipts",
    )


def dispatch_payment_receipt_notifications(payment):
    """Send the receipt in the background once the payment is durably committed.

    For payments that arrive without an admin waiting on the screen (bank
    webhooks, statement imports). The admin's own buttons call
    deliver_payment_receipt directly instead, so they can show the outcome.

    Every finance endpoint runs under ATOMIC_REQUESTS, so at the moment a view
    records a payment the row is not committed yet. Delivering from inside that
    transaction would mean texting a parent about a payment that a later error
    could still roll back. on_commit is what makes "only after the payment is
    confirmed" true.

    Delivery then runs on a background thread, not through Celery. This used
    to queue a Celery task and only send inline if that raised, which broke
    receipts wherever no worker is running - and this codebase has no confirmed
    Celery worker in production (see send_wallet_sms):
      - with no broker, .delay() blocked ~110 seconds retrying the connection
        before it raised, so recording a payment hung until the web server
        killed the request, and the inline fallback never ran;
      - with a broker but no worker, .delay() succeeded, the task sat in the
        queue forever, and the parent was never told.
    A thread has neither failure mode and still lets the request return
    immediately. Whatever it cannot deliver is retried automatically, and is
    otherwise left "pending"/"failed" on the payment row for the retry sweep
    (retry_failed_payment_receipts, if Celery beat runs) or the Resend button.
    """
    payment_id = str(payment.id)

    def _deliver():
        fresh = BankPayment.objects.select_related("student__user", "tenant").get(id=payment_id)
        deliver_payment_receipt(fresh)

    transaction.on_commit(lambda: _run_in_background(_deliver, f"payment-receipt-{payment_id}", pool="receipts"))


def _match_payment_reference_from_narration(tenant, narration):
    narration_upper = str(narration or "").upper()
    refs = StudentPaymentReference.objects.select_related("student", "student__user").filter(is_active=True)
    if tenant:
        refs = refs.filter(tenant=tenant)
    for reference in refs.order_by("-created_at")[:5000]:
        if reference.code.upper() in narration_upper:
            return reference
    return None


def apply_bank_payment_to_student(payment, student_profile, actor=None):
    amount_remaining = _as_decimal(payment.amount)
    if amount_remaining <= 0:
        raise ValueError("Payment amount must be greater than zero.")

    sync_student_class_fees(student_profile, actor=actor)
    # Defense-in-depth: a student can still reach this with zero SchoolFee
    # rows if they were added to a class after its Bill was published (the
    # real fix is backfilling this at student-creation/class-assignment
    # time - see users.app_views._sync_student_finance_for_class) - without
    # this, a payment for such a student has nothing to apply against and
    # silently becomes 100% "overpayment" wallet credit instead of paying
    # the invoice it was actually for.
    if student_profile.current_class_id:
        for bill in Bill.objects.filter(classes=student_profile.current_class_id, status=Bill.STATUS_PUBLISHED).distinct():
            sync_bill_invoices(bill, actor=actor)
    admin_wallet = get_or_create_admin_wallet(student_profile.user.tenant)
    applied = Decimal("0.00")

    with transaction.atomic():
        locked_admin = AdminWallet.objects.select_for_update().get(pk=admin_wallet.pk)
        fees = list(
            SchoolFee.objects.select_for_update()
            .filter(student=student_profile)
            .exclude(status=SchoolFee.STATUS_PAID)
            .order_by("due_date", "created_at")
        )
        for fee in fees:
            if amount_remaining <= 0:
                break
            paid_amount = fee_paid_amount(fee)
            fee_balance = max(fee.amount - paid_amount, Decimal("0.00"))
            if fee_balance <= 0:
                fee.status = SchoolFee.STATUS_PAID
                fee.save(update_fields=["status", "updated_at"])
                continue
            allocation = min(amount_remaining, fee_balance)
            locked_admin.balance += allocation
            applied += allocation
            amount_remaining -= allocation
            Transaction.objects.create(
                admin_wallet=locked_admin,
                amount=allocation,
                currency=payment.currency,
                tx_type=Transaction.FEE_CREDIT,
                status=Transaction.STATUS_SUCCESS,
                reference=generate_reference("BKP"),
                narration=f"Bank transfer fee payment • {fee.title}",
                metadata={
                    "fee_id": str(fee.id),
                    "bank_payment_id": str(payment.id),
                    "student_id": str(student_profile.id),
                    "payment_reference": payment.payment_reference.code if payment.payment_reference_id else "",
                    "received_on": (payment.metadata or {}).get("received_on", ""),
                },
                created_by=actor,
            )
            if allocation >= fee_balance:
                fee.status = SchoolFee.STATUS_PAID
                fee.last_attempted_at = timezone.now()
                fee.save(update_fields=["status", "last_attempted_at", "updated_at"])

        locked_admin.save(update_fields=["balance", "updated_at"])

        # This path already knows exactly which student the payment belongs
        # to (unlike the admin "recover/match" flow, which is for payments
        # with no known student yet) - any leftover after their fees are
        # fully paid is real overpayment, so credit it to their wallet rather
        # than leaving it stranded as unapplied_amount indefinitely.
        credited = Decimal("0.00")
        if amount_remaining > 0:
            try:
                wallet = ensure_student_wallet(student_profile.user)
                credit_wallet(
                    wallet,
                    amount_remaining,
                    Transaction.ADJUSTMENT_CREDIT,
                    generate_reference("OVP"),
                    f"Overpayment carried to credit balance - Bank payment {payment.bank_reference}",
                    metadata={
                        "source": "bank_payment",
                        "bank_payment_id": str(payment.id),
                        "student_id": str(student_profile.id),
                        "received_on": (payment.metadata or {}).get("received_on", ""),
                    },
                    created_by=actor,
                )
                credited = amount_remaining
            except Exception:
                logger.exception(
                    "Failed to credit bank-payment overpayment of %s to student %s (payment=%s).",
                    amount_remaining, student_profile.id, payment.id,
                )
                record_finance_activity(
                    student_profile.user.tenant, actor, "overpayment_uncredited",
                    f"Could not credit overpayment for bank payment {payment.id}.",
                    amount=amount_remaining, reference=payment.bank_reference or "",
                    metadata={"bank_payment_id": str(payment.id), "student_id": str(student_profile.id)},
                )

        locked_payment = BankPayment.objects.select_for_update().get(pk=payment.pk)
        locked_payment.student = student_profile
        locked_payment.tenant = student_profile.user.tenant
        locked_payment.applied_amount = applied
        # Once credited, this money lives in the wallet, not on the payment
        # record - zeroing unapplied_amount here avoids double-counting it
        # (once as a wallet credit, once as "still owed") and keeps it out of
        # the admin recover/match queue, which could otherwise re-apply it.
        locked_payment.unapplied_amount = Decimal("0.00") if credited > 0 else max(amount_remaining, Decimal("0.00"))
        locked_payment.status = (
            BankPayment.STATUS_CONFIRMED
            if amount_remaining <= 0 or credited > 0
            else BankPayment.STATUS_PARTIAL
            if applied > 0
            else BankPayment.STATUS_PENDING
        )
        locked_payment.matched_at = timezone.now()
        locked_payment.receipt_number = locked_payment.receipt_number or generate_reference("RCT")
        locked_payment.save(
            update_fields=[
                "student",
                "tenant",
                "applied_amount",
                "unapplied_amount",
                "status",
                "matched_at",
                "receipt_number",
                "updated_at",
            ]
        )

    payment.refresh_from_db()
    return payment


RECORDABLE_PAYMENT_METHODS = ("cash", "bank_transfer", "pos")

_RECORDABLE_PAYMENT_NARRATIONS = {
    "cash": "Cash payment received in person",
    "bank_transfer": "Bank transfer payment recorded at school",
    "pos": "POS payment recorded at school",
}

_RECORDABLE_PAYMENT_REFERENCE_PREFIXES = {
    "cash": "CSH",
    "bank_transfer": "BKT",
    "pos": "POS",
}


def record_cash_payment(student_profile, amount, note="", actor=None, payment_method="cash", received_on=None):
    """Record a payment taken in person (cash, bank transfer, or POS) and
    apply it to the student immediately.

    Unlike an incoming bank transfer matched by webhook, a payment recorded
    here has no narration to auto-match and no ambiguity about which student
    it belongs to - the admin is looking at the money and the student at the
    same time - so this skips straight to apply_bank_payment_to_student
    instead of going through the unmatched -> recover queue built for
    webhook-matched bank transfers.
    """
    amount = _as_decimal(amount)
    if amount <= 0:
        raise ValueError("Amount must be greater than zero.")

    payment_method = str(payment_method or "cash").strip().lower()
    if payment_method not in RECORDABLE_PAYMENT_METHODS:
        raise ValueError("Unsupported payment method.")

    try:
        received_on = date.fromisoformat(str(received_on or timezone.localdate().isoformat())).isoformat()
    except ValueError as exc:
        raise ValueError("Received date must be a valid date.") from exc

    tenant = student_profile.user.tenant
    reference = get_or_create_student_payment_reference(student_profile)
    payment = BankPayment.objects.create(
        tenant=tenant,
        student=student_profile,
        payment_reference=reference,
        amount=amount,
        currency="NGN",
        narration=str(note or "").strip() or _RECORDABLE_PAYMENT_NARRATIONS[payment_method],
        bank_reference=generate_reference(_RECORDABLE_PAYMENT_REFERENCE_PREFIXES[payment_method]),
        status=BankPayment.STATUS_PENDING,
        unapplied_amount=amount,
        metadata={
            "payment_method": payment_method,
            "note": str(note or "").strip(),
            "recorded_by": actor.email if actor else "",
            "received_on": received_on,
        },
    )
    return apply_bank_payment_to_student(payment, student_profile, actor=actor)


def ingest_bank_payment(tenant, amount, narration, bank_reference, currency="NGN", metadata=None, actor=None):
    amount = _as_decimal(amount)
    payment, created = BankPayment.objects.get_or_create(
        bank_reference=str(bank_reference).strip(),
        defaults={
            "tenant": tenant,
            "amount": amount,
            "currency": currency or "NGN",
            "narration": str(narration or "").strip(),
            "status": BankPayment.STATUS_PENDING,
            "unapplied_amount": amount,
            "metadata": metadata or {},
        },
    )
    if not created:
        return payment, False

    matched_reference = _match_payment_reference_from_narration(tenant, narration)
    if not matched_reference:
        payment.status = BankPayment.STATUS_UNMATCHED
        payment.save(update_fields=["status", "updated_at"])
        return payment, True

    payment.payment_reference = matched_reference
    payment.student = matched_reference.student
    payment.save(update_fields=["payment_reference", "student", "updated_at"])
    payment = apply_bank_payment_to_student(payment, matched_reference.student, actor=actor)
    return payment, True


def credit_wallet(wallet: Wallet, amount: Decimal, tx_type: str, reference: str, narration: str = "", metadata=None, created_by=None):
    amount = _as_decimal(amount)
    with transaction.atomic():
        Wallet.objects.select_for_update().filter(pk=wallet.pk).update(
            balance=F("balance") + amount,
            updated_at=timezone.now(),
        )
        wallet.refresh_from_db()
        Transaction.objects.create(
            wallet=wallet,
            amount=amount,
            currency=wallet.currency,
            tx_type=tx_type,
            status=Transaction.STATUS_SUCCESS,
            reference=reference,
            narration=narration,
            metadata=metadata or {},
            created_by=created_by,
        )
    return wallet


def debit_wallet(wallet: Wallet, amount: Decimal, tx_type: str, reference: str, narration: str = "", metadata=None, created_by=None):
    amount = _as_decimal(amount)
    with transaction.atomic():
        wallet_locked = Wallet.objects.select_for_update().get(pk=wallet.pk)
        if wallet_locked.balance < amount:
            raise ValueError("Insufficient wallet balance.")
        wallet_locked.balance -= amount
        wallet_locked.save(update_fields=["balance", "updated_at"])
        Transaction.objects.create(
            wallet=wallet_locked,
            amount=amount,
            currency=wallet_locked.currency,
            tx_type=tx_type,
            status=Transaction.STATUS_SUCCESS,
            reference=reference,
            narration=narration,
            metadata=metadata or {},
            created_by=created_by,
        )
    return wallet


def deduct_document_generation_credit(
    tenant, document_type: str, student_profile=None, action: str = "generate", actor=None, credits: int = 1
):
    """Deduct credits for a student document once per document type."""
    if credits <= 0:
        raise ValueError("credits must be a positive number.")
    
    pool = get_or_create_activation_credit_pool(tenant)
    charged = False
    
    with transaction.atomic():
        locked_pool = ActivationCreditPool.objects.select_for_update().get(pk=pool.pk)
        if student_profile is not None and DocumentGenerationCreditTransaction.objects.filter(
            pool=locked_pool,
            student=student_profile,
            document_type=document_type,
        ).exists():
            locked_pool.document_credit_charged = False
            return locked_pool

        if locked_pool.balance < credits:
            raise ValueError(f"Insufficient document generation credits. Required: {credits}, Available: {locked_pool.balance}")
        
        locked_pool.balance -= credits
        locked_pool.save(update_fields=["balance", "updated_at"])
        
        DocumentGenerationCreditTransaction.objects.create(
            pool=locked_pool,
            student=student_profile,
            document_type=document_type,
            credits_deducted=credits,
            action=action,
            created_by=actor,
        )
        charged = True
    
    pool.refresh_from_db()
    pool.document_credit_charged = charged
    return pool


def process_due_fees(student_profile, actor=None, due_only=True):
    """Auto-deduct pending fees that are due; returns summary dict."""
    today = timezone.localdate()
    wallet = Wallet.objects.filter(user=student_profile.user).first()
    if not wallet:
        return {"deducted": [], "overdue": []}

    admin_wallet = get_or_create_admin_wallet(student_profile.user.tenant)
    due_fees = (
        SchoolFee.objects.select_for_update()
        .filter(student=student_profile, status=SchoolFee.STATUS_PENDING, auto_deduct=True)
        .order_by("due_date")
    )
    if due_only:
        due_fees = due_fees.filter(due_date__lte=today)

    deducted, overdue = [], []
    with transaction.atomic():
        wallet_locked = Wallet.objects.select_for_update().get(pk=wallet.pk)
        admin_locked = AdminWallet.objects.select_for_update().get(pk=admin_wallet.pk)

        for fee in due_fees:
            if wallet_locked.balance >= fee.amount:
                wallet_locked.balance -= fee.amount
                admin_locked.balance += fee.amount
                fee.status = SchoolFee.STATUS_PAID
                fee.last_attempted_at = timezone.now()
                fee.save(update_fields=["status", "last_attempted_at", "updated_at"])
                Transaction.objects.create(
                    wallet=wallet_locked,
                    amount=fee.amount,
                    currency=wallet_locked.currency,
                    tx_type=Transaction.FEE_DEBIT,
                    status=Transaction.STATUS_SUCCESS,
                    reference=generate_reference("FEE"),
                    narration=f"Auto fee deduction • {fee.title}",
                    metadata={"fee_id": str(fee.id)},
                    created_by=actor,
                )
                Transaction.objects.create(
                    admin_wallet=admin_locked,
                    amount=fee.amount,
                    currency=admin_locked.currency,
                    tx_type=Transaction.FEE_CREDIT,
                    status=Transaction.STATUS_SUCCESS,
                    reference=generate_reference("ADM"),
                    narration=f"Fee received from {student_profile.user.email}",
                    metadata={"fee_id": str(fee.id)},
                    created_by=actor,
                )
                deducted.append(str(fee.id))
            else:
                if fee.due_date <= today:
                    fee.status = SchoolFee.STATUS_OVERDUE
                fee.last_attempted_at = timezone.now()
                fee.save(update_fields=["status", "last_attempted_at", "updated_at"])
                overdue.append(str(fee.id))

        wallet_locked.save(update_fields=["balance", "updated_at"])
        admin_locked.save(update_fields=["balance", "updated_at"])

    return {"deducted": deducted, "overdue": overdue}


def apply_wallet_credit_to_fee(fee: SchoolFee, actor=None):
    """Manually settle as much of `fee` as the student's wallet credit covers
    right now - the admin-triggered counterpart to process_due_fees, for
    fees that are intentionally excluded from the automatic sweep
    (auto_deduct=False, e.g. every Bill-based invoice - see
    sync_bill_invoices) where otherwise no action exists to apply an
    existing credit short of a developer running a one-off script."""
    wallet = Wallet.objects.filter(user=fee.student.user).first()
    if not wallet or wallet.balance <= 0:
        raise ValueError("This student has no wallet credit available.")

    with transaction.atomic():
        wallet_locked = Wallet.objects.select_for_update().get(pk=wallet.pk)
        fee_locked = SchoolFee.objects.select_for_update().get(pk=fee.pk)
        outstanding = fee_outstanding_amount(fee_locked)
        if outstanding <= 0:
            raise ValueError("This fee is already fully paid.")
        if wallet_locked.balance <= 0:
            raise ValueError("This student has no wallet credit available.")

        admin_wallet = get_or_create_admin_wallet(fee_locked.student.user.tenant)
        admin_locked = AdminWallet.objects.select_for_update().get(pk=admin_wallet.pk)

        amount = min(wallet_locked.balance, outstanding)
        wallet_locked.balance -= amount
        admin_locked.balance += amount
        fully_paid = amount >= outstanding
        fee_locked.status = SchoolFee.STATUS_PAID if fully_paid else SchoolFee.STATUS_PARTIAL
        fee_locked.last_attempted_at = timezone.now()
        if fully_paid:
            fee_locked.payment_date = timezone.now()
        fee_locked.save(update_fields=["status", "last_attempted_at", "payment_date", "updated_at"])
        wallet_locked.save(update_fields=["balance", "updated_at"])
        admin_locked.save(update_fields=["balance", "updated_at"])

        Transaction.objects.create(
            wallet=wallet_locked,
            amount=amount,
            currency=wallet_locked.currency,
            tx_type=Transaction.FEE_DEBIT,
            status=Transaction.STATUS_SUCCESS,
            reference=generate_reference("FEE"),
            narration=f"Wallet credit applied to {fee_locked.title}",
            metadata={"fee_id": str(fee_locked.id), "source": "manual_credit_apply"},
            created_by=actor,
        )
        Transaction.objects.create(
            admin_wallet=admin_locked,
            amount=amount,
            currency=admin_locked.currency,
            tx_type=Transaction.FEE_CREDIT,
            status=Transaction.STATUS_SUCCESS,
            reference=generate_reference("ADM"),
            narration=f"Fee received from {fee_locked.student.user.email} (wallet credit)",
            metadata={"fee_id": str(fee_locked.id), "source": "manual_credit_apply"},
            created_by=actor,
        )

    return {"amount_applied": amount, "fee_status": fee_locked.status, "wallet_balance": wallet_locked.balance}


def initiate_admin_withdrawal(admin_wallet: AdminWallet, amount: Decimal, reference: str, bank_payload: dict, actor=None):
    """Reserve balance and kick off a provider transfer. Caller handles response messaging."""
    amount = _as_decimal(amount)
    provider = active_payment_provider()
    
    # If provider is paystack, use Paystack transfer API
    if provider == "paystack":
        return initiate_paystack_transfer(admin_wallet, amount, reference, bank_payload, actor)

    with transaction.atomic():
        locked = AdminWallet.objects.select_for_update().get(pk=admin_wallet.pk)
        if locked.balance < amount:
            raise ValueError("Insufficient admin wallet balance.")
        locked.balance -= amount
        locked.save(update_fields=["balance", "updated_at"])
        tx = Transaction.objects.create(
            admin_wallet=locked,
            amount=amount,
            currency=locked.currency,
            tx_type=Transaction.WITHDRAWAL,
            status=Transaction.STATUS_PENDING,
            reference=reference,
            narration="Admin wallet withdrawal",
            metadata={"bank": bank_payload, "provider": provider},
            created_by=actor,
        )

    try:
        if provider == "kuda":
            transfer_payload = {
                "reference": reference,
                "amount": str(amount),
                "currency": locked.currency or "NGN",
                "narration": f"Admin withdrawal - {reference}",
                "beneficiary": {
                    "account_number": bank_payload.get("account_number"),
                    "bank_code": bank_payload.get("bank_code"),
                    "account_name": bank_payload.get("account_name"),
                },
            }
            transfer_resp = requests.post(
                f"{_kuda_base_url()}/{getattr(settings, 'KUDA_TRANSFER_ENDPOINT', '/transfers').lstrip('/')}",
                json=transfer_payload,
                headers=_kuda_headers(),
                timeout=getattr(settings, "KUDA_REQUEST_TIMEOUT", 25),
            )
            transfer_data = _kuda_json(transfer_resp)
        else:
            transfer_payload = {
                "account_bank": bank_payload.get("bank_code"),
                "account_number": bank_payload.get("account_number"),
                "amount": str(amount),
                "narration": f"Admin withdrawal - {reference}",
                "currency": locked.currency or "NGN",
                "reference": reference,
            }
            transfer_resp = requests.post(
                f"{_flutterwave_base_url()}/transfers",
                json=transfer_payload,
                headers=_flutterwave_headers(),
                timeout=25,
            )
            transfer_data = _flutterwave_json(transfer_resp)
            if transfer_data.get("status") != "success":
                raise RuntimeError(transfer_data.get("message") or "Transfer failed to start.")
    except Exception as exc:
        # Roll back balance and mark failure
        with transaction.atomic():
            locked = AdminWallet.objects.select_for_update().get(pk=admin_wallet.pk)
            locked.balance += amount
            locked.save(update_fields=["balance", "updated_at"])
            Transaction.objects.filter(reference=reference).update(
                status=Transaction.STATUS_FAILED,
                metadata={"error": str(exc), "bank": bank_payload},
            )
        raise

    Transaction.objects.filter(reference=reference).update(
        status=Transaction.STATUS_SUCCESS,
        metadata={"bank": bank_payload, "provider": provider, "transfer": transfer_data.get("data") or transfer_data},
    )
    return {"status": "successful"}


# NEW: Paystack Transfer/Withdrawal
def initiate_paystack_transfer(admin_wallet: AdminWallet, amount: Decimal, reference: str, bank_payload: dict, actor=None):
    """
    Initiate a transfer from Schooldom Paystack wallet to school's bank account.
    """
    amount = _as_decimal(amount)
    
    # Get the Paystack transfer recipient code
    recipient_code = get_or_create_paystack_transfer_recipient(
        bank_payload.get("account_number"),
        bank_payload.get("bank_code"),
        bank_payload.get("account_name")
    )
    
    # Initiate transfer via Paystack
    url = f"{_paystack_base_url()}/transfer"
    payload = {
        "source": "balance",
        "amount": int(amount * 100),  # Convert to kobo
        "recipient": recipient_code,
        "reason": f"School withdrawal - {reference}",
        "reference": reference
    }
    
    response = requests.post(url, json=payload, headers=_paystack_headers(), timeout=30)
    data = _paystack_json(response)
    
    if response.status_code not in (200, 201) or data.get("status") is not True:
        raise RuntimeError(data.get("message", "Failed to initiate transfer"))
    
    # Record transaction
    with transaction.atomic():
        locked = AdminWallet.objects.select_for_update().get(pk=admin_wallet.pk)
        if locked.balance < amount:
            raise ValueError("Insufficient admin wallet balance.")
        locked.balance -= amount
        locked.save(update_fields=["balance", "updated_at"])
        
        Transaction.objects.create(
            admin_wallet=locked,
            amount=amount,
            currency=locked.currency,
            tx_type=Transaction.WITHDRAWAL,
            status=Transaction.STATUS_SUCCESS,
            reference=reference,
            narration="Admin wallet withdrawal via Paystack",
            metadata={
                "bank": bank_payload,
                "provider": "paystack",
                "transfer": data.get("data", {})
            },
            created_by=actor,
        )
    
    return {"status": "successful", "transfer_code": data.get("data", {}).get("transfer_code")}


def process_virtual_account_payment(
    tenant,
    account_number: str,
    amount_naira: Decimal,
    paystack_reference: str,
    metadata: dict = None,
) -> dict:
    """
    Process a Paystack dedicated virtual account (DVA) charge.success payment.
    Called from process_paystack_webhook when channel == 'dedicated_nuban'.
    Matches account_number → parent, allocates payment to their children's fees.
    """
    from finance.models import ParentVirtualAccount, Transaction, FeeAllocation
    from users.models import ParentProfile, User

    logger.info(
        "DVA payment received: ref=%s account=%s amount=%.2f",
        paystack_reference, account_number, float(amount_naira),
    )

    # A Transaction already exists for this reference either because it was
    # fully processed before (nothing to do - skip), or because a prior
    # attempt created the Transaction and then raised before allocating it to
    # any fee (e.g. a transient DB error inside the allocation block below,
    # which the webhook view turns into an HTTP 400). Treating both cases the
    # same used to leave a failed payment stuck forever: Paystack's own
    # webhook retries, and any manual resend, would bounce off this check
    # before ever reaching the allocation logic again. Only a Transaction
    # that actually finished allocating (or was genuinely overpaid with
    # nowhere to put the rest) is skipped; one still stuck at "pending" is
    # retried using the same row instead of creating a duplicate.
    existing_tx = Transaction.objects.filter(paystack_ref=paystack_reference).first()
    if existing_tx and existing_tx.allocation_status != Transaction.ALLOCATION_PENDING:
        logger.info("DVA payment %s already processed — skipping.", paystack_reference)
        return {"status": "duplicate", "message": "Already processed"}

    if existing_tx:
        # Resolve the parent from the existing Transaction rather than
        # re-matching account_number - the virtual account may have been
        # reassigned to a different parent since the first attempt, and this
        # retry must still credit the original payer.
        try:
            parent_user = User.objects.get(id=existing_tx.parent_id)
        except User.DoesNotExist:
            logger.error(
                "DVA payment %s: retry found no user for parent_id=%s.",
                paystack_reference, existing_tx.parent_id,
            )
            return {"status": "error", "message": "Could not resolve parent for retry."}
        amount = existing_tx.amount
        resolved_tenant = parent_user.tenant or tenant
        tx = existing_tx
        logger.warning(
            "DVA payment %s: retrying allocation for a Transaction stuck at allocation_status=pending.",
            paystack_reference,
        )
    else:
        # Look up parent by virtual account number. account_number has no DB
        # uniqueness constraint (the admin-assignment endpoint now blocks new
        # duplicates, but data assigned before that guard existed may still
        # collide) - .get() would raise MultipleObjectsReturned and this payment
        # would be lost with only a server log to show for it, so resolve
        # deterministically instead and loudly flag the ambiguity for a human.
        matches = list(
            ParentVirtualAccount.objects.select_related("parent")
            .filter(account_number=account_number, is_active=True)
            .order_by("-created_at")
        )
        if len(matches) > 1:
            logger.error(
                "DVA payment %s: account_number=%s is assigned to %d active parents - "
                "allocating to the most recently assigned one and flagging for review.",
                paystack_reference, account_number, len(matches),
            )
            record_finance_activity(
                tenant, None, "duplicate_virtual_account",
                f"Virtual account {account_number} is assigned to {len(matches)} parents - "
                f"payment {paystack_reference} was allocated to one of them. Resolve the duplicate assignment.",
                amount=_as_decimal(amount_naira), reference=paystack_reference,
                metadata={"account_number": account_number, "parent_ids": [str(m.parent_id) for m in matches]},
            )
        vac = matches[0] if matches else None
        if vac is None:
            # Fall back: check if this is the school's main collection DVA (AdminWallet)
            try:
                admin_wallet = AdminWallet.objects.select_related("tenant").get(
                    bank_account_number=account_number
                )
                school_tenant = admin_wallet.tenant or tenant
                narration_text = (
                    (metadata or {}).get("webhook_data", {}).get("narration", "")
                    or f"Paystack DVA {paystack_reference}"
                )
                payment, created = ingest_bank_payment(
                    tenant=school_tenant,
                    amount=amount_naira,
                    narration=narration_text,
                    bank_reference=paystack_reference,
                    currency="NGN",
                    metadata=metadata or {},
                    actor=None,
                )
                logger.info(
                    "DVA payment %s ingested as school BankPayment — status=%s created=%s",
                    paystack_reference, payment.status, created,
                )
                return {
                    "status": "ingested_school_account",
                    "bank_payment_status": payment.status,
                    "bank_payment_id": str(payment.id),
                }
            except AdminWallet.DoesNotExist:
                pass

            logger.error(
                "DVA payment %s: no active ParentVirtualAccount or AdminWallet for account_number=%s",
                paystack_reference, account_number,
            )
            return {"status": "error", "message": f"No active virtual account for {account_number}"}

        parent_user = vac.parent
        amount = _as_decimal(amount_naira)
        # Prefer the parent's own tenant over the Paystack metadata lookup above -
        # metadata.school_id is only as reliable as what the frontend sent when
        # initializing the charge, whereas the parent's tenant is always set.
        resolved_tenant = parent_user.tenant or tenant

        # Create the parent transaction record
        reference = generate_reference("DVA")
        tx = Transaction.objects.create(
            tx_type=Transaction.SPLIT_PAYMENT,
            status=Transaction.STATUS_SUCCESS,
            amount=amount,
            reference=reference,
            paystack_ref=paystack_reference,
            provider="paystack",
            narration=f"Virtual account payment — {parent_user.get_full_name() or parent_user.email}",
            parent_id=parent_user.id,
            school_id=resolved_tenant.id if resolved_tenant else None,
            tuition_amount=amount,
            allocation_status=Transaction.ALLOCATION_PENDING,
            metadata=metadata or {},
        )

    # Get parent's children's unpaid fees
    try:
        parent_profile = ParentProfile.objects.prefetch_related("children").get(user=parent_user)
        students = parent_profile.children.all()
    except ParentProfile.DoesNotExist:
        students = []

    # Allocate payment to fees (oldest due first, no extra ₦400 markup for DVA payments)
    remaining = amount
    allocations = []
    last_student = None

    # Locked for the same reason allocate_split_payment locks its fee queryset:
    # two distinct payments for this parent's children landing within
    # milliseconds of each other must not both read a fee as "still fully
    # owed" and each conclude they fully paid it - that double-books the fee
    # and leaves one payment's money with no record of where it went.
    # of=("self",): see the matching note in allocate_split_payment - without
    # it, Postgres raises "FOR UPDATE cannot be applied to the nullable side
    # of an outer join" on every row (student__current_class is nullable), which
    # is the actual, still-live cause behind the 400s on every DVA webhook call.
    with transaction.atomic():
        unpaid_fees = list(
            SchoolFee.objects.select_for_update(of=("self",))
            .filter(
                student__in=students,
                status__in=[SchoolFee.STATUS_PENDING, SchoolFee.STATUS_OVERDUE, SchoolFee.STATUS_PARTIAL],
            )
            .select_related("student", "student__user", "student__current_class")
            .order_by("due_date", "created_at")
        )

        # Ledger-backed, not the amount_paid column - see allocate_split_payment.
        # A DVA payment must not re-charge a fee the parent already part-paid in cash.
        prior_paid = bulk_fee_paid_amounts(unpaid_fees)

        for fee in unpaid_fees:
            if remaining <= 0:
                break
            already_paid = prior_paid.get(fee.id, Decimal("0.00"))
            tuition_left = fee.amount - already_paid
            if tuition_left <= 0:
                continue

            allocated = min(remaining, tuition_left)
            new_paid = already_paid + allocated
            fully_paid = new_paid >= fee.amount

            fee.amount_paid = new_paid
            fee.status = SchoolFee.STATUS_PAID if fully_paid else SchoolFee.STATUS_PARTIAL
            if fully_paid:
                fee.payment_date = timezone.now()
            fee.last_payment_date = timezone.now()
            fee.paystack_ref = paystack_reference
            fee.save(update_fields=["amount_paid", "status", "payment_date", "last_payment_date", "paystack_ref", "updated_at"])

            FeeAllocation.objects.create(
                fee=fee,
                transaction=tx,
                amount_allocated=allocated,
                status=FeeAllocation.STATUS_PAID if fully_paid else FeeAllocation.STATUS_PARTIAL,
            )
            allocations.append({
                "fee_id": str(fee.id),
                "fee_title": fee.title,
                "allocated": float(allocated),
                "status": "paid" if fully_paid else "partial",
            })
            remaining -= allocated
            last_student = fee.student

            # Send receipt — email (if available) + SMS with receipt link via eBulkSMS
            student = fee.student
            student_name = student.user.get_full_name() if student and student.user else ""
            class_obj = getattr(student, "current_class", None)
            class_name = class_obj.name if class_obj else ""
            school_name = (getattr(getattr(student, "user", None), "tenant", None) or {})
            school_name = getattr(school_name, "name", "") if school_name else (resolved_tenant.name if resolved_tenant else "")
            try:
                # fee_paid_amount, not the amount_paid column, so a parent who part-paid
                # in cash before topping up online sees their real remaining balance.
                balance_left = float(fee_outstanding_amount(fee))
                receipt_data = {
                    "type": "receipt",
                    "school_name": school_name,
                    "student_name": student_name,
                    "class_name": class_name,
                    "amount_paid": str(allocated),
                    "fee_total": str(fee.amount),
                    "balance_remaining": "0.00" if fully_paid else str(max(0, balance_left)),
                    "payment_status": "paid" if fully_paid else "partial",
                    "payment_date": timezone.now().strftime("%d %b %Y"),
                    "reference": paystack_reference,
                }
                receipt_url = create_receipt_link(receipt_data, tenant=resolved_tenant)
                receipt_message = build_paystack_receipt_message(
                    student_name=student_name,
                    class_name=class_name,
                    amount_paid=float(allocated),
                    fee_total=float(fee.amount),
                    payment_status="paid" if fully_paid else "partial",
                    school_name=school_name,
                    balance_remaining=None if fully_paid else max(0, balance_left),
                )

                recipient_email = (parent_user.email or "").strip()
                if recipient_email:
                    send_payment_receipt(
                        recipient_email,
                        receipt_message,
                        receipt_url=receipt_url,
                        data=receipt_data,
                        receipt_type="receipt",
                    )

                parent_phone = (getattr(parent_user, "phone", "") or "").strip()
                if parent_phone:
                    # Free to the school: this confirms money they have already been
                    # paid, so it is never billed to their wallet - but still blocked,
                    # like every other message, if that wallet is empty or locked.
                    send_wallet_sms(
                        resolved_tenant,
                        parent_phone,
                        _sms_message_with_receipt_link(receipt_message, receipt_url),
                        category=SmsMessageLog.RECEIPT,
                        narration="Payment receipt (not billed)",
                        charge_wallet=False,
                    )
            except Exception:
                logger.exception("DVA receipt notification failed for fee %s (ref=%s)", fee.id, paystack_reference)

    overpayment_credited = Decimal("0.00")
    if remaining > 0:
        # Everything unpaid has been consumed (loop only stops early via the
        # `remaining <= 0` guard), so any money left here is genuine
        # overpayment - credit it to the last student whose fee was touched,
        # falling back to the parent's first child for a pure-prepayment case
        # where no fee needed touching at all.
        credit_student = last_student
        if credit_student is None and students:
            credit_student = students[0] if not hasattr(students, "first") else students.first()
        if credit_student is not None:
            try:
                wallet = ensure_student_wallet(credit_student.user)
                credit_wallet(
                    wallet,
                    remaining,
                    Transaction.ADJUSTMENT_CREDIT,
                    generate_reference("OVP"),
                    f"Overpayment carried to credit balance - DVA {paystack_reference}",
                    metadata={
                        "paystack_ref": paystack_reference,
                        "source": "dva",
                        "parent_tx_id": str(tx.id),
                        "student_id": str(credit_student.id),
                    },
                )
                overpayment_credited = remaining
            except Exception:
                logger.exception(
                    "Failed to credit DVA overpayment of %s to student %s for ref %s.",
                    remaining, credit_student.id, paystack_reference,
                )
                record_finance_activity(
                    resolved_tenant, None, "overpayment_uncredited",
                    f"Could not credit overpayment for DVA payment {paystack_reference}.",
                    amount=remaining, reference=paystack_reference,
                    metadata={"transaction_id": str(tx.id), "student_id": str(credit_student.id)},
                )
        else:
            logger.warning(
                "DVA overpayment of %s on ref %s has no resolvable student to credit.",
                remaining, paystack_reference,
            )
            record_finance_activity(
                resolved_tenant, None, "overpayment_uncredited",
                f"DVA payment {paystack_reference} overpayment has no student to credit.",
                amount=remaining, reference=paystack_reference,
                metadata={"transaction_id": str(tx.id)},
            )

    tx.allocation_status = (
        Transaction.ALLOCATION_ALLOCATED if remaining <= 0 or overpayment_credited > 0
        # Reaching here means real money is left over that couldn't be
        # credited anywhere (no resolvable student, or the credit itself
        # failed) - flag it for manual reconciliation rather than mislabeling
        # it "partial" (every fee that could be paid already was).
        else Transaction.ALLOCATION_OVERPAID
    )
    tx.fee_ids = [a["fee_id"] for a in allocations]
    tx.save(update_fields=["allocation_status", "fee_ids", "updated_at"])

    if allocations:
        record_finance_activity(
            resolved_tenant,
            None,
            "paystack_dva_payment",
            f"Virtual account payment {paystack_reference}: {len(allocations)} fee(s) allocated",
            amount=amount - remaining if remaining > 0 else amount,
            reference=paystack_reference,
            metadata={"transaction_id": str(tx.id), "allocations": allocations},
        )

    logger.info(
        "DVA payment %s allocated: parent=%s fees_updated=%d remaining=%.2f status=%s",
        paystack_reference,
        parent_user.email,
        len(allocations),
        float(remaining),
        tx.allocation_status,
    )

    return {
        "status": "success",
        "reference": tx.reference,
        "paystack_ref": paystack_reference,
        "amount": float(amount),
        "allocated_count": len(allocations),
        "remaining": float(remaining),
        "allocations": allocations,
    }


def get_or_create_paystack_transfer_recipient(account_number: str, bank_code: str, account_name: str) -> str:
    """
    Get or create a Paystack transfer recipient.
    """
    url = f"{_paystack_base_url()}/transferrecipient"
    
    # Check if recipient exists
    # Note: In production, you'd want to cache this or check existence first
    payload = {
        "type": "nuban",
        "name": account_name,
        "account_number": account_number,
        "bank_code": bank_code,
        "currency": "NGN"
    }
    
    response = requests.post(url, json=payload, headers=_paystack_headers(), timeout=30)
    data = _paystack_json(response)
    
    if response.status_code not in (200, 201) or data.get("status") is not True:
        raise RuntimeError(data.get("message", "Failed to create transfer recipient"))
    
    return data["data"]["recipient_code"]