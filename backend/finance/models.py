"""Finance domain models for SchoolDom wallets and school fees."""
from decimal import Decimal
import uuid

import django
from django.conf import settings
from django.db import models
from django.utils import timezone

# Django 5.1 renamed CheckConstraint's check= kwarg to condition=, removed
# entirely in 6.0 - production and dev can run different Django versions,
# so resolving this at import time keeps a single model definition working
# on whichever is installed. See device_fleet/models.py and exams/models.py
# for the same shim, added after this exact mismatch took production down
# once already (that earlier fix never made it to this file).
_CHECK_CONSTRAINT_KWARG = "condition" if django.VERSION >= (5, 1) else "check"


class Wallet(models.Model):
    """Student wallet that holds on-platform balance."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="wallet",
    )
    balance = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0.00"))
    currency = models.CharField(max_length=5, default="NGN")
    is_locked = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=["user"]),
        ]

    def __str__(self):
        return f"Wallet({self.user.email})"


class AdminWallet(models.Model):
    """Platform-controlled wallet that receives fees and payouts per school tenant."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "core.SchoolTenant",
        on_delete=models.CASCADE,
        related_name="admin_wallet",
        null=True,
        blank=True,
    )
    balance = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal("0.00"))
    currency = models.CharField(max_length=5, default="NGN")
    bank_account_name = models.CharField(max_length=150, blank=True)
    bank_account_number = models.CharField(max_length=20, blank=True)
    bank_code = models.CharField(max_length=20, blank=True)
    kuda_virtual_account_number = models.CharField(max_length=20, blank=True)
    kuda_virtual_account_name = models.CharField(max_length=150, blank=True)
    kuda_virtual_account_bank_name = models.CharField(max_length=80, blank=True, default="Kuda Microfinance Bank")
    kuda_virtual_account_reference = models.CharField(max_length=100, blank=True)
    kuda_virtual_account_status = models.CharField(max_length=30, blank=True)
    kuda_virtual_account_metadata = models.JSONField(default=dict, blank=True)
    last_settled_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    # NEW: Paystack split payment fields
    subaccount_code = models.CharField(max_length=50, blank=True, null=True, help_text="Paystack subaccount code for this school")
    split_code = models.CharField(max_length=50, blank=True, null=True, help_text="Paystack split code for this school (flat, used at checkout)")
    dva_split_code = models.CharField(max_length=50, blank=True, null=True, help_text="Paystack percentage split code applied to this school's dedicated virtual accounts")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["tenant"], name="unique_admin_wallet_per_tenant"),
        ]

    def __str__(self):
        code = self.tenant.schema_name if self.tenant else "public"
        return f"AdminWallet({code})"


class FinanceLedgerLog(models.Model):
    """Append-only audit ledger for school financial activity."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "core.SchoolTenant",
        on_delete=models.PROTECT,
        related_name="finance_ledger_logs",
        null=True,
        blank=True,
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="finance_ledger_logs",
        null=True,
        blank=True,
    )
    action = models.CharField(max_length=80)
    description = models.CharField(max_length=255)
    amount = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal("0.00"))
    currency = models.CharField(max_length=5, default="NGN")
    reference = models.CharField(max_length=100, blank=True)
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["tenant", "created_at"]),
            models.Index(fields=["action"]),
            models.Index(fields=["reference"]),
        ]

    def save(self, *args, **kwargs):
        if self.pk and FinanceLedgerLog.objects.filter(pk=self.pk).exists():
            raise ValueError("Finance ledger logs are append-only and cannot be modified.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("Finance ledger logs are append-only and cannot be deleted.")

    def __str__(self):
        return f"FinanceLedgerLog({self.action}: {self.amount} {self.currency})"


class ActivationCreditPool(models.Model):
    """School-owned activation credits used only for student login access."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.OneToOneField(
        "core.SchoolTenant",
        on_delete=models.CASCADE,
        related_name="activation_credit_pool",
        null=True,
        blank=True,
    )
    balance = models.PositiveIntegerField(default=0)
    price_per_credit = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("200.00"))
    currency = models.CharField(max_length=5, default="NGN")
    auto_assign_enabled = models.BooleanField(default=False)
    auto_assign_scope = models.CharField(max_length=20, default="all")
    last_auto_assigned_month = models.CharField(max_length=7, blank=True)
    last_reminder_month = models.CharField(max_length=7, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        code = self.tenant.schema_name if self.tenant else "public"
        return f"ActivationCreditPool({code}: {self.balance})"


class StudentActivationCredit(models.Model):
    """Per-student account activation state controlled by monthly credits."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    student = models.OneToOneField(
        "users.StudentProfile",
        on_delete=models.CASCADE,
        related_name="activation_credit",
    )
    credits_assigned = models.PositiveIntegerField(default=0)
    active_until = models.DateField(null=True, blank=True)
    last_credit_assigned_at = models.DateTimeField(null=True, blank=True)
    inactive_since = models.DateField(null=True, blank=True)
    inactive_flagged_at = models.DateTimeField(null=True, blank=True)
    is_excluded_from_auto_deductions = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=["active_until"]),
            models.Index(fields=["is_excluded_from_auto_deductions"]),
        ]

    @property
    def has_login_credit(self):
        return bool(self.active_until and self.active_until >= timezone.localdate())

    def __str__(self):
        return f"ActivationCredit({self.student.user.email})"


class ActivationCreditTransaction(models.Model):
    """Ledger for activation credit pool purchases and student assignments."""

    PURCHASE = "purchase"
    ASSIGNMENT = "assignment"
    AUTO_ASSIGNMENT = "auto_assignment"
    ADJUSTMENT = "adjustment"
    TYPE_CHOICES = [
        (PURCHASE, "Credit Purchase"),
        (ASSIGNMENT, "Manual Assignment"),
        (AUTO_ASSIGNMENT, "Auto Assignment"),
        (ADJUSTMENT, "Adjustment"),
    ]
    STATUS_PENDING = "pending"
    STATUS_SUCCESS = "successful"
    STATUS_FAILED = "failed"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_SUCCESS, "Successful"),
        (STATUS_FAILED, "Failed"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    pool = models.ForeignKey(
        ActivationCreditPool,
        on_delete=models.CASCADE,
        related_name="transactions",
    )
    student_credit = models.ForeignKey(
        StudentActivationCredit,
        on_delete=models.SET_NULL,
        related_name="transactions",
        null=True,
        blank=True,
    )
    tx_type = models.CharField(max_length=32, choices=TYPE_CHOICES)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_SUCCESS)
    credits = models.IntegerField()
    price_per_credit = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("200.00"))
    amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    reference = models.CharField(max_length=64, unique=True)
    narration = models.CharField(max_length=255, blank=True)
    provider = models.CharField(max_length=30, default="flutterwave")
    metadata = models.JSONField(default=dict, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="activation_credit_transactions",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["pool", "tx_type"]),
            models.Index(fields=["created_at"]),
        ]


class TokenAllocation(models.Model):
    """A school-level batch grant of activation tokens with its own start/expiry
    lifecycle, on top of (but feeding into) the school's single, fungible
    ActivationCreditPool.balance. A school can have several allocations active
    at once; each is tracked and expired independently. On expiry, the
    allocation's credits are deducted back out of the pool balance - since that
    balance is what actually gates student activation/login, this is a real
    access revocation, not just a status label."""

    STATUS_ACTIVE = "active"
    STATUS_EXPIRING_SOON = "expiring_soon"
    STATUS_EXPIRED = "expired"
    STATUS_LABELS = {
        STATUS_ACTIVE: "Active",
        STATUS_EXPIRING_SOON: "Expiring Soon",
        STATUS_EXPIRED: "Expired",
    }
    EXPIRING_SOON_WINDOW_DAYS = 7

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "core.SchoolTenant", on_delete=models.CASCADE, related_name="token_allocations",
    )
    pool = models.ForeignKey(
        ActivationCreditPool, on_delete=models.CASCADE, related_name="allocations",
    )
    credits = models.PositiveIntegerField()
    start_date = models.DateField()
    expires_at = models.DateField(
        null=True, blank=True,
        help_text="Leave blank for an allocation that never expires.",
    )
    revoked_at = models.DateTimeField(
        null=True, blank=True,
        help_text="Set automatically once the daily expiry job has deducted this allocation's credits from the pool.",
    )
    notified_7d_at = models.DateTimeField(null=True, blank=True)
    notified_1d_at = models.DateTimeField(null=True, blank=True)
    notified_expired_at = models.DateTimeField(null=True, blank=True)
    notes = models.CharField(max_length=255, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.SET_NULL, related_name="token_allocations_created",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-start_date"]
        indexes = [
            models.Index(fields=["tenant", "expires_at"]),
        ]

    def __str__(self):
        expiry = self.expires_at.isoformat() if self.expires_at else "no expiry"
        return f"{self.tenant} - {self.credits} tokens ({self.start_date} to {expiry})"

    @property
    def days_remaining(self):
        if not self.expires_at:
            return None
        return (self.expires_at - timezone.localdate()).days

    @property
    def status(self):
        if not self.expires_at:
            return self.STATUS_ACTIVE
        days = self.days_remaining
        if days < 0:
            return self.STATUS_EXPIRED
        if days <= self.EXPIRING_SOON_WINDOW_DAYS:
            return self.STATUS_EXPIRING_SOON
        return self.STATUS_ACTIVE

    @property
    def status_label(self):
        return self.STATUS_LABELS[self.status]


class DocumentGenerationCreditTransaction(models.Model):
    """Ledger for document generation credit deductions (1 credit per transcript/testimonial/ID card)."""

    TRANSCRIPT = "transcript"
    TESTIMONIAL = "testimonial"
    ID_CARD = "id_card"
    DOCUMENT_TYPE_CHOICES = [
        (TRANSCRIPT, "Transcript"),
        (TESTIMONIAL, "Testimonial"),
        (ID_CARD, "ID Card"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    pool = models.ForeignKey(
        ActivationCreditPool,
        on_delete=models.CASCADE,
        related_name="document_credit_transactions",
    )
    student = models.ForeignKey(
        "users.StudentProfile",
        on_delete=models.CASCADE,
        related_name="document_generation_credits",
        null=True,
        blank=True,
    )
    document_type = models.CharField(max_length=20, choices=DOCUMENT_TYPE_CHOICES)
    credits_deducted = models.PositiveIntegerField(default=1)
    action = models.CharField(max_length=50, blank=True, help_text="generate, download, print, etc.")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="document_credit_transactions",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["pool", "student", "document_type"],
                condition=models.Q(student__isnull=False),
                name="unique_student_document_generation_charge",
            ),
        ]
        indexes = [
            models.Index(fields=["pool", "document_type"]),
            models.Index(fields=["created_at"]),
        ]

    def __str__(self):
        return f"DocCredit({self.document_type}: -{self.credits_deducted})"


class Transaction(models.Model):
    """Ledger entries for both student and admin wallets."""
    
    # NEW: Add split payment transaction types
    SPLIT_PAYMENT = "split_payment"
    SCHOOL_SETTLEMENT = "school_settlement"
    SCHOOLDOM_FEE = "schooldom_fee"
    PAYSTACK_FEE = "paystack_fee"

    FUNDING = "fund"
    FEE_DEBIT = "fee_debit"
    FEE_CREDIT = "fee_credit"
    WITHDRAWAL = "withdrawal"
    ADJUSTMENT_CREDIT = "adjustment_credit"
    ADJUSTMENT_DEBIT = "adjustment_debit"

    TYPE_CHOICES = [
        (FUNDING, "Funding"),
        (FEE_DEBIT, "Fee Debit"),
        (FEE_CREDIT, "Fee Credit"),
        (WITHDRAWAL, "Withdrawal"),
        (ADJUSTMENT_CREDIT, "Adjustment Credit"),
        (ADJUSTMENT_DEBIT, "Adjustment Debit"),
        (SPLIT_PAYMENT, "Split Payment"),
        (SCHOOL_SETTLEMENT, "School Settlement"),
        (SCHOOLDOM_FEE, "Schooldom Fee"),
        (PAYSTACK_FEE, "Paystack Fee"),
    ]

    STATUS_PENDING = "pending"
    STATUS_SUCCESS = "successful"
    STATUS_FAILED = "failed"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_SUCCESS, "Successful"),
        (STATUS_FAILED, "Failed"),
    ]

    # NEW: Allocation status for split payments
    ALLOCATION_PENDING = "pending"
    ALLOCATION_ALLOCATED = "allocated"
    ALLOCATION_PARTIAL = "partial"
    ALLOCATION_OVERPAID = "overpaid"
    ALLOCATION_CHOICES = [
        (ALLOCATION_PENDING, "Pending"),
        (ALLOCATION_ALLOCATED, "Allocated"),
        (ALLOCATION_PARTIAL, "Partial"),
        (ALLOCATION_OVERPAID, "Overpaid"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    wallet = models.ForeignKey(
        Wallet,
        on_delete=models.CASCADE,
        related_name="transactions",
        null=True,
        blank=True,
    )
    admin_wallet = models.ForeignKey(
        AdminWallet,
        on_delete=models.CASCADE,
        related_name="transactions",
        null=True,
        blank=True,
    )
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    currency = models.CharField(max_length=5, default="NGN")
    tx_type = models.CharField(max_length=32, choices=TYPE_CHOICES)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_PENDING)
    reference = models.CharField(max_length=64, unique=True)
    provider = models.CharField(max_length=30, default="flutterwave")
    narration = models.CharField(max_length=255, blank=True)
    metadata = models.JSONField(default=dict, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="initiated_transactions",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    # NEW: Split payment fields
    paystack_ref = models.CharField(max_length=100, blank=True, null=True, unique=True, help_text="Paystack transaction reference")
    split_code = models.CharField(max_length=50, blank=True, null=True, help_text="Paystack split code used")
    allocation_status = models.CharField(max_length=16, choices=ALLOCATION_CHOICES, default=ALLOCATION_PENDING)
    tuition_amount = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0.00"), help_text="Total tuition amount")
    schooldom_markup = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0.00"), help_text="Schooldom service fee")
    paystack_fee_amount = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0.00"), help_text="Paystack processing fee")
    school_id = models.UUIDField(null=True, blank=True, help_text="School tenant ID for this transaction")
    parent_id = models.UUIDField(null=True, blank=True, help_text="Parent user ID for this transaction")
    fee_ids = models.JSONField(default=list, blank=True, help_text="List of fee IDs allocated")

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                **{
                    _CHECK_CONSTRAINT_KWARG: (
                        models.Q(wallet__isnull=False, admin_wallet__isnull=True)
                        | models.Q(wallet__isnull=True, admin_wallet__isnull=False)
                        | models.Q(wallet__isnull=True, admin_wallet__isnull=True, tx_type="split_payment")
                    ),
                },
                name="transaction_requires_single_wallet",
            ),
        ]
        indexes = [
            models.Index(fields=["paystack_ref"]),
            models.Index(fields=["allocation_status"]),
            models.Index(fields=["parent_id"]),
            models.Index(fields=["school_id"]),
        ]

    def __str__(self):
        return f"{self.reference} • {self.tx_type} • {self.status}"
    
    def get_breakdown(self):
        """Get payment breakdown for this transaction"""
        return {
            'total_paid': float(self.amount),
            'tuition': float(self.tuition_amount),
            'schooldom_fee': float(self.schooldom_markup),
            'paystack_fee': float(self.paystack_fee_amount),
            'school_net': float(self.tuition_amount - self.paystack_fee_amount)
        }


class SchoolFee(models.Model):
    """School fee schedules tracked per student profile."""

    STATUS_PENDING = "pending"
    STATUS_PAID = "paid"
    STATUS_OVERDUE = "overdue"
    STATUS_PARTIAL = "partial"  # NEW: For partial payments
    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_PAID, "Paid"),
        (STATUS_OVERDUE, "Overdue"),
        (STATUS_PARTIAL, "Partial"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    student = models.ForeignKey(
        "users.StudentProfile",
        on_delete=models.CASCADE,
        related_name="fees",
    )
    class_fee = models.ForeignKey(
        "finance.ClassFee",
        on_delete=models.SET_NULL,
        related_name="student_fees",
        null=True,
        blank=True,
    )
    title = models.CharField(max_length=150)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=5, default="NGN")
    due_date = models.DateField()
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default=STATUS_PENDING)
    auto_deduct = models.BooleanField(default=True)
    is_customized = models.BooleanField(default=False)
    last_attempted_at = models.DateTimeField(null=True, blank=True)
    
    # NEW: Track payments
    amount_paid = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    payment_date = models.DateTimeField(null=True, blank=True)
    last_payment_date = models.DateTimeField(null=True, blank=True)
    
    # NEW: Split payment tracking
    paystack_ref = models.CharField(max_length=100, blank=True, null=True, help_text="Paystack reference for last payment")

    # Bill/Invoice tracking - set only when this fee was generated by the
    # Generate Bill system (finance.Bill), mutually exclusive with class_fee.
    bill = models.ForeignKey(
        "finance.Bill",
        on_delete=models.SET_NULL,
        related_name="invoices",
        null=True,
        blank=True,
    )
    invoice_number = models.CharField(max_length=40, blank=True, null=True, unique=True, db_index=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    viewed_at = models.DateTimeField(null=True, blank=True)

    # Which term this fee belongs to - stamped from class_fee.term or bill.term
    # at creation time (see sync_class_fee_for_student/sync_tenant_class_fees/
    # sync_bill_invoices in finance/services.py), so a fee still carries its
    # term even if the class_fee/bill it came from is later deleted (both are
    # SET_NULL). Null on fees created before this field existed - never
    # backfilled, since guessing a historical fee's term from its due_date
    # would be a guess, not a fact. close_term_finance (finance/services.py)
    # is the only thing that reads this to decide what a closing term's
    # outstanding fees are.
    term = models.ForeignKey(
        "academic.Term",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="school_fees",
    )
    # Set when this fee's remaining balance has been rolled into a newer
    # "Arrears carried from <term>" fee by close_term_finance - excluded from
    # fee_totals_by_student's manual_fees sum from then on, so the same money
    # is never counted twice (once here, once on the arrears fee). A
    # class_fee-sourced fee doesn't need this: deactivating its ClassFee
    # already removes it from that same total.
    closed_at = models.DateTimeField(null=True, blank=True)

    # Set only when this fee was generated by the anniversary billing engine
    # (finance.StudentBillingSubscription / finance.OneTimeBillingCharge) -
    # same "at most one source" convention as class_fee/bill. term is
    # deliberately left null for these (see generate_due_subscription_invoices/
    # apply_one_time_charge_to_student), which keeps them permanently outside
    # close_term_finance's `term=closing_term` sweep - isolated from the
    # K12/annual term-close machinery by construction, not by a special case.
    subscription = models.ForeignKey(
        "finance.StudentBillingSubscription",
        on_delete=models.SET_NULL,
        related_name="invoices",
        null=True,
        blank=True,
    )
    one_time_charge = models.ForeignKey(
        "finance.OneTimeBillingCharge",
        on_delete=models.SET_NULL,
        related_name="invoices",
        null=True,
        blank=True,
    )

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="created_fees",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["due_date"]
        indexes = [
            models.Index(fields=["student", "due_date"]),
            models.Index(fields=["status"]),
            models.Index(fields=["paystack_ref"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["subscription", "due_date"],
                name="unique_subscription_invoice_per_cycle",
            ),
        ]

    def mark_attempted(self):
        self.last_attempted_at = timezone.now()
        self.save(update_fields=["last_attempted_at"])
    
    def calculate_total_with_fees(self):
        """Calculate total including Schooldom and Paystack fees"""
        tuition = float(self.amount)
        return {
            'tuition': tuition,
            'schooldom_fee': 100,
            'paystack_fee': 300,
            'total': tuition + 400,
            'fee_id': str(self.id),
            'student_name': self.student.user.get_full_name() if self.student.user else str(self.student),
            'class': self.student.class_name if hasattr(self.student, 'class_name') else ''
        }
    
    def _paid_amount(self):
        """What has actually been received against this fee.

        The amount_paid column only ever gets written by the online Paystack
        paths; cash, POS and matched bank transfers are booked as Transaction
        and FeeAllocation rows instead. fee_paid_amount reads all of them, and
        is what the serializers and admin tables already use - reading the
        column directly here reported an offline payer as owing the full fee.
        Imported lazily because finance.services imports this module.
        """
        from finance.services import fee_paid_amount

        return float(fee_paid_amount(self))

    def get_remaining_balance(self):
        """Get remaining balance including fees"""
        tuition = float(self.amount)
        remaining_tuition = tuition - self._paid_amount()
        if remaining_tuition <= 0:
            return 0
        # Add fees only if not fully paid
        return remaining_tuition + 400  # 100 Schooldom + 300 Paystack

    def is_fully_paid(self):
        return self._paid_amount() >= float(self.amount)

    def __str__(self):
        return f"{self.title} • {self.student.user.email}"


class FeeWaiver(models.Model):
    """A discount, scholarship, or fee waiver granted to one student -
    SchoolDom's equivalent of a college billing statement's "financial
    aid" line items (admin_student_statement). Two-tier like a real
    financial-aid award, same distinction a billing statement itself
    draws: authorized (confirmed, actually reduces the student's total
    amount due) vs memoed (granted but not yet applied - shown on the
    statement for visibility, never subtracted from what's currently
    owed until an admin flips it to authorized).

    Not tied to a specific SchoolFee by default (`fee` is nullable) - a
    waiver is usually a general account credit ("20% sibling discount"),
    not a reduction against one particular bill line."""

    STATUS_AUTHORIZED = "authorized"
    STATUS_MEMOED = "memoed"
    STATUS_CHOICES = [
        (STATUS_AUTHORIZED, "Authorized"),
        (STATUS_MEMOED, "Memoed"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "core.SchoolTenant",
        on_delete=models.CASCADE,
        related_name="fee_waivers",
    )
    student = models.ForeignKey(
        "users.StudentProfile",
        on_delete=models.CASCADE,
        related_name="fee_waivers",
    )
    fee = models.ForeignKey(
        "finance.SchoolFee",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="waivers",
    )
    title = models.CharField(max_length=150)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default=STATUS_AUTHORIZED)
    reason = models.TextField(blank=True, default="")
    granted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="granted_fee_waivers",
    )
    granted_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-granted_at"]
        indexes = [
            models.Index(fields=["student", "granted_at"]),
        ]

    def __str__(self):
        return f"{self.title} - {self.student.user.email} ({self.status})"


class StudentPaymentReference(models.Model):
    """Stable bank-transfer narration code assigned to one student."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    student = models.OneToOneField(
        "users.StudentProfile",
        on_delete=models.CASCADE,
        related_name="payment_reference",
    )
    tenant = models.ForeignKey(
        "core.SchoolTenant",
        on_delete=models.CASCADE,
        related_name="student_payment_references",
        null=True,
        blank=True,
    )
    code = models.CharField(max_length=32, unique=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=["tenant", "code"]),
            models.Index(fields=["student"]),
        ]

    def __str__(self):
        return f"{self.code} • {self.student.user.email}"


class BankPayment(models.Model):
    """Incoming transfer from a school bank account matched by narration code."""

    STATUS_PENDING = "pending"
    STATUS_CONFIRMED = "confirmed"
    STATUS_PARTIAL = "partial"
    STATUS_FAILED = "failed"
    STATUS_UNMATCHED = "unmatched"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_CONFIRMED, "Confirmed"),
        (STATUS_PARTIAL, "Partial"),
        (STATUS_FAILED, "Failed"),
        (STATUS_UNMATCHED, "Unmatched"),
    ]

    # Delivery state of the receipt sent to the parent, tracked per channel so
    # an admin can see at a glance whether the parent actually got it.
    # "skipped" is a deliberate no-op (no phone/email on file) rather than a
    # failure, so the retry task leaves it alone instead of hammering it.
    NOTIFY_PENDING = "pending"
    NOTIFY_SENT = "sent"
    NOTIFY_FAILED = "failed"
    NOTIFY_SKIPPED = "skipped"
    NOTIFY_CHOICES = [
        (NOTIFY_PENDING, "Pending"),
        (NOTIFY_SENT, "Sent"),
        (NOTIFY_FAILED, "Failed"),
        (NOTIFY_SKIPPED, "Skipped"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "core.SchoolTenant",
        on_delete=models.CASCADE,
        related_name="bank_payments",
        null=True,
        blank=True,
    )
    student = models.ForeignKey(
        "users.StudentProfile",
        on_delete=models.SET_NULL,
        related_name="bank_payments",
        null=True,
        blank=True,
    )
    payment_reference = models.ForeignKey(
        StudentPaymentReference,
        on_delete=models.SET_NULL,
        related_name="bank_payments",
        null=True,
        blank=True,
    )
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    currency = models.CharField(max_length=5, default="NGN")
    narration = models.CharField(max_length=255)
    bank_reference = models.CharField(max_length=100, unique=True)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_PENDING)
    applied_amount = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0.00"))
    unapplied_amount = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0.00"))
    matched_at = models.DateTimeField(null=True, blank=True)
    receipt_number = models.CharField(max_length=64, unique=True, null=True, blank=True)
    receipt_sms_status = models.CharField(max_length=12, choices=NOTIFY_CHOICES, default=NOTIFY_PENDING)
    receipt_email_status = models.CharField(max_length=12, choices=NOTIFY_CHOICES, default=NOTIFY_PENDING)
    receipt_notified_at = models.DateTimeField(null=True, blank=True)
    receipt_notification_attempts = models.PositiveIntegerField(default=0)
    receipt_notification_error = models.TextField(blank=True)
    receipt_link_url = models.CharField(max_length=300, blank=True)
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["tenant", "status"]),
            models.Index(fields=["student", "created_at"]),
            models.Index(fields=["bank_reference"]),
            # Serves the retry sweep, which scans for any channel still
            # pending or failed.
            models.Index(fields=["receipt_sms_status", "receipt_email_status"]),
        ]

    def __str__(self):
        return f"{self.bank_reference} • {self.status} • {self.amount}"

    @property
    def receipt_notification_status(self):
        """One rolled-up label for the admin table.

        A receipt only counts as fully "sent" when every channel that could
        deliver it did. A channel skipped for want of a phone number or email
        address is not a failure - it is simply not a channel for this parent -
        so a parent with only a phone still shows a clean "sent"; only a real
        delivery failure downgrades the row.
        """
        channels = [self.receipt_sms_status, self.receipt_email_status]
        if self.NOTIFY_PENDING in channels:
            return self.NOTIFY_PENDING
        if self.NOTIFY_SENT in channels:
            return self.NOTIFY_FAILED if self.NOTIFY_FAILED in channels else self.NOTIFY_SENT
        if self.NOTIFY_FAILED in channels:
            return self.NOTIFY_FAILED
        return self.NOTIFY_SKIPPED


class BankLink(models.Model):
    """Bank app URI template used to prefill parent transfers."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    bank_name = models.CharField(max_length=80, unique=True)
    deep_link_template = models.CharField(max_length=500)
    nuban_format = models.CharField(max_length=120, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["bank_name"]
        indexes = [
            models.Index(fields=["bank_name", "is_active"]),
        ]

    def __str__(self):
        return self.bank_name


class ExpenseRecord(models.Model):
    """School-owned bills, expenses, and receipts tracked by authenticated admins."""

    TYPE_EXPENSE = "expense"
    TYPE_BILL = "bill"
    TYPE_RECEIPT = "receipt"
    TYPE_PAYSLIP = "payslip"
    TYPE_INVENTORY_PURCHASE = "inventory_purchase"
    TYPE_CHOICES = [
        (TYPE_EXPENSE, "Expense"),
        (TYPE_BILL, "Bill"),
        (TYPE_RECEIPT, "Receipt"),
        (TYPE_PAYSLIP, "Payslip"),
        (TYPE_INVENTORY_PURCHASE, "Inventory Purchase"),
    ]

    STATUS_PENDING = "pending"
    STATUS_DUE = "due"
    STATUS_PAID = "paid"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_DUE, "Due"),
        (STATUS_PAID, "Paid"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "core.SchoolTenant",
        on_delete=models.CASCADE,
        related_name="expense_records",
        null=True,
        blank=True,
    )
    title = models.CharField(max_length=160)
    vendor = models.CharField(max_length=160, blank=True)
    phone_number = models.CharField(max_length=40, blank=True)
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    currency = models.CharField(max_length=5, default="NGN")
    record_type = models.CharField(max_length=24, choices=TYPE_CHOICES, default=TYPE_EXPENSE)
    category = models.CharField(max_length=80, default="Operations")
    color = models.CharField(max_length=16, default="#14b8a6")
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_PENDING)
    record_date = models.DateField()
    receipt_number = models.CharField(max_length=80, blank=True)
    note = models.TextField(blank=True)
    payroll_record = models.OneToOneField(
        "hr.PayrollRecord",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="expense_record",
        help_text="For record_type=payslip - the payroll transaction this row was generated from. "
                   "OneToOne so a given staff/month payroll can never produce more than one Payslip row here.",
    )
    inventory_item = models.OneToOneField(
        "inventory.InventoryItem",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="expense_record",
        help_text="For record_type=inventory_purchase - the inventory item this row was generated from.",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="created_expense_records",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-record_date", "-created_at"]
        indexes = [
            models.Index(fields=["tenant", "record_type"]),
            models.Index(fields=["tenant", "status"]),
            models.Index(fields=["record_date"]),
        ]

    def __str__(self):
        return f"{self.title} - {self.record_type} - {self.amount}"


class ClassFee(models.Model):
    """Fee amount per class that is auto-assigned to students in that class."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    school_class = models.ForeignKey(
        "academic.Class",
        on_delete=models.CASCADE,
        related_name="fees",
    )
    title = models.CharField(max_length=150)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=5, default="NGN")
    due_date = models.DateField()
    is_active = models.BooleanField(default=True)
    # Which term this fee template belongs to - defaults to the school's
    # currently active term at creation (see admin_class_fee_create in
    # finance/views.py) when not given explicitly. close_term_finance
    # deactivates every ClassFee tagged with the term that just closed, the
    # same way admin_class_fee_detail's DELETE already deactivates one by
    # hand - so a class fee never keeps generating or counting fees for a
    # term that's over. Null for fees created before this field existed.
    term = models.ForeignKey(
        "academic.Term",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="class_fees",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="created_class_fees",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["due_date"]
        indexes = [
            models.Index(fields=["school_class", "is_active"]),
        ]
        unique_together = [["school_class", "title", "due_date"]]

    def __str__(self):
        return f"{self.title} • {self.school_class.name} • ₦{self.amount}"


# NEW: Fee Allocation Model for Split Payments
class FeeAllocation(models.Model):
    """Track how split payments are allocated to individual fees."""
    
    STATUS_PAID = "paid"
    STATUS_PARTIAL = "partial"
    STATUS_PENDING = "pending"
    STATUS_CHOICES = [
        (STATUS_PAID, "Paid"),
        (STATUS_PARTIAL, "Partial"),
        (STATUS_PENDING, "Pending"),
    ]
    
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    fee = models.ForeignKey(
        SchoolFee,
        on_delete=models.CASCADE,
        related_name="allocations",
    )
    transaction = models.ForeignKey(
        Transaction,
        on_delete=models.CASCADE,
        related_name="allocations",
    )
    amount_allocated = models.DecimalField(max_digits=14, decimal_places=2, help_text="Tuition amount allocated to this fee")
    paystack_fee_paid = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0.00"))
    schooldom_fee_paid = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0.00"))
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_PENDING)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["fee", "status"]),
            models.Index(fields=["transaction"]),
        ]
        unique_together = [["fee", "transaction"]]  # One allocation per fee per transaction
    
    def __str__(self):
        return f"Allocation {self.fee.title} - {self.amount_allocated} ({self.status})"


class ParentVirtualAccount(models.Model):
    """Static virtual account manually assigned by admin to a parent for school fee payments."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    parent = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="virtual_account",
    )
    tenant = models.ForeignKey(
        "core.SchoolTenant",
        on_delete=models.CASCADE,
        related_name="parent_virtual_accounts",
        null=True,
        blank=True,
    )
    account_number = models.CharField(max_length=20)
    bank_name = models.CharField(max_length=100)
    account_name = models.CharField(max_length=150)
    provider = models.CharField(max_length=30, default="paystack", help_text="Payment provider (paystack, kuda, etc.)")
    paystack_reference = models.CharField(max_length=100, blank=True, help_text="Paystack DVA customer code or reference")
    is_active = models.BooleanField(default=True)
    assigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="assigned_virtual_accounts",
    )
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=["account_number"]),
            models.Index(fields=["tenant"]),
        ]

    def __str__(self):
        return f"VirtualAccount({self.account_number} → {self.parent.email})"


class PaymentReceiptLink(models.Model):
    RECEIPT = "receipt"
    BILL = "bill"
    INVOICE = "invoice"
    TYPE_CHOICES = [(RECEIPT, "Receipt"), (BILL, "Bill"), (INVOICE, "Invoice")]

    token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    short_code = models.CharField(max_length=12, unique=True, null=True, blank=True, editable=False)
    receipt_type = models.CharField(max_length=20, choices=TYPE_CHOICES, default=RECEIPT)
    tenant = models.ForeignKey(
        "core.SchoolTenant",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="receipt_links",
    )
    phone = models.CharField(max_length=20, blank=True)
    data = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["token"]),
            models.Index(fields=["short_code"], name="finance_pay_short_c_5f6a89_idx"),
        ]

    def save(self, *args, **kwargs):
        if not self.short_code:
            code = uuid.uuid4().hex[:8]
            while PaymentReceiptLink.objects.filter(short_code=code).exists():
                code = uuid.uuid4().hex[:8]
            self.short_code = code
        super().save(*args, **kwargs)


class Bill(models.Model):
    """Admin-authored tuition invoice template/campaign for one or more
    classes. Publishing fans out one invoice-numbered SchoolFee row per
    targeted student (mirrors ClassFee's sync_tenant_class_fees fan-out).

    Deleting a Bill removes the row outright (BillItem cascades with it) -
    safe even once published, since SchoolFee.bill is SET_NULL: any invoices
    and payments already generated survive, just detached from this record.
    STATUS_CANCELLED remains for bills soft-cancelled before this changed."""

    STATUS_DRAFT = "draft"
    STATUS_PUBLISHED = "published"
    STATUS_CANCELLED = "cancelled"
    STATUS_CHOICES = [
        (STATUS_DRAFT, "Draft"),
        (STATUS_PUBLISHED, "Published"),
        (STATUS_CANCELLED, "Cancelled"),
    ]
    # Sent/Viewed/Partially Paid/Paid/Overdue are NOT stored here - they are
    # computed live from the linked SchoolFee rows (see finance.services
    # bulk_bill_status_counts), following this codebase's existing
    # "compute, don't duplicate" convention.

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey("core.SchoolTenant", on_delete=models.CASCADE, related_name="bills")
    title = models.CharField(max_length=150)
    classes = models.ManyToManyField("academic.Class", related_name="bills", blank=True)
    academic_year = models.ForeignKey(
        "academic.AcademicYear", on_delete=models.SET_NULL, null=True, blank=True, related_name="bills"
    )
    term = models.ForeignKey(
        "academic.Term", on_delete=models.SET_NULL, null=True, blank=True, related_name="bills"
    )
    due_date = models.DateField(null=True, blank=True)
    discount_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    tax_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    payment_instructions = models.TextField(blank=True)
    footer_note = models.TextField(blank=True)
    accent_color = models.CharField(max_length=7, default="#0f766e", help_text="Hex color applied to the invoice's headers, borders, and highlights.")
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default=STATUS_DRAFT)
    published_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="created_bills"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["tenant", "status"]),
            models.Index(fields=["tenant", "due_date"]),
        ]

    def __str__(self):
        return f"Bill({self.title} - {self.status})"

    @property
    def subtotal(self):
        return sum((item.amount for item in self.items.all()), Decimal("0.00"))

    @property
    def total(self):
        return self.subtotal - self.discount_amount + self.tax_amount


class BillItem(models.Model):
    """One fee line-item template within a Bill (description + amount),
    applied identically to every student targeted at publish time. Not a
    per-student row - that's SchoolFee."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    bill = models.ForeignKey(Bill, on_delete=models.CASCADE, related_name="items")
    description = models.CharField(max_length=200)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "id"]

    def __str__(self):
        return f"BillItem({self.description} - {self.amount})"


class RecurringBillingPlan(models.Model):
    """A recurring charge template (monthly tuition, transport, feeding...)
    billed to each student on their OWN enrollment anniversary, not a single
    school-wide date - see StudentBillingSubscription, which holds each
    student's own billing_anchor_date, and generate_due_subscription_invoices
    (the scheduled job that actually bills them). Deliberately distinct from
    ClassFee/Bill (both of which share ONE due_date across a whole class) -
    this is what "recurring" means for a non-K12 school with no termly
    calendar to anchor a shared date to.

    Never hard-deleted - same `status` soft-disable convention as ClassFee's
    is_active/Bill's status, so existing subscriptions/invoices keep their
    provenance intact forever."""

    FREQUENCY_MONTHLY = "monthly"
    FREQUENCY_CHOICES = [
        (FREQUENCY_MONTHLY, "Monthly"),
    ]

    STATUS_ACTIVE = "active"
    STATUS_PAUSED = "paused"
    STATUS_ARCHIVED = "archived"
    STATUS_CHOICES = [
        (STATUS_ACTIVE, "Active"),
        (STATUS_PAUSED, "Paused"),
        (STATUS_ARCHIVED, "Archived"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey("core.SchoolTenant", on_delete=models.CASCADE, related_name="recurring_billing_plans")
    title = models.CharField(max_length=150)
    description = models.TextField(blank=True)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=5, default="NGN")
    classes = models.ManyToManyField("academic.Class", related_name="recurring_billing_plans", blank=True)
    # An empty `classes` M2M is NOT "applies to everyone" - Bill.classes
    # already has that exact ambiguity (sync_bill_invoices treats an empty
    # M2M as "applies to nobody"). This field makes "every class" a
    # deliberate admin choice instead of an easy-to-make accident.
    applies_to_all_classes = models.BooleanField(default=False)
    frequency = models.CharField(max_length=20, choices=FREQUENCY_CHOICES, default=FREQUENCY_MONTHLY)
    effective_start_date = models.DateField(
        help_text="Only students admitted on or after this date are ever auto-enrolled - "
        "see finance.services.apply_eligible_recurring_plans_for_new_student."
    )
    effective_end_date = models.DateField(null=True, blank=True)
    auto_apply_to_new_students = models.BooleanField(default=True)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_ACTIVE)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="created_recurring_billing_plans",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["tenant", "status"])]

    def __str__(self):
        return f"RecurringBillingPlan({self.title} - {self.status})"


class StudentBillingSubscription(models.Model):
    """One student's own enrollment in a RecurringBillingPlan - the per-
    student anniversary schedule the plan itself doesn't carry. Every future
    due date is computed as `billing_anchor_date + relativedelta(months=
    cycles_billed)` - always from this immutable original anchor, NEVER by
    repeatedly adding a month to a previously-computed (and possibly
    month-end-clamped) date, or a student anchored on the 31st would drift
    to the 28th within a few cycles instead of returning to the 31st every
    time a long month allows it. See
    finance.services.generate_due_subscription_invoices."""

    STATUS_ACTIVE = "active"
    STATUS_PAUSED = "paused"
    STATUS_CANCELLED = "cancelled"
    STATUS_CHOICES = [
        (STATUS_ACTIVE, "Active"),
        (STATUS_PAUSED, "Paused"),
        (STATUS_CANCELLED, "Cancelled"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    plan = models.ForeignKey(
        RecurringBillingPlan, on_delete=models.PROTECT, related_name="subscriptions",
    )
    student = models.ForeignKey("users.StudentProfile", on_delete=models.CASCADE, related_name="billing_subscriptions")
    # Immutable once set - no endpoint ever edits this after creation.
    billing_anchor_date = models.DateField()
    next_billing_date = models.DateField()
    cycles_billed = models.PositiveIntegerField(default=0)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_ACTIVE)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["next_billing_date"]
        constraints = [
            models.UniqueConstraint(fields=["plan", "student"], name="unique_subscription_per_plan_per_student"),
        ]
        indexes = [models.Index(fields=["status", "next_billing_date"])]

    def __str__(self):
        return f"StudentBillingSubscription({self.student_id} -> {self.plan.title})"


class OneTimeBillingCharge(models.Model):
    """A one-off charge (registration, admission, exam fee...) auto-applied
    to each eligible new student exactly once - see
    StudentOneTimeChargeApplication for the dedupe/audit record that
    guarantees the "exactly once" part even across duplicate/retried
    scheduled-job runs or API calls. Never recurs on its own - that's what
    RecurringBillingPlan is for."""

    STATUS_ACTIVE = "active"
    STATUS_PAUSED = "paused"
    STATUS_ARCHIVED = "archived"
    STATUS_CHOICES = [
        (STATUS_ACTIVE, "Active"),
        (STATUS_PAUSED, "Paused"),
        (STATUS_ARCHIVED, "Archived"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey("core.SchoolTenant", on_delete=models.CASCADE, related_name="one_time_billing_charges")
    title = models.CharField(max_length=150)
    description = models.TextField(blank=True)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=5, default="NGN")
    classes = models.ManyToManyField("academic.Class", related_name="one_time_billing_charges", blank=True)
    applies_to_all_classes = models.BooleanField(default=False)
    effective_start_date = models.DateField(
        help_text="Only students admitted on or after this date are ever auto-applied - "
        "see finance.services.apply_eligible_one_time_charges_for_new_student."
    )
    # Scoped to the AUTO-apply path only - a manual bulk-apply by an admin
    # (apply_one_time_charge_to_students) is a deliberate override and may
    # ignore this.
    expiry_date = models.DateField(null=True, blank=True)
    # A charge is applied on a different real-world date per student (their
    # own enrollment moment), so there's no single shared due_date the way
    # Bill/ClassFee have one - the generated invoice's due_date is computed
    # as application_date + due_in_days instead.
    due_in_days = models.PositiveIntegerField(default=0)
    auto_apply_to_new_students = models.BooleanField(default=True)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_ACTIVE)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="created_one_time_billing_charges",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["tenant", "status"])]

    def __str__(self):
        return f"OneTimeBillingCharge({self.title} - {self.status})"


class StudentOneTimeChargeApplication(models.Model):
    """Records that `charge` has already been applied to `student` - the
    explicit "exactly once" guarantee the brief calls for, enforced at the
    database level so a duplicate scheduled-job run, a retried API request,
    or two concurrent requests can never double-charge a student no matter
    what the Python-level logic does."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    charge = models.ForeignKey(OneTimeBillingCharge, on_delete=models.CASCADE, related_name="applications")
    student = models.ForeignKey("users.StudentProfile", on_delete=models.CASCADE, related_name="one_time_charge_applications")
    school_fee = models.OneToOneField(
        "finance.SchoolFee", on_delete=models.SET_NULL, null=True, blank=True, related_name="one_time_charge_application",
    )
    applied_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="applied_one_time_charges",
        help_text="Null for the system's own auto-apply-on-enrollment; set for an admin's manual bulk-apply.",
    )
    applied_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["charge", "student"], name="unique_one_time_charge_application"),
        ]

    def __str__(self):
        return f"StudentOneTimeChargeApplication({self.student_id} -> {self.charge.title})"


class SmsBundle(models.Model):
    """Purchasable SMS credit package. Managed by SchoolDom staff, bought by schools."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=100)
    credits = models.PositiveIntegerField(help_text="Number of SMS credits (1 credit = 1 SMS, up to 160 chars).")
    bonus_credits = models.PositiveIntegerField(default=0)
    price = models.DecimalField(max_digits=10, decimal_places=2)
    currency = models.CharField(max_length=5, default="NGN")
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["sort_order", "credits"]

    def __str__(self):
        return f"SmsBundle({self.name}: {self.credits}+{self.bonus_credits} credits, {self.currency} {self.price})"


class SmsWallet(models.Model):
    """Per-school prepaid SMS credit balance. SchoolDom uses a single shared eBulkSMS
    account/API key; this wallet is what actually meters and caps each school's usage."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.OneToOneField(
        "core.SchoolTenant",
        on_delete=models.CASCADE,
        related_name="sms_wallet",
        null=True,
        blank=True,
    )
    balance = models.PositiveIntegerField(default=0)
    low_balance_threshold = models.PositiveIntegerField(default=50)
    is_locked = models.BooleanField(default=False, help_text="Kill switch - blocks all sends for this school.")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        code = self.tenant.schema_name if self.tenant else "public"
        return f"SmsWallet({code}: {self.balance})"


class SmsWalletTransaction(models.Model):
    """Immutable ledger for every SMS wallet balance movement. Every row records a unique
    reference and the balance before/after the movement - balances must never be mutated
    without a matching row here."""

    PURCHASE = "purchase"
    DEBIT = "debit"
    REFUND = "refund"
    ADMIN_CREDIT = "admin_credit"
    ADJUSTMENT = "adjustment"
    TYPE_CHOICES = [
        (PURCHASE, "Purchase"),
        (DEBIT, "Debit"),
        (REFUND, "Refund"),
        (ADMIN_CREDIT, "Admin Credit"),
        (ADJUSTMENT, "Adjustment"),
    ]
    STATUS_PENDING = "pending"
    STATUS_SUCCESS = "successful"
    STATUS_FAILED = "failed"
    STATUS_CANCELLED = "cancelled"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_SUCCESS, "Successful"),
        (STATUS_FAILED, "Failed"),
        (STATUS_CANCELLED, "Cancelled"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    wallet = models.ForeignKey(SmsWallet, on_delete=models.CASCADE, related_name="transactions")
    tx_type = models.CharField(max_length=20, choices=TYPE_CHOICES)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_SUCCESS)
    credits = models.IntegerField(help_text="Signed: positive for purchase/refund/admin_credit, negative for debit.")
    balance_before = models.PositiveIntegerField(null=True, blank=True)
    balance_after = models.PositiveIntegerField(null=True, blank=True)
    amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    reference = models.CharField(max_length=64, unique=True)
    bundle = models.ForeignKey(SmsBundle, on_delete=models.SET_NULL, null=True, blank=True, related_name="purchases")
    related_message_log = models.ForeignKey(
        "finance.SmsMessageLog",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="wallet_transactions",
    )
    narration = models.CharField(max_length=255, blank=True)
    provider = models.CharField(max_length=30, default="paystack")
    metadata = models.JSONField(default=dict, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="sms_wallet_transactions",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["wallet", "tx_type"], name="finance_smswtx_wt_idx"),
            models.Index(fields=["created_at"], name="finance_smswtx_ca_idx"),
        ]

    def __str__(self):
        return f"SmsWalletTransaction({self.tx_type}: {self.credits})"


class SmsMessageLog(models.Model):
    """Per-SMS delivery record - every message sent through the wallet-metered pipeline
    gets a row here, regardless of which part of the app triggered it."""

    ATTENDANCE = "attendance"
    FEE_REMINDER = "fee_reminder"
    RESULTS = "results"
    OTP = "otp"
    PARENT_ALERT = "parent_alert"
    TEACHER_NOTICE = "teacher_notice"
    BULK = "bulk"
    RECEIPT = "receipt"
    ACTIVITY = "activity"
    BIRTHDAY = "birthday"
    OTHER = "other"
    CATEGORY_CHOICES = [
        (ATTENDANCE, "Attendance"),
        (FEE_REMINDER, "Fee Reminder"),
        (RESULTS, "Results"),
        (OTP, "OTP"),
        (PARENT_ALERT, "Parent Alert"),
        (TEACHER_NOTICE, "Teacher Notice"),
        (BULK, "Bulk Message"),
        (RECEIPT, "Payment Receipt"),
        (ACTIVITY, "School Activity"),
        (BIRTHDAY, "Student Birthday"),
        (OTHER, "Other"),
    ]
    QUEUED = "queued"
    SENT = "sent"
    DELIVERED = "delivered"
    FAILED = "failed"
    REFUNDED = "refunded"
    DELIVERY_STATUS_CHOICES = [
        (QUEUED, "Queued"),
        (SENT, "Sent"),
        (DELIVERED, "Delivered"),
        (FAILED, "Failed"),
        (REFUNDED, "Refunded"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "core.SchoolTenant",
        on_delete=models.CASCADE,
        related_name="sms_message_logs",
        null=True,
        blank=True,
    )
    wallet = models.ForeignKey(SmsWallet, on_delete=models.CASCADE, related_name="message_logs")
    category = models.CharField(max_length=20, choices=CATEGORY_CHOICES, default=OTHER)
    recipient_phone = models.CharField(max_length=20)
    message = models.TextField()
    credits_charged = models.PositiveIntegerField(default=1)
    delivery_status = models.CharField(max_length=16, choices=DELIVERY_STATUS_CHOICES, default=QUEUED)
    provider_response = models.JSONField(default=dict, blank=True)
    provider_message_id = models.CharField(max_length=100, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    refunded_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="sms_message_logs",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["tenant", "created_at"], name="finance_smsmsg_tc_idx"),
            models.Index(fields=["wallet", "delivery_status"], name="finance_smsmsg_wds_idx"),
            models.Index(fields=["category"], name="finance_smsmsg_cat_idx"),
        ]

    def __str__(self):
        return f"SmsMessageLog({self.recipient_phone}: {self.delivery_status})"