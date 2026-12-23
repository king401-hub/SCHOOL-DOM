from datetime import date, timedelta
from decimal import Decimal
import io
import os
import uuid
from unittest.mock import Mock, patch

from django.core import mail
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.db import connection
from django.utils import timezone
from rest_framework.test import APIClient

from core.models import SchoolTenant
from academic.models import AcademicYear, Class, Term
from finance.models import (
    ActivationCreditPool,
    ActivationCreditTransaction,
    AdminWallet,
    BankPayment,
    Bill,
    BillItem,
    ClassFee,
    DocumentGenerationCreditTransaction,
    ExpenseRecord,
    FeeAllocation,
    FinanceLedgerLog,
    ParentVirtualAccount,
    PaymentReceiptLink,
    SchoolFee,
    SmsWalletTransaction,
    StudentPaymentReference,
    Transaction,
    Wallet,
)
from hr.models import PayrollRecord, StaffProfile
from finance.services import (
    ACTIVATION_CREDIT_PRICE,
    SMS_CHAR_LIMIT,
    InsufficientSmsCreditsError,
    SmsWalletLockedError,
    _sms_message_with_receipt_link,
    _sms_safe_text,
    activation_credit_bonus_for_purchase,
    adjust_sms_wallet,
    assign_monthly_activation_credits,
    include_student_in_activation_credits,
    update_student_activation_alerts,
    allocate_split_payment,
    apply_bank_payment_to_student,
    build_paystack_receipt_message,
    cancel_sms_wallet_purchase,
    charge_sms_wallet,
    complete_wallet_funding,
    credit_sms_wallet_from_purchase,
    mark_sms_wallet_purchase_failed,
    normalize_phone_number,
    provision_parent_dva,
    send_ebulksms,
    send_kudisms,
    credit_wallet,
    deduct_document_generation_credit,
    ensure_student_wallet,
    bulk_fee_paid_amounts,
    fee_paid_amount,
    generate_fee_insight_notifications,
    get_or_create_activation_credit_pool,
    get_or_create_sms_wallet,
    get_or_create_student_activation_credit,
    get_or_create_student_payment_reference,
    initialize_activation_credit_purchase,
    initialize_sms_credit_purchase,
    process_due_fees,
    process_virtual_account_payment,
    record_cash_payment,
    refund_sms_wallet,
    send_bulk_message_to_parents,
    send_parent_virtual_account_fee_reminder,
    build_payment_receipt_data,
    RECEIPT_AUTO_RETRY_DELAYS,
    SMS_RATE_LIMIT_RETRY_DELAYS,
    close_term_finance,
    deliver_payment_receipt,
    dispatch_payment_receipt_notifications,
    fee_outstanding_amount,
    fee_totals_by_student,
    send_payment_receipt_notifications,
    total_outstanding_for_fees,
    send_payment_receipt_sms,
    send_wallet_sms,
    sms_failure_reason,
    sync_bill_invoices,
    sync_class_fee_assignments,
    sync_student_class_fees,
    sync_tenant_class_fees,
    verify_activation_credit_purchase,
)
from finance.models import SmsMessageLog
from finance.tasks import MAX_RECEIPT_NOTIFICATION_ATTEMPTS, retry_failed_payment_receipts
from finance.queue_handlers import handle_wallet_withdrawal
from notifications.models import Notification
from request_queue.exceptions import RequestRejectedError, RetriableRequestError
from request_queue.models import QueuedRequest
from request_queue.services import enqueue_request
from tenants.models import Tenant
from users.models import ParentProfile, StudentProfile, User, generate_short_student_id, generate_short_teacher_id


class StudentFeeReferenceTests(TestCase):
    def setUp(self):
        self.school = SchoolTenant.objects.create(name="Fee School", schema_name="fee_school", is_active=True)
        self.user = User.objects.create_user(
            email="student.fee@school.edu",
            password="StudentPass123",
            first_name="Fee",
            last_name="Student",
            role="student",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        self.student = StudentProfile.objects.create(
            user=self.user,
            student_id="STU12345",
            admission_number="ADM-FEE-001",
            admission_date=timezone.localdate(),
            guardian_name="Guardian",
            guardian_relation="Parent",
        )

    def test_generated_student_id_is_short(self):
        student_id = generate_short_student_id("abcdef123456", self.school)
        self.assertEqual(len(student_id), 7)
        self.assertRegex(student_id, r"^STFS\d{3}$")

    def test_generated_teacher_id_is_short(self):
        teacher_id = generate_short_teacher_id("abcdef123456", self.school)
        self.assertEqual(len(teacher_id), 7)
        self.assertRegex(teacher_id, r"^TCFS\d{3}$")

    def test_fee_payment_reference_matches_student_id(self):
        reference = get_or_create_student_payment_reference(self.student)
        self.assertEqual(reference.code, "STU12345")

    def test_existing_fee_payment_reference_updates_to_student_id(self):
        reference = StudentPaymentReference.objects.create(
            student=self.student,
            tenant=self.school,
            code="SDFEESCHOOL12345",
        )
        updated = get_or_create_student_payment_reference(self.student)
        self.assertEqual(updated.id, reference.id)
        self.assertEqual(updated.code, "STU12345")


class ActivationCreditBonusTests(TestCase):
    def setUp(self):
        self.school = SchoolTenant.objects.create(name="Bonus School", schema_name="bonus_school", is_active=True)
        self.admin = User.objects.create_user(
            email="admin@bonus.test",
            password="AdminPass123",
            first_name="Bonus",
            last_name="Admin",
            role="school_admin",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )

    def test_bonus_is_ten_for_every_hundred_tokens(self):
        self.assertEqual(activation_credit_bonus_for_purchase(99), 0)
        self.assertEqual(activation_credit_bonus_for_purchase(100), 10)
        self.assertEqual(activation_credit_bonus_for_purchase(250), 20)

    @patch("finance.services.verify_flutterwave_transaction")
    def test_verified_purchase_credits_paid_tokens_plus_bonus(self, mock_verify):
        pool = get_or_create_activation_credit_pool(self.school)
        tx = ActivationCreditTransaction.objects.create(
            pool=pool,
            tx_type=ActivationCreditTransaction.PURCHASE,
            status=ActivationCreditTransaction.STATUS_PENDING,
            credits=100,
            price_per_credit=ACTIVATION_CREDIT_PRICE,
            amount=ACTIVATION_CREDIT_PRICE * 100,
            reference="CRPBONUS100",
            narration="Activation token purchase via Flutterwave",
            created_by=self.admin,
        )
        mock_verify.return_value = {"status": "successful", "amount": "20000.00"}

        verified_pool = verify_activation_credit_purchase(tx.reference, actor=self.admin)
        tx.refresh_from_db()

        self.assertEqual(verified_pool.balance, 110)

    @patch("finance.services.verify_paystack_transaction")
    def test_a_paystack_successful_status_also_credits_tokens(self, mock_verify):
        """Flutterwave's transaction-level status is "successful"; Paystack's
        is "success" (confirmed by this codebase's own webhook event name,
        charge.success, and credit_sms_wallet_from_purchase's working check).
        verify_activation_credit_purchase only checked "successful", so every
        real Paystack purchase through this function was permanently marked
        FAILED regardless of the real outcome - the school's money landed in
        Paystack, the tokens never arrived. This is that exact bug."""
        pool = get_or_create_activation_credit_pool(self.school)
        tx = ActivationCreditTransaction.objects.create(
            pool=pool,
            tx_type=ActivationCreditTransaction.PURCHASE,
            status=ActivationCreditTransaction.STATUS_PENDING,
            credits=100,
            price_per_credit=ACTIVATION_CREDIT_PRICE,
            amount=ACTIVATION_CREDIT_PRICE * 100,
            reference="CRPPAYSTACK100",
            narration="Activation token purchase via Paystack",
            provider="paystack",
            created_by=self.admin,
        )
        mock_verify.return_value = {"status": "success", "amount": str(ACTIVATION_CREDIT_PRICE * 100 * 100)}  # kobo

        verified_pool = verify_activation_credit_purchase(tx.reference, actor=self.admin)
        tx.refresh_from_db()

        self.assertEqual(tx.status, ActivationCreditTransaction.STATUS_SUCCESS)
        self.assertEqual(verified_pool.balance, 110)

    @patch("finance.services.verify_paystack_transaction")
    def test_a_genuinely_failed_paystack_payment_is_still_marked_failed(self, mock_verify):
        pool = get_or_create_activation_credit_pool(self.school)
        initial_balance = pool.balance
        tx = ActivationCreditTransaction.objects.create(
            pool=pool,
            tx_type=ActivationCreditTransaction.PURCHASE,
            status=ActivationCreditTransaction.STATUS_PENDING,
            credits=100,
            price_per_credit=ACTIVATION_CREDIT_PRICE,
            amount=ACTIVATION_CREDIT_PRICE * 100,
            reference="CRPPAYSTACKFAIL",
            narration="Activation token purchase via Paystack",
            provider="paystack",
            created_by=self.admin,
        )
        mock_verify.return_value = {"status": "failed", "amount": "0"}

        with self.assertRaises(ValueError):
            verify_activation_credit_purchase(tx.reference, actor=self.admin)
        tx.refresh_from_db()
        pool.refresh_from_db()

        self.assertEqual(tx.status, ActivationCreditTransaction.STATUS_FAILED)
        self.assertEqual(pool.balance, initial_balance)

    @override_settings(PAYMENT_PROVIDER="paystack", PAYSTACK_SECRET_KEY="sk_test_fake")
    @patch("finance.services.requests.post")
    def test_paystack_activation_credit_purchase_initializes_instead_of_raising(self, mock_post):
        """Regression: initialize_payment_transaction used to hard-raise for
        Paystack ("Use initialize_paystack_school_fee_payment..."), which is
        the school-fee split-payment function and wrong for a pure
        Schooldom-revenue purchase like activation tokens - this made buying
        tokens completely broken for any school on the Paystack provider."""
        def fake_paystack_initialize(url, json, headers, timeout):
            # Real Paystack echoes back whatever reference we send it.
            response = Mock()
            response.json.return_value = {
                "status": True,
                "data": {
                    "authorization_url": "https://checkout.paystack.com/abc123",
                    "access_code": "abc123",
                    "reference": json["reference"],
                },
            }
            return response

        mock_post.side_effect = fake_paystack_initialize

        result = initialize_activation_credit_purchase(self.school, 100, self.admin)

        self.assertEqual(result["provider"], "paystack")
        self.assertEqual(result["authorization_url"], "https://checkout.paystack.com/abc123")
        # Our own reference must be the one sent to Paystack (not omitted),
        # since verification later looks the transaction up by this exact
        # reference via verify_paystack_transaction.
        sent_payload = mock_post.call_args.kwargs["json"]
        self.assertEqual(sent_payload["reference"], result["reference"])

        tx = ActivationCreditTransaction.objects.get(reference=result["reference"])
        self.assertEqual(tx.provider, "paystack")
        self.assertEqual(tx.metadata.get("authorization_url"), "https://checkout.paystack.com/abc123")
        self.assertEqual(tx.credits, 100)
        self.assertEqual(tx.metadata["purchased_credits"], 100)
        self.assertEqual(tx.metadata["bonus_credits"], 10)
        self.assertEqual(tx.metadata["total_credits"], 110)

    def test_charge_success_webhook_for_an_activation_credit_purchase_credits_it_without_a_stray_transaction(self):
        """Paystack sends the same charge.success webhook for every purchase
        type on the account. Before this fix, a reference the generic
        webhook handler didn't recognize fell straight through to the
        "unknown reference" branch and created a permanently
        ALLOCATION_PENDING finance.Transaction for money that the
        browser-triggered verify call had already (or was about to) credit
        correctly - a stray row that looked exactly like a genuinely stuck
        payment to anyone reconciling the ledger later."""
        from finance.services import process_paystack_webhook

        pool = get_or_create_activation_credit_pool(self.school)
        tx = ActivationCreditTransaction.objects.create(
            pool=pool,
            tx_type=ActivationCreditTransaction.PURCHASE,
            status=ActivationCreditTransaction.STATUS_PENDING,
            credits=100,
            price_per_credit=ACTIVATION_CREDIT_PRICE,
            amount=ACTIVATION_CREDIT_PRICE * 100,
            reference="CRPWEBHOOK100",
            narration="Activation token purchase via Paystack",
            provider="paystack",
            created_by=self.admin,
        )
        webhook_payload = {
            "event": "charge.success",
            "data": {
                "reference": tx.reference,
                "channel": "card",
                "status": "success",
                "amount": str(tx.amount * 100),  # kobo
                "metadata": {"purpose": "activation_tokens"},
            },
        }

        result = process_paystack_webhook(webhook_payload)

        self.assertEqual(result["status"], "success")
        tx.refresh_from_db()
        pool.refresh_from_db()
        self.assertEqual(tx.status, ActivationCreditTransaction.STATUS_SUCCESS)
        self.assertEqual(pool.balance, 110)
        self.assertFalse(Transaction.objects.filter(paystack_ref=tx.reference).exists())

    def test_charge_success_webhook_for_an_unknown_crp_reference_is_ignored_not_fatal(self):
        from finance.services import process_paystack_webhook

        webhook_payload = {
            "event": "charge.success",
            "data": {
                "reference": "CRPNOTREAL00000",
                "channel": "card",
                "status": "success",
                "amount": "1000",
                "metadata": {"purpose": "activation_tokens"},
            },
        }

        result = process_paystack_webhook(webhook_payload)

        self.assertEqual(result["status"], "ignored")
        self.assertFalse(Transaction.objects.filter(paystack_ref="CRPNOTREAL00000").exists())


class ActivationCreditExclusionTests(TestCase):
    """A student with no login credit and no activity gets auto-excluded
    from token assignment after 15 days inactive (see
    update_student_activation_alerts). Before include_student_in_activation_credits
    existed, there was no way back in: assign_monthly_activation_credits
    refuses an excluded student outright (finance/services.py:3952-3953), and
    the only code path that clears the flag requires an already-active login
    credit, which can never happen while assignment is blocked - a dead end."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(
            name="Exclusion School", schema_name="exclusion_school", is_active=True,
        )
        self.admin = User.objects.create_user(
            email="admin@exclusion.test", password="AdminPass123", role="school_admin",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.student_user = User.objects.create_user(
            email="student@exclusion.test", password="StudentPass123", role="student",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.profile = StudentProfile.objects.create(
            user=self.student_user, student_id="STU-EXCL-1", admission_number="ADM-EXCL-1",
            admission_date=timezone.now().date(), guardian_name="Guardian", guardian_relation="Parent",
        )
        self.credit = get_or_create_student_activation_credit(self.profile)
        self.credit.inactive_since = timezone.localdate() - timedelta(days=20)
        self.credit.save(update_fields=["inactive_since"])
        update_student_activation_alerts(self.school)
        self.credit.refresh_from_db()
        self.assertTrue(self.credit.is_excluded_from_auto_deductions)

        pool = get_or_create_activation_credit_pool(self.school)
        pool.balance = 10
        pool.save(update_fields=["balance"])

    def test_assigning_a_token_to_an_excluded_student_is_refused(self):
        with self.assertRaises(ValueError):
            assign_monthly_activation_credits(
                self.school, scope="student", student_id=str(self.profile.id), actor=self.admin,
            )

    def test_include_student_clears_the_exclusion(self):
        included_credit = include_student_in_activation_credits(self.school, str(self.profile.id), actor=self.admin)
        self.assertFalse(included_credit.is_excluded_from_auto_deductions)
        self.assertIsNone(included_credit.inactive_since)
        self.assertIsNone(included_credit.inactive_flagged_at)

    def test_included_student_can_then_be_assigned_a_token(self):
        include_student_in_activation_credits(self.school, str(self.profile.id), actor=self.admin)
        result = assign_monthly_activation_credits(
            self.school, scope="student", student_id=str(self.profile.id), actor=self.admin,
        )
        self.assertEqual(result["assigned"], 1)

    def test_including_a_student_who_is_not_excluded_raises(self):
        include_student_in_activation_credits(self.school, str(self.profile.id), actor=self.admin)
        with self.assertRaises(ValueError):
            include_student_in_activation_credits(self.school, str(self.profile.id), actor=self.admin)

    def test_including_an_unknown_student_raises(self):
        with self.assertRaises(ValueError):
            include_student_in_activation_credits(self.school, str(uuid.uuid4()), actor=self.admin)

    def test_including_a_student_from_another_school_raises(self):
        other_school = SchoolTenant.objects.create(name="Other Excl School", schema_name="other_excl_school")
        with self.assertRaises(ValueError):
            include_student_in_activation_credits(other_school, str(self.profile.id), actor=self.admin)

    def test_admin_endpoint_includes_the_student_back(self):
        client = APIClient()
        client.force_authenticate(user=self.admin)
        response = client.post(
            "/api/finance/admin/activation-credits/include/", {"student_id": str(self.profile.id)}, format="json",
        )
        self.assertEqual(response.status_code, 200, getattr(response, "data", response))
        self.credit.refresh_from_db()
        self.assertFalse(self.credit.is_excluded_from_auto_deductions)

    def test_admin_endpoint_rejects_an_already_included_student(self):
        include_student_in_activation_credits(self.school, str(self.profile.id), actor=self.admin)
        client = APIClient()
        client.force_authenticate(user=self.admin)
        response = client.post(
            "/api/finance/admin/activation-credits/include/", {"student_id": str(self.profile.id)}, format="json",
        )
        self.assertEqual(response.status_code, 400)

    def test_a_teacher_cannot_use_the_include_endpoint(self):
        teacher = User.objects.create_user(
            email="teacher@exclusion.test", password="TeacherPass123", role="teacher",
            tenant=self.school, is_active=True, is_verified=True,
        )
        client = APIClient()
        client.force_authenticate(user=teacher)
        response = client.post(
            "/api/finance/admin/activation-credits/include/", {"student_id": str(self.profile.id)}, format="json",
        )
        self.assertEqual(response.status_code, 403)


class SchoolGatePaymentVerificationTests(TestCase):
    """Same bug as verify_activation_credit_purchase/complete_wallet_funding:
    Flutterwave's transaction-level status is "successful", Paystack's is
    "success" - checking only "successful" meant a real Paystack-routed
    SchoolGate device/termly payment here was permanently marked FAILED,
    money received, nothing activated, regardless of the real outcome."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(name="Gate School", schema_name="gate_school", is_active=True)
        self.admin = User.objects.create_user(
            email="admin@gate.test", password="AdminPass123", role="school_admin",
            tenant=self.school, is_active=True, is_verified=True,
        )

    def _payment(self, reference):
        from core.schoolgate import SchoolGatePayment

        return SchoolGatePayment.objects.create(
            tenant=self.school, payment_type=SchoolGatePayment.TYPE_DEVICE,
            amount=Decimal("15000.00"), reference=reference,
            status=SchoolGatePayment.STATUS_PENDING,
        )

    @patch("finance.services.verify_paystack_transaction")
    def test_a_paystack_success_status_marks_the_payment_successful(self, mock_verify):
        from core.schoolgate import SchoolGatePayment
        from finance.services import verify_schoolgate_payment

        payment = self._payment("GATEPAYSTACK001")
        mock_verify.return_value = {"status": "success", "amount": "15000.00"}

        verify_schoolgate_payment(payment.reference, actor=self.admin)
        payment.refresh_from_db()

        self.assertEqual(payment.status, SchoolGatePayment.STATUS_SUCCESSFUL)

    @patch("finance.services.verify_paystack_transaction")
    def test_a_genuinely_failed_paystack_payment_stays_failed(self, mock_verify):
        from core.schoolgate import SchoolGatePayment
        from finance.services import verify_schoolgate_payment

        payment = self._payment("GATEPAYSTACKFAIL")
        mock_verify.return_value = {"status": "abandoned", "amount": "0"}

        with self.assertRaises(ValueError):
            verify_schoolgate_payment(payment.reference, actor=self.admin)
        payment.refresh_from_db()

        self.assertEqual(payment.status, SchoolGatePayment.STATUS_FAILED)


class FinanceSnapshotDoesNotAutoSpendTokensTests(TestCase):
    """A newly-created student is immediately "eligible" for monthly
    auto-assignment. _admin_finance_snapshot used to also run that
    auto-assignment as a side effect of a plain GET, so simply loading the
    Finance page (or the Expense Tracker, which shares the same snapshot
    helper) right after adding a student would silently spend a token on
    them before anyone clicked "Assign tokens". Auto-assignment must now
    only happen via the explicit "Run auto assign" action or the scheduled
    Celery task - never as a side effect of viewing a page."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(name="Snapshot School", schema_name="snapshot_school", is_active=True)
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        self.admin = User.objects.create_user(
            email="admin@snapshot.test", password="AdminPass123", role="school_admin",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.school_class = Class.objects.create(tenant=self.legacy_tenant, name="Basic 1", section="A")
        self.student_user = User.objects.create_user(
            email="newstudent@snapshot.test", password="StudentPass123", role="student",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.student = StudentProfile.objects.create(
            user=self.student_user, student_id="SNAP001", admission_number="ADM-SNAP-001",
            admission_date=timezone.localdate(), guardian_name="Guardian", guardian_relation="Parent",
            current_class=self.school_class,
        )
        pool = get_or_create_activation_credit_pool(self.school)
        pool.balance = 10
        pool.auto_assign_enabled = True
        pool.auto_assign_scope = "all"
        pool.save(update_fields=["balance", "auto_assign_enabled", "auto_assign_scope"])
        self.client = APIClient()
        self.client.force_authenticate(user=self.admin)

    def test_loading_finance_overview_does_not_spend_a_token(self):
        response = self.client.get("/api/finance/admin/overview/")
        self.assertEqual(response.status_code, 200)

        pool = get_or_create_activation_credit_pool(self.school)
        self.assertEqual(pool.balance, 10)
        credit = get_or_create_student_activation_credit(self.student)
        self.assertFalse(credit.has_login_credit)

    def test_loading_expense_tracker_does_not_spend_a_token(self):
        response = self.client.get("/api/finance/admin/expenses/")
        self.assertEqual(response.status_code, 200)

        pool = get_or_create_activation_credit_pool(self.school)
        self.assertEqual(pool.balance, 10)

    def test_explicit_run_auto_assign_still_spends_a_token(self):
        response = self.client.post("/api/finance/admin/activation-credits/run-auto/")
        self.assertEqual(response.status_code, 200)

        pool = get_or_create_activation_credit_pool(self.school)
        self.assertEqual(pool.balance, 9)
        credit = get_or_create_student_activation_credit(self.student)
        self.assertTrue(credit.has_login_credit)


class AdminFinanceSnapshotGoldenValuesTests(TestCase):
    """Ground-truth values for _admin_finance_snapshot, captured against the
    unbatched implementation. This locks in exact numbers across all three
    fee_paid_amount sources (wallet debit, bank credit, split-payment
    FeeAllocation) so a later performance refactor of the snapshot can be
    proven to produce byte-identical output."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(name="Batch School", schema_name="batch_school", is_active=True)
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        self.admin = User.objects.create_user(
            email="admin@batch.test", password="AdminPass123", role="school_admin",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.basic1 = Class.objects.create(tenant=self.legacy_tenant, name="Basic 1", section="A")
        self.basic2 = Class.objects.create(tenant=self.legacy_tenant, name="Basic 2", section="A")

        ClassFee.objects.create(
            school_class=self.basic1, title="Term Fee", amount=Decimal("20000.00"),
            due_date=timezone.localdate(), is_active=True, created_by=self.admin,
        )
        ClassFee.objects.create(
            school_class=self.basic2, title="Term Fee", amount=Decimal("15000.00"),
            due_date=timezone.localdate(), is_active=True, created_by=self.admin,
        )
        # Inactive class fee - must never be synced/counted.
        ClassFee.objects.create(
            school_class=self.basic1, title="Old Fee", amount=Decimal("99999.00"),
            due_date=timezone.localdate(), is_active=False, created_by=self.admin,
        )

        def make_student(email, code, admission, school_class):
            user = User.objects.create_user(
                email=email, password="StudentPass123", first_name="Stu", last_name=code,
                role="student", tenant=self.school, is_active=True, is_verified=True,
            )
            return StudentProfile.objects.create(
                user=user, student_id=code, admission_number=admission,
                admission_date=timezone.localdate(), guardian_name="Guardian",
                guardian_relation="Parent", current_class=school_class,
            )

        self.student_wallet = make_student("wallet@batch.test", "BW001", "ADM-BW-001", self.basic1)
        self.student_bank = make_student("bank@batch.test", "BB001", "ADM-BB-001", self.basic1)
        self.student_split = make_student("split@batch.test", "BS001", "ADM-BS-001", self.basic2)

        self.client = APIClient()
        self.client.force_authenticate(user=self.admin)

        # Generate the class fees for all three students first (mirrors what
        # sync_tenant_class_fees does on every GET in production).
        sync_tenant_class_fees(self.school, actor=self.admin)
        self.fee_wallet = SchoolFee.objects.get(student=self.student_wallet)
        self.fee_bank = SchoolFee.objects.get(student=self.student_bank)
        self.fee_split = SchoolFee.objects.get(student=self.student_split)

        # Wallet debit: fully pays the Basic 1 fee via auto-deduction.
        wallet = ensure_student_wallet(self.student_wallet.user)
        credit_wallet(wallet, Decimal("20000.00"), Transaction.ADJUSTMENT_CREDIT, "TOPUP-BW-001", "Test top-up")
        process_due_fees(self.student_wallet, actor=self.admin, due_only=False)

        # Bank credit: partially pays the Basic 1 fee via a matched transfer.
        reference = get_or_create_student_payment_reference(self.student_bank)
        payment = BankPayment.objects.create(
            tenant=self.school, student=self.student_bank, payment_reference=reference,
            amount=Decimal("12000.00"), currency="NGN", narration="Test bank transfer",
            bank_reference="BANKREF-BB-001", status=BankPayment.STATUS_PENDING,
            unapplied_amount=Decimal("12000.00"),
        )
        apply_bank_payment_to_student(payment, self.student_bank, actor=self.admin)

        # Split payment: fully pays the Basic 2 fee via a Paystack DVA.
        self.parent_user = User.objects.create_user(
            email="parent@batch.test", password="ParentPass123", role="parent",
            tenant=self.school, is_active=True, is_verified=True,
        )
        parent_profile = ParentProfile.objects.create(user=self.parent_user)
        parent_profile.children.add(self.student_split)
        vac = ParentVirtualAccount.objects.create(
            parent=self.parent_user, tenant=self.school,
            account_number="9990001111", bank_name="Test Bank", account_name="Parent User",
        )
        process_virtual_account_payment(
            tenant=self.school, account_number=vac.account_number,
            amount_naira=Decimal("15000.00"), paystack_reference="DVA-BATCH-001",
        )

    def test_golden_values_for_wallet_bank_and_split_payments(self):
        response = self.client.get("/api/finance/admin/overview/")
        self.assertEqual(response.status_code, 200)
        data = response.data

        self.assertEqual(data["expected_fee_amount"], Decimal("55000.00"))
        self.assertEqual(data["amount_received"], Decimal("47000.00"))
        self.assertEqual(data["outstanding_balance"], Decimal("8000.00"))
        self.assertEqual(data["pending_payments"], 1)
        self.assertEqual(data["debtors_count"], 1)

        rows_by_student = {row["id"]: row for row in data["student_payment_rows"]}
        wallet_row = rows_by_student[str(self.student_wallet.id)]
        self.assertEqual(wallet_row["payment_status"], "paid")
        self.assertEqual(wallet_row["expected_amount"], Decimal("20000.00"))
        self.assertEqual(wallet_row["amount_paid"], Decimal("20000.00"))
        self.assertEqual(wallet_row["remaining_balance"], Decimal("0.00"))

        bank_row = rows_by_student[str(self.student_bank.id)]
        self.assertEqual(bank_row["payment_status"], "partial")
        self.assertEqual(bank_row["expected_amount"], Decimal("20000.00"))
        self.assertEqual(bank_row["amount_paid"], Decimal("12000.00"))
        self.assertEqual(bank_row["remaining_balance"], Decimal("8000.00"))

        split_row = rows_by_student[str(self.student_split.id)]
        self.assertEqual(split_row["payment_status"], "paid")
        self.assertEqual(split_row["expected_amount"], Decimal("15000.00"))
        self.assertEqual(split_row["amount_paid"], Decimal("15000.00"))
        self.assertEqual(split_row["remaining_balance"], Decimal("0.00"))

        class_fee_rows_by_class = {row["school_class"]: row for row in data["class_fee_rows"]}
        basic1_row = class_fee_rows_by_class[self.basic1.id]
        self.assertEqual(basic1_row["student_count"], 2)
        self.assertEqual(basic1_row["expected_amount"], Decimal("40000.00"))
        self.assertEqual(basic1_row["amount_received"], Decimal("32000.00"))
        basic2_row = class_fee_rows_by_class[self.basic2.id]
        self.assertEqual(basic2_row["student_count"], 1)
        self.assertEqual(basic2_row["expected_amount"], Decimal("15000.00"))
        self.assertEqual(basic2_row["amount_received"], Decimal("15000.00"))

        # The inactive "Old Fee" class fee must never appear.
        self.assertNotIn("Old Fee", [row["title"] for row in data["class_fee_rows"]])

        fee_rows_by_id = {row["id"]: row for row in data["student_fee_rows"]}
        self.assertEqual(fee_rows_by_id[str(self.fee_wallet.id)]["payment_status"], "paid")
        self.assertEqual(fee_rows_by_id[str(self.fee_bank.id)]["payment_status"], "partial")
        self.assertEqual(fee_rows_by_id[str(self.fee_split.id)]["payment_status"], "paid")

        summary = data["activation_credit_summary"]
        self.assertEqual(summary["active_students"], 0)
        self.assertEqual(summary["inactive_students"], 3)
        self.assertEqual(summary["eligible_all"], 3)


class AdminStudentStatementTests(TestCase):
    """GET admin/students/<id>/statement/ - one student's own fee + payment
    history, independent of admin_overview's tenant-wide, 100-row-capped
    feeds. Fixture mirrors AdminFinanceSnapshotGoldenValuesTests (one
    student per payment path: wallet, bank, split) so the same golden
    numbers can be asserted per-student instead of tenant-wide."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(name="Statement School", schema_name="statement_school", is_active=True)
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        self.admin = User.objects.create_user(
            email="admin@statement.test", password="AdminPass123", role="school_admin",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.basic1 = Class.objects.create(tenant=self.legacy_tenant, name="Basic 1", section="A")

        ClassFee.objects.create(
            school_class=self.basic1, title="Term Fee", amount=Decimal("20000.00"),
            due_date=timezone.localdate(), is_active=True, created_by=self.admin,
        )

        def make_student(email, code, admission):
            user = User.objects.create_user(
                email=email, password="StudentPass123", first_name="Stu", last_name=code,
                role="student", tenant=self.school, is_active=True, is_verified=True,
            )
            return StudentProfile.objects.create(
                user=user, student_id=code, admission_number=admission,
                admission_date=timezone.localdate(), guardian_name="Guardian",
                guardian_relation="Parent", current_class=self.basic1,
            )

        self.student_wallet = make_student("wallet@statement.test", "SW001", "ADM-SW-001")
        self.student_bank = make_student("bank@statement.test", "SB001", "ADM-SB-001")
        self.other_tenant_student = make_student("other@statement.test", "SX001", "ADM-SX-001")

        self.client = APIClient()
        self.client.force_authenticate(user=self.admin)

        sync_tenant_class_fees(self.school, actor=self.admin)
        self.fee_wallet = SchoolFee.objects.get(student=self.student_wallet)
        self.fee_bank = SchoolFee.objects.get(student=self.student_bank)

        wallet = ensure_student_wallet(self.student_wallet.user)
        credit_wallet(wallet, Decimal("20000.00"), Transaction.ADJUSTMENT_CREDIT, "TOPUP-SW-001", "Test top-up")
        process_due_fees(self.student_wallet, actor=self.admin, due_only=False)

        reference = get_or_create_student_payment_reference(self.student_bank)
        payment = BankPayment.objects.create(
            tenant=self.school, student=self.student_bank, payment_reference=reference,
            amount=Decimal("12000.00"), currency="NGN", narration="Test bank transfer",
            bank_reference="BANKREF-SB-001", status=BankPayment.STATUS_PENDING,
            unapplied_amount=Decimal("12000.00"),
        )
        apply_bank_payment_to_student(payment, self.student_bank, actor=self.admin)

        # A different school entirely - proves tenant scoping, not just a
        # different student.
        self.other_school = SchoolTenant.objects.create(name="Other School", schema_name="statement_other_school", is_active=True)
        self.other_tenant_student.user.tenant = self.other_school
        self.other_tenant_student.user.save(update_fields=["tenant"])

    def test_statement_for_a_wallet_paid_student(self):
        response = self.client.get(f"/api/finance/admin/students/{self.student_wallet.id}/statement/")
        self.assertEqual(response.status_code, 200)
        data = response.data

        self.assertEqual(data["student"]["id"], str(self.student_wallet.id))
        self.assertEqual(len(data["fees"]), 1)
        self.assertEqual(data["fees"][0]["id"], str(self.fee_wallet.id))
        self.assertEqual(data["totals"]["total_billed"], Decimal("20000.00"))
        self.assertEqual(data["totals"]["total_paid"], Decimal("20000.00"))
        self.assertEqual(data["totals"]["balance"], Decimal("0.00"))
        self.assertEqual(len(data["bank_payments"]), 0)
        self.assertEqual(len(data["online_payments"]), 1)
        self.assertEqual(data["online_payments"][0]["source"], "wallet")
        self.assertEqual(data["online_payments"][0]["amount"], Decimal("20000.00"))

    def test_statement_for_a_bank_paid_student(self):
        response = self.client.get(f"/api/finance/admin/students/{self.student_bank.id}/statement/")
        self.assertEqual(response.status_code, 200)
        data = response.data

        self.assertEqual(data["totals"]["total_billed"], Decimal("20000.00"))
        self.assertEqual(data["totals"]["total_paid"], Decimal("12000.00"))
        self.assertEqual(data["totals"]["balance"], Decimal("8000.00"))
        self.assertEqual(len(data["bank_payments"]), 1)
        self.assertEqual(Decimal(data["bank_payments"][0]["amount"]), Decimal("12000.00"))
        self.assertEqual(len(data["online_payments"]), 0)

    def test_a_date_range_excludes_a_fee_due_outside_it(self):
        far_future = timezone.localdate().replace(year=timezone.localdate().year + 1)
        response = self.client.get(
            f"/api/finance/admin/students/{self.student_wallet.id}/statement/",
            {"from": far_future.isoformat(), "to": far_future.isoformat()},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["fees"], [])
        # The payment itself was made today, outside the requested range -
        # must not show up either.
        self.assertEqual(response.data["online_payments"], [])

    def test_a_student_from_a_different_school_is_not_found(self):
        response = self.client.get(f"/api/finance/admin/students/{self.other_tenant_student.id}/statement/")
        self.assertEqual(response.status_code, 404)

    def test_a_non_finance_role_is_forbidden(self):
        teacher = User.objects.create_user(
            email="teacher@statement.test", password="TeacherPass123", role="teacher",
            tenant=self.school, is_active=True, is_verified=True,
        )
        client = APIClient()
        client.force_authenticate(user=teacher)

        response = client.get(f"/api/finance/admin/students/{self.student_wallet.id}/statement/")
        self.assertEqual(response.status_code, 403)


class AdminFinanceSnapshotProtectionTests(TestCase):
    """A customized or already-paid SchoolFee must never be silently
    overwritten by the background class-fee sync that runs on every GET."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(name="Protect School", schema_name="protect_school", is_active=True)
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        self.admin = User.objects.create_user(
            email="admin@protect.test", password="AdminPass123", role="school_admin",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.school_class = Class.objects.create(tenant=self.legacy_tenant, name="Basic 1", section="A")
        self.class_fee = ClassFee.objects.create(
            school_class=self.school_class, title="Term Fee", amount=Decimal("20000.00"),
            due_date=timezone.localdate(), is_active=True, created_by=self.admin,
        )

        def make_student(email, code):
            user = User.objects.create_user(
                email=email, password="StudentPass123", role="student",
                tenant=self.school, is_active=True, is_verified=True,
            )
            return StudentProfile.objects.create(
                user=user, student_id=code, admission_number=f"ADM-{code}",
                admission_date=timezone.localdate(), guardian_name="Guardian",
                guardian_relation="Parent", current_class=self.school_class,
            )

        self.customized_student = make_student("customized@protect.test", "PC001")
        self.paid_student = make_student("paid@protect.test", "PP001")

        # StudentProfile creation already auto-generates a matching SchoolFee
        # via the sync_class_fees_after_student_save signal (finance/signals.py)
        # - mutate those into the customized/paid states under test rather than
        # creating a second row for the same (student, class_fee) pair, which
        # would trip SchoolFee.MultipleObjectsReturned once the endpoint's own
        # sync runs get_or_create(student=..., class_fee=...).
        self.customized_fee = SchoolFee.objects.get(student=self.customized_student, class_fee=self.class_fee)
        self.customized_fee.title = "Discounted Term Fee"
        self.customized_fee.amount = Decimal("5000.00")
        self.customized_fee.is_customized = True
        self.customized_fee.save(update_fields=["title", "amount", "is_customized", "updated_at"])

        self.paid_fee = SchoolFee.objects.get(student=self.paid_student, class_fee=self.class_fee)
        self.paid_fee.status = SchoolFee.STATUS_PAID
        self.paid_fee.save(update_fields=["status", "updated_at"])

        self.client = APIClient()
        self.client.force_authenticate(user=self.admin)

    def test_customized_fee_is_never_overwritten_by_sync(self):
        response = self.client.get("/api/finance/admin/overview/")
        self.assertEqual(response.status_code, 200)

        self.customized_fee.refresh_from_db()
        self.assertEqual(self.customized_fee.title, "Discounted Term Fee")
        self.assertEqual(self.customized_fee.amount, Decimal("5000.00"))
        self.assertTrue(self.customized_fee.is_customized)

    def test_paid_fee_is_never_overwritten_by_sync(self):
        response = self.client.get("/api/finance/admin/overview/")
        self.assertEqual(response.status_code, 200)

        self.paid_fee.refresh_from_db()
        self.assertEqual(self.paid_fee.status, SchoolFee.STATUS_PAID)
        self.assertEqual(self.paid_fee.amount, Decimal("20000.00"))
        # fee_paid_amount falls back to fee.amount for a PAID fee with no
        # ledger-backed payment behind it - must still report as fully paid.
        self.assertEqual(fee_paid_amount(self.paid_fee), Decimal("20000.00"))


class AdminFinanceSnapshotQueryScalingTests(TestCase):
    """Proves the N+1 fix: the number of DB queries the Finance/Expense
    Tracker snapshot makes must not scale linearly with student count. This
    is what actually caused the production outage - a tenant with enough
    students made this endpoint slow enough to exceed gunicorn's worker
    timeout, starving every other request on the platform."""

    def _build_tenant(self, schema_name, student_count):
        school = SchoolTenant.objects.create(name=schema_name, schema_name=schema_name, is_active=True)
        legacy_tenant = Tenant.objects.create(name=school.name, slug=school.schema_name)
        admin = User.objects.create_user(
            email=f"admin@{schema_name}.test", password="AdminPass123", role="school_admin",
            tenant=school, is_active=True, is_verified=True,
        )
        school_class = Class.objects.create(tenant=legacy_tenant, name="Basic 1", section="A")
        ClassFee.objects.create(
            school_class=school_class, title="Term Fee", amount=Decimal("10000.00"),
            due_date=timezone.localdate(), is_active=True, created_by=admin,
        )
        for index in range(student_count):
            user = User.objects.create_user(
                email=f"student{index}@{schema_name}.test", password="StudentPass123",
                role="student", tenant=school, is_active=True, is_verified=True,
            )
            StudentProfile.objects.create(
                user=user, student_id=f"{schema_name.upper()}{index:04d}",
                admission_number=f"ADM-{schema_name}-{index}", admission_date=timezone.localdate(),
                guardian_name="Guardian", guardian_relation="Parent", current_class=school_class,
            )
        client = APIClient()
        client.force_authenticate(user=admin)
        return client

    def test_query_count_does_not_scale_linearly_with_student_count(self):
        small_client = self._build_tenant("scale_small", 3)
        large_client = self._build_tenant("scale_large", 30)

        # Warm both up first so the comparison reflects steady-state polling
        # (the realistic production scenario - a page loaded repeatedly),
        # not first-ever-load fee generation.
        small_client.get("/api/finance/admin/overview/")
        large_client.get("/api/finance/admin/overview/")

        with CaptureQueriesContext(connection) as small_queries:
            response = small_client.get("/api/finance/admin/overview/")
        self.assertEqual(response.status_code, 200)

        with CaptureQueriesContext(connection) as large_queries:
            response = large_client.get("/api/finance/admin/overview/")
        self.assertEqual(response.status_code, 200)

        # 10x the students must not mean anywhere near 10x the queries - the
        # old unbatched implementation scaled almost linearly with student
        # count; the batched version should add only a small constant number
        # of extra queries regardless of how many students there are.
        self.assertLess(
            len(large_queries),
            len(small_queries) * 3,
            f"Query count scaled with student count: {len(small_queries)} queries for 3 students, "
            f"{len(large_queries)} queries for 30 students.",
        )


class AdminFinanceSnapshotGuardedWriteTests(TestCase):
    """A student whose activation-credit state doesn't need any change must
    not be written to on every request - this used to unconditionally
    UPDATE every non-activated student's StudentActivationCredit row on
    every single Finance/Expense Tracker page load."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(name="Guard School", schema_name="guard_school", is_active=True)
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        self.admin = User.objects.create_user(
            email="admin@guard.test", password="AdminPass123", role="school_admin",
            tenant=self.school, is_active=True, is_verified=True,
        )
        school_class = Class.objects.create(tenant=self.legacy_tenant, name="Basic 1", section="A")
        student_user = User.objects.create_user(
            email="student@guard.test", password="StudentPass123", role="student",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.student = StudentProfile.objects.create(
            user=student_user, student_id="GD001", admission_number="ADM-GD-001",
            admission_date=timezone.localdate(), guardian_name="Guardian", guardian_relation="Parent",
            current_class=school_class,
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.admin)

    def test_second_request_does_not_rewrite_unchanged_activation_credit(self):
        # First request establishes inactive_since - a real, one-time change.
        response = self.client.get("/api/finance/admin/overview/")
        self.assertEqual(response.status_code, 200)
        credit = get_or_create_student_activation_credit(self.student)
        first_updated_at = credit.updated_at
        self.assertIsNotNone(credit.inactive_since)

        response = self.client.get("/api/finance/admin/overview/")
        self.assertEqual(response.status_code, 200)
        credit.refresh_from_db()
        self.assertEqual(credit.updated_at, first_updated_at)


class FlutterwaveSchoolFeeSettlementTests(TestCase):
    def setUp(self):
        self.school = SchoolTenant.objects.create(name="Settlement School", schema_name="settlement_school", is_active=True)
        self.student_user = User.objects.create_user(
            email="student@settlement.test",
            password="StudentPass123",
            first_name="Settle",
            last_name="Student",
            role="student",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        self.student = StudentProfile.objects.create(
            user=self.student_user,
            student_id="STSET01",
            admission_number="ADM-SET-001",
            admission_date=timezone.localdate(),
            guardian_name="Guardian",
            guardian_relation="Parent",
        )
        self.admin_wallet = AdminWallet.objects.create(
            tenant=self.school,
            bank_account_name="Settlement School",
            bank_account_number="0123456789",
            bank_code="044",
        )

    # PAYMENT_PROVIDER is pinned: it comes from the environment (.env), and
    # this test exercises the Flutterwave transfer path specifically.
    @override_settings(PAYMENT_PROVIDER="flutterwave", FLUTTERWAVE_SECRET_KEY="flw-secret", FLUTTERWAVE_AUTO_SETTLE_SCHOOL_FEES=True)
    @patch("finance.services.requests.post")
    @patch("finance.services.verify_flutterwave_transaction")
    def test_verified_student_payment_transfers_to_admin_saved_account(self, mock_verify, mock_post):
        wallet = ensure_student_wallet(self.student_user)
        tx = Transaction.objects.create(
            wallet=wallet,
            amount=Decimal("1500.00"),
            tx_type=Transaction.FUNDING,
            status=Transaction.STATUS_PENDING,
            reference="PAYSETTLEMENT001",
            narration="School fee payment via Flutterwave",
            created_by=self.student_user,
        )
        mock_verify.return_value = {"status": "successful", "amount": "1500.00"}
        mock_post.return_value.json.return_value = {"status": "success", "data": {"id": 12345}}

        complete_wallet_funding(tx.reference, actor=self.student_user)

        tx.refresh_from_db()
        self.admin_wallet.refresh_from_db()
        withdrawal = Transaction.objects.get(
            admin_wallet=self.admin_wallet,
            tx_type=Transaction.WITHDRAWAL,
            metadata__bank__account_number="0123456789",
        )
        transfer_payload = mock_post.call_args.kwargs["json"]

        self.assertEqual(tx.status, Transaction.STATUS_SUCCESS)
        self.assertEqual(tx.metadata["admin_bank_settlement"]["status"], Transaction.STATUS_SUCCESS)
        self.assertEqual(withdrawal.amount, Decimal("1500.00"))
        self.assertEqual(withdrawal.status, Transaction.STATUS_SUCCESS)
        self.assertEqual(self.admin_wallet.balance, Decimal("0.00"))
        self.assertEqual(transfer_payload["account_bank"], "044")
        self.assertEqual(transfer_payload["account_number"], "0123456789")


class DocumentGenerationCreditTests(TestCase):
    def setUp(self):
        self.school = SchoolTenant.objects.create(name="Document School", schema_name="document_school", is_active=True)
        self.admin = User.objects.create_user(
            email="admin@documents.test",
            password="AdminPass123",
            first_name="Document",
            last_name="Admin",
            role="school_admin",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        self.student_user = User.objects.create_user(
            email="student@documents.test",
            password="StudentPass123",
            first_name="Document",
            last_name="Student",
            role="student",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        self.student = StudentProfile.objects.create(
            user=self.student_user,
            student_id="STDOC01",
            admission_number="ADM-DOC-001",
            admission_date=timezone.localdate(),
            guardian_name="Guardian",
            guardian_relation="Parent",
        )
        self.pool = get_or_create_activation_credit_pool(self.school)
        self.pool.balance = 3
        self.pool.save(update_fields=["balance", "updated_at"])

    def test_student_document_generation_charges_only_once_per_document_type(self):
        first_pool = deduct_document_generation_credit(
            self.school,
            document_type=DocumentGenerationCreditTransaction.TRANSCRIPT,
            student_profile=self.student,
            actor=self.admin,
        )
        second_pool = deduct_document_generation_credit(
            self.school,
            document_type=DocumentGenerationCreditTransaction.TRANSCRIPT,
            student_profile=self.student,
            actor=self.admin,
        )

        self.pool.refresh_from_db()
        self.assertTrue(first_pool.document_credit_charged)
        self.assertFalse(second_pool.document_credit_charged)
        self.assertEqual(self.pool.balance, 2)
        self.assertEqual(
            DocumentGenerationCreditTransaction.objects.filter(
                student=self.student,
                document_type=DocumentGenerationCreditTransaction.TRANSCRIPT,
            ).count(),
            1,
        )

    def test_different_student_document_type_still_charges_once(self):
        deduct_document_generation_credit(
            self.school,
            document_type=DocumentGenerationCreditTransaction.TRANSCRIPT,
            student_profile=self.student,
            actor=self.admin,
        )
        testimonial_pool = deduct_document_generation_credit(
            self.school,
            document_type=DocumentGenerationCreditTransaction.TESTIMONIAL,
            student_profile=self.student,
            actor=self.admin,
        )

        self.pool.refresh_from_db()
        self.assertTrue(testimonial_pool.document_credit_charged)
        self.assertEqual(self.pool.balance, 1)


class ManualFeeEditingTests(TestCase):
    def setUp(self):
        self.school = SchoolTenant.objects.create(name="Manual Fee School", schema_name="manual_fee", is_active=True)
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        self.admin = User.objects.create_user(
            email="admin@manual.test",
            password="AdminPass123",
            first_name="Manual",
            last_name="Admin",
            role="school_admin",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        self.student_user = User.objects.create_user(
            email="student@manual.test",
            password="StudentPass123",
            first_name="Manual",
            last_name="Student",
            role="student",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        self.school_class = Class.objects.create(tenant=self.legacy_tenant, name="Basic 1", section="A")
        self.student = StudentProfile.objects.create(
            user=self.student_user,
            student_id="STMNL01",
            admission_number="ADM-MNL-001",
            admission_date=timezone.localdate(),
            guardian_name="Guardian",
            guardian_relation="Parent",
            current_class=self.school_class,
        )
        self.client = APIClient()
        self.client.force_authenticate(self.admin)

    def test_class_fee_edit_updates_existing_student_fee_without_duplicate(self):
        class_fee = ClassFee.objects.create(
            school_class=self.school_class,
            title="First Term",
            amount=Decimal("1000.00"),
            due_date=timezone.localdate(),
            created_by=self.admin,
        )
        sync_class_fee_assignments(class_fee, actor=self.admin)

        response = self.client.patch(
            f"/api/finance/admin/class-fees/{class_fee.id}/",
            {"amount": "1250.00", "title": "First Term Updated"},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(SchoolFee.objects.filter(student=self.student, class_fee=class_fee).count(), 1)
        student_fee = SchoolFee.objects.get(student=self.student, class_fee=class_fee)
        self.assertEqual(student_fee.amount, Decimal("1250.00"))
        self.assertEqual(student_fee.title, "First Term Updated")
        self.assertEqual(Decimal(str(response.data["finance"]["expected_fee_amount"])), Decimal("1250.00"))

    def test_class_fee_create_sends_bill_to_every_student_in_class(self):
        second_user = User.objects.create_user(
            email="student2@manual.test",
            password="StudentPass123",
            first_name="Second",
            last_name="Student",
            role="student",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        second_student = StudentProfile.objects.create(
            user=second_user,
            student_id="STMNL02",
            admission_number="ADM-MNL-002",
            admission_date=timezone.localdate(),
            guardian_name="Guardian",
            guardian_relation="Parent",
            current_class=self.school_class,
        )

        response = self.client.post(
            "/api/finance/admin/class-fees/",
            {
                "school_class": str(self.school_class.id),
                "title": "Second Term",
                "amount": "2000.00",
                "due_date": timezone.localdate().isoformat(),
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["assigned_count"], 2)
        self.assertEqual(
            SchoolFee.objects.filter(class_fee=response.data["class_fee"]["id"]).count(),
            2,
        )
        self.assertTrue(
            SchoolFee.objects.filter(student=self.student, title="Second Term", amount=Decimal("2000.00")).exists()
        )
        self.assertTrue(
            SchoolFee.objects.filter(student=second_student, title="Second Term", amount=Decimal("2000.00")).exists()
        )
        self.assertEqual(
            Notification.objects.filter(
                user__in=[self.student_user, second_user],
                event_type="fee_due",
                deep_link="/fees",
            ).count(),
            2,
        )

    def test_student_fee_amount_increase_reopens_status_against_recorded_payments(self):
        fee = SchoolFee.objects.create(
            student=self.student,
            title="Tuition",
            amount=Decimal("1000.00"),
            due_date=timezone.localdate(),
            status=SchoolFee.STATUS_PAID,
            created_by=self.admin,
        )
        admin_wallet = AdminWallet.objects.create(tenant=self.school, balance=Decimal("1000.00"))
        Transaction.objects.create(
            admin_wallet=admin_wallet,
            amount=Decimal("1000.00"),
            tx_type=Transaction.FEE_CREDIT,
            status=Transaction.STATUS_SUCCESS,
            reference="ADMMANUAL1000",
            narration="Recorded fee payment",
            metadata={"fee_id": str(fee.id), "bank_payment_id": "BANK001"},
            created_by=self.admin,
        )

        response = self.client.patch(
            f"/api/finance/admin/fees/{fee.id}/",
            {"amount": "1500.00"},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        fee.refresh_from_db()
        self.assertNotEqual(fee.status, SchoolFee.STATUS_PAID)
        self.assertEqual(fee_paid_amount(fee), Decimal("1000.00"))
        self.assertEqual(Decimal(str(response.data["fee"]["remaining_balance"])), Decimal("500.00"))


class PhoneNumberNormalizationTests(TestCase):
    def test_local_format_with_leading_zero_gets_234_prefix(self):
        self.assertEqual(normalize_phone_number("08012345678"), "2348012345678")

    def test_ten_digit_number_without_leading_zero_gets_234_prefix(self):
        self.assertEqual(normalize_phone_number("8012345678"), "2348012345678")

    def test_already_normalized_number_is_left_alone(self):
        self.assertEqual(normalize_phone_number("+2348012345678"), "2348012345678")
        self.assertEqual(normalize_phone_number("2348012345678"), "2348012345678")

    def test_double_prefixed_number_has_the_stray_leading_zero_stripped(self):
        """Regression test: a guardian phone saved as "+234" plus a local
        number that still carried its own leading 0 (e.g. "+23408147446317")
        used to pass straight through unnormalized - 14 digits instead of 13
        - and still cleared send_ebulksms's "starts with 234" check, so it
        was marked "sent" without ever reaching a real subscriber. Found via
        a live guardian phone that received no SMS despite receipt_sms_status
        showing "sent"."""
        self.assertEqual(normalize_phone_number("+23408147446317"), "2348147446317")
        self.assertEqual(normalize_phone_number("23408147446317"), "2348147446317")


class KudiSmsServiceTests(TestCase):
    """send_kudisms is used only by the SchoolGate product's own SMS (gate
    clock-in/out, fee reminder, weekly digest) - every other SMS in the
    platform (receipts, fee reminders, bulk messages) stays on
    send_ebulksms. These test the provider call directly, same level as
    send_ebulksms has no dedicated low-level test for either."""

    NOT_FOUND = {"status": "error", "error_code": "106", "msg": "The sender ID used does not exist"}
    SENT = {"status": "success", "error_code": "000", "cost": "3.50", "msg": "Message received Successfully"}
    CORPORATE_URL = "https://my.kudisms.net/api/corporate"
    BULK_URL = "https://my.kudisms.net/api/sms"

    def setUp(self):
        # The route that last delivered is remembered for the life of the
        # process; every test starts without a memory.
        from finance import services
        services._kudisms_route_hint["route"] = None
        self.addCleanup(services._kudisms_route_hint.update, route=None)

    @override_settings(KUDISMS_API_KEY="test-token")
    @patch("finance.services.requests.post")
    def test_sends_the_documented_corporate_payload_shape(self, mock_post):
        mock_post.return_value = Mock(status_code=200, json=lambda: {
            "status": "success", "error_code": "000", "cost": "3.50",
            "data": "2348012345678|abc-123", "msg": "Message received Successfully",
            "length": 8, "page": 1, "balance": "102,954.20",
        })

        result = send_kudisms("08012345678", "Chidi arrived at school at 7:45 AM. -SchoolDom")

        mock_post.assert_called_once()
        call_args, call_kwargs = mock_post.call_args
        self.assertEqual(call_args[0], self.CORPORATE_URL)
        payload = call_kwargs["json"]
        self.assertEqual(payload["token"], "test-token")
        self.assertEqual(payload["senderID"], "XCEL")
        self.assertEqual(payload["recipients"], "2348012345678")
        self.assertEqual(payload["message"], "Chidi arrived at school at 7:45 AM. -SchoolDom")
        self.assertNotIn("gateway", payload)  # the corporate endpoint takes none
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["error_code"], "000")
        self.assertEqual(result["route"], "corporate")

    @override_settings(KUDISMS_API_KEY="test-token", KUDISMS_ROUTE="bulk")
    @patch("finance.services.requests.post")
    def test_the_bulk_route_uses_the_promotional_endpoint_with_a_gateway(self, mock_post):
        mock_post.return_value = Mock(status_code=200, json=lambda: dict(self.SENT))

        result = send_kudisms("08012345678", "Hello")

        mock_post.assert_called_once()
        call_args, call_kwargs = mock_post.call_args
        self.assertEqual(call_args[0], self.BULK_URL)
        self.assertEqual(call_kwargs["json"]["gateway"], "2")
        self.assertEqual(result["route"], "bulk")

    @override_settings(KUDISMS_API_KEY="test-token")
    @patch("finance.services.requests.post")
    def test_a_106_on_one_route_falls_back_to_the_other_and_remembers_it(self, mock_post):
        """A sender ID is approved for one type only, so the same name is
        reported as missing when it is sent down the wrong endpoint."""
        mock_post.side_effect = [
            Mock(status_code=200, json=lambda: dict(self.NOT_FOUND)),
            Mock(status_code=200, json=lambda: dict(self.SENT)),
            Mock(status_code=200, json=lambda: dict(self.SENT)),
        ]

        first = send_kudisms("08012345678", "First")

        self.assertEqual([c.args[0] for c in mock_post.call_args_list], [self.CORPORATE_URL, self.BULK_URL])
        self.assertEqual((first["status"], first["error_code"], first["route"]), ("success", "000", "bulk"))

        # The next message goes straight to the route that worked.
        send_kudisms("08012345678", "Second")
        self.assertEqual(mock_post.call_count, 3)
        self.assertEqual(mock_post.call_args_list[-1].args[0], self.BULK_URL)

    @override_settings(KUDISMS_API_KEY="test-token")
    @patch("finance.services.requests.post")
    def test_it_gives_up_when_neither_route_knows_the_sender_id(self, mock_post):
        mock_post.side_effect = lambda *a, **k: Mock(status_code=200, json=lambda: dict(self.NOT_FOUND))

        result = send_kudisms("08012345678", "Hello")

        self.assertEqual(mock_post.call_count, 2)  # one per route, never a third
        self.assertEqual(result["error_code"], "106")

    @override_settings(KUDISMS_API_KEY="test-token")
    @patch("finance.services.requests.post")
    def test_other_errors_do_not_trigger_a_second_send(self, mock_post):
        mock_post.return_value = Mock(status_code=401, json=lambda: {"status": "error", "error_code": "100", "msg": "Token provided is invalid"})

        result = send_kudisms("08012345678", "Hello")

        mock_post.assert_called_once()
        self.assertEqual(result["error_code"], "100")

    @override_settings(KUDISMS_API_KEY="test-token", SCHOOLGATE_SMS_SENDER="SchoolDom")
    @patch("finance.services.requests.post")
    def test_the_sender_name_comes_from_the_setting(self, mock_post):
        mock_post.return_value = Mock(status_code=200, json=lambda: dict(self.SENT))

        send_kudisms("08012345678", "Hello")

        self.assertEqual(mock_post.call_args.kwargs["json"]["senderID"], "SchoolDom")

    @override_settings(KUDISMS_API_KEY="test-token", SCHOOLGATE_SMS_SENDER="SchoolDom")
    @patch("finance.services.requests.post")
    def test_an_explicit_sender_overrides_the_setting(self, mock_post):
        mock_post.return_value = Mock(status_code=200, json=lambda: dict(self.SENT))

        send_kudisms("08012345678", "Hello", sender="Other")

        self.assertEqual(mock_post.call_args.kwargs["json"]["senderID"], "Other")

    @override_settings(KUDISMS_API_KEY="")
    @patch("finance.services.requests.post")
    def test_missing_credentials_skips_without_calling_the_provider(self, mock_post):
        result = send_kudisms("08012345678", "Test message")
        mock_post.assert_not_called()
        self.assertEqual(result["status"], "skipped")

    @override_settings(KUDISMS_API_KEY="test-token")
    @patch("finance.services.requests.post")
    def test_unnormalizable_phone_is_rejected_without_calling_the_provider(self, mock_post):
        result = send_kudisms("not-a-phone-number", "Test message")
        mock_post.assert_not_called()
        self.assertEqual(result["status"], "error")

    @override_settings(KUDISMS_API_KEY="test-token")
    @patch("finance.services.requests.post")
    def test_long_message_is_truncated_to_the_sms_char_limit(self, mock_post):
        mock_post.return_value = Mock(status_code=200, json=lambda: {"status": "success", "error_code": "000"})
        send_kudisms("08012345678", "x" * 300)
        payload = mock_post.call_args.kwargs["json"]
        self.assertLessEqual(len(payload["message"]), 160)


class EbulksmsLoggingTests(TestCase):
    """send_ebulksms logs every request for delivery debugging; that line ends
    up in the journal / log files, so it must never carry the account login."""

    @override_settings(EBULKSMS_USERNAME="login@example.com", EBULKSMS_APIKEY="super-secret-api-key")
    @patch("finance.services.requests.post")
    def test_credentials_are_never_written_to_the_log(self, mock_post):
        mock_post.return_value = Mock(status_code=200, json=lambda: {"response": {"status": "SUCCESS", "totalsent": 1}})

        with self.assertLogs("finance.services", level="INFO") as captured:
            result = send_ebulksms("08012345678", "Payment confirmed")

        logged = "\n".join(captured.output)
        self.assertNotIn("super-secret-api-key", logged)
        self.assertNotIn("login@example.com", logged)
        # The line is still useful: recipient, sender and the message go through.
        self.assertIn("2348012345678", logged)
        self.assertIn("Payment confirmed", logged)
        # ...and the request that actually goes to the provider is untouched.
        sent_auth = mock_post.call_args.kwargs["json"]["SMS"]["auth"]
        self.assertEqual(sent_auth, {"username": "login@example.com", "apikey": "super-secret-api-key"})
        self.assertEqual(result["response"]["status"], "SUCCESS")


class SmsWalletTests(TestCase):
    def setUp(self):
        self.school = SchoolTenant.objects.create(name="SMS School", schema_name="sms_school", is_active=True)
        self.admin = User.objects.create_user(
            email="admin@sms.test",
            password="AdminPass123",
            first_name="Sms",
            last_name="Admin",
            role="school_admin",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )

    def test_get_or_create_sms_wallet_grants_welcome_credit_once(self):
        wallet_a = get_or_create_sms_wallet(self.school)
        self.assertEqual(wallet_a.balance, 100)
        welcome_tx = SmsWalletTransaction.objects.get(wallet=wallet_a, tx_type=SmsWalletTransaction.ADMIN_CREDIT)
        self.assertEqual(welcome_tx.credits, 100)
        self.assertEqual(welcome_tx.balance_before, 0)
        self.assertEqual(welcome_tx.balance_after, 100)

        wallet_a.balance = 250
        wallet_a.save(update_fields=["balance", "updated_at"])
        wallet_b = get_or_create_sms_wallet(self.school)

        self.assertEqual(wallet_a.id, wallet_b.id)
        self.assertEqual(wallet_b.balance, 250)  # unchanged - welcome credit only applies once
        self.assertEqual(SmsWalletTransaction.objects.filter(wallet=wallet_a, tx_type=SmsWalletTransaction.ADMIN_CREDIT).count(), 1)

    def test_sms_wallet_is_dry_reflects_whether_one_more_message_is_affordable(self):
        from finance.services import sms_wallet_is_dry

        wallet = get_or_create_sms_wallet(self.school)  # starts at 100 (welcome credit)
        self.assertFalse(sms_wallet_is_dry(self.school))

        wallet.balance = 0
        wallet.save(update_fields=["balance", "updated_at"])
        self.assertTrue(sms_wallet_is_dry(self.school))

    def test_initialize_purchase_rejects_units_not_a_multiple_of_100(self):
        with self.assertRaises(ValueError):
            initialize_sms_credit_purchase(self.school, 150, self.admin)
        with self.assertRaises(ValueError):
            initialize_sms_credit_purchase(self.school, 50, self.admin)  # below minimum

    @patch("finance.services.requests.post")
    def test_initialize_purchase_creates_pending_transaction_at_100_per_1000(self, mock_post):
        # initialize_sms_credit_purchase must NOT call Paystack itself - the
        # frontend's PaystackPop.setup({ref, ...}) does the actual
        # initialize/charge for this reference. If our backend also calls
        # /transaction/initialize, Paystack rejects the widget's later
        # attempt with "Duplicate transaction reference" and the popup never
        # opens - this regression-tests that requests.post is never touched.
        result = initialize_sms_credit_purchase(self.school, 300, self.admin)

        tx = SmsWalletTransaction.objects.get(reference=result["reference"])
        self.assertEqual(tx.status, SmsWalletTransaction.STATUS_PENDING)
        self.assertEqual(tx.credits, 300)
        self.assertEqual(tx.amount, Decimal("3000.00"))
        self.assertEqual(result["amount"], Decimal("3000.00"))
        mock_post.assert_not_called()

    @patch("finance.services.verify_paystack_transaction")
    def test_credit_from_purchase_adds_units_on_top_of_welcome_credit(self, mock_verify):
        wallet = get_or_create_sms_wallet(self.school)  # starts at 100 (welcome credit)
        tx = SmsWalletTransaction.objects.create(
            wallet=wallet,
            tx_type=SmsWalletTransaction.PURCHASE,
            status=SmsWalletTransaction.STATUS_PENDING,
            credits=200,
            amount=Decimal("2000.00"),
            reference="SMSWTEST0001",
            created_by=self.admin,
        )
        mock_verify.return_value = {"status": "success", "amount": 200000}  # kobo

        credited_tx = credit_sms_wallet_from_purchase(tx.reference)
        wallet.refresh_from_db()

        self.assertEqual(wallet.balance, 300)
        self.assertEqual(credited_tx.status, SmsWalletTransaction.STATUS_SUCCESS)
        self.assertEqual(credited_tx.balance_before, 100)
        self.assertEqual(credited_tx.balance_after, 300)

    @patch("finance.services.verify_paystack_transaction")
    def test_credit_from_purchase_is_idempotent(self, mock_verify):
        wallet = get_or_create_sms_wallet(self.school)
        tx = SmsWalletTransaction.objects.create(
            wallet=wallet,
            tx_type=SmsWalletTransaction.PURCHASE,
            status=SmsWalletTransaction.STATUS_PENDING,
            credits=200,
            amount=Decimal("2000.00"),
            reference="SMSWTEST0002",
            created_by=self.admin,
        )
        mock_verify.return_value = {"status": "success", "amount": 200000}

        credit_sms_wallet_from_purchase(tx.reference)
        # Simulates the webhook and the client-side verify call both firing for the
        # same payment - balance must only be credited once.
        credit_sms_wallet_from_purchase(tx.reference)
        wallet.refresh_from_db()

        self.assertEqual(wallet.balance, 300)
        self.assertEqual(SmsWalletTransaction.objects.filter(reference=tx.reference).count(), 1)

    @patch("finance.services.verify_paystack_transaction")
    def test_credit_from_purchase_fails_on_amount_mismatch(self, mock_verify):
        wallet = get_or_create_sms_wallet(self.school)
        tx = SmsWalletTransaction.objects.create(
            wallet=wallet,
            tx_type=SmsWalletTransaction.PURCHASE,
            status=SmsWalletTransaction.STATUS_PENDING,
            credits=200,
            amount=Decimal("2000.00"),
            reference="SMSWTEST0003",
            created_by=self.admin,
        )
        mock_verify.return_value = {"status": "success", "amount": 100000}  # only NGN1000 paid, needed NGN2000

        with self.assertRaises(ValueError):
            credit_sms_wallet_from_purchase(tx.reference)

        wallet.refresh_from_db()
        tx.refresh_from_db()
        self.assertEqual(wallet.balance, 100)  # unchanged from welcome credit
        self.assertEqual(tx.status, SmsWalletTransaction.STATUS_FAILED)

    def test_cancel_pending_purchase_transitions_to_cancelled(self):
        wallet = get_or_create_sms_wallet(self.school)
        tx = SmsWalletTransaction.objects.create(
            wallet=wallet, tx_type=SmsWalletTransaction.PURCHASE, status=SmsWalletTransaction.STATUS_PENDING,
            credits=200, amount=Decimal("2000.00"), reference="SMSWCANCEL0001", created_by=self.admin,
        )

        cancelled_tx = cancel_sms_wallet_purchase(tx.reference, tenant=self.school)

        self.assertEqual(cancelled_tx.status, SmsWalletTransaction.STATUS_CANCELLED)
        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, 100)  # unchanged from welcome credit - no credit was ever added

    def test_cancel_is_a_noop_against_an_already_successful_purchase(self):
        wallet = get_or_create_sms_wallet(self.school)
        tx = SmsWalletTransaction.objects.create(
            wallet=wallet, tx_type=SmsWalletTransaction.PURCHASE, status=SmsWalletTransaction.STATUS_SUCCESS,
            credits=200, amount=Decimal("2000.00"), reference="SMSWCANCEL0002", created_by=self.admin,
            balance_before=100, balance_after=300,
        )

        result_tx = cancel_sms_wallet_purchase(tx.reference, tenant=self.school)

        # A cancel request racing behind a webhook that already confirmed success must
        # never clobber the successful row - onClose firing after onSuccess is a real
        # Paystack SDK quirk this guards against.
        self.assertEqual(result_tx.status, SmsWalletTransaction.STATUS_SUCCESS)

    def test_cancel_is_a_noop_against_an_already_failed_purchase(self):
        wallet = get_or_create_sms_wallet(self.school)
        tx = SmsWalletTransaction.objects.create(
            wallet=wallet, tx_type=SmsWalletTransaction.PURCHASE, status=SmsWalletTransaction.STATUS_FAILED,
            credits=200, amount=Decimal("2000.00"), reference="SMSWCANCEL0003", created_by=self.admin,
        )

        result_tx = cancel_sms_wallet_purchase(tx.reference, tenant=self.school)

        self.assertEqual(result_tx.status, SmsWalletTransaction.STATUS_FAILED)

    def test_mark_purchase_failed_transitions_pending_to_failed(self):
        wallet = get_or_create_sms_wallet(self.school)
        tx = SmsWalletTransaction.objects.create(
            wallet=wallet, tx_type=SmsWalletTransaction.PURCHASE, status=SmsWalletTransaction.STATUS_PENDING,
            credits=200, amount=Decimal("2000.00"), reference="SMSWFAILED0001", created_by=self.admin,
        )

        failed_tx = mark_sms_wallet_purchase_failed(tx.reference, verification={"status": "failed"})

        self.assertEqual(failed_tx.status, SmsWalletTransaction.STATUS_FAILED)
        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, 100)  # unchanged from welcome credit

    def test_mark_purchase_failed_is_a_noop_against_an_already_successful_purchase(self):
        wallet = get_or_create_sms_wallet(self.school)
        tx = SmsWalletTransaction.objects.create(
            wallet=wallet, tx_type=SmsWalletTransaction.PURCHASE, status=SmsWalletTransaction.STATUS_SUCCESS,
            credits=200, amount=Decimal("2000.00"), reference="SMSWFAILED0002", created_by=self.admin,
            balance_before=100, balance_after=300,
        )

        result_tx = mark_sms_wallet_purchase_failed(tx.reference)

        self.assertEqual(result_tx.status, SmsWalletTransaction.STATUS_SUCCESS)

    def test_charge_debits_wallet_and_records_before_after(self):
        wallet = get_or_create_sms_wallet(self.school)
        wallet.balance = 100
        wallet.save(update_fields=["balance", "updated_at"])

        tx = charge_sms_wallet(self.school, 5, category="attendance", narration="Attendance alert")
        wallet.refresh_from_db()

        self.assertEqual(wallet.balance, 95)
        self.assertEqual(tx.tx_type, SmsWalletTransaction.DEBIT)
        self.assertEqual(tx.credits, -5)
        self.assertEqual(tx.balance_before, 100)
        self.assertEqual(tx.balance_after, 95)
        self.assertEqual(tx.metadata["category"], "attendance")

    def test_charge_raises_when_balance_insufficient(self):
        wallet = get_or_create_sms_wallet(self.school)
        wallet.balance = 2
        wallet.save(update_fields=["balance", "updated_at"])

        with self.assertRaises(InsufficientSmsCreditsError):
            charge_sms_wallet(self.school, 5, category="attendance")

        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, 2)
        self.assertEqual(SmsWalletTransaction.objects.filter(wallet=wallet, tx_type=SmsWalletTransaction.DEBIT).count(), 0)

    def test_charge_raises_when_wallet_locked(self):
        wallet = get_or_create_sms_wallet(self.school)
        wallet.balance = 100
        wallet.is_locked = True
        wallet.save(update_fields=["balance", "is_locked", "updated_at"])

        with self.assertRaises(SmsWalletLockedError):
            charge_sms_wallet(self.school, 5, category="attendance")

    def test_refund_restores_exact_amount_and_records_before_after(self):
        wallet = get_or_create_sms_wallet(self.school)
        wallet.balance = 100
        wallet.save(update_fields=["balance", "updated_at"])
        debit_tx = charge_sms_wallet(self.school, 5, category="attendance")

        refund_tx = refund_sms_wallet(debit_tx, reason="Delivery permanently failed")
        wallet.refresh_from_db()

        self.assertEqual(wallet.balance, 100)
        self.assertEqual(refund_tx.tx_type, SmsWalletTransaction.REFUND)
        self.assertEqual(refund_tx.credits, 5)
        self.assertEqual(refund_tx.balance_before, 95)
        self.assertEqual(refund_tx.balance_after, 100)
        self.assertEqual(refund_tx.metadata["refund_of"], str(debit_tx.id))

    def test_adjust_can_credit_and_debit_with_ledger_entry(self):
        wallet = get_or_create_sms_wallet(self.school)  # starts at 100 (welcome credit)

        credit_tx = adjust_sms_wallet(self.school, 20, reason="Goodwill credit", actor=self.admin)
        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, 120)
        self.assertEqual(credit_tx.tx_type, SmsWalletTransaction.ADJUSTMENT)
        self.assertEqual(credit_tx.balance_before, 100)
        self.assertEqual(credit_tx.balance_after, 120)

        debit_tx = adjust_sms_wallet(self.school, -5, reason="Correction", actor=self.admin)
        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, 115)
        self.assertEqual(debit_tx.balance_before, 120)
        self.assertEqual(debit_tx.balance_after, 115)

    def test_adjust_raises_rather_than_going_negative(self):
        wallet = get_or_create_sms_wallet(self.school)
        wallet.balance = 3
        wallet.save(update_fields=["balance", "updated_at"])

        with self.assertRaises(InsufficientSmsCreditsError):
            adjust_sms_wallet(self.school, -10, reason="Bad correction", actor=self.admin)

    @patch("finance.services.send_kudisms")
    def test_charge_notifies_admins_once_crossing_into_low_balance(self, mock_kudisms):
        mock_kudisms.return_value = {"status": "success", "error_code": "000"}
        self.admin.phone = "+15550009999"
        self.admin.save(update_fields=["phone"])
        wallet = get_or_create_sms_wallet(self.school)
        wallet.balance = 55
        wallet.save(update_fields=["balance", "updated_at"])

        charge_sms_wallet(self.school, 10, category="attendance")  # 55 -> 45, crosses the 50 threshold

        mock_kudisms.assert_called_once()
        phone_arg, message_arg = mock_kudisms.call_args[0][:2]
        self.assertEqual(phone_arg, "+15550009999")
        self.assertIn("45 credit", message_arg)

        mock_kudisms.reset_mock()
        charge_sms_wallet(self.school, 1, category="attendance")  # still below threshold - no repeat text
        mock_kudisms.assert_not_called()

    @patch("finance.services.send_kudisms")
    def test_charge_notifies_admins_when_wallet_goes_dry(self, mock_kudisms):
        mock_kudisms.return_value = {"status": "success", "error_code": "000"}
        self.admin.phone = "+15550009999"
        self.admin.save(update_fields=["phone"])
        wallet = get_or_create_sms_wallet(self.school)
        wallet.balance = 1
        wallet.save(update_fields=["balance", "updated_at"])

        charge_sms_wallet(self.school, 1, category="attendance")

        mock_kudisms.assert_called_once()
        message_arg = mock_kudisms.call_args[0][1]
        self.assertIn("wallet is empty", message_arg)

    @patch("finance.services.send_kudisms")
    def test_sms_wallet_notification_does_not_itself_spend_wallet_credits(self, mock_kudisms):
        # The admin notice goes out via send_kudisms (billed to SchoolDom's own
        # platform account), never through this same wallet - otherwise a
        # dry/near-dry wallet could never afford to warn anyone about it.
        mock_kudisms.return_value = {"status": "success", "error_code": "000"}
        self.admin.phone = "+15550009999"
        self.admin.save(update_fields=["phone"])
        wallet = get_or_create_sms_wallet(self.school)
        wallet.balance = 55
        wallet.save(update_fields=["balance", "updated_at"])

        charge_sms_wallet(self.school, 10, category="attendance")

        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, 45)

    @patch("finance.services.send_kudisms")
    def test_charge_does_not_notify_an_admin_with_no_phone_on_file(self, mock_kudisms):
        mock_kudisms.return_value = {"status": "success", "error_code": "000"}
        wallet = get_or_create_sms_wallet(self.school)
        wallet.balance = 55
        wallet.save(update_fields=["balance", "updated_at"])

        charge_sms_wallet(self.school, 10, category="attendance")
        mock_kudisms.assert_not_called()

    @patch("finance.services.send_kudisms")
    def test_adjust_sms_wallet_also_notifies_on_crossing_into_low_balance(self, mock_kudisms):
        mock_kudisms.return_value = {"status": "success", "error_code": "000"}
        self.admin.phone = "+15550009999"
        self.admin.save(update_fields=["phone"])
        wallet = get_or_create_sms_wallet(self.school)
        wallet.balance = 55
        wallet.save(update_fields=["balance", "updated_at"])

        adjust_sms_wallet(self.school, -10, reason="Manual correction", actor=self.admin)

        mock_kudisms.assert_called_once()

        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, 45)

    @patch("finance.services._dispatch_wallet_sms")
    def test_send_wallet_sms_charges_one_credit_and_logs_sent(self, mock_send):
        # Real eBulkSMS success shape, confirmed from production logs - nested
        # under "response", not a top-level "status" key.
        wallet = get_or_create_sms_wallet(self.school)
        wallet.balance = 50
        wallet.save(update_fields=["balance", "updated_at"])
        mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}

        log = send_wallet_sms(self.school, "2348012345678", "Test message", category=SmsMessageLog.BULK)
        wallet.refresh_from_db()

        self.assertEqual(wallet.balance, 49)
        self.assertEqual(log.delivery_status, SmsMessageLog.SENT)
        self.assertEqual(log.credits_charged, 1)
        self.assertIsNotNone(log.sent_at)
        debit_tx = SmsWalletTransaction.objects.get(related_message_log=log)
        self.assertEqual(debit_tx.tx_type, SmsWalletTransaction.DEBIT)
        self.assertEqual(debit_tx.balance_before, 50)
        self.assertEqual(debit_tx.balance_after, 49)

    @patch("finance.services._dispatch_wallet_sms")
    def test_uncharged_send_delivers_and_logs_without_touching_the_wallet(self, mock_send):
        """Payment receipts confirm money already received, so they are never billed."""
        wallet = get_or_create_sms_wallet(self.school)
        wallet.balance = 50
        wallet.save(update_fields=["balance", "updated_at"])
        mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}

        log = send_wallet_sms(
            self.school, "2348012345678", "Payment received",
            category=SmsMessageLog.RECEIPT, charge_wallet=False,
        )
        wallet.refresh_from_db()

        self.assertEqual(wallet.balance, 50)
        self.assertEqual(log.delivery_status, SmsMessageLog.SENT)
        self.assertEqual(log.credits_charged, 0)
        self.assertIsNotNone(log.sent_at)
        self.assertEqual(SmsWalletTransaction.objects.filter(wallet=wallet, tx_type=SmsWalletTransaction.DEBIT).count(), 0)
        mock_send.assert_called_once()

    @patch("finance.services._dispatch_wallet_sms")
    def test_uncharged_send_is_still_blocked_on_an_empty_or_locked_wallet(self, mock_send):
        """Unbilled or not, a dry/locked wallet blocks every message - no
        exceptions, including a payment receipt. The school must top up
        before anything texts out again."""
        wallet = get_or_create_sms_wallet(self.school)
        wallet.balance = 0
        wallet.is_locked = True
        wallet.save(update_fields=["balance", "is_locked", "updated_at"])
        mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}

        with self.assertRaises(SmsWalletLockedError):
            send_wallet_sms(
                self.school, "2348012345678", "Payment received",
                category=SmsMessageLog.RECEIPT, charge_wallet=False,
            )
        mock_send.assert_not_called()

        wallet.is_locked = False
        wallet.save(update_fields=["is_locked", "updated_at"])
        with self.assertRaises(InsufficientSmsCreditsError):
            send_wallet_sms(
                self.school, "2348012345678", "Payment received",
                category=SmsMessageLog.RECEIPT, charge_wallet=False,
            )
        mock_send.assert_not_called()

    @patch("finance.services._dispatch_wallet_sms")
    def test_billed_sends_are_unaffected_by_the_uncharged_path(self, mock_send):
        """The default stays charge-the-wallet, so reminders and bulk still bill."""
        wallet = get_or_create_sms_wallet(self.school)
        wallet.balance = 10
        wallet.save(update_fields=["balance", "updated_at"])
        mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}

        send_wallet_sms(self.school, "2348012345678", "Reminder", category=SmsMessageLog.FEE_REMINDER)
        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, 9)

    @patch("finance.services._dispatch_wallet_sms")
    def test_send_wallet_sms_never_charges_on_provider_failure(self, mock_send):
        # No charge-then-refund anymore: a confirmed provider failure must
        # never touch the wallet balance at all, and never create a debit or
        # refund transaction - there's nothing to undo because nothing was
        # ever charged.
        wallet = get_or_create_sms_wallet(self.school)
        wallet.balance = 50
        wallet.save(update_fields=["balance", "updated_at"])
        mock_send.return_value = {"response": {"status": "FAILED", "totalsent": 0}}

        log = send_wallet_sms(self.school, "2348012345678", "Test message", category=SmsMessageLog.BULK)
        wallet.refresh_from_db()

        self.assertEqual(wallet.balance, 50)
        self.assertEqual(log.delivery_status, SmsMessageLog.FAILED)
        self.assertEqual(log.credits_charged, 0)
        self.assertIsNone(log.refunded_at)
        self.assertEqual(SmsWalletTransaction.objects.filter(wallet=wallet, tx_type=SmsWalletTransaction.DEBIT).count(), 0)
        self.assertEqual(SmsWalletTransaction.objects.filter(wallet=wallet, tx_type=SmsWalletTransaction.REFUND).count(), 0)
        self.assertIn("FAILED", sms_failure_reason(log))

    @patch("finance.services.send_ebulksms")
    def test_send_wallet_sms_treats_ambiguous_response_as_failure_not_success(self, mock_send):
        # Regression test for the actual production bug: send_wallet_sms used to
        # check the wrong (top-level, nonexistent) "status" key, so ANY response
        # that wasn't literally this module's own {"status": "error"/"skipped"}
        # sentinel was treated as a successful, chargeable send - including a
        # response like this one, which confirms nothing.
        wallet = get_or_create_sms_wallet(self.school)
        wallet.balance = 50
        wallet.save(update_fields=["balance", "updated_at"])
        mock_send.return_value = {"status": "ok", "message": "queued"}

        log = send_wallet_sms(self.school, "2348012345678", "Test message", category=SmsMessageLog.BULK)
        wallet.refresh_from_db()

        self.assertEqual(wallet.balance, 50)
        self.assertEqual(log.delivery_status, SmsMessageLog.FAILED)
        self.assertEqual(SmsWalletTransaction.objects.filter(wallet=wallet, tx_type=SmsWalletTransaction.DEBIT).count(), 0)

    @patch("finance.services._run_in_background_later")
    @patch("finance.services._dispatch_wallet_sms")
    def test_a_provider_rate_limit_is_retried_automatically_not_lost(self, mock_send, mock_later):
        # Real KudiSMS corporate-route response, confirmed from production logs -
        # fired when two wallet-billed SMS go out seconds apart (two siblings
        # scanning the gate one after another). Before the retry existed, this
        # was indistinguishable from any other failure and the message was gone.
        wallet = get_or_create_sms_wallet(self.school)
        wallet.balance = 50
        wallet.save(update_fields=["balance", "updated_at"])
        mock_send.return_value = {
            "msg": "Please wait 30 seconds before resending OTP/Corporate SMS.",
            "route": "corporate",
            "status": "error",
            "error_code": "429",
        }

        log = send_wallet_sms(self.school, "2348012345678", "Test message", category=SmsMessageLog.ATTENDANCE)
        wallet.refresh_from_db()

        self.assertEqual(log.delivery_status, SmsMessageLog.FAILED)
        self.assertEqual(wallet.balance, 50)
        mock_later.assert_called_once()
        self.assertEqual(mock_later.call_args.args[0], SMS_RATE_LIMIT_RETRY_DELAYS[0])
        self.assertEqual(mock_later.call_args.kwargs["pool"], "sms-retries")

    @patch("finance.services._run_in_background_later")
    @patch("finance.services._dispatch_wallet_sms")
    def test_the_retry_delivers_once_the_providers_window_clears(self, mock_send, mock_later):
        wallet = get_or_create_sms_wallet(self.school)
        wallet.balance = 50
        wallet.save(update_fields=["balance", "updated_at"])
        mock_send.return_value = {"status": "error", "error_code": "429", "msg": "Please wait 30 seconds"}

        send_wallet_sms(self.school, "2348012345678", "Test message", category=SmsMessageLog.ATTENDANCE)
        retry = mock_later.call_args.args[1]

        mock_send.return_value = {"status": "success", "error_code": "000"}
        mock_later.reset_mock()
        retry()

        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, 49)
        self.assertEqual(SmsMessageLog.objects.filter(recipient_phone="2348012345678", delivery_status=SmsMessageLog.SENT).count(), 1)
        mock_later.assert_not_called()

    @patch("finance.services._run_in_background_later")
    @patch("finance.services._dispatch_wallet_sms")
    def test_rate_limit_retries_stop_after_the_last_delay(self, mock_send, mock_later):
        wallet = get_or_create_sms_wallet(self.school)
        wallet.balance = 50
        wallet.save(update_fields=["balance", "updated_at"])
        mock_send.return_value = {"status": "error", "error_code": "429", "msg": "Please wait 30 seconds"}

        send_wallet_sms(self.school, "2348012345678", "Test message", category=SmsMessageLog.ATTENDANCE)
        for expected_delay in SMS_RATE_LIMIT_RETRY_DELAYS[1:]:
            retry = mock_later.call_args.args[1]
            mock_later.reset_mock()
            retry()
            self.assertEqual(mock_later.call_args.args[0], expected_delay)
        # One more retry exhausts the schedule - no further attempt is queued.
        retry = mock_later.call_args.args[1]
        mock_later.reset_mock()
        retry()
        mock_later.assert_not_called()
        self.assertEqual(
            SmsMessageLog.objects.filter(recipient_phone="2348012345678").count(),
            1 + len(SMS_RATE_LIMIT_RETRY_DELAYS),
        )

    @patch("finance.services._run_in_background_later")
    @patch("finance.services._dispatch_wallet_sms")
    def test_a_genuine_failure_is_not_retried_like_a_rate_limit(self, mock_send, mock_later):
        wallet = get_or_create_sms_wallet(self.school)
        wallet.balance = 50
        wallet.save(update_fields=["balance", "updated_at"])
        mock_send.return_value = {"status": "error", "error_code": "107", "msg": "No Phone Number provided."}

        send_wallet_sms(self.school, "2348012345678", "Test message", category=SmsMessageLog.ATTENDANCE)
        mock_later.assert_not_called()

    @patch("finance.services.send_ebulksms")
    def test_send_wallet_sms_raises_before_sending_when_balance_insufficient(self, mock_send):
        wallet = get_or_create_sms_wallet(self.school)
        wallet.balance = 0
        wallet.save(update_fields=["balance", "updated_at"])

        with self.assertRaises(InsufficientSmsCreditsError):
            send_wallet_sms(self.school, "2348012345678", "Test message", category=SmsMessageLog.BULK)

        mock_send.assert_not_called()
        self.assertEqual(SmsMessageLog.objects.filter(wallet=wallet).count(), 0)


class CrossTenantIsolationTests(TestCase):
    """
    Every test here proves a School A finance admin cannot read or act on School B's
    data by passing a School-B id/reference into a School-A-authenticated request.
    """

    def setUp(self):
        self.school_a = SchoolTenant.objects.create(name="School A", schema_name="school_a_iso", is_active=True)
        self.school_b = SchoolTenant.objects.create(name="School B", schema_name="school_b_iso", is_active=True)

        self.admin_a = User.objects.create_user(
            email="admin@a.test", password="AdminPass123", first_name="Admin", last_name="A",
            role="school_admin", tenant=self.school_a, is_active=True, is_verified=True,
        )
        self.admin_b = User.objects.create_user(
            email="admin@b.test", password="AdminPass123", first_name="Admin", last_name="B",
            role="school_admin", tenant=self.school_b, is_active=True, is_verified=True,
        )
        self.parent_b = User.objects.create_user(
            email="parent@b.test", password="ParentPass123", first_name="Parent", last_name="B",
            role="parent", tenant=self.school_b, is_active=True, is_verified=True,
        )

        self.client = APIClient()
        self.client.force_authenticate(self.admin_a)

    def test_admin_cannot_manage_another_schools_parent_virtual_account(self):
        response = self.client.get(f"/api/finance/admin/virtual-accounts/{self.parent_b.id}/")
        self.assertEqual(response.status_code, 404)

        response = self.client.post(
            f"/api/finance/admin/virtual-accounts/{self.parent_b.id}/",
            {"account_number": "0123456789", "bank_name": "Fake Bank", "account_name": "Attacker"},
            format="json",
        )
        self.assertEqual(response.status_code, 404)
        self.assertFalse(ParentVirtualAccount.objects.filter(parent=self.parent_b).exists())

    def test_admin_cannot_provision_dva_for_another_schools_parent(self):
        response = self.client.post(f"/api/finance/admin/virtual-accounts/{self.parent_b.id}/provision/")
        self.assertEqual(response.status_code, 404)

    def test_admin_cannot_send_fee_reminder_to_another_schools_parent(self):
        response = self.client.post(f"/api/finance/admin/virtual-accounts/{self.parent_b.id}/remind/")
        self.assertEqual(response.status_code, 404)

    def test_admin_cannot_view_another_schools_transaction(self):
        tx = Transaction.objects.create(
            amount=Decimal("1000.00"),
            tx_type=Transaction.SPLIT_PAYMENT,
            status=Transaction.STATUS_SUCCESS,
            reference="PAYCROSSTENANT001",
            paystack_ref="PAYCROSSTENANT001",
            school_id=self.school_b.id,
            parent_id=self.parent_b.id,
        )
        response = self.client.get(f"/api/finance/paystack/verify/?reference={tx.paystack_ref}")
        self.assertEqual(response.status_code, 404)

    def test_admin_cannot_view_another_schools_transaction_detail(self):
        tx = Transaction.objects.create(
            amount=Decimal("1000.00"),
            tx_type=Transaction.SPLIT_PAYMENT,
            status=Transaction.STATUS_SUCCESS,
            reference="PAYCROSSTENANTDETAIL001",
            paystack_ref="PAYCROSSTENANTDETAIL001",
            school_id=self.school_b.id,
            parent_id=self.parent_b.id,
        )
        response = self.client.get(f"/api/finance/transactions/{tx.paystack_ref}/")
        self.assertEqual(response.status_code, 404)

    def test_admin_cannot_credit_another_schools_sms_wallet_via_guessed_reference(self):
        from finance.models import SmsWallet
        wallet_b = SmsWallet.objects.create(tenant=self.school_b, balance=0)
        tx = SmsWalletTransaction.objects.create(
            wallet=wallet_b,
            tx_type=SmsWalletTransaction.PURCHASE,
            status=SmsWalletTransaction.STATUS_PENDING,
            credits=100,
            amount=Decimal("1000.00"),
            reference="SMSWCROSSTENANT01",
        )
        response = self.client.post(f"/api/finance/admin/sms-wallet/verify/{tx.reference}/")
        self.assertEqual(response.status_code, 404)
        tx.refresh_from_db()
        self.assertEqual(tx.status, SmsWalletTransaction.STATUS_PENDING)
        wallet_b.refresh_from_db()
        self.assertEqual(wallet_b.balance, 0)

    def test_admin_cannot_cancel_another_schools_sms_purchase_via_guessed_reference(self):
        from finance.models import SmsWallet
        wallet_b = SmsWallet.objects.create(tenant=self.school_b, balance=0)
        tx = SmsWalletTransaction.objects.create(
            wallet=wallet_b,
            tx_type=SmsWalletTransaction.PURCHASE,
            status=SmsWalletTransaction.STATUS_PENDING,
            credits=100,
            amount=Decimal("1000.00"),
            reference="SMSWCROSSTENANT02",
        )
        response = self.client.post(f"/api/finance/admin/sms-wallet/cancel/{tx.reference}/")
        self.assertEqual(response.status_code, 404)
        tx.refresh_from_db()
        self.assertEqual(tx.status, SmsWalletTransaction.STATUS_PENDING)

    def test_admin_cannot_see_another_schools_sms_wallet_transaction_history(self):
        from finance.models import SmsWallet
        wallet_b = SmsWallet.objects.create(tenant=self.school_b, balance=500)
        SmsWalletTransaction.objects.create(
            wallet=wallet_b, tx_type=SmsWalletTransaction.PURCHASE, status=SmsWalletTransaction.STATUS_SUCCESS,
            credits=500, amount=Decimal("5000.00"), reference="SMSWCROSSTENANT03",
        )
        response = self.client.get("/api/finance/admin/sms-wallet/transactions/")
        self.assertEqual(response.status_code, 200)
        # Only school A's own welcome-credit transaction should appear - school B's
        # purchase must never leak across the tenant boundary.
        self.assertEqual(response.data["count"], 1)
        self.assertEqual(response.data["results"][0]["tx_type"], SmsWalletTransaction.ADMIN_CREDIT)

    def test_parent_cannot_see_another_familys_fee_breakdown(self):
        from academic.models import Class
        from tenants.models import Tenant as LegacyTenant
        from users.models import ParentProfile, StudentProfile

        legacy_tenant_b = LegacyTenant.objects.create(name=self.school_b.name, slug=self.school_b.schema_name)
        school_class = Class.objects.create(tenant=legacy_tenant_b, name="Basic 1", section="A")
        student_user_b = User.objects.create_user(
            email="student@b.test", password="StudentPass123", first_name="Student", last_name="B",
            role="student", tenant=self.school_b, is_active=True, is_verified=True,
        )
        student_b = StudentProfile.objects.create(
            user=student_user_b, student_id="STB001", admission_number="ADM-B-001",
            admission_date=timezone.localdate(), guardian_name="Guardian", guardian_relation="Parent",
            current_class=school_class,
        )
        fee_b = SchoolFee.objects.create(
            student=student_b, title="Tuition", amount=Decimal("5000.00"),
            due_date=timezone.localdate(), status=SchoolFee.STATUS_PENDING,
        )

        parent_a = User.objects.create_user(
            email="parent@a.test", password="ParentPass123", first_name="Parent", last_name="A",
            role="parent", tenant=self.school_a, is_active=True, is_verified=True,
        )
        ParentProfile.objects.create(user=parent_a)
        self.client.force_authenticate(parent_a)

        response = self.client.post(
            "/api/finance/paystack/breakdown/",
            {"fee_ids": [str(fee_b.id)]},
            format="json",
        )
        self.assertEqual(response.status_code, 404)


class SmsWalletHistoryApiTests(TestCase):
    """API-level coverage for the redesigned SMS Wallet: the 3-row preview, the
    paginated/filterable history endpoint, and the cancel endpoint - all must never
    leak the raw Paystack reference to the admin-facing transaction interface."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(name="SMS History School", schema_name="sms_history_school", is_active=True)
        self.admin = User.objects.create_user(
            email="admin@smshistory.test", password="AdminPass123", first_name="Sms", last_name="Admin",
            role="school_admin", tenant=self.school, is_active=True, is_verified=True,
        )
        self.client = APIClient()
        self.client.force_authenticate(self.admin)

    def test_overview_returns_at_most_three_transactions_newest_first_without_reference(self):
        wallet = get_or_create_sms_wallet(self.school)  # 1 welcome-credit transaction already exists
        for index in range(4):
            SmsWalletTransaction.objects.create(
                wallet=wallet, tx_type=SmsWalletTransaction.DEBIT, status=SmsWalletTransaction.STATUS_SUCCESS,
                credits=-1, balance_before=100, balance_after=99, reference=f"SMSDOVERVIEW{index:03d}",
            )

        response = self.client.get("/api/finance/admin/sms-wallet/")

        self.assertEqual(response.status_code, 200)
        rows = response.data["recent_transactions"]
        self.assertEqual(len(rows), 3)
        for row in rows:
            self.assertNotIn("reference", row)
        created_dates = [row["created_at"] for row in rows]
        self.assertEqual(created_dates, sorted(created_dates, reverse=True))

    def test_overview_flags_low_balance_and_dry_separately(self):
        wallet = get_or_create_sms_wallet(self.school)  # starts at 100, threshold defaults to 50

        response = self.client.get("/api/finance/admin/sms-wallet/")
        self.assertFalse(response.data["wallet"]["is_low_balance"])
        self.assertFalse(response.data["wallet"]["is_dry"])

        wallet.balance = 30
        wallet.save(update_fields=["balance", "updated_at"])
        response = self.client.get("/api/finance/admin/sms-wallet/")
        self.assertTrue(response.data["wallet"]["is_low_balance"])
        self.assertFalse(response.data["wallet"]["is_dry"])

        wallet.balance = 0
        wallet.save(update_fields=["balance", "updated_at"])
        response = self.client.get("/api/finance/admin/sms-wallet/")
        self.assertTrue(response.data["wallet"]["is_low_balance"])
        self.assertTrue(response.data["wallet"]["is_dry"])

    def test_transaction_history_paginates_filters_and_hides_reference(self):
        wallet = get_or_create_sms_wallet(self.school)
        SmsWalletTransaction.objects.create(
            wallet=wallet, tx_type=SmsWalletTransaction.PURCHASE, status=SmsWalletTransaction.STATUS_SUCCESS,
            credits=100, balance_before=100, balance_after=200, reference="SMSWHIST0001",
            narration="SMS credit purchase: 100 units",
        )
        SmsWalletTransaction.objects.create(
            wallet=wallet, tx_type=SmsWalletTransaction.PURCHASE, status=SmsWalletTransaction.STATUS_CANCELLED,
            credits=200, reference="SMSWHIST0002", narration="SMS credit purchase: 200 units",
        )
        SmsWalletTransaction.objects.create(
            wallet=wallet, tx_type=SmsWalletTransaction.DEBIT, status=SmsWalletTransaction.STATUS_SUCCESS,
            credits=-1, balance_before=200, balance_after=199, reference="SMSDHIST0001", narration="Bulk message",
        )

        response = self.client.get("/api/finance/admin/sms-wallet/transactions/?limit=2&page=1")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["limit"], 2)
        self.assertEqual(response.data["page"], 1)
        self.assertEqual(response.data["count"], 4)  # 3 created above + 1 welcome credit
        self.assertEqual(len(response.data["results"]), 2)
        for row in response.data["results"]:
            self.assertNotIn("reference", row)

        status_response = self.client.get("/api/finance/admin/sms-wallet/transactions/?status=cancelled")
        self.assertEqual(status_response.data["count"], 1)
        self.assertEqual(status_response.data["results"][0]["narration"], "SMS credit purchase: 200 units")

        type_response = self.client.get("/api/finance/admin/sms-wallet/transactions/?tx_type=debit")
        self.assertEqual(type_response.data["count"], 1)
        self.assertEqual(type_response.data["results"][0]["tx_type"], SmsWalletTransaction.DEBIT)

        search_response = self.client.get("/api/finance/admin/sms-wallet/transactions/?search=Bulk")
        self.assertEqual(search_response.data["count"], 1)
        self.assertEqual(search_response.data["results"][0]["narration"], "Bulk message")

    def test_cancel_endpoint_transitions_pending_purchase_and_is_idempotent(self):
        wallet = get_or_create_sms_wallet(self.school)
        tx = SmsWalletTransaction.objects.create(
            wallet=wallet, tx_type=SmsWalletTransaction.PURCHASE, status=SmsWalletTransaction.STATUS_PENDING,
            credits=100, amount=Decimal("1000.00"), reference="SMSWCANCELAPI001",
        )

        response = self.client.post(f"/api/finance/admin/sms-wallet/cancel/{tx.reference}/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["status"], SmsWalletTransaction.STATUS_CANCELLED)
        tx.refresh_from_db()
        self.assertEqual(tx.status, SmsWalletTransaction.STATUS_CANCELLED)

        # Idempotent repeat call - still succeeds, status unchanged. (A byte-identical
        # repeat POST within 10s is actually served by middleware.idempotency's cache
        # rather than re-entering the view, so this checks .json() rather than DRF's
        # .data - the view's own pending-only guard is covered directly in
        # SmsWalletTests.test_cancel_is_a_noop_against_an_already_successful_purchase.)
        second_response = self.client.post(f"/api/finance/admin/sms-wallet/cancel/{tx.reference}/")
        self.assertEqual(second_response.status_code, 200)
        self.assertEqual(second_response.json()["status"], SmsWalletTransaction.STATUS_CANCELLED)

    def test_cancel_endpoint_rejects_non_finance_roles(self):
        teacher = User.objects.create_user(
            email="teacher@smshistory.test", password="TeacherPass123", first_name="Teach", last_name="Er",
            role="teacher", tenant=self.school, is_active=True, is_verified=True,
        )
        wallet = get_or_create_sms_wallet(self.school)
        tx = SmsWalletTransaction.objects.create(
            wallet=wallet, tx_type=SmsWalletTransaction.PURCHASE, status=SmsWalletTransaction.STATUS_PENDING,
            credits=100, amount=Decimal("1000.00"), reference="SMSWCANCELAPI002",
        )
        client = APIClient()
        client.force_authenticate(teacher)

        response = client.post(f"/api/finance/admin/sms-wallet/cancel/{tx.reference}/")

        self.assertEqual(response.status_code, 403)
        tx.refresh_from_db()
        self.assertEqual(tx.status, SmsWalletTransaction.STATUS_PENDING)


class PaystackDvaReconciliationTests(TestCase):
    """Regression coverage: a parent's Paystack virtual-account payment must
    reconcile the fee balance and show up on the admin ledger and the
    student's own dashboard - not just trigger a receipt notification."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(
            name="Reconcile School", schema_name="reconcile_school", is_active=True
        )
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)

        self.admin_user = User.objects.create_user(
            email="admin@reconcile.edu", password="AdminPass123", first_name="Admin", last_name="User",
            role="school_admin", tenant=self.school, is_active=True, is_verified=True,
        )
        self.parent_user = User.objects.create_user(
            email="parent@reconcile.edu", password="ParentPass123", first_name="Parent", last_name="User",
            role="parent", tenant=self.school, is_active=True, is_verified=True,
        )
        self.parent_profile = ParentProfile.objects.create(user=self.parent_user)

        self.student_user = User.objects.create_user(
            email="student@reconcile.edu", password="StudentPass123", first_name="Stu", last_name="Dent",
            role="student", tenant=self.school, is_active=True, is_verified=True,
        )
        school_class = Class.objects.create(tenant=self.legacy_tenant, name="Basic 1", section="A")
        self.student = StudentProfile.objects.create(
            user=self.student_user, student_id="STR001", admission_number="ADM-R-001",
            admission_date=timezone.localdate(), guardian_name="Guardian", guardian_relation="Parent",
            current_class=school_class,
        )
        self.parent_profile.children.add(self.student)

        self.fee = SchoolFee.objects.create(
            student=self.student, title="Term Fee", amount=Decimal("50000.00"),
            due_date=timezone.localdate(), status=SchoolFee.STATUS_PENDING,
        )

        self.vac = ParentVirtualAccount.objects.create(
            parent=self.parent_user, tenant=self.school,
            account_number="1234567890", bank_name="Test Bank", account_name="Parent User",
        )

    def test_partial_dva_payment_reconciles_fee_amount_paid(self):
        result = process_virtual_account_payment(
            tenant=self.school,
            account_number=self.vac.account_number,
            amount_naira=Decimal("30000.00"),
            paystack_reference="DVA-TEST-PARTIAL",
        )
        self.assertEqual(result["status"], "success")

        self.fee.refresh_from_db()
        self.assertEqual(self.fee.status, SchoolFee.STATUS_PARTIAL)
        # This is the exact bug: amount_paid on the model was correct, but
        # fee_paid_amount() (what the admin table and student dashboard both
        # read) used to ignore FeeAllocation rows and report 0 here.
        self.assertEqual(fee_paid_amount(self.fee), Decimal("30000.00"))

    def test_full_dva_payment_reconciles_fee_status_and_amount(self):
        process_virtual_account_payment(
            tenant=self.school,
            account_number=self.vac.account_number,
            amount_naira=Decimal("50000.00"),
            paystack_reference="DVA-TEST-FULL",
        )
        self.fee.refresh_from_db()
        self.assertEqual(self.fee.status, SchoolFee.STATUS_PAID)
        self.assertEqual(fee_paid_amount(self.fee), Decimal("50000.00"))

    def test_webhook_credits_dva_bank_transfer_with_null_metadata_and_authorization(self):
        # Reproduces the real shape of a Paystack charge.success webhook for a
        # bank transfer straight into a Dedicated Virtual Account: it never went
        # through our own /paystack/initialize/ flow, so Paystack sends
        # "metadata": null and "authorization": null (present, not omitted) -
        # every DVA bank transfer webhook was raising AttributeError on this
        # shape and getting turned into an HTTP 400, so no transfer was ever
        # credited.
        from finance.services import process_paystack_webhook

        webhook_payload = {
            "event": "charge.success",
            "data": {
                "reference": "DVA-REAL-SHAPE-001",
                "channel": "dedicated_nuban",
                "amount": 3000000,
                "metadata": None,
                "authorization": None,
                "dedicated_account": {"account_number": self.vac.account_number},
            },
        }

        result = process_paystack_webhook(webhook_payload)

        self.assertEqual(result["status"], "success")
        self.fee.refresh_from_db()
        self.assertEqual(self.fee.status, SchoolFee.STATUS_PARTIAL)
        self.assertEqual(fee_paid_amount(self.fee), Decimal("30000.00"))

    def test_dva_payment_appears_on_admin_finance_ledger(self):
        process_virtual_account_payment(
            tenant=self.school,
            account_number=self.vac.account_number,
            amount_naira=Decimal("50000.00"),
            paystack_reference="DVA-TEST-LEDGER",
        )
        tx = Transaction.objects.get(paystack_ref="DVA-TEST-LEDGER")

        client = APIClient()
        client.force_authenticate(self.admin_user)
        response = client.get("/api/finance/admin/overview/")

        self.assertEqual(response.status_code, 200)
        ledger_ids = [row["id"] for row in response.data["transaction_history"]]
        self.assertIn(str(tx.id), ledger_ids)

    def test_dva_payment_writes_a_finance_ledger_log_entry(self):
        process_virtual_account_payment(
            tenant=self.school,
            account_number=self.vac.account_number,
            amount_naira=Decimal("50000.00"),
            paystack_reference="DVA-TEST-AUDIT",
        )
        self.assertTrue(
            FinanceLedgerLog.objects.filter(tenant=self.school, reference="DVA-TEST-AUDIT").exists()
        )

    def test_dva_payment_appears_in_students_own_wallet_transactions(self):
        process_virtual_account_payment(
            tenant=self.school,
            account_number=self.vac.account_number,
            amount_naira=Decimal("50000.00"),
            paystack_reference="DVA-TEST-STUDENT",
        )
        tx = Transaction.objects.get(paystack_ref="DVA-TEST-STUDENT")

        client = APIClient()
        client.force_authenticate(self.student_user)
        response = client.get("/api/finance/wallet/")

        self.assertEqual(response.status_code, 200)
        transaction_ids = [row["id"] for row in response.data["transactions"]]
        self.assertIn(str(tx.id), transaction_ids)

    def test_dva_payment_sets_school_id_from_parents_tenant(self):
        process_virtual_account_payment(
            tenant=None,  # simulates Paystack metadata not resolving a tenant
            account_number=self.vac.account_number,
            amount_naira=Decimal("50000.00"),
            paystack_reference="DVA-TEST-NOTENANT",
        )
        # school_id is a UUIDField storing the (int) SchoolTenant pk - filtering
        # the same way the admin ledger query does is the real contract here.
        self.assertTrue(
            Transaction.objects.filter(paystack_ref="DVA-TEST-NOTENANT", school_id=self.school.id).exists()
        )

    def test_second_partial_payment_sms_shows_true_outstanding_not_stale_figure(self):
        """Regression: the SMS used to compute 'Outstanding' as fee_total minus
        only *this* transaction's amount, ignoring what was already paid
        before - so a second payment's SMS showed a stale, too-high balance."""
        self.parent_user.phone = "+2348012345678"
        self.parent_user.save(update_fields=["phone"])

        with patch("finance.services._dispatch_wallet_sms") as mock_sms:
            mock_sms.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}
            process_virtual_account_payment(
                tenant=self.school, account_number=self.vac.account_number,
                amount_naira=Decimal("20000.00"), paystack_reference="DVA-TEST-FIRST",
            )
            process_virtual_account_payment(
                tenant=self.school, account_number=self.vac.account_number,
                amount_naira=Decimal("20000.00"), paystack_reference="DVA-TEST-SECOND",
            )

        self.fee.refresh_from_db()
        self.assertEqual(self.fee.amount_paid, Decimal("40000.00"))
        second_call_message = mock_sms.call_args_list[1].args[1]
        # True outstanding after both payments: 50000 - 40000 = 10000.
        self.assertIn("Outstanding: 10,000", second_call_message)
        self.assertNotIn("Outstanding: 30,000", second_call_message)

    def test_stuck_pending_transaction_is_retried_not_treated_as_duplicate(self):
        """Regression: a Transaction left at allocation_status=PENDING (the
        shape a prior attempt leaves behind if it raised partway through
        allocation - the webhook view turns that into an HTTP 400, and
        Paystack retries the same reference) used to be treated exactly like
        an already-processed payment and skipped forever, permanently
        stranding the money with nothing to show for it on the fee."""
        stuck_tx = Transaction.objects.create(
            tx_type=Transaction.SPLIT_PAYMENT,
            status=Transaction.STATUS_SUCCESS,
            amount=Decimal("50000.00"),
            reference="DVA-STUCK-REF",
            paystack_ref="DVA-TEST-STUCK",
            provider="paystack",
            narration="Virtual account payment — Parent User",
            parent_id=self.parent_user.id,
            school_id=self.school.id,
            tuition_amount=Decimal("50000.00"),
            allocation_status=Transaction.ALLOCATION_PENDING,
        )
        self.assertEqual(FeeAllocation.objects.filter(transaction=stuck_tx).count(), 0)

        result = process_virtual_account_payment(
            tenant=self.school,
            account_number=self.vac.account_number,
            amount_naira=Decimal("50000.00"),
            paystack_reference="DVA-TEST-STUCK",
        )

        self.assertEqual(result["status"], "success")
        self.assertEqual(Transaction.objects.filter(paystack_ref="DVA-TEST-STUCK").count(), 1)
        stuck_tx.refresh_from_db()
        self.assertEqual(stuck_tx.allocation_status, Transaction.ALLOCATION_ALLOCATED)
        self.fee.refresh_from_db()
        self.assertEqual(self.fee.status, SchoolFee.STATUS_PAID)
        self.assertEqual(fee_paid_amount(self.fee), Decimal("50000.00"))
        self.assertTrue(FeeAllocation.objects.filter(transaction=stuck_tx, fee=self.fee).exists())

    def test_fully_allocated_transaction_is_still_skipped_as_duplicate(self):
        """A Transaction that already finished allocating must still be
        skipped on a retry/redelivery - only a stuck PENDING one should be
        retried, never one that already moved real money."""
        done_tx = Transaction.objects.create(
            tx_type=Transaction.SPLIT_PAYMENT,
            status=Transaction.STATUS_SUCCESS,
            amount=Decimal("50000.00"),
            reference="DVA-DONE-REF",
            paystack_ref="DVA-TEST-DONE",
            provider="paystack",
            narration="Virtual account payment — Parent User",
            parent_id=self.parent_user.id,
            school_id=self.school.id,
            tuition_amount=Decimal("50000.00"),
            allocation_status=Transaction.ALLOCATION_ALLOCATED,
        )

        result = process_virtual_account_payment(
            tenant=self.school,
            account_number=self.vac.account_number,
            amount_naira=Decimal("50000.00"),
            paystack_reference="DVA-TEST-DONE",
        )

        self.assertEqual(result["status"], "duplicate")
        self.assertEqual(Transaction.objects.filter(paystack_ref="DVA-TEST-DONE").count(), 1)
        self.fee.refresh_from_db()
        self.assertEqual(self.fee.status, SchoolFee.STATUS_PENDING)
        self.assertEqual(FeeAllocation.objects.filter(transaction=done_tx).count(), 0)


class FeeReminderSecureLinkTests(TestCase):
    """Fee reminder SMS (single-parent and bulk-personalized) must include a
    secure /r/<code> bill link, same as report cards and broadsheets."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(name="Reminder School", schema_name="reminder_school", is_active=True)
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        self.parent_user = User.objects.create_user(
            email="parent@reminder.edu", password="ParentPass123", first_name="Parent", last_name="User",
            role="parent", tenant=self.school, is_active=True, is_verified=True, phone="+2348012340001",
        )
        self.parent_profile = ParentProfile.objects.create(user=self.parent_user, preferred_contact="sms")
        self.student_user = User.objects.create_user(
            email="student@reminder.edu", password="StudentPass123", first_name="Stu", last_name="Dent",
            role="student", tenant=self.school, is_active=True, is_verified=True,
        )
        school_class = Class.objects.create(tenant=self.legacy_tenant, name="Basic 1", section="A")
        self.student = StudentProfile.objects.create(
            user=self.student_user, student_id="STR900", admission_number="ADM-R-900",
            admission_date=timezone.localdate(), guardian_name="Guardian", guardian_relation="Parent",
            current_class=school_class,
        )
        self.parent_profile.children.add(self.student)
        self.fee = SchoolFee.objects.create(
            student=self.student, title="Term Fee", amount=Decimal("50000.00"),
            due_date=timezone.localdate(), status=SchoolFee.STATUS_PENDING,
        )

    @patch("finance.services._dispatch_wallet_sms")
    def test_single_sms_reminder_includes_working_bill_link_within_char_limit(self, mock_send):
        mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}

        result = send_parent_virtual_account_fee_reminder(self.parent_user)

        self.assertTrue(result["success"], result)
        sent_message = mock_send.call_args.args[1]
        self.assertLessEqual(len(sent_message), SMS_CHAR_LIMIT)
        link = PaymentReceiptLink.objects.get(receipt_type="bill")
        self.assertIn("/r/" + link.short_code, sent_message)
        self.assertEqual(link.data["students"][0]["total_outstanding"], "50000.00")

    @patch("finance.services._dispatch_wallet_sms")
    def test_bulk_personalized_sms_reminder_includes_bill_link(self, mock_send):
        mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}

        results = send_bulk_message_to_parents(
            self.school, [self.parent_user.id], "sms", "", personalize=True,
        )

        self.assertEqual(results["sent"], 1, results)
        sent_message = mock_send.call_args.args[1]
        self.assertLessEqual(len(sent_message), SMS_CHAR_LIMIT)
        link = PaymentReceiptLink.objects.get(receipt_type="bill")
        self.assertIn("/r/" + link.short_code, sent_message)


class FeeInsightNotificationTests(TestCase):
    """generate_fee_insight_notifications surfaces overdue fees to a school's
    admins via the normal in-app Notification/bell path (GlobalNotificationBell),
    not just inside the AI chat widget - with an AI-phrased message when
    available and a plain template otherwise."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(name="Insight School", schema_name="insight_school", is_active=True)
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        self.admin_user = User.objects.create_user(
            email="admin@insight.edu", password="AdminPass123", first_name="Ada", last_name="Min",
            role="school_admin", tenant=self.school, is_active=True, is_verified=True,
        )
        self.student_user = User.objects.create_user(
            email="student@insight.edu", password="StudentPass123", first_name="Stu", last_name="Dent",
            role="student", tenant=self.school, is_active=True, is_verified=True,
        )
        school_class = Class.objects.create(tenant=self.legacy_tenant, name="Basic 1", section="A")
        self.student = StudentProfile.objects.create(
            user=self.student_user, student_id="INS900", admission_number="ADM-INS-900",
            admission_date=timezone.localdate(), guardian_name="Guardian", guardian_relation="Parent",
            current_class=school_class,
        )

    @patch("core.ai_insights.generate_ai_opinion")
    def test_overdue_fee_notifies_admin_with_ai_phrased_message(self, mock_opinion):
        from datetime import timedelta

        mock_opinion.return_value = "Three fees are overdue - consider a reminder blast."
        SchoolFee.objects.create(
            student=self.student, title="Term Fee", amount=Decimal("50000.00"),
            due_date=timezone.localdate() - timedelta(days=3), status=SchoolFee.STATUS_PENDING,
        )

        created = generate_fee_insight_notifications()

        self.assertEqual(created, 1)
        notification = Notification.objects.get(user=self.admin_user, event_type="ai_fee_insight")
        self.assertEqual(notification.message, "Three fees are overdue - consider a reminder blast.")
        self.assertEqual(notification.title, "Overdue fees need attention")
        self.assertTrue(mock_opinion.called)

    @patch("core.ai_insights.generate_ai_opinion")
    def test_falls_back_to_template_when_ai_unavailable(self, mock_opinion):
        from datetime import timedelta

        mock_opinion.return_value = None
        SchoolFee.objects.create(
            student=self.student, title="Term Fee", amount=Decimal("50000.00"),
            due_date=timezone.localdate() - timedelta(days=3), status=SchoolFee.STATUS_PENDING,
        )

        created = generate_fee_insight_notifications()

        self.assertEqual(created, 1)
        notification = Notification.objects.get(user=self.admin_user, event_type="ai_fee_insight")
        self.assertIn("NGN 50,000.00", notification.message)
        self.assertIn("past their due date", notification.message)

    @patch("core.ai_insights.generate_ai_opinion")
    def test_no_notification_when_fee_not_yet_due(self, mock_opinion):
        from datetime import timedelta

        SchoolFee.objects.create(
            student=self.student, title="Term Fee", amount=Decimal("50000.00"),
            due_date=timezone.localdate() + timedelta(days=3), status=SchoolFee.STATUS_PENDING,
        )

        created = generate_fee_insight_notifications()

        self.assertEqual(created, 0)
        self.assertFalse(Notification.objects.filter(event_type="ai_fee_insight").exists())
        mock_opinion.assert_not_called()

    @patch("core.ai_insights.generate_ai_opinion")
    def test_paid_fee_past_due_date_is_not_counted(self, mock_opinion):
        from datetime import timedelta

        SchoolFee.objects.create(
            student=self.student, title="Term Fee", amount=Decimal("50000.00"),
            due_date=timezone.localdate() - timedelta(days=3), status=SchoolFee.STATUS_PAID,
        )

        created = generate_fee_insight_notifications()

        self.assertEqual(created, 0)
        mock_opinion.assert_not_called()

    @patch("core.ai_insights.generate_ai_opinion")
    def test_unresolved_backlog_is_not_renotified_within_seven_days(self, mock_opinion):
        from datetime import timedelta

        mock_opinion.return_value = "Heads up about overdue fees."
        SchoolFee.objects.create(
            student=self.student, title="Term Fee", amount=Decimal("50000.00"),
            due_date=timezone.localdate() - timedelta(days=3), status=SchoolFee.STATUS_PENDING,
        )

        first_run = generate_fee_insight_notifications()
        second_run = generate_fee_insight_notifications()

        self.assertEqual(first_run, 1)
        self.assertEqual(second_run, 0)
        self.assertEqual(Notification.objects.filter(event_type="ai_fee_insight").count(), 1)


class CreditBalanceCarryForwardTests(TestCase):
    """Overpayment across all three payment paths (Paystack checkout, DVA bank
    transfer, manually-matched bank payment) must land as a real credit on the
    student's own Wallet - not be silently dropped - and that credit must
    then carry forward and auto-pay a later term's fees with no extra code."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(
            name="Credit School", schema_name="credit_school", is_active=True
        )
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)

        self.parent_user = User.objects.create_user(
            email="parent@credit.edu", password="ParentPass123", first_name="Parent", last_name="User",
            role="parent", tenant=self.school, is_active=True, is_verified=True,
        )
        self.parent_profile = ParentProfile.objects.create(user=self.parent_user)

        self.student_user = User.objects.create_user(
            email="student@credit.edu", password="StudentPass123", first_name="Stu", last_name="Dent",
            role="student", tenant=self.school, is_active=True, is_verified=True,
        )
        self.school_class = Class.objects.create(tenant=self.legacy_tenant, name="Basic 1", section="A")
        self.student = StudentProfile.objects.create(
            user=self.student_user, student_id="CRD001", admission_number="ADM-C-001",
            admission_date=timezone.localdate(), guardian_name="Guardian", guardian_relation="Parent",
            current_class=self.school_class,
        )
        self.parent_profile.children.add(self.student)

        self.fee = SchoolFee.objects.create(
            student=self.student, title="Term Fee", amount=Decimal("50000.00"),
            due_date=timezone.localdate(), status=SchoolFee.STATUS_PENDING,
        )

    def _wallet_balance(self):
        wallet = Wallet.objects.filter(user=self.student_user).first()
        return wallet.balance if wallet else Decimal("0.00")

    def test_overpaid_paystack_checkout_credits_student_wallet(self):
        tx = Transaction.objects.create(
            tx_type=Transaction.SPLIT_PAYMENT,
            status=Transaction.STATUS_SUCCESS,
            amount=Decimal("60300.00"),
            reference="PSK-OVERPAY-1",
            parent_id=self.parent_user.id,
        )
        result = allocate_split_payment(
            parent_id=self.parent_user.id,
            amount_paid=Decimal("60300.00"),  # fee (50000) + schooldom fee (150) + ~300 flat fee + 9850 genuine surplus
            paystack_ref="PSK-OVERPAY-1",
            transaction_id=tx.id,
        )
        self.fee.refresh_from_db()
        self.assertEqual(self.fee.status, SchoolFee.STATUS_PAID)
        self.assertGreater(result["overpayment"], 0)

        self.assertEqual(self._wallet_balance(), Decimal(str(result["overpayment"])))
        self.assertTrue(
            Transaction.objects.filter(
                wallet__user=self.student_user, tx_type=Transaction.ADJUSTMENT_CREDIT, reference__startswith="OVP",
            ).exists()
        )

    def test_overpaid_dva_payment_credits_student_wallet(self):
        vac = ParentVirtualAccount.objects.create(
            parent=self.parent_user, tenant=self.school,
            account_number="1112223334", bank_name="Test Bank", account_name="Parent User",
        )
        result = process_virtual_account_payment(
            tenant=self.school,
            account_number=vac.account_number,
            amount_naira=Decimal("70000.00"),  # 50000 fee + 20000 genuine surplus
            paystack_reference="DVA-OVERPAY-1",
        )
        self.assertEqual(result["status"], "success")

        self.fee.refresh_from_db()
        self.assertEqual(self.fee.status, SchoolFee.STATUS_PAID)
        self.assertEqual(self._wallet_balance(), Decimal("20000.00"))

        tx = Transaction.objects.get(paystack_ref="DVA-OVERPAY-1")
        self.assertEqual(tx.allocation_status, Transaction.ALLOCATION_ALLOCATED)

        # Re-processing the same reference must not double-credit (existing
        # duplicate-payment guard covers the new credit too).
        process_virtual_account_payment(
            tenant=self.school, account_number=vac.account_number,
            amount_naira=Decimal("70000.00"), paystack_reference="DVA-OVERPAY-1",
        )
        self.assertEqual(self._wallet_balance(), Decimal("20000.00"))

    def test_manual_bank_payment_leftover_credits_student_wallet(self):
        payment = BankPayment.objects.create(
            tenant=self.school, amount=Decimal("65000.00"),
            narration="Test transfer", bank_reference="BANK-OVERPAY-1",
        )
        apply_bank_payment_to_student(payment, self.student)

        self.fee.refresh_from_db()
        self.assertEqual(self.fee.status, SchoolFee.STATUS_PAID)
        self.assertEqual(self._wallet_balance(), Decimal("15000.00"))

        payment.refresh_from_db()
        self.assertEqual(payment.unapplied_amount, Decimal("0.00"))
        self.assertEqual(payment.status, BankPayment.STATUS_CONFIRMED)
        self.assertTrue(
            Transaction.objects.filter(
                wallet__user=self.student_user, tx_type=Transaction.ADJUSTMENT_CREDIT,
                metadata__bank_payment_id=str(payment.id),
            ).exists()
        )

    def test_credit_balance_auto_pays_a_new_terms_fee_with_no_extra_code(self):
        """The whole point of the feature: once a credit balance correctly
        lands in the wallet, the existing sync-then-sweep pattern (already
        used by the Fees screen) must carry it into a brand new fee with no
        term-transition-specific code required."""
        # Give the fee an existing overpaid credit balance directly (isolating
        # this test from exactly *how* the credit got there).
        wallet = ensure_student_wallet(self.student_user)
        wallet.balance = Decimal("30000.00")
        wallet.save(update_fields=["balance"])
        self.fee.status = SchoolFee.STATUS_PAID
        self.fee.amount_paid = self.fee.amount
        self.fee.save(update_fields=["status", "amount_paid"])

        # "Next term" - a brand new ClassFee the admin creates for the class.
        ClassFee.objects.create(
            school_class=self.school_class, title="Next Term Fee",
            amount=Decimal("25000.00"), due_date=timezone.localdate(), is_active=True,
        )

        # Exactly what finance/views.py's Fees-screen path does.
        sync_student_class_fees(self.student, actor=self.student_user)
        process_due_fees(self.student, actor=self.student_user)

        new_fee = SchoolFee.objects.get(title="Next Term Fee", student=self.student)
        self.assertEqual(new_fee.status, SchoolFee.STATUS_PAID)
        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, Decimal("5000.00"))
        self.assertTrue(
            Transaction.objects.filter(
                wallet=wallet, tx_type=Transaction.FEE_DEBIT, metadata__fee_id=str(new_fee.id),
            ).exists()
        )

    def test_parent_dashboard_sweeps_existing_wallet_credit_onto_a_new_fee(self):
        """A parent who only ever uses the parent portal (never opens the
        student's own Fees screen, where the sync-then-sweep already ran)
        must still see an existing wallet credit applied to a fee that only
        becomes due after the credit landed - otherwise the dashboard shows
        an "Overpayment" balance sitting right next to a fee of the same
        amount still marked outstanding, with nothing to reconcile the two."""
        wallet = ensure_student_wallet(self.student_user)
        wallet.balance = Decimal("30000.00")
        wallet.save(update_fields=["balance"])
        self.fee.status = SchoolFee.STATUS_PAID
        self.fee.amount_paid = self.fee.amount
        self.fee.save(update_fields=["status", "amount_paid"])

        ClassFee.objects.create(
            school_class=self.school_class, title="Next Term Fee",
            amount=Decimal("25000.00"), due_date=timezone.localdate(), is_active=True,
        )

        client = APIClient()
        client.force_authenticate(self.parent_user)
        response = client.get("/api/finance/parent/dashboard/")
        self.assertEqual(response.status_code, 200)

        new_fee = SchoolFee.objects.get(title="Next Term Fee", student=self.student)
        self.assertEqual(new_fee.status, SchoolFee.STATUS_PAID)
        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, Decimal("5000.00"))

        child_row = next(c for c in response.data["children"] if c["id"] == str(self.student.id))
        fee_row = next(f for f in child_row["fees"] if f["title"] == "Next Term Fee")
        self.assertEqual(fee_row["status"], SchoolFee.STATUS_PAID)
        self.assertEqual(fee_row["remaining"], 0.0)

    def test_dva_overpayment_with_no_student_is_logged_not_lost(self):
        """A DVA payment against a parent with zero children can't be
        credited anywhere - it must be flagged for reconciliation, not
        silently discarded."""
        childless_parent = User.objects.create_user(
            email="childless@credit.edu", password="ParentPass123", role="parent",
            tenant=self.school, is_active=True, is_verified=True,
        )
        ParentProfile.objects.create(user=childless_parent)
        vac = ParentVirtualAccount.objects.create(
            parent=childless_parent, tenant=self.school,
            account_number="9998887776", bank_name="Test Bank", account_name="Childless Parent",
        )
        result = process_virtual_account_payment(
            tenant=self.school, account_number=vac.account_number,
            amount_naira=Decimal("10000.00"), paystack_reference="DVA-NOCHILD-1",
        )
        self.assertEqual(result["status"], "success")
        tx = Transaction.objects.get(paystack_ref="DVA-NOCHILD-1")
        self.assertEqual(tx.allocation_status, Transaction.ALLOCATION_OVERPAID)
        self.assertTrue(
            FinanceLedgerLog.objects.filter(action="overpayment_uncredited", reference="DVA-NOCHILD-1").exists()
        )


class ManualWalletCreditApplicationTests(TestCase):
    """The admin-facing counterpart to the automatic due-fee sweep: a Bill
    invoice (auto_deduct=False) is deliberately never auto-settled from an
    existing wallet credit, so without this, the only way to apply one was a
    developer running a one-off script (see the Emmanuel Udeze incident,
    2026-10-30 - a DVA transfer landed before his Bill existed, banked as
    wallet credit, and then just sat there next to the outstanding invoice
    with no code path able to reconcile the two)."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(
            name="Credit Apply School", schema_name="credit_apply_school", is_active=True
        )
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        self.admin = User.objects.create_user(
            email="admin@creditapply.edu", password="AdminPass123", first_name="Admin", last_name="User",
            role="school_admin", tenant=self.school, is_active=True, is_verified=True,
        )
        self.student_user = User.objects.create_user(
            email="student@creditapply.edu", password="StudentPass123", first_name="Stu", last_name="Dent",
            role="student", tenant=self.school, is_active=True, is_verified=True,
        )
        self.school_class = Class.objects.create(tenant=self.legacy_tenant, name="Basic 1", section="A")
        self.student = StudentProfile.objects.create(
            user=self.student_user, student_id="CAP001", admission_number="ADM-CAP-001",
            admission_date=timezone.localdate(), guardian_name="Guardian", guardian_relation="Parent",
            current_class=self.school_class,
        )
        self.fee = SchoolFee.objects.create(
            student=self.student, title="October Invoice", amount=Decimal("11500.00"),
            due_date=timezone.localdate(), status=SchoolFee.STATUS_PENDING, auto_deduct=False,
        )
        self.client = APIClient()
        self.client.force_authenticate(self.admin)

    def _give_wallet_credit(self, amount):
        wallet = ensure_student_wallet(self.student_user)
        wallet.balance = Decimal(str(amount))
        wallet.save(update_fields=["balance"])
        return wallet

    def test_full_credit_settles_a_bill_fee_that_auto_deduct_would_never_touch(self):
        from finance.services import get_or_create_admin_wallet

        wallet = self._give_wallet_credit("11500.00")
        admin_wallet = get_or_create_admin_wallet(self.school)

        response = self.client.post(f"/api/finance/admin/fees/{self.fee.id}/apply-wallet-credit/")

        self.assertEqual(response.status_code, 200)
        self.fee.refresh_from_db()
        wallet.refresh_from_db()
        admin_wallet.refresh_from_db()
        self.assertEqual(self.fee.status, SchoolFee.STATUS_PAID)
        self.assertEqual(wallet.balance, Decimal("0.00"))
        self.assertEqual(admin_wallet.balance, Decimal("11500.00"))
        self.assertTrue(
            Transaction.objects.filter(
                wallet=wallet, tx_type=Transaction.FEE_DEBIT, metadata__fee_id=str(self.fee.id),
            ).exists()
        )

    def test_partial_credit_leaves_the_fee_partially_paid(self):
        wallet = self._give_wallet_credit("4000.00")

        response = self.client.post(f"/api/finance/admin/fees/{self.fee.id}/apply-wallet-credit/")

        self.assertEqual(response.status_code, 200)
        self.fee.refresh_from_db()
        wallet.refresh_from_db()
        self.assertEqual(self.fee.status, SchoolFee.STATUS_PARTIAL)
        self.assertEqual(wallet.balance, Decimal("0.00"))
        self.assertEqual(fee_outstanding_amount(self.fee), Decimal("7500.00"))

    def test_no_wallet_credit_is_a_clean_400_not_a_crash(self):
        response = self.client.post(f"/api/finance/admin/fees/{self.fee.id}/apply-wallet-credit/")

        self.assertEqual(response.status_code, 400)
        self.fee.refresh_from_db()
        self.assertEqual(self.fee.status, SchoolFee.STATUS_PENDING)

    def test_already_fully_paid_fee_is_rejected(self):
        self._give_wallet_credit("11500.00")
        self.fee.status = SchoolFee.STATUS_PAID
        self.fee.save(update_fields=["status"])

        response = self.client.post(f"/api/finance/admin/fees/{self.fee.id}/apply-wallet-credit/")

        self.assertEqual(response.status_code, 400)

    def test_non_finance_role_is_forbidden(self):
        self._give_wallet_credit("11500.00")
        teacher = User.objects.create_user(
            email="teacher@creditapply.edu", password="TeacherPass123", role="teacher",
            tenant=self.school, is_active=True, is_verified=True,
        )
        client = APIClient()
        client.force_authenticate(teacher)

        response = client.post(f"/api/finance/admin/fees/{self.fee.id}/apply-wallet-credit/")

        self.assertEqual(response.status_code, 403)
        self.fee.refresh_from_db()
        self.assertEqual(self.fee.status, SchoolFee.STATUS_PENDING)

    def test_cannot_apply_credit_to_another_schools_fee(self):
        other_school = SchoolTenant.objects.create(name="Other School CAP", schema_name="other_school_cap", is_active=True)
        other_admin = User.objects.create_user(
            email="admin@othercap.edu", password="AdminPass123", role="school_admin",
            tenant=other_school, is_active=True, is_verified=True,
        )
        self._give_wallet_credit("11500.00")
        client = APIClient()
        client.force_authenticate(other_admin)

        response = client.post(f"/api/finance/admin/fees/{self.fee.id}/apply-wallet-credit/")

        self.assertEqual(response.status_code, 404)
        self.fee.refresh_from_db()
        self.assertEqual(self.fee.status, SchoolFee.STATUS_PENDING)


class DailyFinanceReconciliationCommandTests(TestCase):
    """The daily cron safeguard added after the Emmanuel Udeze incident:
    catch a stuck DVA payment or an unswept wallet credit automatically,
    before a parent has to notice and complain."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(
            name="Daily Recon School", schema_name="daily_recon_school", is_active=True
        )
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        self.student_user = User.objects.create_user(
            email="student@dailyrecon.edu", password="StudentPass123", first_name="Stu", last_name="Dent",
            role="student", tenant=self.school, is_active=True, is_verified=True,
        )
        school_class = Class.objects.create(tenant=self.legacy_tenant, name="Basic 1", section="A")
        self.student = StudentProfile.objects.create(
            user=self.student_user, student_id="DRC001", admission_number="ADM-DRC-001",
            admission_date=timezone.localdate(), guardian_name="Guardian", guardian_relation="Parent",
            current_class=school_class,
        )

    def _empty_paystack_page(self):
        response = Mock()
        response.json.return_value = {"status": True, "data": [], "meta": {"pageCount": 1}}
        return response

    def test_nothing_found_prints_clean_message_and_sends_no_email(self):
        from django.core.management import call_command

        with patch("requests.get", return_value=self._empty_paystack_page()), \
             patch.dict(os.environ, {"FINANCE_ALERT_EMAIL": "ops@example.com"}):
            out = io.StringIO()
            call_command("daily_finance_reconciliation", stdout=out)

        self.assertIn("nothing found", out.getvalue().lower())
        self.assertEqual(len(mail.outbox), 0)

    def test_unswept_wallet_credit_is_found_and_emailed(self):
        from django.core.management import call_command

        SchoolFee.objects.create(
            student=self.student, title="October Invoice", amount=Decimal("11500.00"),
            due_date=timezone.localdate(), status=SchoolFee.STATUS_PENDING, auto_deduct=False,
        )
        wallet = ensure_student_wallet(self.student_user)
        wallet.balance = Decimal("11500.00")
        wallet.save(update_fields=["balance"])

        with patch("requests.get", return_value=self._empty_paystack_page()), \
             patch.dict(os.environ, {"FINANCE_ALERT_EMAIL": "ops@example.com"}):
            out = io.StringIO()
            call_command("daily_finance_reconciliation", stdout=out)

        self.assertIn("Dent Stu", out.getvalue())
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("ops@example.com", mail.outbox[0].to)
        self.assertIn("Dent Stu", mail.outbox[0].body)

    def test_no_alert_email_configured_still_prints_findings(self):
        from django.core.management import call_command

        SchoolFee.objects.create(
            student=self.student, title="October Invoice", amount=Decimal("11500.00"),
            due_date=timezone.localdate(), status=SchoolFee.STATUS_PENDING,
        )
        wallet = ensure_student_wallet(self.student_user)
        wallet.balance = Decimal("5000.00")
        wallet.save(update_fields=["balance"])

        with patch("requests.get", return_value=self._empty_paystack_page()), \
             patch.dict(os.environ, {}, clear=False):
            os.environ.pop("FINANCE_ALERT_EMAIL", None)
            out = io.StringIO()
            call_command("daily_finance_reconciliation", stdout=out)

        self.assertIn("Dent Stu", out.getvalue())
        self.assertIn("FINANCE_ALERT_EMAIL is not set", out.getvalue())
        self.assertEqual(len(mail.outbox), 0)

    def test_a_fully_paid_fee_does_not_count_as_unswept_credit(self):
        from django.core.management import call_command

        SchoolFee.objects.create(
            student=self.student, title="Paid Invoice", amount=Decimal("5000.00"),
            due_date=timezone.localdate(), status=SchoolFee.STATUS_PAID,
        )
        wallet = ensure_student_wallet(self.student_user)
        wallet.balance = Decimal("2000.00")
        wallet.save(update_fields=["balance"])

        with patch("requests.get", return_value=self._empty_paystack_page()):
            out = io.StringIO()
            call_command("daily_finance_reconciliation", stdout=out)

        self.assertIn("nothing found", out.getvalue().lower())

    def test_a_stuck_dva_payment_is_surfaced(self):
        from django.core.management import call_command

        def fake_get(url, headers, params, timeout):
            response = Mock()
            response.json.return_value = {
                "status": True,
                "data": [{
                    "channel": "dedicated_nuban",
                    "reference": "DAILYRECON-STUCK-1",
                    "amount": 500000,
                    "customer": {"email": "parent@dailyrecon.edu"},
                }],
                "meta": {"pageCount": 1},
            }
            return response

        with patch("requests.get", side_effect=fake_get):
            out = io.StringIO()
            call_command("daily_finance_reconciliation", stdout=out)

        self.assertIn("DAILYRECON-STUCK-1", out.getvalue())
        self.assertIn("Stuck DVA payments", out.getvalue())


class CashPaymentTests(TestCase):
    """Walk-in cash payments skip the bank-transfer unmatched/recover queue -
    the admin already knows the student, so record_cash_payment applies the
    money immediately and tags it so it's distinguishable from real bank
    transfers in the same BankPayment table."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(
            name="Cash School", schema_name="cash_school", is_active=True
        )
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)

        self.admin_user = User.objects.create_user(
            email="admin@cash.edu", password="AdminPass123", first_name="Ada", last_name="Min",
            role="school_admin", tenant=self.school, is_active=True, is_verified=True,
        )

        self.student_user = User.objects.create_user(
            email="student@cash.edu", password="StudentPass123", first_name="Stu", last_name="Dent",
            role="student", tenant=self.school, is_active=True, is_verified=True,
        )
        self.school_class = Class.objects.create(tenant=self.legacy_tenant, name="Basic 1", section="A")
        self.student = StudentProfile.objects.create(
            user=self.student_user, student_id="CSH001", admission_number="ADM-CSH-001",
            admission_date=timezone.localdate(), guardian_name="Guardian", guardian_relation="Parent",
            current_class=self.school_class,
        )

        self.fee = SchoolFee.objects.create(
            student=self.student, title="Term Fee", amount=Decimal("20000.00"),
            due_date=timezone.localdate(), status=SchoolFee.STATUS_PENDING,
        )

    def test_record_cash_payment_pays_fee_and_tags_payment_method(self):
        payment = record_cash_payment(self.student, Decimal("20000.00"), note="Paid at front desk", actor=self.admin_user)
        self.fee.refresh_from_db()
        self.assertEqual(self.fee.status, SchoolFee.STATUS_PAID)
        self.assertEqual(payment.status, BankPayment.STATUS_CONFIRMED)
        self.assertEqual(payment.metadata.get("payment_method"), "cash")
        self.assertEqual(payment.metadata.get("note"), "Paid at front desk")
        self.assertTrue(payment.bank_reference.startswith("CSH"))

    def test_record_cash_payment_overpayment_credits_wallet(self):
        payment = record_cash_payment(self.student, Decimal("25000.00"), actor=self.admin_user)
        self.fee.refresh_from_db()
        self.assertEqual(self.fee.status, SchoolFee.STATUS_PAID)
        wallet = Wallet.objects.get(user=self.student_user)
        self.assertEqual(wallet.balance, Decimal("5000.00"))
        self.assertEqual(payment.applied_amount, Decimal("20000.00"))

    def test_record_cash_payment_rejects_non_positive_amount(self):
        with self.assertRaises(ValueError):
            record_cash_payment(self.student, Decimal("0.00"), actor=self.admin_user)

    @patch("finance.services._dispatch_wallet_sms")
    def test_a_recorded_payments_receipt_texts_the_guardian_and_bills_the_school(self, mock_send):
        """A payment an admin recorded in person (cash, POS, a bank transfer
        typed into the form) is an ordinary billed message: the school already
        has independent proof it was paid (it was standing at the till), so
        texting a receipt too is a service like any other, not a free courtesy."""
        self.student.guardian_phone = "2348012345678"
        self.student.save(update_fields=["guardian_phone"])
        wallet = get_or_create_sms_wallet(self.school)
        wallet.balance = 25
        wallet.save(update_fields=["balance", "updated_at"])
        mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}

        payment = record_cash_payment(self.student, Decimal("20000.00"), actor=self.admin_user)
        result = send_payment_receipt_sms(payment)

        self.assertTrue(result["sent"])
        self.assertEqual(result["phone"], "2348012345678")
        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, 24)  # billed, unlike an auto-reconciled payment's receipt

        log = SmsMessageLog.objects.get(category=SmsMessageLog.RECEIPT)
        self.assertEqual(log.credits_charged, 1)
        self.assertEqual(log.delivery_status, SmsMessageLog.SENT)
        # The receipt link is the whole point of the message.
        self.assertIn("/r/", log.message)
        self.assertTrue(PaymentReceiptLink.objects.filter(tenant=self.school).exists())

    @patch("finance.services._dispatch_wallet_sms")
    def test_a_recorded_payments_receipt_is_skipped_not_forced_on_an_empty_wallet(self, mock_send):
        """Being billed like any other message cuts both ways: it can now be
        held back by an empty or locked wallet, same as a fee reminder would -
        the money is still banked and the payment is unaffected either way."""
        self.student.guardian_phone = "2348012345678"
        self.student.save(update_fields=["guardian_phone"])
        wallet = get_or_create_sms_wallet(self.school)
        wallet.balance = 0
        wallet.save(update_fields=["balance", "updated_at"])
        mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}

        payment = record_cash_payment(self.student, Decimal("20000.00"), actor=self.admin_user)
        result = send_payment_receipt_sms(payment)

        self.assertFalse(result["sent"])
        self.assertTrue(result["skipped"])
        self.assertIn("Insufficient SMS credits", result["reason"])
        mock_send.assert_not_called()
        self.fee.refresh_from_db()
        self.assertEqual(self.fee.status, SchoolFee.STATUS_PAID)  # the payment itself is unaffected

    @patch("finance.services._dispatch_wallet_sms")
    def test_an_auto_reconciled_payments_receipt_stays_free_but_still_blocked_on_an_empty_wallet(self, mock_send):
        """A payment nobody at the school touched (an incoming bank transfer
        matched by webhook, no admin recording it) is never billed for its
        receipt SMS - but a dry/locked wallet blocks it exactly like any
        other message, no exceptions. The school must top up before any
        texts resume."""
        self.student.guardian_phone = "2348012345678"
        self.student.save(update_fields=["guardian_phone"])
        wallet = get_or_create_sms_wallet(self.school)
        wallet.balance = 0
        wallet.save(update_fields=["balance", "updated_at"])
        mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}

        payment = BankPayment.objects.create(
            tenant=self.school, amount=Decimal("20000.00"), narration="Bank transfer", bank_reference="BANK-AUTO-1",
        )
        payment = apply_bank_payment_to_student(payment, self.student)
        self.assertNotIn("recorded_by", payment.metadata or {})

        result = send_payment_receipt_sms(payment)

        self.assertFalse(result["sent"])
        self.assertTrue(result["skipped"])
        self.assertIn("Insufficient SMS credits", result["reason"])
        mock_send.assert_not_called()
        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, 0)

        wallet.balance = 50
        wallet.save(update_fields=["balance", "updated_at"])
        result = send_payment_receipt_sms(payment)
        self.assertTrue(result["sent"])
        mock_send.assert_called_once()
        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, 50)  # never billed, once it's actually sent
        self.assertEqual(SmsMessageLog.objects.get(category=SmsMessageLog.RECEIPT).credits_charged, 0)

    @patch("finance.services.send_ebulksms")
    def test_receipt_sms_falls_back_to_the_second_guardian_and_skips_when_none(self, mock_send):
        mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}
        self.student.guardian_phone = ""
        self.student.second_guardian_phone = "2348099999999"
        self.student.save(update_fields=["guardian_phone", "second_guardian_phone"])

        payment = record_cash_payment(self.student, Decimal("5000.00"), actor=self.admin_user)
        self.assertEqual(send_payment_receipt_sms(payment)["phone"], "2348099999999")

        self.student.second_guardian_phone = ""
        self.student.save(update_fields=["second_guardian_phone"])
        second = record_cash_payment(self.student, Decimal("1000.00"), actor=self.admin_user)
        result = send_payment_receipt_sms(second)
        self.assertFalse(result["sent"])
        self.assertIn("No guardian phone", result["reason"])

    @patch("finance.services.send_ebulksms")
    def test_a_failed_receipt_sms_never_breaks_the_payment(self, mock_send):
        """The money is already banked - a texting failure must not surface as an error."""
        self.student.guardian_phone = "2348012345678"
        self.student.save(update_fields=["guardian_phone"])
        mock_send.side_effect = RuntimeError("provider down")

        payment = record_cash_payment(self.student, Decimal("20000.00"), actor=self.admin_user)
        result = send_payment_receipt_sms(payment)

        self.assertFalse(result["sent"])
        self.fee.refresh_from_db()
        self.assertEqual(self.fee.status, SchoolFee.STATUS_PAID)

    def test_admin_cash_payment_endpoint_requires_finance_role(self):
        non_finance_user = User.objects.create_user(
            email="teacher@cash.edu", password="TeacherPass123", role="teacher",
            tenant=self.school, is_active=True, is_verified=True,
        )
        client = APIClient()
        client.force_authenticate(user=non_finance_user)
        response = client.post(
            "/api/finance/admin/cash-payments/record/",
            {"student_id": self.student.student_id, "amount": "5000"},
        )
        self.assertEqual(response.status_code, 403)

    def test_admin_cash_payment_endpoint_records_and_applies(self):
        client = APIClient()
        client.force_authenticate(user=self.admin_user)
        response = client.post(
            "/api/finance/admin/cash-payments/record/",
            {"student_id": self.student.student_id, "amount": "20000", "note": "Cash at desk"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["success"])
        self.assertEqual(response.data["payment"]["payment_method"], "cash")
        self.fee.refresh_from_db()
        self.assertEqual(self.fee.status, SchoolFee.STATUS_PAID)


class RecordedPaymentMethodTests(TestCase):
    """The Record Payment form covers cash, bank transfer, and POS - all three
    go through record_cash_payment and must get the same auto-deduct /
    overpayment treatment cash already had, just tagged with the method the
    admin actually picked."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(
            name="Recorded Payment School", schema_name="recorded_payment_school", is_active=True
        )
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)

        self.admin_user = User.objects.create_user(
            email="admin@recorded.edu", password="AdminPass123", first_name="Ada", last_name="Min",
            role="school_admin", tenant=self.school, is_active=True, is_verified=True,
        )
        self.student_user = User.objects.create_user(
            email="student@recorded.edu", password="StudentPass123", first_name="Stu", last_name="Dent",
            role="student", tenant=self.school, is_active=True, is_verified=True,
        )
        self.school_class = Class.objects.create(tenant=self.legacy_tenant, name="Basic 1", section="A")
        self.student = StudentProfile.objects.create(
            user=self.student_user, student_id="RCP001", admission_number="ADM-RCP-001",
            admission_date=timezone.localdate(), guardian_name="Guardian", guardian_relation="Parent",
            current_class=self.school_class,
        )
        self.fee = SchoolFee.objects.create(
            student=self.student, title="Term Fee", amount=Decimal("20000.00"),
            due_date=timezone.localdate(), status=SchoolFee.STATUS_PENDING,
        )

    def test_bank_transfer_and_pos_auto_deduct_outstanding_balance(self):
        # Fully settle the fee from setUp first, in cash, so it can't absorb
        # the payments below (allocation runs oldest-due-first across every
        # unpaid fee for the student, not just the one this test creates).
        record_cash_payment(self.student, Decimal("20000.00"), actor=self.admin_user)
        self.fee.refresh_from_db()
        self.assertEqual(self.fee.status, SchoolFee.STATUS_PAID)

        for method, prefix in (("bank_transfer", "BKT"), ("pos", "POS")):
            with self.subTest(method=method):
                fee = SchoolFee.objects.create(
                    student=self.student, title=f"{method} fee", amount=Decimal("15000.00"),
                    due_date=timezone.localdate(), status=SchoolFee.STATUS_PENDING,
                )
                payment = record_cash_payment(
                    self.student, Decimal("15000.00"), actor=self.admin_user, payment_method=method,
                )
                fee.refresh_from_db()
                self.assertEqual(fee.status, SchoolFee.STATUS_PAID)
                self.assertEqual(payment.metadata.get("payment_method"), method)
                self.assertTrue(payment.bank_reference.startswith(prefix))

    def test_bank_transfer_overpayment_credits_wallet_as_overpayment(self):
        payment = record_cash_payment(
            self.student, Decimal("25000.00"), actor=self.admin_user, payment_method="bank_transfer",
        )
        self.fee.refresh_from_db()
        self.assertEqual(self.fee.status, SchoolFee.STATUS_PAID)
        wallet = Wallet.objects.get(user=self.student_user)
        self.assertEqual(wallet.balance, Decimal("5000.00"))
        self.assertEqual(payment.applied_amount, Decimal("20000.00"))

    def test_rejects_unsupported_payment_method(self):
        with self.assertRaises(ValueError):
            record_cash_payment(self.student, Decimal("1000.00"), actor=self.admin_user, payment_method="cheque")

    def test_admin_endpoint_records_pos_payment(self):
        client = APIClient()
        client.force_authenticate(user=self.admin_user)
        response = client.post(
            "/api/finance/admin/cash-payments/record/",
            {"student_id": self.student.student_id, "amount": "20000", "payment_method": "pos", "received_on": "2026-04-12"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["success"])
        self.assertEqual(response.data["payment"]["payment_method"], "pos")
        self.assertEqual(response.data["payment"]["recorded_by"], self.admin_user.email)
        self.assertEqual(response.data["payment"]["received_on"], "2026-04-12")
        from finance.models import Transaction
        transaction = Transaction.objects.filter(
            metadata__bank_payment_id=response.data["payment"]["id"],
        ).first()
        self.assertIsNotNone(transaction)
        self.assertEqual(transaction.metadata["received_on"], "2026-04-12")
        from finance.serializers import TransactionSerializer
        transaction.metadata.pop("received_on")
        transaction.save(update_fields=["metadata"])
        self.assertEqual(TransactionSerializer(transaction).data["received_on"], "2026-04-12")

    def test_admin_endpoint_rejects_invalid_received_date(self):
        client = APIClient()
        client.force_authenticate(user=self.admin_user)
        response = client.post(
            "/api/finance/admin/cash-payments/record/",
            {"student_id": self.student.student_id, "amount": "20000", "received_on": "not-a-date"},
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.data["success"])

    def test_admin_endpoint_rejects_unsupported_payment_method(self):
        client = APIClient()
        client.force_authenticate(user=self.admin_user)
        response = client.post(
            "/api/finance/admin/cash-payments/record/",
            {"student_id": self.student.student_id, "amount": "20000", "payment_method": "cheque"},
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.data["success"])

    def test_finance_snapshot_rows_carry_every_identifier_the_payment_form_accepts(self):
        """Record Payment takes a student ID, admission number or email. The web
        app warns before recording a payment for a student who owes nothing by
        finding the student in these rows, so all three - and the balance - have
        to be on them."""
        client = APIClient()
        client.force_authenticate(user=self.admin_user)

        def row():
            rows = client.get("/api/finance/admin/overview/").data["student_payment_rows"]
            return next(r for r in rows if r["id"] == str(self.student.id))

        owing = row()
        self.assertEqual(owing["student_id"], "RCP001")
        self.assertEqual(owing["admission_number"], "ADM-RCP-001")
        self.assertEqual(owing["student_email"], "student@recorded.edu")
        self.assertEqual(owing["remaining_balance"], Decimal("20000.00"))

        record_cash_payment(self.student, Decimal("20000.00"), actor=self.admin_user)
        self.assertEqual(row()["remaining_balance"], Decimal("0.00"))

    def test_recorded_by_distinguishes_manual_entries_from_auto_matched_transfers(self):
        """A manually-recorded bank transfer and a webhook auto-matched one can
        share payment_method "bank_transfer" - recorded_by is what tells them
        apart in the admin Payments table."""
        from finance.serializers import BankPaymentSerializer

        manual = record_cash_payment(
            self.student, Decimal("1000.00"), actor=self.admin_user, payment_method="bank_transfer",
        )
        auto_matched = BankPayment.objects.create(
            tenant=self.school, student=self.student, amount=Decimal("1000.00"), currency="NGN",
            narration="Incoming transfer", bank_reference="AUTO-REF-1",
            status=BankPayment.STATUS_CONFIRMED, applied_amount=Decimal("1000.00"),
        )

        manual_data = BankPaymentSerializer(manual).data
        auto_data = BankPaymentSerializer(auto_matched).data

        self.assertEqual(manual_data["payment_method"], "bank_transfer")
        self.assertEqual(manual_data["recorded_by"], self.admin_user.email)
        self.assertEqual(auto_data["payment_method"], "bank_transfer")
        self.assertEqual(auto_data["recorded_by"], "")


class OutstandingBillLabelTests(TestCase):
    """A student who changes class keeps their unpaid invoice from the old class:
    it stays on their account and counts in what they owe. The screens call it
    an "Outstanding bill", so it is not mistaken for a duplicate of the new
    class's own bill."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(
            name="Outstanding Bill School", schema_name="outstanding_bill_school", is_active=True
        )
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        self.admin_user = User.objects.create_user(
            email="admin@outstanding.edu", password="AdminPass123", role="school_admin",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.jss1 = Class.objects.create(tenant=self.legacy_tenant, name="JSS", section="1")
        self.jss2 = Class.objects.create(tenant=self.legacy_tenant, name="JSS", section="2")
        student_user = User.objects.create_user(
            email="ade@outstanding.edu", password="StudentPass123", first_name="Ade", last_name="Mola",
            role="student", tenant=self.school, is_active=True, is_verified=True,
        )
        self.student = StudentProfile.objects.create(
            user=student_user, student_id="OBL001", admission_number="ADM-OBL-001",
            admission_date=timezone.localdate(), guardian_name="Guardian", guardian_relation="Parent",
            current_class=self.jss1,
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.admin_user)

    def _publish(self, title, school_class, amount, due_in_days):
        from datetime import timedelta
        from finance.services import sync_bill_invoices

        bill = Bill.objects.create(
            tenant=self.school, title=title, status=Bill.STATUS_PUBLISHED, created_by=self.admin_user,
            published_at=timezone.now(), due_date=timezone.localdate() + timedelta(days=due_in_days),
        )
        if school_class is not None:
            bill.classes.set([school_class])
        BillItem.objects.create(bill=bill, description="Tuition", amount=Decimal(amount))
        sync_bill_invoices(bill, actor=self.admin_user)
        return bill

    def _move_to(self, school_class):
        self.student.current_class = school_class
        self.student.save(update_fields=["current_class"])

    def _overview(self):
        data = self.client.get("/api/finance/admin/overview/").data
        row = next(r for r in data["student_payment_rows"] if r["id"] == str(self.student.id))
        fees = {f["title"]: f for f in data["student_fee_rows"] if str(f["student"]) == str(self.student.id)}
        return row, fees

    def _move_up_with_an_unpaid_old_bill(self):
        self._publish("JSS 1 Term Fee", self.jss1, "60000", due_in_days=-14)
        self._move_to(self.jss2)
        self._publish("JSS 2 Term Fee", self.jss2, "48000", due_in_days=14)

    def test_an_unpaid_invoice_from_the_old_class_is_called_an_outstanding_bill(self):
        self._move_up_with_an_unpaid_old_bill()

        row, fees = self._overview()

        # Both still count - nothing was dropped - and the old one is named.
        self.assertEqual(row["expected_amount"], Decimal("108000.00"))
        self.assertEqual(row["outstanding_bill_amount"], Decimal("60000.00"))
        self.assertEqual(row["outstanding_bill_from"], "JSS - 1")
        self.assertEqual(fees["JSS 1 Term Fee"]["outstanding_from"], "JSS - 1")
        self.assertTrue(fees["JSS 1 Term Fee"]["is_outstanding_bill"])
        self.assertEqual(fees["JSS 2 Term Fee"]["outstanding_from"], "")
        self.assertFalse(fees["JSS 2 Term Fee"]["is_outstanding_bill"])

    def test_it_is_no_longer_outstanding_once_it_is_paid(self):
        self._move_up_with_an_unpaid_old_bill()
        # Oldest due date first, so this pays the JSS 1 invoice.
        record_cash_payment(self.student, Decimal("60000.00"), actor=self.admin_user)

        row, fees = self._overview()

        self.assertEqual(row["outstanding_bill_amount"], Decimal("0.00"))
        self.assertEqual(row["outstanding_bill_from"], "")
        self.assertEqual(fees["JSS 1 Term Fee"]["outstanding_from"], "")

    def test_a_part_paid_old_invoice_only_counts_what_is_left(self):
        self._move_up_with_an_unpaid_old_bill()
        record_cash_payment(self.student, Decimal("25000.00"), actor=self.admin_user)

        row, fees = self._overview()

        self.assertEqual(row["outstanding_bill_amount"], Decimal("35000.00"))
        self.assertEqual(fees["JSS 1 Term Fee"]["outstanding_from"], "JSS - 1")

    def test_a_student_still_in_the_bills_class_is_not_flagged(self):
        self._publish("JSS 1 Term Fee", self.jss1, "60000", due_in_days=14)

        row, fees = self._overview()

        self.assertEqual(row["outstanding_bill_amount"], Decimal("0.00"))
        self.assertEqual(fees["JSS 1 Term Fee"]["outstanding_from"], "")

    def test_a_bill_whose_class_is_gone_is_still_an_outstanding_bill(self):
        """A school that removed or renamed a class leaves its old bill listing no
        class at all. The invoice is still owed, so it is still an outstanding
        bill - just without a class to name."""
        bill = self._publish("JSS 1 Term Fee", self.jss1, "60000", due_in_days=-14)
        bill.classes.clear()

        row, fees = self._overview()

        self.assertEqual(row["outstanding_bill_amount"], Decimal("60000.00"))
        self.assertEqual(row["outstanding_bill_from"], "")
        self.assertTrue(fees["JSS 1 Term Fee"]["is_outstanding_bill"])
        self.assertEqual(fees["JSS 1 Term Fee"]["outstanding_from"], "")

    def test_a_class_less_bill_stops_being_outstanding_once_it_is_paid(self):
        bill = self._publish("JSS 1 Term Fee", self.jss1, "60000", due_in_days=-14)
        bill.classes.clear()
        record_cash_payment(self.student, Decimal("60000.00"), actor=self.admin_user)

        row, fees = self._overview()

        self.assertEqual(row["outstanding_bill_amount"], Decimal("0.00"))
        self.assertFalse(fees["JSS 1 Term Fee"]["is_outstanding_bill"])

    def test_a_student_without_a_class_is_not_flagged(self):
        self._publish("JSS 1 Term Fee", self.jss1, "60000", due_in_days=-14)
        self._move_to(None)

        row, fees = self._overview()

        self.assertEqual(row["outstanding_bill_amount"], Decimal("0.00"))
        self.assertFalse(fees["JSS 1 Term Fee"]["is_outstanding_bill"])


class ClassChangeDropsStaleFeesTests(TestCase):
    """The admin deliberately moving a student to a new class (Edit Student,
    or bulk Promote) is different from the raw class edits OutstandingBillLabelTests
    covers: at that exact moment we KNOW the old class's bill no longer
    applies, so a fee nobody has paid anything toward and nobody hand-edited
    is dropped outright instead of lingering as a merely-labelled
    "outstanding bill" - the student ends up carrying only the new class's
    fee, not both. A fee with a payment or is_customized=True is never
    touched either way - that's real money/an admin's deliberate edit, and
    must not silently disappear just because the class changed."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(
            name="Class Change School", schema_name="class_change_school", is_active=True
        )
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        self.admin_user = User.objects.create_user(
            email="admin@classchange.edu", password="AdminPass123", role="school_admin",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.jss1 = Class.objects.create(tenant=self.legacy_tenant, name="JSS", section="1")
        self.jss2 = Class.objects.create(tenant=self.legacy_tenant, name="JSS", section="2")
        student_user = User.objects.create_user(
            email="bola@classchange.edu", password="StudentPass123", first_name="Bola", last_name="Ade",
            role="student", tenant=self.school, is_active=True, is_verified=True,
        )
        self.student = StudentProfile.objects.create(
            user=student_user, student_id="CCS001", admission_number="ADM-CCS-001",
            admission_date=timezone.localdate(), guardian_name="Guardian", guardian_relation="Parent",
            current_class=self.jss1,
        )

    def _publish_bill(self, title, school_class, amount):
        from finance.services import sync_bill_invoices

        bill = Bill.objects.create(
            tenant=self.school, title=title, status=Bill.STATUS_PUBLISHED, created_by=self.admin_user,
            published_at=timezone.now(), due_date=timezone.localdate(),
        )
        bill.classes.set([school_class])
        BillItem.objects.create(bill=bill, description="Tuition", amount=Decimal(amount))
        sync_bill_invoices(bill, actor=self.admin_user)
        return bill

    def test_moving_class_drops_the_unpaid_old_bill_and_keeps_only_the_new_one(self):
        from finance.services import drop_stale_fees_for_class_change, sync_bill_invoices

        self._publish_bill("JSS 1 Term Fee", self.jss1, "60000")
        jss2_bill = self._publish_bill("JSS 2 Term Fee", self.jss2, "48000")
        self.student.current_class = self.jss2
        self.student.save(update_fields=["current_class"])
        # The student wasn't in JSS 2 when that bill was published, so (as in
        # production, where _sync_student_finance_for_class re-syncs the new
        # class's bills before dropping stale ones) it has to be re-synced now.
        sync_bill_invoices(jss2_bill, actor=self.admin_user)

        drop_stale_fees_for_class_change(self.student, actor=self.admin_user)

        fees = SchoolFee.objects.filter(student=self.student)
        self.assertEqual(list(fees.values_list("title", flat=True)), ["JSS 2 Term Fee"])

    def test_a_paid_old_bill_is_kept_not_dropped(self):
        from finance.services import drop_stale_fees_for_class_change

        self._publish_bill("JSS 1 Term Fee", self.jss1, "60000")
        record_cash_payment(self.student, Decimal("60000.00"), actor=self.admin_user)
        self.student.current_class = self.jss2
        self.student.save(update_fields=["current_class"])

        dropped = drop_stale_fees_for_class_change(self.student, actor=self.admin_user)

        self.assertEqual(dropped, 0)
        self.assertTrue(SchoolFee.objects.filter(student=self.student, title="JSS 1 Term Fee").exists())

    def test_a_part_paid_old_bill_is_kept_not_dropped(self):
        from finance.services import drop_stale_fees_for_class_change

        self._publish_bill("JSS 1 Term Fee", self.jss1, "60000")
        record_cash_payment(self.student, Decimal("20000.00"), actor=self.admin_user)
        self.student.current_class = self.jss2
        self.student.save(update_fields=["current_class"])

        dropped = drop_stale_fees_for_class_change(self.student, actor=self.admin_user)

        self.assertEqual(dropped, 0)
        self.assertTrue(SchoolFee.objects.filter(student=self.student, title="JSS 1 Term Fee").exists())

    def test_a_customized_old_bill_is_kept_not_dropped(self):
        from finance.services import drop_stale_fees_for_class_change

        self._publish_bill("JSS 1 Term Fee", self.jss1, "60000")
        fee = SchoolFee.objects.get(student=self.student, title="JSS 1 Term Fee")
        fee.is_customized = True
        fee.save(update_fields=["is_customized"])
        self.student.current_class = self.jss2
        self.student.save(update_fields=["current_class"])

        dropped = drop_stale_fees_for_class_change(self.student, actor=self.admin_user)

        self.assertEqual(dropped, 0)
        self.assertTrue(SchoolFee.objects.filter(student=self.student, title="JSS 1 Term Fee").exists())

    def test_the_same_cleanup_applies_to_class_fee_based_fees(self):
        from finance.services import drop_stale_fees_for_class_change, sync_student_class_fees

        ClassFee.objects.create(school_class=self.jss1, title="JSS 1 Levy", amount=Decimal("5000.00"), due_date=timezone.localdate())
        ClassFee.objects.create(school_class=self.jss2, title="JSS 2 Levy", amount=Decimal("4000.00"), due_date=timezone.localdate())
        sync_student_class_fees(self.student, actor=self.admin_user)

        self.student.current_class = self.jss2
        self.student.save(update_fields=["current_class"])
        sync_student_class_fees(self.student, actor=self.admin_user)
        drop_stale_fees_for_class_change(self.student, actor=self.admin_user)

        fees = SchoolFee.objects.filter(student=self.student)
        self.assertEqual(list(fees.values_list("title", flat=True)), ["JSS 2 Levy"])

    def test_moving_a_student_off_bill_classes_entirely_drops_the_unpaid_fee(self):
        from finance.services import drop_stale_fees_for_class_change

        self._publish_bill("JSS 1 Term Fee", self.jss1, "60000")
        self.student.current_class = None
        self.student.save(update_fields=["current_class"])

        dropped = drop_stale_fees_for_class_change(self.student, actor=self.admin_user)

        self.assertEqual(dropped, 1)
        self.assertFalse(SchoolFee.objects.filter(student=self.student).exists())

    def test_editing_the_student_via_the_admin_endpoint_drops_the_old_bill(self):
        """End-to-end: the actual "Edit Student" flow an admin uses in the UI."""
        self._publish_bill("JSS 1 Term Fee", self.jss1, "60000")
        self._publish_bill("JSS 2 Term Fee", self.jss2, "48000")

        client = APIClient()
        client.force_authenticate(user=self.admin_user)
        response = client.patch(
            f"/api/app/students/{self.student.id}/", {"class_id": str(self.jss2.id)}, format="json"
        )

        self.assertEqual(response.status_code, 200, response.data)
        fees = SchoolFee.objects.filter(student=self.student)
        self.assertEqual(list(fees.values_list("title", flat=True)), ["JSS 2 Term Fee"])

    def test_bulk_promotion_also_drops_the_old_bill(self):
        """Promotion doesn't sync the destination class's Bill invoices at all
        (a separate, pre-existing gap from this fix - it only syncs ClassFee-
        based fees) - so there's no new Bill invoice to find here. What
        matters for this fix is that the stale JSS 1 one is gone either way,
        not left behind for the student to carry alongside their new class."""
        self._publish_bill("JSS 1 Term Fee", self.jss1, "60000")

        client = APIClient()
        client.force_authenticate(user=self.admin_user)
        payload = {
            "action": "apply",
            "confirm": True,
            "scope": "class",
            "source_class_id": str(self.jss1.id),
            "target_class_id": str(self.jss2.id),
        }
        response = client.post("/api/app/classes/promotions/", payload, format="json")

        self.assertEqual(response.status_code, 200, response.data)
        self.assertFalse(SchoolFee.objects.filter(student=self.student, title="JSS 1 Term Fee").exists())


class BillInvoiceEditTests(TestCase):
    """Editing one student's bill invoice (Finance > Student Fees > Edit) has to
    stick. It used to be reset to the bill's amount the next time the bill
    synced - which happens whenever anyone in the class makes a payment."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(
            name="Invoice Edit School", schema_name="invoice_edit_school", is_active=True
        )
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        self.admin_user = User.objects.create_user(
            email="admin@invoiceedit.edu", password="AdminPass123", role="school_admin",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.school_class = Class.objects.create(tenant=self.legacy_tenant, name="JSS", section="2")
        self.edited_student = self._student("edited@invoiceedit.edu", "IE001")
        self.other_student = self._student("other@invoiceedit.edu", "IE002")
        self.bill = Bill.objects.create(
            tenant=self.school, title="Term Fee", status=Bill.STATUS_PUBLISHED, created_by=self.admin_user,
            published_at=timezone.now(), due_date=timezone.localdate(),
        )
        self.bill.classes.set([self.school_class])
        self.item = BillItem.objects.create(bill=self.bill, description="Tuition", amount=Decimal("48000.00"))
        from finance.services import sync_bill_invoices
        self.sync = sync_bill_invoices
        self.sync(self.bill, actor=self.admin_user)
        self.client = APIClient()
        self.client.force_authenticate(user=self.admin_user)

    def _student(self, email, code):
        user = User.objects.create_user(
            email=email, password="StudentPass123", role="student", tenant=self.school,
            is_active=True, is_verified=True,
        )
        return StudentProfile.objects.create(
            user=user, student_id=code, admission_number=f"ADM-{code}", admission_date=timezone.localdate(),
            guardian_name="Guardian", guardian_relation="Parent", current_class=self.school_class,
        )

    def _invoice(self, student):
        return SchoolFee.objects.get(student=student, bill=self.bill)

    def _edit_amount(self, student, amount):
        response = self.client.patch(f"/api/finance/admin/fees/{self._invoice(student).id}/", {"amount": amount}, format="json")
        self.assertEqual(response.status_code, 200, response.data)

    def test_an_edited_invoice_keeps_its_amount_when_the_bill_syncs_again(self):
        self._edit_amount(self.edited_student, 30000)

        self.sync(self.bill, actor=self.admin_user)

        self.assertEqual(self._invoice(self.edited_student).amount, Decimal("30000.00"))
        self.assertEqual(self._invoice(self.other_student).amount, Decimal("48000.00"))

    def test_recording_a_payment_for_a_classmate_does_not_undo_the_edit(self):
        """Recording a payment re-syncs every published bill of the payer's class."""
        self._edit_amount(self.edited_student, 30000)

        record_cash_payment(self.other_student, Decimal("10000.00"), actor=self.admin_user)

        self.assertEqual(self._invoice(self.edited_student).amount, Decimal("30000.00"))

    def test_an_untouched_invoice_still_follows_the_bill(self):
        self._edit_amount(self.edited_student, 30000)
        self.item.amount = Decimal("50000.00")
        self.item.save(update_fields=["amount"])

        self.sync(self.bill, actor=self.admin_user)

        self.assertEqual(self._invoice(self.other_student).amount, Decimal("50000.00"))
        self.assertEqual(self._invoice(self.edited_student).amount, Decimal("30000.00"))


class BillDeleteTests(TestCase):
    """DELETE on a bill now removes it outright instead of soft-cancelling -
    must stay safe for a published bill with real invoices/payments already
    against it (SchoolFee.bill is SET_NULL, so those survive detached)."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(
            name="Bill Delete School", schema_name="bill_delete_school", is_active=True
        )
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        self.admin_user = User.objects.create_user(
            email="admin@billdelete.edu", password="AdminPass123", first_name="Ada", last_name="Min",
            role="school_admin", tenant=self.school, is_active=True, is_verified=True,
        )
        self.school_class = Class.objects.create(tenant=self.legacy_tenant, name="Basic 1", section="A")
        self.student_user = User.objects.create_user(
            email="student@billdelete.edu", password="StudentPass123", first_name="Stu", last_name="Dent",
            role="student", tenant=self.school, is_active=True, is_verified=True,
        )
        self.student = StudentProfile.objects.create(
            user=self.student_user, student_id="BILL001", admission_number="ADM-BILL-001",
            admission_date=timezone.localdate(), guardian_name="Guardian", guardian_relation="Parent",
            current_class=self.school_class,
        )

    def test_deleting_a_draft_bill_removes_it_and_its_items(self):
        bill = Bill.objects.create(tenant=self.school, title="Term 2 Fees", created_by=self.admin_user)
        item = BillItem.objects.create(bill=bill, description="Tuition", amount=Decimal("10000.00"))

        client = APIClient()
        client.force_authenticate(user=self.admin_user)
        response = client.delete(f"/api/finance/admin/bills/{bill.id}/")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["success"])
        self.assertFalse(Bill.objects.filter(id=bill.id).exists())
        self.assertFalse(BillItem.objects.filter(id=item.id).exists())

    def test_deleting_a_published_bill_keeps_its_invoices_and_payments(self):
        bill = Bill.objects.create(
            tenant=self.school, title="Published Term Fees", status=Bill.STATUS_PUBLISHED,
            created_by=self.admin_user,
        )
        BillItem.objects.create(bill=bill, description="Tuition", amount=Decimal("15000.00"))
        fee = SchoolFee.objects.create(
            student=self.student, bill=bill, title="Published Term Fees", amount=Decimal("15000.00"),
            due_date=timezone.localdate(), status=SchoolFee.STATUS_PENDING,
        )
        payment = record_cash_payment(self.student, Decimal("15000.00"), actor=self.admin_user)

        client = APIClient()
        client.force_authenticate(user=self.admin_user)
        response = client.delete(f"/api/finance/admin/bills/{bill.id}/")
        self.assertEqual(response.status_code, 200)

        self.assertFalse(Bill.objects.filter(id=bill.id).exists())
        fee.refresh_from_db()
        self.assertIsNone(fee.bill_id)
        self.assertEqual(fee.status, SchoolFee.STATUS_PAID)
        self.assertTrue(BankPayment.objects.filter(id=payment.id).exists())

    def test_delete_requires_finance_role(self):
        bill = Bill.objects.create(tenant=self.school, title="Term 2 Fees", created_by=self.admin_user)
        non_finance_user = User.objects.create_user(
            email="teacher@billdelete.edu", password="TeacherPass123", role="teacher",
            tenant=self.school, is_active=True, is_verified=True,
        )
        client = APIClient()
        client.force_authenticate(user=non_finance_user)
        response = client.delete(f"/api/finance/admin/bills/{bill.id}/")
        self.assertEqual(response.status_code, 403)
        self.assertTrue(Bill.objects.filter(id=bill.id).exists())

    def test_deleting_a_bill_removes_an_untouched_invoice_but_keeps_a_part_paid_one(self):
        """Regression: an invoice nobody had paid anything toward used to
        survive the bill's deletion as an orphan (bill=NULL) exactly like a
        paid one - so recreating the same bill later (or any edit that
        re-syncs) found no invoice linked to the NEW bill and created a
        second one, duplicating the fee with the payment history stranded on
        the first. An untouched invoice has nothing worth preserving once its
        bill is gone; a part-paid one still does."""
        bill = Bill.objects.create(
            tenant=self.school, title="Mixed Fees", status=Bill.STATUS_PUBLISHED, created_by=self.admin_user,
        )
        BillItem.objects.create(bill=bill, description="Tuition", amount=Decimal("15000.00"))
        untouched_student = self._other_student("untouched@billdelete.edu", "BILL002")
        untouched_fee = SchoolFee.objects.create(
            student=untouched_student, bill=bill, title="Mixed Fees", amount=Decimal("15000.00"),
            due_date=timezone.localdate(), status=SchoolFee.STATUS_PENDING,
        )
        part_paid_fee = SchoolFee.objects.create(
            student=self.student, bill=bill, title="Mixed Fees", amount=Decimal("15000.00"),
            due_date=timezone.localdate(), status=SchoolFee.STATUS_PENDING,
        )
        record_cash_payment(self.student, Decimal("5000.00"), actor=self.admin_user)

        client = APIClient()
        client.force_authenticate(user=self.admin_user)
        response = client.delete(f"/api/finance/admin/bills/{bill.id}/")
        self.assertEqual(response.status_code, 200)

        self.assertFalse(SchoolFee.objects.filter(id=untouched_fee.id).exists())
        part_paid_fee.refresh_from_db()
        self.assertIsNone(part_paid_fee.bill_id)

    def _other_student(self, email, code):
        user = User.objects.create_user(
            email=email, password="StudentPass123", role="student", tenant=self.school,
            is_active=True, is_verified=True,
        )
        return StudentProfile.objects.create(
            user=user, student_id=code, admission_number=f"ADM-{code}", admission_date=timezone.localdate(),
            guardian_name="Guardian", guardian_relation="Parent", current_class=self.school_class,
        )


class BillDeleteThenRecreateTests(TestCase):
    """The actual end-to-end bug: delete a bill, then publish a new one that
    covers the same students - a student who had already paid must not end
    up with a second, duplicate invoice for the same fee with their payment
    stuck on the orphaned first one."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(
            name="Bill Recreate School", schema_name="bill_recreate_school", is_active=True
        )
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        self.admin_user = User.objects.create_user(
            email="admin@billrecreate.edu", password="AdminPass123", role="school_admin",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.school_class = Class.objects.create(tenant=self.legacy_tenant, name="JSS", section="3")
        self.paid_student = self._student("paid@billrecreate.edu", "REC001")
        self.unpaid_student = self._student("unpaid@billrecreate.edu", "REC002")

    def _student(self, email, code):
        user = User.objects.create_user(
            email=email, password="StudentPass123", role="student", tenant=self.school,
            is_active=True, is_verified=True,
        )
        return StudentProfile.objects.create(
            user=user, student_id=code, admission_number=f"ADM-{code}", admission_date=timezone.localdate(),
            guardian_name="Guardian", guardian_relation="Parent", current_class=self.school_class,
        )

    def test_recreating_a_deleted_bill_reattaches_the_paid_invoice_instead_of_duplicating_it(self):
        from finance.services import sync_bill_invoices

        first_bill = Bill.objects.create(
            tenant=self.school, title="Term Fee", status=Bill.STATUS_PUBLISHED, created_by=self.admin_user,
            published_at=timezone.now(), due_date=timezone.localdate(),
        )
        first_bill.classes.set([self.school_class])
        BillItem.objects.create(bill=first_bill, description="Tuition", amount=Decimal("40000.00"))
        sync_bill_invoices(first_bill, actor=self.admin_user)
        record_cash_payment(self.paid_student, Decimal("40000.00"), actor=self.admin_user)

        client = APIClient()
        client.force_authenticate(user=self.admin_user)
        response = client.delete(f"/api/finance/admin/bills/{first_bill.id}/")
        self.assertEqual(response.status_code, 200)
        # The unpaid classmate's invoice was removed with the bill; the paid
        # one survived, orphaned, exactly as BillDeleteTests already covers.
        self.assertEqual(SchoolFee.objects.filter(student=self.unpaid_student).count(), 0)
        self.assertEqual(SchoolFee.objects.filter(student=self.paid_student).count(), 1)

        second_bill = Bill.objects.create(
            tenant=self.school, title="Term Fee", status=Bill.STATUS_PUBLISHED, created_by=self.admin_user,
            published_at=timezone.now(), due_date=timezone.localdate(),
        )
        second_bill.classes.set([self.school_class])
        BillItem.objects.create(bill=second_bill, description="Tuition", amount=Decimal("40000.00"))
        sync_bill_invoices(second_bill, actor=self.admin_user)

        # No duplicate for the student who already paid - their one invoice
        # now belongs to the new bill, still showing as paid.
        paid_invoices = SchoolFee.objects.filter(student=self.paid_student)
        self.assertEqual(paid_invoices.count(), 1)
        reattached = paid_invoices.get()
        self.assertEqual(reattached.bill_id, second_bill.id)
        self.assertEqual(fee_paid_amount(reattached), Decimal("40000.00"))
        # The classmate who never paid simply gets a fresh invoice, as normal.
        unpaid_invoices = SchoolFee.objects.filter(student=self.unpaid_student)
        self.assertEqual(unpaid_invoices.count(), 1)
        self.assertEqual(unpaid_invoices.get().bill_id, second_bill.id)

    def test_a_customized_orphaned_invoice_keeps_its_custom_amount_when_reattached(self):
        from finance.services import sync_bill_invoices

        first_bill = Bill.objects.create(
            tenant=self.school, title="Custom Term Fee", status=Bill.STATUS_PUBLISHED, created_by=self.admin_user,
            published_at=timezone.now(), due_date=timezone.localdate(),
        )
        first_bill.classes.set([self.school_class])
        BillItem.objects.create(bill=first_bill, description="Tuition", amount=Decimal("40000.00"))
        sync_bill_invoices(first_bill, actor=self.admin_user)

        client = APIClient()
        client.force_authenticate(user=self.admin_user)
        invoice = SchoolFee.objects.get(student=self.paid_student, bill=first_bill)
        edit = client.patch(f"/api/finance/admin/fees/{invoice.id}/", {"amount": "25000"}, format="json")
        self.assertEqual(edit.status_code, 200, edit.data)
        record_cash_payment(self.paid_student, Decimal("25000.00"), actor=self.admin_user)

        client.delete(f"/api/finance/admin/bills/{first_bill.id}/")

        second_bill = Bill.objects.create(
            tenant=self.school, title="Custom Term Fee", status=Bill.STATUS_PUBLISHED, created_by=self.admin_user,
            published_at=timezone.now(), due_date=timezone.localdate(),
        )
        second_bill.classes.set([self.school_class])
        BillItem.objects.create(bill=second_bill, description="Tuition", amount=Decimal("40000.00"))
        sync_bill_invoices(second_bill, actor=self.admin_user)

        reattached = SchoolFee.objects.get(student=self.paid_student)
        self.assertEqual(reattached.bill_id, second_bill.id)
        self.assertEqual(reattached.amount, Decimal("25000.00"))  # the edit survived, not overwritten to 40000


class BillItemEditAfterPublishTests(TestCase):
    """Items used to be locked the moment a bill was published, and even
    after that lock was lifted, an edit still required a separate manual
    "Regenerate invoices" click before it reached already-generated
    invoices - an admin who didn't know to press it saw their edit silently
    not take effect. Items (add/amend/remove) are editable post-publish and
    the PATCH itself resyncs invoices inline (sync_bill_invoices is
    idempotent and skips any invoice already paid against); title/classes/
    discount/tax stay locked, matching Bill's own docstring."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(
            name="Bill Item Edit School", schema_name="bill_item_edit_school", is_active=True
        )
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        self.admin_user = User.objects.create_user(
            email="admin@billitemedit.edu", password="AdminPass123", first_name="Ada", last_name="Min",
            role="school_admin", tenant=self.school, is_active=True, is_verified=True,
        )
        self.school_class = Class.objects.create(tenant=self.legacy_tenant, name="Basic 2", section="A")
        self.paid_student = self._make_student("paid@billitemedit.edu", "BIEP001")
        self.unpaid_student = self._make_student("unpaid@billitemedit.edu", "BIEP002")
        self.bill = Bill.objects.create(
            tenant=self.school, title="Term Fees", status=Bill.STATUS_PUBLISHED,
            created_by=self.admin_user, published_at=timezone.now(),
        )
        self.bill.classes.set([self.school_class])
        BillItem.objects.create(bill=self.bill, description="Tuition", amount=Decimal("10000.00"))
        self.paid_fee = SchoolFee.objects.create(
            student=self.paid_student, bill=self.bill, title="Term Fees", amount=Decimal("10000.00"),
            due_date=timezone.localdate(), status=SchoolFee.STATUS_PENDING,
        )
        record_cash_payment(self.paid_student, Decimal("10000.00"), actor=self.admin_user)
        self.unpaid_fee = SchoolFee.objects.create(
            student=self.unpaid_student, bill=self.bill, title="Term Fees", amount=Decimal("10000.00"),
            due_date=timezone.localdate(), status=SchoolFee.STATUS_PENDING,
        )

    def _make_student(self, email, student_id):
        user = User.objects.create_user(
            email=email, password="StudentPass123", first_name="Stu", last_name="Dent",
            role="student", tenant=self.school, is_active=True, is_verified=True,
        )
        return StudentProfile.objects.create(
            user=user, student_id=student_id, admission_number=f"ADM-{student_id}",
            admission_date=timezone.localdate(), guardian_name="Guardian", guardian_relation="Parent",
            current_class=self.school_class,
        )

    def test_a_new_item_can_be_added_to_a_published_bill(self):
        client = APIClient()
        client.force_authenticate(user=self.admin_user)
        response = client.patch(
            f"/api/finance/admin/bills/{self.bill.id}/",
            {"items": [
                {"description": "Tuition", "amount": "10000.00"},
                {"description": "Excursion Fee", "amount": "2000.00"},
            ]},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.bill.refresh_from_db()
        self.assertEqual(self.bill.items.count(), 2)
        self.assertEqual(self.bill.total, Decimal("12000.00"))

    def test_title_and_classes_stay_locked_on_a_published_bill(self):
        other_class = Class.objects.create(tenant=self.legacy_tenant, name="Basic 3", section="A")
        client = APIClient()
        client.force_authenticate(user=self.admin_user)
        response = client.patch(
            f"/api/finance/admin/bills/{self.bill.id}/",
            {"title": "Renamed", "class_ids": [str(other_class.id)]},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.bill.refresh_from_db()
        self.assertEqual(self.bill.title, "Term Fees")
        self.assertEqual(list(self.bill.classes.values_list("id", flat=True)), [self.school_class.id])

    def test_saving_an_item_add_auto_syncs_unpaid_but_not_paid_invoices(self):
        """No separate "Regenerate invoices" click - the PATCH that adds the
        item is the only request made here."""
        client = APIClient()
        client.force_authenticate(user=self.admin_user)
        response = client.patch(
            f"/api/finance/admin/bills/{self.bill.id}/",
            {"items": [
                {"description": "Tuition", "amount": "10000.00"},
                {"description": "Excursion Fee", "amount": "2000.00"},
            ]},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["synced_count"], 1)

        self.unpaid_fee.refresh_from_db()
        self.assertEqual(self.unpaid_fee.amount, Decimal("12000.00"))

        self.paid_fee.refresh_from_db()
        self.assertEqual(self.paid_fee.amount, Decimal("10000.00"))

    def test_saving_a_draft_bill_does_not_auto_sync(self):
        """sync_bill_invoices only makes sense once a bill has invoices to
        sync - a draft has none yet, and Publish is still the action that
        creates the first batch."""
        draft = Bill.objects.create(tenant=self.school, title="Draft Fees", created_by=self.admin_user)
        draft.classes.set([self.school_class])
        BillItem.objects.create(bill=draft, description="Tuition", amount=Decimal("5000.00"))

        client = APIClient()
        client.force_authenticate(user=self.admin_user)
        response = client.patch(
            f"/api/finance/admin/bills/{draft.id}/",
            {"items": [{"description": "Tuition", "amount": "6000.00"}]},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.data["synced_count"])
        self.assertFalse(SchoolFee.objects.filter(bill=draft).exists())


class BillPublishAutoSendTests(TestCase):
    """Publishing a draft bill (the "Generate Bill" action) now also sends
    it straight to every parent across the bill's classes by SMS, billed to
    the school's own SMS wallet - no separate manual Send step. Regenerating
    an already-published bill must never re-send it."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(
            name="Bill Auto Send School", schema_name="bill_auto_send_school", is_active=True
        )
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        self.admin_user = User.objects.create_user(
            email="admin@billautosend.edu", password="AdminPass123", first_name="Ada", last_name="Min",
            role="school_admin", tenant=self.school, is_active=True, is_verified=True,
        )
        self.school_class = Class.objects.create(tenant=self.legacy_tenant, name="Basic 4", section="A")
        student_user = User.objects.create_user(
            email="student@billautosend.edu", password="StudentPass123", first_name="Stu", last_name="Dent",
            role="student", tenant=self.school, is_active=True, is_verified=True,
        )
        self.student = StudentProfile.objects.create(
            user=student_user, student_id="BAS001", admission_number="ADM-BAS-001",
            admission_date=timezone.localdate(), guardian_name="Guardian", guardian_relation="Parent",
            current_class=self.school_class,
        )
        self.parent_user = User.objects.create_user(
            email="parent@billautosend.edu", password="ParentPass123", first_name="Parent", last_name="User",
            role="parent", tenant=self.school, is_active=True, is_verified=True,
        )
        self.parent_user.phone = "2348012345678"
        self.parent_user.save(update_fields=["phone"])
        self.parent_profile = ParentProfile.objects.create(user=self.parent_user)
        self.parent_profile.children.add(self.student)

        self.bill = Bill.objects.create(tenant=self.school, title="Term Fees", created_by=self.admin_user)
        self.bill.classes.set([self.school_class])
        BillItem.objects.create(bill=self.bill, description="Tuition", amount=Decimal("5000.00"))

        self.client = APIClient()
        self.client.force_authenticate(user=self.admin_user)

    @patch("finance.services._dispatch_wallet_sms")
    def test_publishing_a_draft_bill_auto_sends_it_to_every_parent_in_the_class(self, mock_send):
        mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}
        wallet = get_or_create_sms_wallet(self.school)
        starting_balance = wallet.balance

        response = self.client.post(f"/api/finance/admin/bills/{self.bill.id}/publish/")

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["send_result"]["sent"], 1)
        mock_send.assert_called_once()
        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, starting_balance - 1)
        fee = SchoolFee.objects.get(bill=self.bill, student=self.student)
        self.assertIsNotNone(fee.sent_at)

    @patch("finance.services._dispatch_wallet_sms")
    def test_a_parent_with_no_phone_is_skipped_not_charged(self, mock_send):
        self.parent_user.phone = ""
        self.parent_user.email = ""
        self.parent_user.save(update_fields=["phone", "email"])
        wallet = get_or_create_sms_wallet(self.school)
        starting_balance = wallet.balance

        response = self.client.post(f"/api/finance/admin/bills/{self.bill.id}/publish/")

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["send_result"]["skipped"], 1)
        mock_send.assert_not_called()
        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, starting_balance)

    @patch("finance.services._dispatch_wallet_sms")
    def test_regenerating_an_already_published_bill_does_not_resend_it(self, mock_send):
        from django.core.cache import cache

        mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}
        first = self.client.post(f"/api/finance/admin/bills/{self.bill.id}/publish/")
        self.assertEqual(first.status_code, 200, first.data)
        mock_send.reset_mock()
        wallet = get_or_create_sms_wallet(self.school)
        wallet.refresh_from_db()
        balance_after_first_publish = wallet.balance

        # Clear the idempotency cache so the second publish below exercises the
        # view again instead of just replaying the first call's cached response
        # (same user/method/path/body as the first POST ...publish/ above).
        cache.clear()
        response = self.client.patch(
            f"/api/finance/admin/bills/{self.bill.id}/",
            {"items": [{"description": "Tuition", "amount": "6000.00"}]},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        cache.clear()
        response = self.client.post(f"/api/finance/admin/bills/{self.bill.id}/publish/")

        self.assertEqual(response.status_code, 200, response.data)
        self.assertIsNone(response.data["send_result"])
        mock_send.assert_not_called()
        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, balance_after_first_publish)


class DuplicateBillCreationGuardTests(TestCase):
    """Production data showed admins repeatedly hitting "Create Bill" for a
    class that already had one, instead of editing it - each new bill fanned
    out its own full set of per-student invoices via publish, so students
    ended up with several duplicate SchoolFee rows for the same fee. The
    create endpoint now rejects a same-title/term/class bill up front and
    points the admin at the existing one instead."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(
            name="Duplicate Bill School", schema_name="duplicate_bill_school", is_active=True
        )
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        self.admin_user = User.objects.create_user(
            email="admin@dupbill.edu", password="AdminPass123", role="school_admin",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.school_class = Class.objects.create(tenant=self.legacy_tenant, name="JSS", section="1")
        self.other_class = Class.objects.create(tenant=self.legacy_tenant, name="JSS", section="2")

    def _payload(self, title="Term Fees", class_ids=None):
        return {
            "title": title,
            "class_ids": class_ids if class_ids is not None else [str(self.school_class.id)],
            "items": [{"description": "Tuition", "amount": "10000.00"}],
        }

    def test_creating_a_second_bill_with_the_same_title_and_class_is_rejected(self):
        from django.core.cache import cache

        client = APIClient()
        client.force_authenticate(user=self.admin_user)
        first = client.post("/api/finance/admin/bills/", self._payload(), format="json")
        self.assertEqual(first.status_code, 201, first.data)

        # Real duplicates happen minutes apart, not back-to-back double-clicks -
        # clear the 10s idempotency cache so this exercises the actual guard
        # instead of just replaying the first response.
        cache.clear()
        second = client.post("/api/finance/admin/bills/", self._payload(), format="json")
        self.assertEqual(second.status_code, 409, second.data)
        self.assertTrue(second.data.get("duplicate_bill"))
        self.assertEqual(second.data.get("existing_bill_id"), str(first.data["bill"]["id"]))
        self.assertEqual(Bill.objects.filter(tenant=self.school, title="Term Fees").count(), 1)

    def test_force_flag_still_allows_an_intentional_duplicate(self):
        from django.core.cache import cache

        client = APIClient()
        client.force_authenticate(user=self.admin_user)
        client.post("/api/finance/admin/bills/", self._payload(), format="json")

        cache.clear()
        forced = client.post(
            "/api/finance/admin/bills/", {**self._payload(), "force": True}, format="json"
        )
        self.assertEqual(forced.status_code, 201, forced.data)
        self.assertEqual(Bill.objects.filter(tenant=self.school, title="Term Fees").count(), 2)

    def test_a_different_class_is_not_blocked(self):
        from django.core.cache import cache

        client = APIClient()
        client.force_authenticate(user=self.admin_user)
        client.post("/api/finance/admin/bills/", self._payload(), format="json")

        cache.clear()
        other = client.post(
            "/api/finance/admin/bills/",
            self._payload(class_ids=[str(self.other_class.id)]),
            format="json",
        )
        self.assertEqual(other.status_code, 201, other.data)

    def test_a_cancelled_bill_does_not_block_a_fresh_one(self):
        from django.core.cache import cache

        client = APIClient()
        client.force_authenticate(user=self.admin_user)
        first = client.post("/api/finance/admin/bills/", self._payload(), format="json")
        bill = Bill.objects.get(id=first.data["bill"]["id"])
        bill.status = Bill.STATUS_CANCELLED
        bill.save(update_fields=["status"])

        cache.clear()
        second = client.post("/api/finance/admin/bills/", self._payload(), format="json")
        self.assertEqual(second.status_code, 201, second.data)


class MergeDuplicateBillsTests(TestCase):
    """Cleanup for duplicates that already exist in production, left behind
    before the create-time guard above started blocking new ones. Covers the
    four shapes found in the real data: a student only on one twin (relink),
    a student with zero paid on both (delete the duplicate's copy), a
    student whose payment landed on the duplicate twin instead of the
    canonical one (swap - the money must never disappear), and a student
    paid on both twins (left alone, not auto-resolved)."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(
            name="Merge Dup School", schema_name="merge_dup_school", is_active=True
        )
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        self.admin_user = User.objects.create_user(
            email="admin@mergedup.edu", password="AdminPass123", role="school_admin",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.school_class = Class.objects.create(tenant=self.legacy_tenant, name="JSS", section="1")

        self.s_only_canonical = self._student("onlycanon@mergedup.edu", "MD001")
        self.s_only_dup = self._student("onlydup@mergedup.edu", "MD002")
        self.s_zero_both = self._student("zero@mergedup.edu", "MD003")
        self.s_paid_on_dup = self._student("paidondup@mergedup.edu", "MD004")
        self.s_conflict = self._student("conflict@mergedup.edu", "MD005")

        from finance.services import sync_bill_invoices

        self.canonical = Bill.objects.create(
            tenant=self.school, title="Term Fees", status=Bill.STATUS_PUBLISHED,
            created_by=self.admin_user, published_at=timezone.now(), due_date=timezone.localdate(),
        )
        self.canonical.classes.set([self.school_class])
        BillItem.objects.create(bill=self.canonical, description="Tuition", amount=Decimal("10000.00"))
        sync_bill_invoices(self.canonical, actor=self.admin_user)
        SchoolFee.objects.filter(bill=self.canonical, student=self.s_only_dup).delete()

        self.duplicate = Bill.objects.create(
            tenant=self.school, title="Term Fees", status=Bill.STATUS_PUBLISHED,
            created_by=self.admin_user, published_at=timezone.now(), due_date=timezone.localdate(),
        )
        self.duplicate.classes.set([self.school_class])
        BillItem.objects.create(bill=self.duplicate, description="Tuition", amount=Decimal("10000.00"))
        sync_bill_invoices(self.duplicate, actor=self.admin_user)
        SchoolFee.objects.filter(bill=self.duplicate, student=self.s_only_canonical).delete()

        paid_fee = SchoolFee.objects.get(bill=self.duplicate, student=self.s_paid_on_dup)
        paid_fee.amount_paid = Decimal("10000.00")
        paid_fee.status = SchoolFee.STATUS_PAID
        paid_fee.save()

        c1 = SchoolFee.objects.get(bill=self.canonical, student=self.s_conflict)
        c1.amount_paid = Decimal("4000.00")
        c1.status = SchoolFee.STATUS_PARTIAL
        c1.save()
        c2 = SchoolFee.objects.get(bill=self.duplicate, student=self.s_conflict)
        c2.amount_paid = Decimal("3000.00")
        c2.status = SchoolFee.STATUS_PARTIAL
        c2.save()

    def _student(self, email, code):
        user = User.objects.create_user(
            email=email, password="StudentPass123", role="student", tenant=self.school,
            is_active=True, is_verified=True,
        )
        return StudentProfile.objects.create(
            user=user, student_id=code, admission_number=f"ADM-{code}", admission_date=timezone.localdate(),
            guardian_name="Guardian", guardian_relation="Parent", current_class=self.school_class,
        )

    def _run(self, commit=False):
        from io import StringIO

        from django.core.management import call_command

        out = StringIO()
        args = ["--school", self.school.schema_name]
        if commit:
            args.append("--commit")
        call_command("merge_duplicate_bills", *args, stdout=out)
        return out.getvalue()

    def test_dry_run_reports_every_case_and_writes_nothing(self):
        before_count = SchoolFee.objects.count()
        output = self._run(commit=False)

        self.assertIn("relinked=1 deleted_zero_paid=1 swapped=1 conflicts=1", output)
        self.assertIn("Dry run only", output)
        self.assertEqual(SchoolFee.objects.count(), before_count)
        self.assertTrue(Bill.objects.filter(id=self.duplicate.id).exists())

    def test_commit_relinks_the_class_only_on_the_duplicate(self):
        self._run(commit=True)
        fee = SchoolFee.objects.get(student=self.s_only_dup)
        self.assertEqual(fee.bill_id, self.canonical.id)

    def test_commit_deletes_the_zero_paid_duplicate_and_keeps_the_canonical_copy(self):
        self._run(commit=True)
        remaining = SchoolFee.objects.filter(student=self.s_zero_both)
        self.assertEqual(remaining.count(), 1)
        self.assertEqual(remaining.get().bill_id, self.canonical.id)

    def test_commit_never_loses_a_payment_that_landed_on_the_duplicate_twin(self):
        from finance.services import fee_paid_amount

        self._run(commit=True)
        remaining = SchoolFee.objects.get(student=self.s_paid_on_dup)
        self.assertEqual(remaining.bill_id, self.canonical.id)
        self.assertEqual(fee_paid_amount(remaining), Decimal("10000.00"))

    def test_commit_leaves_a_genuine_split_payment_untouched_on_both_sides(self):
        self._run(commit=True)
        fees = SchoolFee.objects.filter(student=self.s_conflict)
        self.assertEqual(fees.count(), 2)
        self.assertEqual({f.bill_id for f in fees}, {self.canonical.id, self.duplicate.id})
        # the duplicate bill survives too - it still has an unresolved invoice attached
        self.assertTrue(Bill.objects.filter(id=self.duplicate.id).exists())

    def test_rerunning_after_commit_is_a_no_op(self):
        self._run(commit=True)
        before = {f.id: f.bill_id for f in SchoolFee.objects.all()}
        output = self._run(commit=True)
        after = {f.id: f.bill_id for f in SchoolFee.objects.all()}

        self.assertEqual(before, after)
        self.assertIn("relinked=0 deleted_zero_paid=0 swapped=0 conflicts=1", output)

    def test_resolving_the_conflict_by_hand_then_rerunning_removes_the_empty_duplicate_bill(self):
        self._run(commit=True)
        leftover = SchoolFee.objects.get(student=self.s_conflict, bill=self.duplicate)
        leftover.amount_paid = Decimal("0.00")
        leftover.status = SchoolFee.STATUS_PENDING
        leftover.save()

        output = self._run(commit=True)

        self.assertIn("bills_removed=1", output)
        self.assertFalse(Bill.objects.filter(id=self.duplicate.id).exists())
        self.assertFalse(SchoolFee.objects.filter(bill=self.duplicate).exists())

    def test_two_same_titled_bills_for_different_classes_are_left_alone(self):
        """Same title/term/year alone isn't proof of a duplicate - two bills
        that never shared a class are two deliberate invoices, not a
        double-create, and must not get swept into one."""
        other_class = Class.objects.create(tenant=self.legacy_tenant, name="JSS", section="9")
        unrelated_student = self._student("unrelated@mergedup.edu", "MD006")
        unrelated_student.current_class = other_class
        unrelated_student.save(update_fields=["current_class"])

        from finance.services import sync_bill_invoices

        unrelated_bill = Bill.objects.create(
            tenant=self.school, title="Term Fees", status=Bill.STATUS_PUBLISHED,
            created_by=self.admin_user, published_at=timezone.now(), due_date=timezone.localdate(),
        )
        unrelated_bill.classes.set([other_class])
        BillItem.objects.create(bill=unrelated_bill, description="Tuition", amount=Decimal("10000.00"))
        sync_bill_invoices(unrelated_bill, actor=self.admin_user)

        output = self._run(commit=True)

        self.assertTrue(Bill.objects.filter(id=unrelated_bill.id).exists())
        self.assertEqual(SchoolFee.objects.get(student=unrelated_student).bill_id, unrelated_bill.id)
        self.assertNotIn(str(unrelated_bill.id), output)


class CashPaymentReceiptNotificationTests(TestCase):
    """A recorded cash payment must reach the parent by itself.

    The admin takes the money at the front desk and moves on; nothing else in
    the flow tells the parent it was received, so the receipt has to generate
    and deliver on its own - and the admin has to be able to see whether it
    landed.
    """

    def setUp(self):
        self.school = SchoolTenant.objects.create(
            name="Receipt School", schema_name="receipt_school", is_active=True,
            address="12 School Road, Ikeja", phone="08011112222", email="office@receipt.edu",
        )
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        self.admin_user = User.objects.create_user(
            email="admin@receipt.edu", password="AdminPass123", role="school_admin",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.student_user = User.objects.create_user(
            email="pupil@receipt.edu", password="StudentPass123", first_name="Chidi", last_name="Okafor",
            role="student", tenant=self.school, is_active=True, is_verified=True,
        )
        self.school_class = Class.objects.create(tenant=self.legacy_tenant, name="JSS 2", section="B")
        self.student = StudentProfile.objects.create(
            user=self.student_user, student_id="RCP001", admission_number="ADM-RCP-001",
            admission_date=timezone.localdate(), guardian_name="Ngozi Okafor", guardian_relation="Mother",
            guardian_phone="2348012345678", guardian_email="ngozi@example.com",
            current_class=self.school_class,
        )
        self.fee = SchoolFee.objects.create(
            student=self.student, title="Term Fee", amount=Decimal("50000.00"),
            due_date=timezone.localdate(), status=SchoolFee.STATUS_PENDING,
        )

    def _record(self, amount="50000.00", note="Paid at the front desk", received_on=None):
        return record_cash_payment(self.student, Decimal(amount), note=note, actor=self.admin_user, received_on=received_on)

    def test_receipt_payload_carries_everything_the_document_must_show(self):
        payment = self._record(amount="20000.00", note="Part payment for Term 2", received_on="2026-05-15")
        data = build_payment_receipt_data(payment)

        self.assertEqual(data["amount_paid"], "20000.00")
        self.assertEqual(data["balance_remaining"], "30000.00")
        self.assertEqual(data["payment_status"], "partial")
        self.assertEqual(data["student_name"], "Okafor Chidi")
        self.assertEqual(data["student_id"], "RCP001")
        self.assertEqual(data["class_name"], "JSS 2")
        self.assertEqual(data["payment_method"], "Cash")
        self.assertEqual(data["description"], "Part payment for Term 2")
        self.assertEqual(data["reference"], payment.receipt_number or payment.bank_reference)
        self.assertEqual(data["payment_date"], "15 May 2026")
        # School information, so the receipt stands on its own as a document.
        self.assertEqual(data["school_name"], "Receipt School")
        self.assertEqual(data["school_address"], "12 School Road, Ikeja")
        self.assertEqual(data["school_phone"], "08011112222")
        self.assertEqual(data["school_email"], "office@receipt.edu")
        self.assertEqual(data["school_signature"], "")

    def test_receipt_payload_carries_the_bursar_signature_when_one_is_on_file(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        self.admin_user.director_signature = SimpleUploadedFile("sig.png", b"\x89PNG\r\n\x1a\n" + b"0" * 20, content_type="image/png")
        self.admin_user.save()

        payment = self._record()
        data = build_payment_receipt_data(payment)

        self.assertTrue(data["school_signature"])
        self.assertIn("directors/signatures", data["school_signature"])

    @patch("finance.services._dispatch_wallet_sms")
    def test_cash_payment_sends_both_sms_and_email_from_one_receipt(self, mock_send):
        mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}
        payment = self._record()

        result = send_payment_receipt_notifications(payment)

        self.assertTrue(result["sent"])
        payment.refresh_from_db()
        self.assertEqual(payment.receipt_sms_status, BankPayment.NOTIFY_SENT)
        self.assertEqual(payment.receipt_email_status, BankPayment.NOTIFY_SENT)
        self.assertEqual(payment.receipt_notification_status, BankPayment.NOTIFY_SENT)
        self.assertIsNotNone(payment.receipt_notified_at)
        self.assertEqual(payment.receipt_notification_error, "")

        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("ngozi@example.com", mail.outbox[0].to)
        self.assertIn("Payment Receipt", mail.outbox[0].subject)

        # Both channels point the parent at the same document.
        self.assertEqual(PaymentReceiptLink.objects.filter(tenant=self.school).count(), 1)
        link = PaymentReceiptLink.objects.get(tenant=self.school)
        self.assertIn(link.short_code, payment.receipt_link_url)
        self.assertIn(link.short_code, SmsMessageLog.objects.get(category=SmsMessageLog.RECEIPT).message)

    @patch("finance.services._dispatch_wallet_sms")
    def test_recording_a_cash_payment_delivers_the_receipt_on_the_first_click(self, mock_send):
        """The receipt goes out during the very request that records the
        payment, and the response says what happened to it - no Resend, no
        waiting for a background job, no callbacks to run."""
        mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}
        client = APIClient()
        client.force_authenticate(user=self.admin_user)

        response = client.post(
            "/api/finance/admin/cash-payments/record/",
            {"student_id": self.student.student_id, "amount": "50000", "note": "Cash at desk"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["notification"]["status"], BankPayment.NOTIFY_SENT)
        # The payment in the response already carries the real delivery state...
        self.assertEqual(response.data["payment"]["receipt_sms_status"], BankPayment.NOTIFY_SENT)
        self.assertEqual(response.data["payment"]["receipt_email_status"], BankPayment.NOTIFY_SENT)
        # ...and so does the database.
        payment = BankPayment.objects.get(id=response.data["payment"]["id"])
        self.assertEqual(payment.receipt_sms_status, BankPayment.NOTIFY_SENT)
        self.assertEqual(payment.receipt_email_status, BankPayment.NOTIFY_SENT)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mock_send.call_count, 1)

    def test_the_record_and_match_views_commit_before_they_notify(self):
        """Delivering during the request is only safe once the payment is
        committed, so these views opt out of ATOMIC_REQUESTS and commit
        explicitly; the webhook and bulk-import paths keep the on_commit route."""
        from finance.views import admin_bank_payment_recover, admin_cash_payment_record

        self.assertIn("default", admin_cash_payment_record._non_atomic_requests)
        self.assertIn("default", admin_bank_payment_recover._non_atomic_requests)

    @patch("finance.services._run_in_background_later")
    @patch("finance.services._dispatch_wallet_sms")
    def test_a_failed_first_attempt_is_reported_and_retried_automatically(self, mock_send, mock_later):
        mock_send.side_effect = RuntimeError("gateway down")
        client = APIClient()
        client.force_authenticate(user=self.admin_user)

        response = client.post(
            "/api/finance/admin/cash-payments/record/",
            {"student_id": self.student.student_id, "amount": "50000", "note": "Cash at desk"},
        )

        # The payment is recorded and applied; only the SMS did not go.
        self.assertEqual(response.status_code, 200)
        self.fee.refresh_from_db()
        self.assertEqual(self.fee.status, SchoolFee.STATUS_PAID)
        self.assertEqual(response.data["payment"]["receipt_sms_status"], BankPayment.NOTIFY_FAILED)
        self.assertEqual(response.data["payment"]["receipt_email_status"], BankPayment.NOTIFY_SENT)
        self.assertIn("gateway down", response.data["notification"]["reason"])
        # ...and another attempt is already scheduled, without anyone clicking.
        mock_later.assert_called_once()
        self.assertEqual(mock_later.call_args.args[0], RECEIPT_AUTO_RETRY_DELAYS[0])
        self.assertEqual(mock_later.call_args.kwargs["pool"], "receipts")

    @patch("finance.services._run_in_background_later")
    @patch("finance.services._dispatch_wallet_sms")
    def test_the_automatic_retry_sends_only_what_failed_and_stops_once_delivered(self, mock_send, mock_later):
        mock_send.side_effect = RuntimeError("gateway down")
        payment = self._record()
        deliver_payment_receipt(payment)
        self.assertEqual(len(mail.outbox), 1)
        first_retry = mock_later.call_args.args[1]

        # The gateway is back by the time the timer fires.
        mock_send.side_effect = None
        mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}
        mock_later.reset_mock()
        first_retry()

        payment.refresh_from_db()
        self.assertEqual(payment.receipt_sms_status, BankPayment.NOTIFY_SENT)
        self.assertEqual(payment.receipt_notification_attempts, 2)
        # The email had already landed, so the parent is not mailed twice.
        self.assertEqual(len(mail.outbox), 1)
        # Nothing left to retry.
        mock_later.assert_not_called()

    @patch("finance.services._run_in_background_later")
    @patch("finance.services.send_ebulksms")
    def test_automatic_retries_stop_after_the_last_delay(self, mock_send, mock_later):
        mock_send.side_effect = RuntimeError("gateway down")
        payment = self._record()

        deliver_payment_receipt(payment)
        for expected_delay in RECEIPT_AUTO_RETRY_DELAYS:
            self.assertEqual(mock_later.call_args.args[0], expected_delay)
            retry = mock_later.call_args.args[1]
            mock_later.reset_mock()
            retry()
        # First attempt + one retry per delay, then it gives up.
        payment.refresh_from_db()
        self.assertEqual(payment.receipt_notification_attempts, 1 + len(RECEIPT_AUTO_RETRY_DELAYS))
        mock_later.assert_not_called()

    @patch("finance.services._dispatch_wallet_sms")
    def test_a_stale_copy_of_the_payment_cannot_resend_a_delivered_channel(self, mock_send):
        """Two deliveries can start from the same stale row (an admin's Resend
        click while the automatic one is in flight, a timer and the sweep).
        The delivery re-reads the row under a lock, so the second one sees what
        the first already sent."""
        mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}
        payment = self._record()
        stale = BankPayment.objects.select_related("student__user", "tenant").get(id=payment.id)

        send_payment_receipt_notifications(payment)
        self.assertEqual(mock_send.call_count, 1)
        self.assertEqual(len(mail.outbox), 1)

        result = send_payment_receipt_notifications(stale)

        self.assertTrue(result["sent"])
        self.assertEqual(mock_send.call_count, 1)
        self.assertEqual(len(mail.outbox), 1)

    @patch("finance.services.send_ebulksms")
    def test_a_delivery_already_in_progress_is_left_alone(self, mock_send):
        payment = self._record()
        # What select_for_update(skip_locked=True) yields when another
        # delivery holds the row.
        locked_out = Mock()
        locked_out.filter.return_value.first.return_value = None

        with patch.object(BankPayment.objects, "select_for_update", return_value=locked_out):
            result = send_payment_receipt_notifications(payment)

        self.assertTrue(result["in_progress"])
        self.assertFalse(result["sent"])
        mock_send.assert_not_called()
        self.assertEqual(len(mail.outbox), 0)
        payment.refresh_from_db()
        self.assertEqual(payment.receipt_notification_attempts, 0)

    @patch("finance.services._run_in_background_later")
    @patch("finance.services.build_payment_receipt_data", side_effect=RuntimeError("template exploded"))
    def test_a_crash_while_preparing_the_receipt_is_recorded_not_lost(self, _mock_build, mock_later):
        """Before, an unexpected error here escaped, left the row 'pending'
        with zero attempts and no explanation - invisible to the admin."""
        payment = self._record()

        result = deliver_payment_receipt(payment)

        self.assertFalse(result["sent"])
        payment.refresh_from_db()
        self.assertEqual(payment.receipt_sms_status, BankPayment.NOTIFY_FAILED)
        self.assertEqual(payment.receipt_email_status, BankPayment.NOTIFY_FAILED)
        self.assertEqual(payment.receipt_notification_attempts, 1)
        self.assertIn("template exploded", payment.receipt_notification_error)
        mock_later.assert_called_once()

    @patch("finance.tasks.send_payment_receipt_task.apply_async")
    @patch("finance.tasks.send_payment_receipt_task.delay")
    @patch("finance.services._dispatch_wallet_sms")
    def test_delivery_does_not_depend_on_celery(self, mock_send, mock_delay, mock_apply_async):
        """Regression: receipts were handed to Celery first. With no broker,
        .delay() blocked ~110s retrying the connection (recording a payment
        hung until the web server killed the request); with a broker but no
        worker, it "succeeded" and the receipt sat in the queue forever."""
        mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}
        payment = self._record()

        with self.captureOnCommitCallbacks(execute=True):
            dispatch_payment_receipt_notifications(payment)

        mock_delay.assert_not_called()
        mock_apply_async.assert_not_called()
        payment.refresh_from_db()
        self.assertEqual(payment.receipt_sms_status, BankPayment.NOTIFY_SENT)
        self.assertEqual(payment.receipt_email_status, BankPayment.NOTIFY_SENT)

    @patch("finance.services._run_in_background")
    @patch("finance.services.send_ebulksms")
    def test_webhook_payments_are_delivered_in_the_background(self, mock_send, mock_background):
        """No admin is waiting on a bank webhook, so its receipt is handed to
        the receipts pool after commit rather than sent inside the request."""
        payment = self._record()

        with self.captureOnCommitCallbacks(execute=True):
            dispatch_payment_receipt_notifications(payment)

        mock_background.assert_called_once()
        self.assertEqual(mock_background.call_args.kwargs["pool"], "receipts")
        self.assertIn(str(payment.id), mock_background.call_args.args[1])
        # Nothing was sent in the request's own thread.
        mock_send.assert_not_called()
        self.assertEqual(len(mail.outbox), 0)

    @patch("finance.services._run_in_background")
    def test_nothing_is_delivered_when_the_payment_is_rolled_back(self, mock_background):
        """on_commit is what guarantees a parent is never told about a payment
        that a later error in the same request undid."""
        payment = self._record()

        dispatch_payment_receipt_notifications(payment)

        # TestCase never commits, so the on_commit hook has not fired.
        mock_background.assert_not_called()

    @patch("finance.services._dispatch_wallet_sms")
    def test_a_failing_channel_is_recorded_and_never_touches_the_payment(self, mock_send):
        mock_send.side_effect = RuntimeError("gateway down")
        payment = self._record()

        result = send_payment_receipt_notifications(payment)

        self.assertFalse(result["sent"])
        payment.refresh_from_db()
        # The money is banked and applied regardless of what the SMS gateway did.
        self.fee.refresh_from_db()
        self.assertEqual(self.fee.status, SchoolFee.STATUS_PAID)
        self.assertEqual(payment.status, BankPayment.STATUS_CONFIRMED)
        self.assertEqual(payment.applied_amount, Decimal("50000.00"))
        # ...and the failure is on the record for the admin to see.
        self.assertEqual(payment.receipt_sms_status, BankPayment.NOTIFY_FAILED)
        self.assertEqual(payment.receipt_email_status, BankPayment.NOTIFY_SENT)
        self.assertEqual(payment.receipt_notification_status, BankPayment.NOTIFY_FAILED)
        self.assertIn("gateway down", payment.receipt_notification_error)
        self.assertEqual(BankPayment.objects.filter(student=self.student).count(), 1)

    @patch("finance.services._dispatch_wallet_sms")
    def test_retry_resends_only_the_channel_that_failed(self, mock_send):
        mock_send.side_effect = RuntimeError("gateway down")
        payment = self._record()
        send_payment_receipt_notifications(payment)
        self.assertEqual(len(mail.outbox), 1)

        mock_send.side_effect = None
        mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}
        result = retry_failed_payment_receipts()

        self.assertEqual(result, {"retried": 1, "delivered": 1})
        payment.refresh_from_db()
        self.assertEqual(payment.receipt_sms_status, BankPayment.NOTIFY_SENT)
        self.assertEqual(payment.receipt_notification_attempts, 2)
        # The email already landed, so the parent is not mailed a second time.
        self.assertEqual(len(mail.outbox), 1)

    @patch("finance.services._dispatch_wallet_sms")
    def test_a_delivered_receipt_is_never_swept_up_again(self, mock_send):
        mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}
        payment = self._record()
        send_payment_receipt_notifications(payment)

        self.assertEqual(retry_failed_payment_receipts(), {"retried": 0, "delivered": 0})
        self.assertEqual(mock_send.call_count, 1)
        self.assertEqual(len(mail.outbox), 1)

    @patch("finance.services.send_ebulksms")
    def test_retry_gives_up_after_the_attempt_ceiling(self, mock_send):
        mock_send.side_effect = RuntimeError("gateway down")
        payment = self._record()
        payment.receipt_notification_attempts = MAX_RECEIPT_NOTIFICATION_ATTEMPTS
        payment.receipt_sms_status = BankPayment.NOTIFY_FAILED
        payment.save(update_fields=["receipt_notification_attempts", "receipt_sms_status"])

        self.assertEqual(retry_failed_payment_receipts(), {"retried": 0, "delivered": 0})

    @patch("finance.services._dispatch_wallet_sms")
    def test_a_parent_with_no_email_still_gets_a_clean_sent_status(self, mock_send):
        """"Skipped" is not a failure - it means there was no such channel to
        try, so a phone-only parent must not leave the row looking broken."""
        mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}
        self.student.guardian_email = ""
        self.student.save(update_fields=["guardian_email"])
        payment = self._record()

        send_payment_receipt_notifications(payment)

        payment.refresh_from_db()
        self.assertEqual(payment.receipt_sms_status, BankPayment.NOTIFY_SENT)
        self.assertEqual(payment.receipt_email_status, BankPayment.NOTIFY_SKIPPED)
        self.assertEqual(payment.receipt_notification_status, BankPayment.NOTIFY_SENT)
        self.assertEqual(len(mail.outbox), 0)

    @patch("finance.services.send_ebulksms")
    def test_receipt_email_falls_back_to_a_linked_parent_account(self, mock_send):
        mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}
        self.student.guardian_email = ""
        self.student.save(update_fields=["guardian_email"])
        parent_user = User.objects.create_user(
            email="parent@receipt.edu", password="ParentPass123", role="parent",
            tenant=self.school, is_active=True, is_verified=True,
        )
        parent_profile = ParentProfile.objects.create(user=parent_user)
        parent_profile.children.add(self.student)

        send_payment_receipt_notifications(self._record())

        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("parent@receipt.edu", mail.outbox[0].to)

    @patch("finance.services.send_ebulksms")
    def test_the_receipt_sms_is_still_free_of_the_schools_wallet(self, mock_send):
        mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}
        wallet = get_or_create_sms_wallet(self.school)
        wallet.balance = 25
        wallet.save(update_fields=["balance", "updated_at"])

        send_payment_receipt_notifications(self._record())

        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, 25)
        self.assertEqual(SmsMessageLog.objects.get(category=SmsMessageLog.RECEIPT).credits_charged, 0)

    @patch("finance.services._dispatch_wallet_sms")
    def test_admin_can_resend_a_receipt_that_failed(self, mock_send):
        mock_send.side_effect = RuntimeError("gateway down")
        payment = self._record()
        send_payment_receipt_notifications(payment)

        mock_send.side_effect = None
        mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}
        client = APIClient()
        client.force_authenticate(user=self.admin_user)
        response = client.post(f"/api/finance/admin/payments/{payment.id}/resend-receipt/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["notification"]["status"], BankPayment.NOTIFY_SENT)
        self.assertEqual(response.data["payment"]["receipt_sms_status"], BankPayment.NOTIFY_SENT)

    def test_an_offline_part_payment_reduces_what_is_still_owed_everywhere(self):
        """Cash and bank transfers book to the ledger, never to
        SchoolFee.amount_paid - so anything that derives a balance from that
        column tells a parent who paid at the front desk that they still owe
        the whole fee."""
        record_cash_payment(self.student, Decimal("20000.00"), actor=self.admin_user)

        self.fee.refresh_from_db()
        self.assertEqual(self.fee.amount_paid, Decimal("0.00"))  # the column stays untouched
        self.assertEqual(fee_paid_amount(self.fee), Decimal("20000.00"))
        self.assertEqual(fee_outstanding_amount(self.fee), Decimal("30000.00"))
        self.assertEqual(total_outstanding_for_fees([self.fee]), Decimal("30000.00"))
        self.assertFalse(self.fee.is_fully_paid())
        self.assertEqual(self.fee.get_remaining_balance(), 30000.0 + 400)

    def test_paying_online_after_a_cash_part_payment_only_charges_the_remainder(self):
        """The expensive version of the same bug: allocation read amount_paid
        to decide how much was still owed, so a parent who part-paid in cash
        got billed for the whole fee again and the school over-collected."""
        parent_user = User.objects.create_user(
            email="payer@receipt.edu", password="ParentPass123", role="parent",
            tenant=self.school, is_active=True, is_verified=True,
        )
        ParentProfile.objects.create(user=parent_user).children.add(self.student)
        record_cash_payment(self.student, Decimal("20000.00"), actor=self.admin_user)

        # ₦30,000 of tuition left, plus Schooldom's 0.3% on that remainder.
        tx = Transaction.objects.create(
            tx_type=Transaction.SPLIT_PAYMENT, status=Transaction.STATUS_SUCCESS,
            amount=Decimal("30090.00"), reference="PSK-AFTER-CASH", parent_id=parent_user.id,
        )
        result = allocate_split_payment(
            parent_id=parent_user.id,
            amount_paid=Decimal("30090.00"),
            paystack_ref="PSK-AFTER-CASH",
            transaction_id=tx.id,
        )

        self.assertEqual(len(result["allocations"]), 1)
        self.assertEqual(result["allocations"][0]["status"], "paid")
        self.assertEqual(result["allocations"][0]["tuition_paid"], 30000.0)
        self.fee.refresh_from_db()
        self.assertEqual(self.fee.status, SchoolFee.STATUS_PAID)
        # ₦20,000 cash + ₦30,000 online settles a ₦50,000 fee exactly - the fee
        # must never absorb more than it is worth.
        self.assertEqual(fee_paid_amount(self.fee), Decimal("50000.00"))
        self.assertEqual(fee_outstanding_amount(self.fee), Decimal("0.00"))

    def test_a_legacy_part_payment_recorded_only_on_the_column_still_counts(self):
        """Fees part-paid before FeeAllocation existed have nothing but
        amount_paid to show for it. fee_paid_amount already trusts
        status == PAID on those grounds, so it must trust this too - otherwise
        the fix for offline payments would silently zero out old ones."""
        self.fee.amount_paid = Decimal("20000.00")
        self.fee.status = SchoolFee.STATUS_PARTIAL
        self.fee.save(update_fields=["amount_paid", "status"])

        self.assertEqual(fee_paid_amount(self.fee), Decimal("20000.00"))
        self.assertEqual(fee_outstanding_amount(self.fee), Decimal("30000.00"))
        # The batched path must not disagree with the per-fee one.
        self.assertEqual(bulk_fee_paid_amounts([self.fee])[self.fee.id], Decimal("20000.00"))

    def test_ledger_and_column_are_never_double_counted(self):
        """Online payments write both the column and a ledger row for the same
        money - taking the larger of the two must not read as paying twice."""
        record_cash_payment(self.student, Decimal("20000.00"), actor=self.admin_user)
        self.fee.refresh_from_db()
        self.fee.amount_paid = Decimal("20000.00")  # as the online path would also write
        self.fee.save(update_fields=["amount_paid"])

        self.assertEqual(fee_paid_amount(self.fee), Decimal("20000.00"))
        self.assertEqual(bulk_fee_paid_amounts([self.fee])[self.fee.id], Decimal("20000.00"))

    def test_resending_a_receipt_requires_a_finance_role(self):
        payment = self._record()
        teacher = User.objects.create_user(
            email="teacher@receipt.edu", password="TeacherPass123", role="teacher",
            tenant=self.school, is_active=True, is_verified=True,
        )
        client = APIClient()
        client.force_authenticate(user=teacher)
        response = client.post(f"/api/finance/admin/payments/{payment.id}/resend-receipt/")
        self.assertEqual(response.status_code, 403)

    # --- Resend preview ------------------------------------------------------

    def _preview(self, payment, user=None):
        client = APIClient()
        client.force_authenticate(user=user or self.admin_user)
        return client.get(f"/api/finance/admin/payments/{payment.id}/receipt-preview/")

    @patch("finance.services.send_ebulksms")
    def test_the_preview_is_read_only(self, mock_send):
        """Looking at the message must not send it, mint its link, or change
        the delivery state - it is only there so the admin can decide."""
        payment = self._record()

        response = self._preview(payment)

        self.assertEqual(response.status_code, 200)
        mock_send.assert_not_called()
        self.assertEqual(len(mail.outbox), 0)
        self.assertEqual(PaymentReceiptLink.objects.count(), 0)
        self.assertEqual(SmsMessageLog.objects.count(), 0)
        payment.refresh_from_db()
        self.assertEqual(payment.receipt_sms_status, BankPayment.NOTIFY_PENDING)
        self.assertEqual(payment.receipt_email_status, BankPayment.NOTIFY_PENDING)
        self.assertEqual(payment.receipt_notification_attempts, 0)
        self.assertEqual(payment.receipt_link_url, "")

    def test_the_preview_before_a_link_exists_uses_a_placeholder(self):
        payment = self._record()

        preview = self._preview(payment).data["preview"]

        self.assertTrue(preview["link_pending"])
        self.assertEqual(preview["receipt_url"], "")
        self.assertIn("/r/xxxxxxxx", preview["sms"]["message"])
        self.assertIn("/r/xxxxxxxx", preview["email"]["body"])
        self.assertTrue(preview["sms"]["will_send"])
        self.assertTrue(preview["email"]["will_send"])
        self.assertEqual(preview["sms"]["to"], "2348012345678")
        self.assertEqual(preview["email"]["to"], "ngozi@example.com")

    def test_the_preview_names_the_payment(self):
        payment = self._record(amount="20000.00")

        data = self._preview(payment).data

        self.assertEqual(data["payment"]["student_name"], "Okafor Chidi")
        self.assertEqual(data["payment"]["amount"], "20000.00")
        self.assertEqual(data["payment"]["reference"], payment.receipt_number or payment.bank_reference)
        self.assertIn("Okafor Chidi", data["preview"]["sms"]["message"])
        self.assertIn("Receipt School", data["preview"]["email"]["subject"])
        self.assertIn("Partial Payment", data["preview"]["email"]["subject"])

    @patch("finance.services.send_ebulksms")
    def test_the_preview_shows_exactly_what_is_then_sent(self, mock_send):
        """The previewed SMS and email are built by the same code as the real
        ones. Once the receipt link exists they match character for character."""
        mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}
        payment = self._record()
        # Fail the first attempt (link minted, nothing delivered) so a preview
        # can be taken with a real link and then compared with the real send.
        mock_send.side_effect = RuntimeError("gateway down")
        send_payment_receipt_notifications(payment)
        mail.outbox.clear()
        SmsMessageLog.objects.all().delete()
        payment.refresh_from_db()
        payment.receipt_email_status = BankPayment.NOTIFY_PENDING
        payment.receipt_sms_status = BankPayment.NOTIFY_PENDING
        payment.save(update_fields=["receipt_email_status", "receipt_sms_status"])

        preview = self._preview(payment).data["preview"]
        self.assertFalse(preview["link_pending"])
        self.assertIn(payment.receipt_link_url.split("://", 1)[1], preview["sms"]["message"].replace("www.", ""))

        mock_send.side_effect = None
        mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}
        send_payment_receipt_notifications(payment)

        sms_log = SmsMessageLog.objects.get(category=SmsMessageLog.RECEIPT)
        self.assertEqual(preview["sms"]["message"], _sms_safe_text(sms_log.message))
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(preview["email"]["subject"], mail.outbox[0].subject)
        self.assertEqual(preview["email"]["body"], mail.outbox[0].body)
        self.assertEqual(preview["email"]["to"], mail.outbox[0].to[0])

    @patch("finance.services.send_ebulksms")
    def test_a_channel_that_already_delivered_will_not_be_sent_again(self, mock_send):
        mock_send.side_effect = RuntimeError("gateway down")
        payment = self._record()
        send_payment_receipt_notifications(payment)  # email lands, SMS fails

        preview = self._preview(payment).data["preview"]

        self.assertFalse(preview["email"]["will_send"])
        self.assertIn("Already delivered", preview["email"]["reason"])
        self.assertTrue(preview["sms"]["will_send"])
        self.assertEqual(preview["sms"]["status"], BankPayment.NOTIFY_FAILED)

    def test_a_channel_with_no_contact_says_so_and_will_not_be_sent(self):
        self.student.guardian_phone = ""
        self.student.guardian_email = ""
        self.student.save(update_fields=["guardian_phone", "guardian_email"])
        payment = self._record()

        preview = self._preview(payment).data["preview"]

        self.assertFalse(preview["sms"]["will_send"])
        self.assertEqual(preview["sms"]["reason"], "No guardian phone number on file.")
        self.assertFalse(preview["email"]["will_send"])
        self.assertEqual(preview["email"]["reason"], "No guardian email address on file.")

    def test_the_sms_preview_respects_the_character_limit(self):
        long_note_school = self.school
        long_note_school.name = "The Extremely Long Named Academy of Sciences, Arts and Letters"
        long_note_school.save(update_fields=["name"])
        payment = self._record()

        sms = self._preview(payment).data["preview"]["sms"]

        self.assertLessEqual(sms["characters"], sms["character_limit"])
        self.assertEqual(sms["characters"], len(sms["message"]))
        # The link is what the parent needs, so it survives the trimming.
        self.assertIn("/r/xxxxxxxx", sms["message"])

    def test_the_preview_requires_a_finance_role(self):
        payment = self._record()
        teacher = User.objects.create_user(
            email="teacher2@receipt.edu", password="TeacherPass123", role="teacher",
            tenant=self.school, is_active=True, is_verified=True,
        )

        self.assertEqual(self._preview(payment, user=teacher).status_code, 403)

    def test_another_schools_admin_cannot_preview_this_payment(self):
        payment = self._record()
        other_school = SchoolTenant.objects.create(name="Other School", schema_name="other_receipt_school", is_active=True)
        outsider = User.objects.create_user(
            email="admin@other.edu", password="AdminPass123", role="school_admin",
            tenant=other_school, is_active=True, is_verified=True,
        )

        self.assertEqual(self._preview(payment, user=outsider).status_code, 404)

    def test_a_payment_not_matched_to_a_student_has_nothing_to_preview(self):
        unmatched = BankPayment.objects.create(
            tenant=self.school, amount=Decimal("1000.00"), currency="NGN",
            bank_reference="UNMATCHED-PREVIEW-1", status=BankPayment.STATUS_UNMATCHED,
            unapplied_amount=Decimal("1000.00"),
        )

        self.assertEqual(self._preview(unmatched).status_code, 400)


class BillAndReceiptSignatureTests(TestCase):
    """The admin/bursar's signature (User.director_signature - the same
    field already shown on report cards, transcripts and ID cards) must
    appear on both generated Bills and Payment Receipts, on every path that
    renders one: the admin-authenticated finance payload, the emailed/
    public-link Bill, and the emailed/public-link Receipt."""

    def setUp(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        self.school = SchoolTenant.objects.create(
            name="Signature School", schema_name="signature_school", is_active=True,
        )
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        self.proprietor = User.objects.create_user(
            email="proprietor@signature.edu", password="AdminPass123", role="school_superadmin",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.proprietor.director_signature = SimpleUploadedFile(
            "sig.png", b"\x89PNG\r\n\x1a\n" + b"0" * 20, content_type="image/png"
        )
        self.proprietor.save()

    def test_school_payload_used_by_the_admin_finance_screen_includes_the_signature(self):
        from finance.views import _school_payload

        payload = _school_payload(None, self.school)
        self.assertTrue(payload["signature"])
        self.assertIn("directors/signatures", payload["signature"])

    def test_school_payload_is_blank_when_nobody_has_signed(self):
        from finance.views import _school_payload

        School = type(self.school)
        bare_school = School.objects.create(name="No Signature School", schema_name="no_sig_school", is_active=True)
        Tenant.objects.create(name=bare_school.name, slug=bare_school.schema_name)
        User.objects.create_user(
            email="admin@nosig.edu", password="AdminPass123", role="school_admin",
            tenant=bare_school, is_active=True, is_verified=True,
        )

        payload = _school_payload(None, bare_school)
        self.assertEqual(payload["signature"], "")

    def test_emailed_bill_invoice_carries_the_signature_through_to_the_student(self):
        from finance.services import sync_bill_invoices
        from finance.views import _school_payload

        klass = Class.objects.create(tenant=self.legacy_tenant, name="JSS", section="1")
        student_user = User.objects.create_user(
            email="pupil@signature.edu", password="StudentPass123", role="student",
            tenant=self.school, is_active=True, is_verified=True,
        )
        StudentProfile.objects.create(
            user=student_user, student_id="SIG001", admission_number="ADM-SIG-001",
            admission_date=timezone.localdate(), guardian_name="Guardian", guardian_relation="Parent",
            current_class=klass,
        )
        bill = Bill.objects.create(
            tenant=self.school, title="Term Fees", status=Bill.STATUS_PUBLISHED,
            created_by=self.proprietor, published_at=timezone.now(), due_date=timezone.localdate(),
        )
        bill.classes.set([klass])
        BillItem.objects.create(bill=bill, description="Tuition", amount=Decimal("10000.00"))
        sync_bill_invoices(bill, actor=self.proprietor)

        school_payload = _school_payload(None, self.school)
        self.assertTrue(school_payload["signature"])

    def test_receipt_template_renders_the_signature_only_on_bills_and_receipts(self):
        from django.template.loader import render_to_string

        class _Link:
            created_at = None

        data = {"school_name": self.school.name, "school_signature": "https://example.com/sig.png", "items": []}

        for receipt_type in ("invoice", "receipt"):
            _Link.receipt_type = receipt_type
            html = render_to_string("finance/receipt.html", {"link": _Link(), "data": data, "theme": None})
            self.assertIn('<div class="signoff">', html, receipt_type)
            self.assertIn('src="https://example.com/sig.png"', html, receipt_type)

        for receipt_type in ("payslip", "report_card", "class_broadsheet"):
            _Link.receipt_type = receipt_type
            html = render_to_string("finance/receipt.html", {"link": _Link(), "data": data, "theme": None})
            self.assertNotIn('<div class="signoff">', html, receipt_type)

    def test_receipt_template_shows_a_blank_line_when_nobody_has_signed(self):
        from django.template.loader import render_to_string

        class _Link:
            receipt_type = "receipt"
            created_at = None

        data = {"school_name": self.school.name, "school_signature": "", "items": []}
        html = render_to_string("finance/receipt.html", {"link": _Link(), "data": data, "theme": None})

        self.assertIn('<span class="blank"></span>', html)

    def test_a_receipt_link_saved_before_this_feature_still_shows_a_signature(self):
        """PaymentReceiptLink.data is a frozen JSON snapshot - a link created
        before school_signature existed has none stored. The public page must
        still resolve one live rather than show a permanently blank line."""
        from datetime import timedelta

        link = PaymentReceiptLink.objects.create(
            data={"school_name": self.school.name, "items": []},
            tenant=self.school,
            receipt_type="receipt",
            expires_at=timezone.now() + timedelta(days=90),
        )

        response = self.client.get(f"/r/{link.short_code}")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'<div class="signoff">', response.content)
        self.assertIn(b"directors/signatures", response.content)


class PaystackReceiptMessageTests(TestCase):
    """Unit coverage for the SMS receipt text helpers themselves."""

    def test_balance_remaining_override_is_used_when_provided(self):
        message = build_paystack_receipt_message(
            "Adaeze Chukwuemeka", "JSS 2", Decimal("20000"), Decimal("50000"), "partial",
            school_name="Test School", balance_remaining=Decimal("10000"),
        )
        self.assertIn("Outstanding: 10,000", message)

    def test_balance_remaining_falls_back_to_naive_calc_when_not_provided(self):
        message = build_paystack_receipt_message(
            "Adaeze Chukwuemeka", "JSS 2", Decimal("20000"), Decimal("50000"), "partial",
            school_name="Test School",
        )
        self.assertIn("Outstanding: 30,000", message)

    def test_receipt_link_is_never_truncated_even_with_a_long_message(self):
        long_message = "A" * 200
        combined = _sms_message_with_receipt_link(long_message, "https://schooldom.academy/r/abcd1234")
        self.assertIn("schooldom.academy/r/abcd1234", combined)
        self.assertLessEqual(len(combined), SMS_CHAR_LIMIT)

    def test_receipt_link_untouched_for_a_short_message(self):
        combined = _sms_message_with_receipt_link("Short message.", "https://schooldom.academy/r/abcd1234")
        self.assertEqual(combined, "Short message. Receipt: www.schooldom.academy/r/abcd1234")

    def test_compact_url_keeps_www_prefix_so_sms_apps_auto_detect_it(self):
        # A bare domain with no scheme/www. isn't reliably auto-linkified by
        # phone SMS apps (this is the exact bug reported: link visible as
        # plain text, not tappable) - www. is the shortest reliable prefix.
        from finance.services import sms_compact_url
        self.assertEqual(sms_compact_url("https://schooldom.academy/r/abcd1234"), "www.schooldom.academy/r/abcd1234")
        self.assertEqual(sms_compact_url("https://www.schooldom.academy/r/abcd1234"), "www.schooldom.academy/r/abcd1234")


class PayslipExpenseTests(TestCase):
    """The Expenses page's Payslip type must be a thin, deduplicated front end
    onto hr.PayrollRecord - regenerating a payslip for the same staff/month
    must update the existing PayrollRecord and ExpenseRecord, never create a
    second one."""

    def setUp(self):
        self.client = APIClient()
        self.school = SchoolTenant.objects.create(name="Payslip School", schema_name="payslip_school", is_active=True)
        self.admin = User.objects.create_user(
            email="admin@payslip.edu", password="AdminPass123", role="school_admin",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.accountant = User.objects.create_user(
            email="accountant@payslip.edu", password="AccountantPass123", role="accountant",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.staff = StaffProfile.objects.create(
            tenant=self.school, staff_code="STF001", first_name="Ada", last_name="Okafor",
            email="ada@payslip.edu", phone="08010000001", role="Accountant", department="Finance",
            base_salary=Decimal("150000.00"),
        )
        self.client.force_authenticate(self.admin)

    def _create_payslip(self, **overrides):
        payload = {
            "staff_id": str(self.staff.id), "year": 2026, "month": 6,
            "allowances": "5000", "deductions": "2000", "status": "paid",
            "payment_method": "Bank Transfer", "payment_date": "2026-06-28", "remarks": "June salary",
        }
        payload.update(overrides)
        return self.client.post("/api/finance/admin/expenses/payslip/", payload, format="json")

    def test_creating_a_payslip_links_a_real_payroll_record(self):
        response = self._create_payslip()
        self.assertEqual(response.status_code, 201, response.data)

        payroll = PayrollRecord.objects.get(staff=self.staff, year=2026, month=6)
        self.assertEqual(payroll.net_salary, Decimal("153000.00"))  # 150000 + 5000 - 2000
        self.assertEqual(payroll.status, PayrollRecord.PAID)

        record = ExpenseRecord.objects.get(payroll_record=payroll)
        self.assertEqual(record.record_type, ExpenseRecord.TYPE_PAYSLIP)
        self.assertEqual(record.amount, Decimal("153000.00"))
        self.assertEqual(record.status, ExpenseRecord.STATUS_PAID)
        self.assertIn("Payslip", record.title)

    def test_regenerating_a_payslip_for_the_same_month_updates_not_duplicates(self):
        first = self._create_payslip()
        self.assertEqual(first.status_code, 201)
        second = self._create_payslip(allowances="8000")
        self.assertEqual(second.status_code, 200, second.data)  # 200, not 201 - updated an existing row

        self.assertEqual(PayrollRecord.objects.filter(staff=self.staff, year=2026, month=6).count(), 1)
        self.assertEqual(ExpenseRecord.objects.filter(record_type=ExpenseRecord.TYPE_PAYSLIP).count(), 1)
        payroll = PayrollRecord.objects.get(staff=self.staff, year=2026, month=6)
        self.assertEqual(payroll.net_salary, Decimal("156000.00"))  # 150000 + 8000 - 2000

    def test_net_salary_deducts_paid_salary_advance_for_the_same_period(self):
        from hr.models import SalaryAdvanceRequest
        SalaryAdvanceRequest.objects.create(
            staff=self.staff, amount=Decimal("10000.00"), status=SalaryAdvanceRequest.PAID,
            request_date=timezone.datetime(2026, 6, 15).date(),
        )
        response = self._create_payslip()
        self.assertEqual(response.status_code, 201, response.data)
        payroll = PayrollRecord.objects.get(staff=self.staff, year=2026, month=6)
        self.assertEqual(payroll.net_salary, Decimal("143000.00"))  # 150000 + 5000 - 2000 - 10000

    def test_draft_status_does_not_mark_as_paid(self):
        response = self._create_payslip(status="draft")
        self.assertEqual(response.status_code, 201, response.data)
        payroll = PayrollRecord.objects.get(staff=self.staff, year=2026, month=6)
        self.assertEqual(payroll.status, PayrollRecord.DRAFT)
        self.assertEqual(payroll.amount_paid, Decimal("0.00"))
        record = ExpenseRecord.objects.get(payroll_record=payroll)
        self.assertEqual(record.status, ExpenseRecord.STATUS_PENDING)

    def test_accountant_can_create_payslip_non_finance_role_cannot(self):
        self.client.force_authenticate(self.accountant)
        response = self._create_payslip()
        self.assertEqual(response.status_code, 201, response.data)

        teacher = User.objects.create_user(
            email="teacher@payslip.edu", password="TeacherPass123", role="teacher",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.client.force_authenticate(teacher)
        blocked = self._create_payslip(month=7)
        self.assertEqual(blocked.status_code, 403)

    def test_payslip_appears_in_expense_records_list(self):
        self._create_payslip()
        response = self.client.get("/api/finance/admin/expenses/")
        self.assertEqual(response.status_code, 200)
        types = {row["type"] for row in response.data["records"]}
        self.assertIn("payslip", types)

    @patch("finance.services._dispatch_wallet_sms")
    def test_send_payslip_via_sms_is_wallet_billed_and_uses_secure_link(self, mock_send):
        mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}
        created = self._create_payslip()
        record_id = created.data["record"]["id"]
        wallet = get_or_create_sms_wallet(self.school)
        starting_balance = wallet.balance

        response = self.client.post(f"/api/finance/admin/expenses/payslip/{record_id}/send/", {"channel": "sms"}, format="json")

        self.assertEqual(response.status_code, 200, response.data)
        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, starting_balance - 1)
        self.assertTrue(PaymentReceiptLink.objects.filter(receipt_type="payslip").exists())

    @patch("finance.services.send_ebulksms")
    def test_send_payslip_via_sms_provider_failure_is_not_billed(self, mock_send):
        mock_send.return_value = {"response": {"status": "FAILED", "totalsent": 0}}
        created = self._create_payslip()
        record_id = created.data["record"]["id"]
        wallet = get_or_create_sms_wallet(self.school)
        starting_balance = wallet.balance

        response = self.client.post(f"/api/finance/admin/expenses/payslip/{record_id}/send/", {"channel": "sms"}, format="json")

        self.assertEqual(response.status_code, 502)
        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, starting_balance)

    def test_send_payslip_via_email_uses_staff_email_on_file(self):
        created = self._create_payslip()
        record_id = created.data["record"]["id"]

        response = self.client.post(f"/api/finance/admin/expenses/payslip/{record_id}/send/", {"channel": "email"}, format="json")

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn(self.staff.email, mail.outbox[0].to)
        self.assertIn("Payslip", mail.outbox[0].subject)

    def test_create_payroll_record_endpoint_still_works_unchanged(self):
        """The refactor extracting process_payroll() must not change the
        existing HR payroll endpoint's behavior."""
        response = self.client.post(
            "/api/hr/payroll/create/",
            {"staff_id": str(self.staff.id), "year": 2026, "month": 9, "allowances": "1000", "deductions": "500", "amount_paid": "150500"},
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.data)
        payroll = PayrollRecord.objects.get(staff=self.staff, year=2026, month=9)
        self.assertEqual(payroll.net_salary, Decimal("150500.00"))
        self.assertEqual(payroll.status, PayrollRecord.PAID)
        # This flow does not go through the Expenses page, so no linked
        # ExpenseRecord should be created for it.
        self.assertFalse(ExpenseRecord.objects.filter(payroll_record=payroll).exists())


@override_settings(FLUTTERWAVE_SECRET_KEY="flw-secret")
class WalletWithdrawalQueueHandlerTests(TestCase):
    """handle_wallet_withdrawal is called directly here (not through the
    Celery task) - these tests are about the handler's own idempotency and
    rollback guarantees, which is where real money safety actually lives."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(name="Withdrawal School", schema_name="withdrawal_school", is_active=True)
        self.admin = User.objects.create_user(
            email="withdraw.admin@school.edu",
            password="AdminPass123",
            first_name="With",
            last_name="Admin",
            role="super_admin",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        self.wallet = AdminWallet.objects.create(tenant=self.school, balance=Decimal("100000.00"), currency="NGN")

    def _enqueue(self, amount="10000.00", reference="WD-TEST-001"):
        bank_payload = {"account_number": "0123456789", "bank_code": "058", "account_name": "Test School"}
        return enqueue_request(
            tenant=self.school,
            requester=self.admin,
            request_type="wallet_withdrawal",
            payload={
                "admin_wallet_id": str(self.wallet.id),
                "amount": amount,
                "reference": reference,
                "bank_payload": bank_payload,
                "actor_id": str(self.admin.id),
                "provider": "flutterwave",
            },
            dedupe_payload={"amount": amount, "bank_payload": bank_payload},
        )

    @patch("finance.queue_handlers.requests.post")
    def test_successful_withdrawal_deducts_wallet_once(self, mock_post):
        mock_post.return_value.status_code = 200
        mock_post.return_value.json.return_value = {"status": "success", "data": {}}
        queued_request, created = self._enqueue()
        self.assertTrue(created)

        result = handle_wallet_withdrawal(queued_request)

        self.assertEqual(result["status"], "successful")
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal("90000.00"))
        tx = Transaction.objects.get(reference="WD-TEST-001")
        self.assertEqual(tx.status, Transaction.STATUS_SUCCESS)

    @patch("finance.queue_handlers.requests.post")
    def test_retriable_failure_keeps_deduction_and_retry_does_not_double_deduct(self, mock_post):
        # First attempt: provider returns a 500 -> retriable, wallet stays
        # deducted (Transaction left pending) rather than rolled back.
        mock_post.return_value.status_code = 500
        mock_post.return_value.json.return_value = {"message": "upstream error"}
        queued_request, _ = self._enqueue()

        with self.assertRaises(RetriableRequestError):
            handle_wallet_withdrawal(queued_request)

        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal("90000.00"))
        tx = Transaction.objects.get(reference="WD-TEST-001")
        self.assertEqual(tx.status, Transaction.STATUS_PENDING)

        # Second attempt (simulating a Celery retry with the same reference):
        # provider now succeeds - must not deduct the wallet a second time.
        mock_post.return_value.status_code = 200
        mock_post.return_value.json.return_value = {"status": "success", "data": {}}
        result = handle_wallet_withdrawal(queued_request)

        self.assertEqual(result["status"], "successful")
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal("90000.00"))
        tx.refresh_from_db()
        self.assertEqual(tx.status, Transaction.STATUS_SUCCESS)

    @patch("finance.queue_handlers.requests.post")
    def test_permanent_rejection_rolls_back_wallet(self, mock_post):
        mock_post.return_value.status_code = 400
        mock_post.return_value.json.return_value = {"message": "Invalid account number"}
        queued_request, _ = self._enqueue()

        with self.assertRaises(RequestRejectedError):
            handle_wallet_withdrawal(queued_request)

        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal("100000.00"))
        tx = Transaction.objects.get(reference="WD-TEST-001")
        self.assertEqual(tx.status, Transaction.STATUS_FAILED)

    def test_insufficient_balance_rejects_without_calling_provider(self):
        queued_request, _ = self._enqueue(amount="999999.00")

        with self.assertRaises(RequestRejectedError):
            handle_wallet_withdrawal(queued_request)

        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal("100000.00"))

    def test_duplicate_withdrawal_submission_links_to_original_and_is_archived(self):
        original, created = self._enqueue(reference="WD-ORIG")
        self.assertTrue(created)

        resolved, created_again = self._enqueue(reference="WD-DUP")
        self.assertFalse(created_again)
        self.assertEqual(resolved.id, original.id)

        duplicates = QueuedRequest.objects.filter(linked_request=original)
        self.assertEqual(duplicates.count(), 1)
        duplicate = duplicates.first()
        self.assertEqual(duplicate.status, QueuedRequest.STATUS_CANCELLED)
        self.assertTrue(duplicate.is_archived)
        # The duplicate must never have touched the wallet.
        self.assertFalse(Transaction.objects.filter(reference="WD-DUP").exists())


class PaymentRaceConditionTests(TestCase):
    """A webhook retry or a webhook racing a client-side 'verify' poll for
    the same reference must apply a payment's effects exactly once."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(name="Race School", schema_name="race_school", is_active=True)
        self.student_user = User.objects.create_user(
            email="race.student@school.edu", password="StudentPass123", first_name="Race", last_name="Student",
            role="student", tenant=self.school, is_active=True, is_verified=True,
        )
        StudentProfile.objects.create(
            user=self.student_user, student_id="STRACE01", admission_number="ADM-RACE-001",
            admission_date=timezone.localdate(), guardian_name="Guardian", guardian_relation="Parent",
        )
        AdminWallet.objects.create(tenant=self.school)

    @override_settings(FLUTTERWAVE_SECRET_KEY="flw-secret", FLUTTERWAVE_AUTO_SETTLE_SCHOOL_FEES=False)
    @patch("finance.services.verify_flutterwave_transaction")
    def test_complete_wallet_funding_does_not_double_credit_on_concurrent_calls(self, mock_verify):
        wallet = ensure_student_wallet(self.student_user)
        tx = Transaction.objects.create(
            wallet=wallet, amount=Decimal("1500.00"), tx_type=Transaction.FUNDING,
            status=Transaction.STATUS_PENDING, reference="PAYRACE001",
            narration="School fee payment", created_by=self.student_user,
        )

        def racing_verify(reference):
            # Simulate a concurrent request (e.g. the real webhook) completing
            # this exact payment while THIS call was still verifying with the
            # provider - the classic check-then-act race window.
            Transaction.objects.filter(reference=reference).update(status=Transaction.STATUS_SUCCESS)
            return {"status": "successful", "amount": "1500.00"}

        mock_verify.side_effect = racing_verify

        complete_wallet_funding(tx.reference, actor=self.student_user)

        admin_wallet = AdminWallet.objects.get(tenant=self.school)
        # Only the racing call's status flip happened - THIS call must have
        # detected that and skipped crediting the admin wallet a second time.
        self.assertEqual(admin_wallet.balance, Decimal("0.00"))

    @patch("finance.services.verify_paystack_transaction")
    def test_a_paystack_success_status_still_credits_the_wallet(self, mock_verify):
        """Flutterwave's transaction-level status is "successful"; Paystack's
        is "success" - complete_wallet_funding only checked "successful", so
        a real Paystack-routed payment here was permanently marked FAILED
        and never credited, regardless of whether Paystack approved it."""
        wallet = ensure_student_wallet(self.student_user)
        tx = Transaction.objects.create(
            wallet=wallet, amount=Decimal("1500.00"), tx_type=Transaction.FUNDING,
            status=Transaction.STATUS_PENDING, reference="PAYPAYSTACK001",
            narration="School fee payment via Paystack", created_by=self.student_user,
            provider="paystack",
        )
        mock_verify.return_value = {"status": "success", "amount": "1500.00"}

        complete_wallet_funding(tx.reference, actor=self.student_user)

        tx.refresh_from_db()
        self.assertEqual(tx.status, Transaction.STATUS_SUCCESS)

    def test_process_paystack_webhook_does_not_double_allocate_on_concurrent_calls(self):
        from finance.services import process_paystack_webhook

        tx = Transaction.objects.create(
            amount=Decimal("1000.00"), tx_type=Transaction.SPLIT_PAYMENT,
            status=Transaction.STATUS_PENDING, reference="PAYRACESPLIT001",
            paystack_ref="PAYRACESPLIT001", school_id=self.school.id, parent_id=uuid.uuid4(),
        )

        def racing_verify(reference):
            Transaction.objects.filter(paystack_ref=reference).update(status=Transaction.STATUS_SUCCESS)
            return {"status": "success", "amount": 100000}

        webhook_payload = {
            "event": "charge.success",
            "data": {"reference": tx.paystack_ref, "channel": "card", "amount": 100000, "metadata": {}},
        }

        with patch("finance.services.verify_paystack_transaction", side_effect=racing_verify), \
             patch("finance.services.allocate_split_payment") as mock_allocate:
            result = process_paystack_webhook(webhook_payload)

        mock_allocate.assert_not_called()
        self.assertEqual(result["status"], "already_processed")

    def test_process_paystack_webhook_allocates_exactly_once_without_a_race(self):
        from finance.services import process_paystack_webhook

        tx = Transaction.objects.create(
            amount=Decimal("1000.00"), tx_type=Transaction.SPLIT_PAYMENT,
            status=Transaction.STATUS_PENDING, reference="PAYNORMALSPLIT001",
            paystack_ref="PAYNORMALSPLIT001", school_id=self.school.id, parent_id=uuid.uuid4(),
        )
        webhook_payload = {
            "event": "charge.success",
            "data": {"reference": tx.paystack_ref, "channel": "card", "amount": 100000, "metadata": {}},
        }

        with patch("finance.services.verify_paystack_transaction", return_value={"status": "success", "amount": 100000}), \
             patch("finance.services.allocate_split_payment", return_value={"overpayment": Decimal("0.00"), "allocations": []}) as mock_allocate:
            result = process_paystack_webhook(webhook_payload)

        mock_allocate.assert_called_once()
        self.assertEqual(result["status"], "success")
        tx.refresh_from_db()
        self.assertEqual(tx.status, Transaction.STATUS_SUCCESS)

    def test_webhook_charge_failed_marks_pending_sms_purchase_as_failed(self):
        from finance.services import process_paystack_webhook

        wallet = get_or_create_sms_wallet(self.school)
        tx = SmsWalletTransaction.objects.create(
            wallet=wallet, tx_type=SmsWalletTransaction.PURCHASE, status=SmsWalletTransaction.STATUS_PENDING,
            credits=100, amount=Decimal("1000.00"), reference="SMSWWEBHOOKFAIL01",
        )
        webhook_payload = {
            "event": "charge.failed",
            "data": {"reference": tx.reference, "channel": "card", "amount": 100000, "metadata": {"type": "sms_bundle"}},
        }

        result = process_paystack_webhook(webhook_payload)

        self.assertEqual(result["status"], "success")
        tx.refresh_from_db()
        self.assertEqual(tx.status, SmsWalletTransaction.STATUS_FAILED)
        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, 100)  # unchanged - only the welcome credit

    def test_webhook_charge_failed_for_non_sms_bundle_events_is_still_ignored(self):
        # Regression guard: fees, Kids Monitor, and DVA payments only ever reacted to
        # charge.success before this change and must continue to do so - charge.failed
        # handling is scoped narrowly to the SMS bundle purchase flow only.
        from finance.services import process_paystack_webhook

        tx = Transaction.objects.create(
            amount=Decimal("1000.00"), tx_type=Transaction.SPLIT_PAYMENT,
            status=Transaction.STATUS_PENDING, reference="PAYFAILEDSPLIT001",
            paystack_ref="PAYFAILEDSPLIT001", school_id=self.school.id, parent_id=uuid.uuid4(),
        )
        webhook_payload = {
            "event": "charge.failed",
            "data": {"reference": tx.paystack_ref, "channel": "card", "amount": 100000, "metadata": {}},
        }

        result = process_paystack_webhook(webhook_payload)

        self.assertEqual(result["status"], "ignored")
        tx.refresh_from_db()
        self.assertEqual(tx.status, Transaction.STATUS_PENDING)


class WebhookFailClosedTests(TestCase):
    """An unconfigured webhook secret must reject every request, not accept
    every request - see the finance security audit this session."""

    def setUp(self):
        self.client = APIClient()

    @override_settings(KUDA_WEBHOOK_SECRET="")
    def test_kuda_webhook_rejects_when_secret_unconfigured(self):
        response = self.client.post(
            "/api/finance/kuda/webhook/",
            {"data": {"reference": "SOME-REF", "status": "successful", "amount": 999999}},
            format="json",
        )
        self.assertEqual(response.status_code, 401)

    @override_settings(FLUTTERWAVE_WEBHOOK_SECRET_HASH="")
    def test_flutterwave_webhook_rejects_when_secret_unconfigured(self):
        response = self.client.post(
            "/api/finance/flutterwave/webhook/",
            {"event": "charge.completed", "data": {"tx_ref": "SOME-REF", "status": "successful"}},
            format="json",
        )
        self.assertEqual(response.status_code, 401)

    @override_settings(SCHOOLDOM_BANK_WEBHOOK_SECRET="")
    def test_bank_credit_webhook_rejects_when_secret_unconfigured(self):
        response = self.client.post(
            "/api/finance/bank-credit/webhook/",
            {"amount": 999999, "narration": "FORGED", "bank_reference": "FORGED-REF"},
            format="json",
        )
        self.assertEqual(response.status_code, 403)

    @override_settings(WHATSAPP_BUSINESS_APP_SECRET="")
    def test_whatsapp_webhook_rejects_when_secret_unconfigured(self):
        response = self.client.post(
            "/api/finance/whatsapp/webhook/",
            {"entry": [{"changes": [{"value": {"messages": [{"from": "234800", "text": {"body": "balance"}}]}}]}]},
            format="json",
        )
        self.assertEqual(response.status_code, 401)

    @override_settings(WHATSAPP_BUSINESS_APP_SECRET="whatsapp-secret")
    def test_whatsapp_webhook_accepts_a_correctly_signed_request(self):
        import hashlib
        import hmac as hmac_module
        import json as json_module

        body = json_module.dumps({"entry": []}).encode("utf-8")
        signature = "sha256=" + hmac_module.new(b"whatsapp-secret", body, hashlib.sha256).hexdigest()

        response = self.client.post(
            "/api/finance/whatsapp/webhook/",
            data=body,
            content_type="application/json",
            HTTP_X_HUB_SIGNATURE_256=signature,
        )
        self.assertEqual(response.status_code, 200)


def _bahasha_response(status_code=200, body=None):
    from unittest.mock import MagicMock

    response = MagicMock()
    response.status_code = status_code
    response.ok = 200 <= status_code < 300
    response.json.return_value = body if body is not None else {}
    return response


BAHASHA_SETTINGS = dict(
    BAHASHA_API_KEY="bh_test_key",
    BAHASHA_PHONE_NUMBER_ID="pn_123",
    BAHASHA_API_BASE="https://api.bahasha.test",
)


class BahashaWhatsAppSenderTests(TestCase):
    @override_settings(BAHASHA_API_KEY="", BAHASHA_PHONE_NUMBER_ID="")
    @patch("finance.services.requests.post")
    def test_unconfigured_is_skipped_without_calling_the_api(self, mock_post):
        from finance.services import send_bahasha_whatsapp

        self.assertEqual(send_bahasha_whatsapp("08012345678", "hi")["status"], "skipped")
        mock_post.assert_not_called()

    @override_settings(**BAHASHA_SETTINGS)
    @patch("finance.services.requests.post")
    def test_text_send_uses_e164_bearer_auth_and_phone_number_id(self, mock_post):
        from finance.services import send_bahasha_whatsapp

        mock_post.return_value = _bahasha_response(200, {"success": True, "message_id": "wamid.1"})
        result = send_bahasha_whatsapp("08012345678", "hello")

        self.assertEqual(result, {"status": "success", "message_id": "wamid.1"})
        args, kwargs = mock_post.call_args
        self.assertEqual(args[0], "https://api.bahasha.test/v1/whatsapp/send/text")
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer bh_test_key")
        self.assertEqual(
            kwargs["json"], {"to": "+2348012345678", "text": "hello", "phone_number_id": "pn_123"},
        )

    @override_settings(**BAHASHA_SETTINGS)
    @patch("finance.services.requests.post")
    def test_template_send_includes_variables_only_when_given(self, mock_post):
        from finance.services import send_bahasha_whatsapp_template

        mock_post.return_value = _bahasha_response(200, {"success": True, "message_id": "wamid.2"})
        send_bahasha_whatsapp_template("08012345678", "fee_reminder", "en_US", {"body": {"name": "Ada"}})
        self.assertEqual(mock_post.call_args.kwargs["json"]["variables"], {"body": {"name": "Ada"}})
        self.assertTrue(mock_post.call_args.args[0].endswith("/v1/whatsapp/send"))

        send_bahasha_whatsapp_template("08012345678", "fee_reminder")
        self.assertNotIn("variables", mock_post.call_args.kwargs["json"])

    @override_settings(**BAHASHA_SETTINGS)
    @patch("finance.services.requests.post")
    def test_sandbox_response_counts_as_success(self, mock_post):
        from finance.services import send_bahasha_whatsapp

        mock_post.return_value = _bahasha_response(200, {"sandbox": True, "message_id": "sandbox_1", "status": "simulated"})
        self.assertEqual(send_bahasha_whatsapp("08012345678", "hi")["status"], "success")

    @override_settings(**BAHASHA_SETTINGS)
    @patch("finance.services.requests.post")
    def test_closed_service_window_is_flagged(self, mock_post):
        from finance.services import send_bahasha_whatsapp

        mock_post.return_value = _bahasha_response(
            400, {"statusCode": 400, "message": "Customer service window is closed. Use an approved template to continue."},
        )
        result = send_bahasha_whatsapp("08012345678", "hi")
        self.assertEqual(result["status"], "error")
        self.assertTrue(result["window_closed"])

    @override_settings(**BAHASHA_SETTINGS)
    @patch("finance.services.requests.post", side_effect=RuntimeError("boom"))
    def test_network_failure_returns_an_error_dict(self, mock_post):
        from finance.services import send_bahasha_whatsapp

        self.assertEqual(send_bahasha_whatsapp("08012345678", "hi"), {"status": "error", "reason": "boom"})

    @override_settings(**BAHASHA_SETTINGS)
    @patch("finance.services.send_termii_whatsapp")
    @patch("finance.services.requests.post")
    def test_send_whatsapp_message_prefers_bahasha_and_raises_on_error(self, mock_post, mock_termii):
        from finance.services import send_whatsapp_message

        mock_post.return_value = _bahasha_response(200, {"success": True, "message_id": "wamid.3"})
        send_whatsapp_message("08012345678", "hello")
        mock_termii.assert_not_called()

        mock_post.return_value = _bahasha_response(400, {"message": "Customer service window is closed."})
        with self.assertRaises(RuntimeError):
            send_whatsapp_message("08012345678", "hello")

    @override_settings(**BAHASHA_SETTINGS)
    @patch("finance.services.requests.post")
    def test_send_whatsapp_message_uses_template_when_given(self, mock_post):
        from finance.services import send_whatsapp_message

        mock_post.return_value = _bahasha_response(200, {"success": True, "message_id": "wamid.4"})
        send_whatsapp_message("08012345678", "ignored", template={"name": "fee_reminder", "variables": {"body": {"n": "1"}}})
        self.assertEqual(mock_post.call_args.kwargs["json"]["template_name"], "fee_reminder")
        self.assertEqual(mock_post.call_args.kwargs["json"]["language_code"], "en_US")

    @override_settings(BAHASHA_API_KEY="", BAHASHA_PHONE_NUMBER_ID="")
    @patch("finance.services.send_termii_whatsapp", return_value={"status": "success", "message_id": "t1"})
    def test_send_whatsapp_message_falls_back_to_termii_when_bahasha_unset(self, mock_termii):
        from finance.services import send_whatsapp_message

        send_whatsapp_message("08012345678", "hello")
        mock_termii.assert_called_once()


class StudentsForParentPhoneTests(TestCase):
    def test_blank_and_unknown_phones_match_no_students(self):
        from finance.services import parent_balance_payload, students_for_parent_phone

        self.assertEqual(list(students_for_parent_phone("")), [])
        self.assertEqual(list(students_for_parent_phone("08000000000")), [])
        self.assertEqual(parent_balance_payload("08000000000"), [])


class ParentWhatsAppMenuTests(TestCase):
    """The phone number alone finds the school and children; the reply is text
    for one topic, with the school's contact line and no payment links."""

    PHONE = "2348012345678"

    def setUp(self):
        from datetime import timedelta
        from academic.models import AcademicYear, Term

        self.school = SchoolTenant.objects.create(
            name="Greenfield School", schema_name="greenfield_menu", is_active=True,
            phone="08030000000", email="office@greenfield.test",
        )
        self.legacy = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        today = timezone.localdate()
        self.year = AcademicYear.objects.create(
            tenant=self.legacy, name="2026/2027", start_date=today - timedelta(days=60),
            end_date=today + timedelta(days=300), is_active=True,
        )
        self.term = Term.objects.create(
            tenant=self.legacy, name="First Term", academic_year=self.year,
            start_date=today - timedelta(days=30), end_date=today + timedelta(days=60), is_active=True,
        )
        self.student = self._student(self.school, "tunde@menu.test", "Tunde", "Ade", "STU-MENU-1")

    def _student(self, school, email, first, last, student_id):
        user = User.objects.create_user(
            email=email, password="StudentPass123", first_name=first, last_name=last,
            role="student", tenant=school, is_active=True, is_verified=True,
        )
        return StudentProfile.objects.create(
            user=user, student_id=student_id, admission_number="ADM-" + student_id,
            admission_date=timezone.localdate(), guardian_name="Guardian", guardian_relation="Parent",
            guardian_phone=self.PHONE,
        )

    def test_typed_words_and_taps_map_to_topics(self):
        from finance.services import parent_topic_from_message as topic

        def text(body):
            return {"type": "text", "text": {"body": body}}

        self.assertEqual(topic(text("balance")), "fees")
        self.assertEqual(topic(text("Fee balance")), "fees")
        self.assertEqual(topic(text("ATTENDANCE")), "attendance")
        self.assertEqual(topic(text("results please")), "results")
        self.assertEqual(topic(text("help")), "contact")
        self.assertEqual(topic(text("STOP")), "stop")
        self.assertIsNone(topic(text("Hi")))
        self.assertIsNone(topic(text("it is free")))  # "free" is not "fee"
        self.assertEqual(topic({"type": "button", "button": {"text": "Results"}}), "results")
        self.assertEqual(topic({"type": "button", "button": {"payload": "Attendance"}}), "attendance")
        self.assertEqual(
            topic({"type": "interactive", "interactive": {"list_reply": {"id": "x", "title": "Fee balance"}}}), "fees",
        )

    @patch("finance.services.outstanding_amount_for_student", return_value=Decimal("45000"))
    def test_fee_reply_names_school_and_child_and_has_no_links(self, _owed):
        from finance.services import parent_topic_reply

        reply = parent_topic_reply(self.PHONE, "fees")
        self.assertIn("Greenfield School", reply)
        self.assertIn("Ade Tunde", reply)
        self.assertIn("45,000", reply)
        self.assertIn("office@greenfield.test", reply)
        self.assertNotIn("http", reply)

    @patch("finance.services.outstanding_amount_for_student", return_value=Decimal("45000"))
    def test_fee_reply_shows_the_parents_virtual_account(self, _owed):
        from finance.models import ParentVirtualAccount
        from finance.services import parent_topic_reply
        from users.models import ParentProfile

        parent = User.objects.create_user(
            email="mum@menu.test", password="ParentPass123", first_name="Mum", last_name="Ade",
            role="parent", tenant=self.school, is_active=True, is_verified=True,
        )
        ParentProfile.objects.create(user=parent).children.add(self.student)
        ParentVirtualAccount.objects.create(
            parent=parent, tenant=self.school, account_number="9912345678",
            bank_name="Wema Bank", account_name="GREENFIELD / MUM ADE",
        )

        reply = parent_topic_reply(self.PHONE, "fees")
        self.assertIn("virtual account", reply)
        self.assertIn("9912345678", reply)
        self.assertIn("Wema Bank", reply)
        self.assertIn("GREENFIELD / MUM ADE", reply)
        self.assertNotIn("http", reply)

    @patch("finance.services.outstanding_amount_for_student", return_value=Decimal("45000"))
    def test_fee_reply_falls_back_to_the_school_bank_account(self, _owed):
        from finance.services import parent_topic_reply

        AdminWallet.objects.create(
            tenant=self.school, bank_account_name="Greenfield School Ltd",
            bank_account_number="0123456789", bank_code="044",
        )

        reply = parent_topic_reply(self.PHONE, "fees")
        self.assertIn("school account", reply)
        self.assertIn("Greenfield School Ltd", reply)
        self.assertIn("0123456789", reply)
        self.assertIn("Access Bank", reply)
        self.assertNotIn("044", reply)
        self.assertIn("Narration for Tunde", reply)
        self.assertNotIn("http", reply)

    @patch("finance.services.outstanding_amount_for_student", return_value=Decimal("45000"))
    def test_fee_reply_without_any_account_points_to_the_school_office(self, _owed):
        from finance.services import parent_topic_reply

        self.assertIn("contact the school office", parent_topic_reply(self.PHONE, "fees"))

    @patch("finance.services.outstanding_amount_for_student", return_value=Decimal("0"))
    def test_paid_up_child_gets_no_payment_details(self, _owed):
        from finance.services import parent_topic_reply

        AdminWallet.objects.create(
            tenant=self.school, bank_account_name="Greenfield School Ltd", bank_account_number="0123456789",
        )
        self.assertNotIn("0123456789", parent_topic_reply(self.PHONE, "fees"))

    @patch("finance.services.outstanding_amount_for_student", return_value=Decimal("0"))
    def test_fee_reply_for_a_fully_paid_child(self, _owed):
        from finance.services import parent_topic_reply

        self.assertIn("fees fully paid", parent_topic_reply(self.PHONE, "fees"))

    def test_attendance_reply_counts_the_last_30_days(self):
        from datetime import timedelta
        from academic.models import AttendanceRecord
        from finance.services import parent_topic_reply

        today = timezone.localdate()
        for days_ago, status in ((0, "present"), (1, "present"), (2, "absent"), (45, "absent")):
            AttendanceRecord.objects.create(student=self.student.user, date=today - timedelta(days=days_ago), status=status)

        reply = parent_topic_reply(self.PHONE, "attendance")
        self.assertIn("2 present", reply)
        self.assertIn("1 absent", reply)  # the 45-day-old absence is outside the window

    def test_attendance_reply_when_nothing_is_recorded(self):
        from finance.services import parent_topic_reply

        self.assertIn("no attendance recorded", parent_topic_reply(self.PHONE, "attendance"))

    def test_results_reply_uses_only_published_scores(self):
        from academic.models import ResultBatch, StudentSubjectScore, Subject
        from finance.services import parent_topic_reply

        maths = Subject.objects.create(name="Maths", code="MTH")
        english = Subject.objects.create(name="English", code="ENG")
        StudentSubjectScore.objects.create(
            student=self.student, subject=maths, term=self.term, score=80, max_score=100,
            approval_status=ResultBatch.DRAFT,
        )
        self.assertIn("no results published yet", parent_topic_reply(self.PHONE, "results"))

        StudentSubjectScore.objects.filter(subject=maths).update(approval_status=ResultBatch.PUBLISHED)
        StudentSubjectScore.objects.create(
            student=self.student, subject=english, term=self.term, score=10, max_score=100,
            approval_status=ResultBatch.DRAFT,  # unpublished: must not drag the average down
        )
        reply = parent_topic_reply(self.PHONE, "results")
        self.assertIn("First Term", reply)
        self.assertIn("average 80", reply)

    def test_one_phone_with_children_at_two_schools_gets_both(self):
        from finance.services import parent_topic_reply

        other = SchoolTenant.objects.create(name="Hillcrest College", schema_name="hillcrest_menu", is_active=True)
        self._student(other, "amaka@menu.test", "Amaka", "Ade", "STU-MENU-2")

        with patch("finance.services.outstanding_amount_for_student", return_value=Decimal("0")):
            reply = parent_topic_reply(self.PHONE, "fees")
        self.assertIn("Greenfield School", reply)
        self.assertIn("Hillcrest College", reply)
        self.assertIn("Ade Tunde", reply)
        self.assertIn("Ade Amaka", reply)

    def test_help_gives_the_school_contact_and_an_unknown_number_is_told_so(self):
        from finance.services import PARENT_NOT_LINKED_TEXT, parent_contact_reply

        self.assertIn("08030000000", parent_contact_reply(self.PHONE))
        self.assertEqual(parent_contact_reply("08099990000"), PARENT_NOT_LINKED_TEXT)

    @override_settings(BAHASHA_MENU_TEMPLATE="parent_menu", BAHASHA_MENU_TEMPLATE_LANGUAGE="en")
    @patch("finance.services.send_whatsapp_message")
    def test_menu_uses_the_template_and_falls_back_to_text_if_it_fails(self, mock_send):
        from unittest.mock import call as unittest_call
        from finance.services import PARENT_HELP_TEXT, send_parent_menu

        # A personal greeting as free text first, then the template with the buttons.
        send_parent_menu(self.PHONE)
        self.assertEqual(mock_send.call_count, 2)
        greeting_call, template_call = mock_send.call_args_list
        self.assertIn("Ade Tunde", greeting_call.args[1])
        self.assertEqual(
            template_call, unittest_call(self.PHONE, PARENT_HELP_TEXT, template={"name": "parent_menu", "language": "en"}),
        )

        mock_send.reset_mock()
        mock_send.side_effect = [{"status": "success"}, RuntimeError("template not approved"), {"status": "success"}]
        send_parent_menu(self.PHONE)
        self.assertEqual(mock_send.call_count, 3)  # greeting, template (fails), plain-text menu
        mock_send.assert_called_with(self.PHONE, PARENT_HELP_TEXT)

    @override_settings(BAHASHA_MENU_TEMPLATE="parent_menu", BAHASHA_MENU_TEMPLATE_SCHOOL_PARAM="school")
    @patch("finance.services.send_whatsapp_message")
    def test_menu_template_carries_the_school_name(self, mock_send):
        from finance.services import PARENT_HELP_TEXT, send_parent_menu

        send_parent_menu(self.PHONE)
        template = mock_send.call_args.kwargs["template"]
        self.assertEqual(list(template["variables"]), ["body"])
        self.assertTrue(template["variables"]["body"]["school"])

    def test_receipt_words_map_to_the_receipts_topic(self):
        from finance.services import parent_topic_from_message as topic

        def text(body):
            return {"type": "text", "text": {"body": body}}

        for body in ("receipt", "my receipt", "payment history", "reciept", "RECEIPTS"):
            self.assertEqual(topic(text(body)), "receipts", body)
        self.assertIsNone(topic(text("give me reciept for my payhment")))  # a question: goes to the assistant

    def test_receipts_reply_links_recorded_payments_and_lists_the_rest_as_text(self):
        from finance.models import BankPayment, FeeAllocation, PaymentReceiptLink, SchoolFee, Transaction
        from finance.services import parent_topic_reply

        self.assertIn("no payments recorded", parent_topic_reply(self.PHONE, "receipts"))

        fee = SchoolFee.objects.create(
            student=self.student, title="Tuition", amount=Decimal("50000.00"),
            due_date=timezone.localdate(), status=SchoolFee.STATUS_PARTIAL,
        )
        recorded = BankPayment.objects.create(
            tenant=self.school, student=self.student, amount=Decimal("20000.00"),
            applied_amount=Decimal("20000.00"), narration="Tuition part payment", bank_reference="BANK-REF-1",
            receipt_number="RCT-0001", status=BankPayment.STATUS_CONFIRMED,
        )
        BankPayment.objects.create(  # not confirmed: must not be listed
            tenant=self.school, student=self.student, amount=Decimal("999.00"), narration="x",
            bank_reference="BANK-REF-FAILED", status=BankPayment.STATUS_FAILED,
        )
        split = Transaction.objects.create(
            amount=Decimal("10000.00"), tx_type=Transaction.SPLIT_PAYMENT,
            status=Transaction.STATUS_SUCCESS, reference="SPLIT-REF-2",
        )
        FeeAllocation.objects.create(
            fee=fee, transaction=split, amount_allocated=Decimal("10000.00"), status=FeeAllocation.STATUS_PAID,
        )

        reply = parent_topic_reply(self.PHONE, "receipts")
        self.assertIn("Recent payments", reply)
        self.assertIn("20,000", reply)
        self.assertIn("RCT-0001", reply)
        self.assertIn("Receipt: http", reply)
        self.assertIn("/r/", reply)
        self.assertIn("10,000", reply)
        self.assertIn("SPLIT-REF-2", reply)
        self.assertEqual(reply.count("Receipt: http"), 1)  # the split payment has no receipt page
        self.assertNotIn("BANK-REF-FAILED", reply)

        # The link is saved on the payment and reused, not minted again.
        recorded.refresh_from_db()
        self.assertIn("/r/", recorded.receipt_link_url)
        links_before = PaymentReceiptLink.objects.count()
        again = parent_topic_reply(self.PHONE, "receipts")
        self.assertIn(recorded.receipt_link_url, again)
        self.assertEqual(PaymentReceiptLink.objects.count(), links_before)

    def test_questions_are_told_apart_from_menu_words(self):
        from finance.services import parent_question_from_message as question
        from finance.services import parent_topic_from_message as topic

        def text(body):
            return {"type": "text", "text": {"body": body}}

        self.assertEqual(question(text("what time does school close?")), "what time does school close?")
        self.assertEqual(question(text("is the uniform compulsory")), "is the uniform compulsory")
        self.assertEqual(question(text("uniform?")), "uniform?")
        self.assertIsNone(question(text("Hi")))
        self.assertIsNone(question({"type": "button", "button": {"text": "Results"}}))
        self.assertIsNone(topic(text("what time does school close?")))  # "school" alone is not a question
        self.assertEqual(topic(text("school")), "contact")

    def test_the_models_json_is_parsed_and_anything_else_is_a_plain_answer(self):
        from finance.services import _parse_parent_ai_output as parse

        self.assertEqual(parse('{"intent": "receipts", "answer": ""}'), {"intent": "receipts", "answer": ""})
        self.assertEqual(
            parse('```json\n{"intent": "question", "answer": "We close at 2pm."}\n```'),
            {"intent": "question", "answer": "We close at 2pm."},
        )
        # A data intent never carries model-written text; an unknown intent is a question.
        self.assertEqual(parse('{"intent": "fees", "answer": "You owe 5,000"}'), {"intent": "fees", "answer": ""})
        self.assertEqual(parse('{"intent": "bogus", "answer": "hello"}'), {"intent": "question", "answer": "hello"})
        self.assertEqual(parse("Just plain words."), {"intent": "question", "answer": "Just plain words."})

    @override_settings(WHATSAPP_AI_ENABLED=True, OPENROUTER_API_KEY="or-key")
    @patch("ai_chat.services.openrouter_client.OpenRouterClient.chat")
    def test_the_assistant_reports_what_the_parent_wants(self, mock_chat):
        from django.core.cache import cache
        from finance.services import parent_ai_reply, parent_ai_understand

        cache.clear()
        mock_chat.return_value = {"content": '{"intent": "receipts", "answer": ""}'}
        self.assertEqual(
            parent_ai_understand(self.PHONE, "give me reciept for my payhment"), {"intent": "receipts", "answer": ""},
        )
        self.assertIsNone(parent_ai_reply(self.PHONE, "give me reciept for my payhment"))  # data intent: no text answer

        mock_chat.return_value = {"content": '{"intent": "question", "answer": "We close at 2pm."}'}
        self.assertEqual(parent_ai_reply(self.PHONE, "when do you close"), "We close at 2pm.")
        system = mock_chat.call_args.args[0][0]["content"]
        self.assertIn("never tell the parent to type a keyword", system)

    @override_settings(WHATSAPP_AI_ENABLED=True, OPENROUTER_API_KEY="or-key", WHATSAPP_AI_HOURLY_LIMIT=2)
    @patch("ai_chat.services.openrouter_client.OpenRouterClient.chat")
    def test_ai_answer_uses_school_facts_and_never_child_data(self, mock_chat):
        from django.core.cache import cache
        from finance.services import parent_ai_reply

        cache.clear()
        self.school.parent_faq = "School closes at 2pm on Fridays."
        self.school.save(update_fields=["parent_faq"])
        mock_chat.return_value = {"content": "  We close at 2pm on Fridays.  "}

        answer = parent_ai_reply(self.PHONE, "when do you close on friday?")
        self.assertEqual(answer, "We close at 2pm on Fridays.")
        system = mock_chat.call_args.args[0][0]["content"]
        self.assertIn("School closes at 2pm on Fridays.", system)
        self.assertIn("office@greenfield.test", system)
        self.assertNotIn("Tunde", system)
        self.assertNotIn("Ade", system)

        parent_ai_reply(self.PHONE, "second question please")
        self.assertIsNone(parent_ai_reply(self.PHONE, "third question over the limit"))  # limit is 2 an hour
        self.assertEqual(mock_chat.call_count, 2)

    @patch("ai_chat.services.openrouter_client.OpenRouterClient.chat")
    def test_ai_is_off_by_default_and_when_the_model_fails(self, mock_chat):
        from ai_chat.services.openrouter_client import OpenRouterError
        from django.core.cache import cache
        from finance.services import parent_ai_reply

        cache.clear()
        with override_settings(WHATSAPP_AI_ENABLED=False, OPENROUTER_API_KEY="or-key"):
            self.assertIsNone(parent_ai_reply(self.PHONE, "any question at all here"))
        with override_settings(WHATSAPP_AI_ENABLED=True, OPENROUTER_API_KEY=""):
            self.assertIsNone(parent_ai_reply(self.PHONE, "any question at all here"))
        mock_chat.assert_not_called()

        mock_chat.side_effect = OpenRouterError("boom")
        with override_settings(WHATSAPP_AI_ENABLED=True, OPENROUTER_API_KEY="or-key"):
            self.assertIsNone(parent_ai_reply(self.PHONE, "any question at all here"))

    @override_settings(BAHASHA_MENU_TEMPLATE="")
    @patch("finance.services.send_whatsapp_message")
    def test_menu_is_plain_text_when_no_template_is_configured(self, mock_send):
        from finance.services import PARENT_HELP_TEXT, send_parent_menu

        send_parent_menu(self.PHONE)
        mock_send.assert_called_once()
        text = mock_send.call_args.args[1]
        self.assertTrue(text.endswith(PARENT_HELP_TEXT))
        self.assertIn("Welcome to Greenfield School", text)  # greeting and menu in one message

    def test_the_parent_is_greeted_by_name_with_their_children(self):
        from finance.services import parent_greeting, parent_identity, parent_topic_reply

        self.student.guardian_name = "Mr Adeniyi"
        self.student.save(update_fields=["guardian_name"])

        name, students = parent_identity(self.PHONE)
        self.assertEqual(name, "Mr Adeniyi")
        self.assertEqual(len(students), 1)
        greeting = parent_greeting(self.PHONE)
        self.assertTrue(greeting.startswith("Hello Mr Adeniyi,"))
        self.assertIn("Welcome to Greenfield School. Your child: Ade Tunde", greeting)
        self.assertTrue(parent_topic_reply(self.PHONE, "attendance").startswith("Hello Mr Adeniyi,"))

        second = self._student(self.school, "kemi@menu.test", "Kemi", "Ade", "STU-MENU-2")
        greeting = parent_greeting(self.PHONE)
        self.assertIn("Your children:", greeting)
        self.assertIn("- Ade Kemi", greeting)
        self.assertIn("- Ade Tunde", greeting)
        self.assertEqual(second.guardian_phone, self.PHONE)

    def test_the_second_guardian_is_greeted_by_their_own_name(self):
        from finance.services import parent_identity

        self.student.second_guardian_name = "Mrs Adeniyi"
        self.student.second_guardian_phone = "08099887766"
        self.student.save(update_fields=["second_guardian_name", "second_guardian_phone"])

        self.assertEqual(parent_identity("2348099887766")[0], "Mrs Adeniyi")
        self.assertEqual(parent_identity("08099887766")[0], "Mrs Adeniyi")
        # The first guardian's name is the placeholder "Guardian": not a name, so no greeting by name.
        self.assertEqual(parent_identity(self.PHONE)[0], "")

    def test_statement_words_and_the_fee_statement_button_open_the_statement(self):
        from finance.services import parent_topic_from_message as topic

        def text(body):
            return {"type": "text", "text": {"body": body}}

        self.assertEqual(topic(text("statement")), "statement")
        self.assertEqual(topic(text("my fee statement")), "statement")
        self.assertEqual(topic({"type": "button", "button": {"text": "Fee statement"}}), "statement")
        self.assertEqual(topic({"type": "button", "button": {"text": "Fee Statement"}}), "statement")
        # The quick balance is unchanged.
        self.assertEqual(topic(text("fees")), "fees")
        self.assertEqual(topic(text("Fee Balance")), "fees")
        self.assertEqual(topic({"type": "button", "button": {"text": "Report card"}}), "results")
        self.assertEqual(topic({"type": "button", "button": {"text": "Receipt"}}), "receipts")

    def test_the_fee_statement_shows_the_whole_term_record(self):
        from datetime import timedelta
        from finance.models import AdminWallet, BankPayment, FeeWaiver, SchoolFee, Transaction
        from finance.services import parent_topic_reply

        tuition = SchoolFee.objects.create(
            student=self.student, title="Tuition", amount=Decimal("50000.00"), due_date=timezone.localdate(),
            status=SchoolFee.STATUS_PARTIAL, term=self.term,
        )
        SchoolFee.objects.create(  # unpaid from before this term: carried in and marked
            student=self.student, title="Arrears carried from Third Term", amount=Decimal("10000.00"),
            due_date=timezone.localdate() - timedelta(days=120), status=SchoolFee.STATUS_OVERDUE,
        )
        SchoolFee.objects.create(  # already rolled into a later arrears fee: must not be counted twice
            student=self.student, title="Old closed fee", amount=Decimal("99999.00"),
            due_date=timezone.localdate() - timedelta(days=200), status=SchoolFee.STATUS_OVERDUE,
            closed_at=timezone.now(),
        )
        wallet = AdminWallet.objects.create(tenant=self.school, balance=Decimal("0"))
        Transaction.objects.create(
            admin_wallet=wallet, amount=Decimal("20000.00"), tx_type=Transaction.FEE_CREDIT,
            status=Transaction.STATUS_SUCCESS, reference="LEDGER-1",
            metadata={"fee_id": str(tuition.id), "bank_payment_id": "bp-1"},
        )
        BankPayment.objects.create(
            tenant=self.school, student=self.student, amount=Decimal("20000.00"), applied_amount=Decimal("20000.00"),
            narration="Tuition", bank_reference="BANK-REF-1", receipt_number="RCT-0001",
            status=BankPayment.STATUS_CONFIRMED,
        )
        FeeWaiver.objects.create(
            tenant=self.school, student=self.student, title="Scholarship", amount=Decimal("5000.00"),
            status=FeeWaiver.STATUS_AUTHORIZED,
        )
        AdminWallet.objects.filter(pk=wallet.pk).update(
            bank_account_name="Greenfield School Ltd", bank_account_number="0123456789", bank_code="058",
        )

        reply = parent_topic_reply(self.PHONE, "statement")
        self.assertIn("Fee statement", reply)
        self.assertIn("Ade Tunde - First Term 2026/2027", reply)
        self.assertIn("First Term 2026/2027", reply)
        self.assertIn("Tuition: NGN 50,000.00 billed, NGN 20,000.00 paid, NGN 30,000.00 left", reply)
        self.assertIn("Arrears carried from Third Term (earlier term): NGN 10,000.00 billed", reply)
        self.assertNotIn("Old closed fee", reply)
        self.assertIn("Total billed: NGN 60,000.00", reply)
        self.assertIn("Total paid: NGN 20,000.00", reply)
        self.assertIn("Waiver - Scholarship: NGN 5,000.00", reply)
        # 60,000 billed - 20,000 paid - 5,000 waived
        self.assertIn("Amount outstanding: NGN 35,000.00", reply)
        self.assertIn("Payments this term:", reply)
        self.assertIn("(Bank transfer), ref RCT-0001", reply)
        self.assertIn("Reply RECEIPT for receipt links.", reply)
        # Owing, so it ends with where to pay; and the statement itself carries no links.
        self.assertIn("Pay to the school account:", reply)
        self.assertIn("GTBank", reply)
        self.assertNotIn("http", reply)

    def test_a_fully_paid_child_gets_a_statement_without_payment_details(self):
        from finance.models import AdminWallet, SchoolFee, Transaction
        from finance.services import parent_topic_reply

        fee = SchoolFee.objects.create(
            student=self.student, title="Tuition", amount=Decimal("40000.00"), due_date=timezone.localdate(),
            status=SchoolFee.STATUS_PAID, term=self.term,
        )
        wallet = AdminWallet.objects.create(
            tenant=self.school, bank_account_name="X", bank_account_number="0123456789",
        )
        Transaction.objects.create(
            admin_wallet=wallet, amount=Decimal("40000.00"), tx_type=Transaction.FEE_CREDIT,
            status=Transaction.STATUS_SUCCESS, reference="LEDGER-PAID",
            metadata={"fee_id": str(fee.id), "bank_payment_id": "bp-paid"},
        )

        reply = parent_topic_reply(self.PHONE, "statement")
        self.assertIn("Amount outstanding: nil, fees fully paid", reply)
        self.assertNotIn("0123456789", reply)
        self.assertNotIn("Pay to", reply)

    def test_a_statement_with_nothing_billed_says_so(self):
        from finance.services import parent_topic_reply

        reply = parent_topic_reply(self.PHONE, "statement")
        self.assertIn("No fees billed this term.", reply)
        self.assertIn("No payments recorded this term.", reply)

    def test_the_results_reply_carries_the_report_card_link(self):
        from academic.models import ResultBatch, StudentSubjectScore, Subject
        from finance.models import PaymentReceiptLink
        from finance.services import parent_topic_reply

        maths = Subject.objects.create(name="Maths", code="MTH")
        StudentSubjectScore.objects.create(
            student=self.student, subject=maths, term=self.term, score=80, max_score=100,
            approval_status=ResultBatch.PUBLISHED,
        )
        cards = []
        reply = parent_topic_reply(self.PHONE, "results", report_cards=cards)

        self.assertIn("Report card: http", reply)
        self.assertIn("/r/", reply)
        link = PaymentReceiptLink.objects.get(receipt_type="report_card")
        self.assertTrue(reply.rstrip().split("Report card: ")[1].split()[0].endswith(link.short_code))
        self.assertEqual(link.data["student_name"], "Ade Tunde")
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0]["label"], "Ade Tunde")
        self.assertTrue(cards[0]["url"].endswith(link.short_code))

    def test_no_report_card_link_when_nothing_is_published(self):
        from finance.models import PaymentReceiptLink
        from finance.services import parent_topic_reply

        cards = []
        reply = parent_topic_reply(self.PHONE, "results", report_cards=cards)
        self.assertIn("no results published yet", reply)
        self.assertNotIn("Report card:", reply)
        self.assertEqual(cards, [])
        self.assertFalse(PaymentReceiptLink.objects.filter(receipt_type="report_card").exists())

    @override_settings(WHATSAPP_REPORT_CARD_PDF=True)
    @patch("finance.services.send_bahasha_whatsapp_document", return_value={"status": "success"})
    @patch("finance.services.requests.get")
    def test_the_report_card_pdf_is_warmed_then_sent_as_a_document(self, mock_get, mock_send):
        from finance.services import send_report_card_pdfs

        mock_get.return_value = Mock(status_code=200, headers={"content-type": "application/pdf"})
        send_report_card_pdfs(self.PHONE, [{"label": "Ade Tunde", "url": "https://schooldom.test/r/abc123"}])

        mock_get.assert_called_once_with("https://schooldom.test/r/abc123.pdf", timeout=90)
        mock_send.assert_called_once_with(
            self.PHONE, "https://schooldom.test/r/abc123.pdf",
            filename="Report Card - Ade Tunde.pdf", caption="Report card: Ade Tunde",
        )

    @override_settings(WHATSAPP_REPORT_CARD_PDF=True)
    @patch("finance.services.send_bahasha_whatsapp_document")
    @patch("finance.services.requests.get")
    def test_a_pdf_that_cannot_be_rendered_is_skipped_quietly(self, mock_get, mock_send):
        from finance.services import send_report_card_pdfs

        mock_get.return_value = Mock(status_code=503, headers={"content-type": "text/html"})
        send_report_card_pdfs(self.PHONE, [{"label": "Ade Tunde", "url": "https://schooldom.test/r/abc123"}])
        mock_send.assert_not_called()

        mock_get.side_effect = RuntimeError("network down")
        send_report_card_pdfs(self.PHONE, [{"label": "Ade Tunde", "url": "https://schooldom.test/r/abc123"}])
        mock_send.assert_not_called()

    @override_settings(WHATSAPP_REPORT_CARD_PDF=False)
    @patch("finance.services.requests.get")
    def test_the_pdf_step_does_nothing_unless_it_is_switched_on(self, mock_get):
        from finance.services import send_report_card_pdfs

        send_report_card_pdfs(self.PHONE, [{"label": "Ade Tunde", "url": "https://schooldom.test/r/abc123"}])
        mock_get.assert_not_called()

    @override_settings(**BAHASHA_SETTINGS)
    @patch("finance.services.requests.post")
    def test_the_document_is_posted_to_bahasha_as_a_media_url(self, mock_post):
        from finance.services import send_bahasha_whatsapp_document

        mock_post.return_value = _bahasha_response(200, {"success": True, "message_id": "wamid.D1"})
        result = send_bahasha_whatsapp_document(
            "08012345678", "https://schooldom.test/r/abc.pdf", "Report Card.pdf", caption="Report card",
        )

        self.assertEqual(result, {"status": "success", "message_id": "wamid.D1"})
        args, kwargs = mock_post.call_args
        self.assertTrue(args[0].endswith("/v1/whatsapp/send/media"))
        self.assertEqual(kwargs["json"], {
            "to": "+2348012345678", "media_type": "document", "media_url": "https://schooldom.test/r/abc.pdf",
            "filename": "Report Card.pdf", "caption": "Report card", "phone_number_id": "pn_123",
        })

    def test_long_replies_are_split_into_parts_that_fit_one_whatsapp_text(self):
        from finance.services import split_whatsapp_text as split

        self.assertEqual(split("short"), ["short"])
        self.assertEqual(split(""), [""])

        blocks = [f"School {n}\n" + "\n".join(f"  - child line {n}-{i} " + "x" * 40 for i in range(8)) for n in range(12)]
        text = "\n\n".join(blocks)
        parts = split(text, limit=1000)
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(len(part) <= 1000 for part in parts))
        # Nothing is lost or reordered.
        self.assertEqual("".join(p.replace("\n", "") for p in parts), text.replace("\n", ""))

        one_school = "Header\n" + "\n".join(f"line {i} " + "y" * 60 for i in range(60))  # a single block over the limit
        parts = split(one_school, limit=500)
        self.assertTrue(all(len(part) <= 500 for part in parts))
        self.assertEqual("".join(p.replace("\n", "") for p in parts), one_school.replace("\n", ""))

        self.assertTrue(all(len(p) <= 100 for p in split("z" * 350, limit=100)))  # one enormous line

    def test_a_parent_with_several_children_gets_every_child_in_each_reply(self):
        from finance.services import parent_topic_reply

        self.student.guardian_name = "Mr Adeniyi"
        self.student.save(update_fields=["guardian_name"])
        names = [("Kemi", "Ade"), ("Dayo", "Ade"), ("Sola", "Ade")]
        for i, (first, last) in enumerate(names):
            self._student(self.school, f"sib{i}@menu.test", first, last, f"STU-SIB-{i}")

        reply = parent_topic_reply(self.PHONE, "attendance")
        self.assertTrue(reply.startswith("Hello Mr Adeniyi,"))
        for first, _last in names:
            self.assertIn(first, reply)
        self.assertIn("Tunde", reply)
        self.assertEqual(reply.count("Greenfield School"), 2)  # one section header + one contact line, not one per child

    def test_a_placeholder_guardian_name_gives_a_plain_hello(self):
        from finance.services import parent_greeting

        for placeholder in ("Guardian", "parent", "N/A", "none.", " Test "):
            self.student.guardian_name = placeholder
            self.student.save(update_fields=["guardian_name"])
            greeting = parent_greeting(self.PHONE)
            self.assertTrue(greeting.startswith("Hello,\n"), (placeholder, greeting))
            self.assertIn("Your child: Ade Tunde", greeting)

    @override_settings(WHATSAPP_AI_ENABLED=True, OPENROUTER_API_KEY="or-key")
    @patch("ai_chat.services.openrouter_client.OpenRouterClient.chat")
    def test_the_assistant_is_told_the_parents_name_but_not_the_childs(self, mock_chat):
        from django.core.cache import cache
        from finance.services import parent_ai_understand

        cache.clear()
        self.student.guardian_name = "Mr Adeniyi"
        self.student.save(update_fields=["guardian_name"])
        mock_chat.return_value = {"content": '{"intent": "question", "answer": "Hello Mr Adeniyi, we close at 2pm."}'}

        parent_ai_understand(self.PHONE, "when do you close on fridays")
        system = mock_chat.call_args.args[0][0]["content"]
        self.assertIn("The parent writing is Mr Adeniyi", system)
        self.assertNotIn("Tunde", system)


class ReceiptPdfRouteTests(TestCase):
    """/r/<code>.pdf: the public page as a PDF, cached, with the same access rules."""

    def setUp(self):
        from django.core.cache import cache

        cache.clear()
        self.school = SchoolTenant.objects.create(name="PDF School", schema_name="pdf_school", is_active=True)

    def _link(self):
        from finance.models import PaymentReceiptLink
        from finance.services import create_receipt_link

        create_receipt_link(
            {"student_name": "Ada Obi", "school_name": "PDF School", "term_name": "First Term",
             "average_score": 70, "scores": []},
            tenant=self.school, receipt_type="report_card",
        )
        return PaymentReceiptLink.objects.latest("created_at")

    @patch("finance.pdf.render_html_to_pdf", return_value=b"%PDF-1.4 fake")
    def test_the_pdf_is_served_and_cached_and_the_page_is_unchanged(self, mock_render):
        link = self._link()

        first = self.client.get(f"/r/{link.short_code}.pdf")
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first["Content-Type"], "application/pdf")
        self.assertTrue(first.content.startswith(b"%PDF"))
        self.assertIn(f"SchoolDom-Report-Card-{link.short_code}.pdf", first["Content-Disposition"])
        # The HTML the PDF is made from is exactly what the page serves.
        self.assertIn("Ada Obi", mock_render.call_args.args[0])

        self.client.get(f"/r/{link.short_code}.pdf")
        mock_render.assert_called_once()  # second fetch comes from the cache

        page = self.client.get(f"/r/{link.short_code}")
        self.assertEqual(page.status_code, 200)
        self.assertIn("text/html", page["Content-Type"])
        self.assertContains(page, "Ada Obi")

    @patch("finance.pdf.render_html_to_pdf", return_value=b"%PDF-1.4 fake")
    def test_unknown_and_expired_links_are_refused(self, mock_render):
        from datetime import timedelta

        self.assertEqual(self.client.get("/r/doesnotexist.pdf").status_code, 404)

        link = self._link()
        link.expires_at = timezone.now() - timedelta(days=1)
        link.save(update_fields=["expires_at"])
        self.assertEqual(self.client.get(f"/r/{link.short_code}.pdf").status_code, 410)
        mock_render.assert_not_called()

    @patch("finance.pdf.render_html_to_pdf", side_effect=RuntimeError("chromium missing"))
    def test_a_render_failure_is_a_503_not_a_crash(self, _render):
        link = self._link()
        self.assertEqual(self.client.get(f"/r/{link.short_code}.pdf").status_code, 503)


class BahashaWhatsAppWebhookTests(TestCase):
    URL = "/api/finance/whatsapp/bahasha/webhook/"

    def setUp(self):
        from django.core.cache import cache
        from rest_framework.test import APIClient

        cache.clear()
        self.client = APIClient()

    def _payload(self, message_id="wamid.IN1", text="balance"):
        return {"entry": [{"changes": [{"value": {"messages": [
            {"from": "2348012345678", "id": message_id, "type": "text", "text": {"body": text}},
        ]}}]}]}

    @override_settings(BAHASHA_WEBHOOK_VERIFY_TOKEN="verify-me")
    def test_handshake_echoes_the_challenge(self):
        response = self.client.get(self.URL, {"hub.mode": "subscribe", "hub.verify_token": "verify-me", "hub.challenge": "abc123"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content.decode(), "abc123")

    @override_settings(BAHASHA_WEBHOOK_VERIFY_TOKEN="verify-me")
    def test_handshake_rejects_a_wrong_token(self):
        response = self.client.get(self.URL, {"hub.mode": "subscribe", "hub.verify_token": "nope", "hub.challenge": "abc123"})
        self.assertEqual(response.status_code, 403)

    @override_settings(BAHASHA_WEBHOOK_VERIFY_TOKEN="")
    def test_handshake_fails_closed_when_unconfigured(self):
        response = self.client.get(self.URL, {"hub.mode": "subscribe", "hub.verify_token": "", "hub.challenge": "abc123"})
        self.assertEqual(response.status_code, 403)

    @override_settings(BAHASHA_WEBHOOK_SECRET="")
    @patch("finance.views.parent_topic_reply")
    def test_post_rejected_when_secret_unconfigured(self, mock_reply):
        response = self.client.post(self.URL + "?token=", self._payload(), format="json")
        self.assertEqual(response.status_code, 401)
        mock_reply.assert_not_called()

    @override_settings(BAHASHA_WEBHOOK_SECRET="s3cret")
    @patch("finance.views.parent_topic_reply")
    def test_post_rejected_with_wrong_token(self, mock_reply):
        response = self.client.post(self.URL + "?token=wrong", self._payload(), format="json")
        self.assertEqual(response.status_code, 401)
        mock_reply.assert_not_called()

    @override_settings(BAHASHA_WEBHOOK_SECRET="s3cret")
    @patch("finance.views.students_for_parent_phone")
    @patch("finance.views.send_whatsapp_message")
    @patch("finance.views.parent_topic_reply", return_value="reply text")
    def test_a_reply_is_sent_once_even_if_redelivered(self, mock_reply, mock_send, mock_students):
        mock_students.return_value.exists.return_value = True
        first = self.client.post(self.URL + "?token=s3cret", self._payload(), format="json")
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json()["processed"][0]["action"], "fees")

        # A retry with the same message id but a different body (so the
        # idempotency middleware's byte-for-byte replay does not catch it).
        retry = self._payload()
        retry["entry"][0]["changes"][0]["value"]["messages"][0]["timestamp"] = "1700000000"
        again = self.client.post(self.URL + "?token=s3cret", retry, format="json")
        self.assertEqual(again.status_code, 200)
        self.assertEqual(again.json()["processed"], [])
        mock_reply.assert_called_once_with("2348012345678", "fees", report_cards=[])
        mock_send.assert_called_once_with("2348012345678", "reply text")

    @override_settings(BAHASHA_WEBHOOK_SECRET="s3cret")
    @patch("finance.views.send_whatsapp_message")
    @patch("finance.services.send_whatsapp_message")
    def test_a_number_not_on_schooldom_gets_no_automatic_reply(self, service_send, view_send):
        # No mocked lookup: the real number lookup finds no student, so nothing is
        # sent (not the menu, not a "not linked" text) and staff answer in the inbox.
        # This is also the path that once raised NameError (StudentProfile import).
        for text in ("balance", "Hi", "what time does school close?"):
            response = self.client.post(
                self.URL + "?token=s3cret",
                self._payload(message_id="wamid." + text[:3], text=text), format="json",
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(
                response.json()["processed"], [{"from": "2348012345678", "action": "unrecognized_ignored"}],
            )
        service_send.assert_not_called()
        view_send.assert_not_called()

    @override_settings(BAHASHA_WEBHOOK_SECRET="s3cret")
    @patch("finance.views.students_for_parent_phone")
    @patch("finance.views.send_whatsapp_message")
    def test_a_tapped_quick_reply_button_gets_that_topics_reply(self, mock_send, mock_students):
        mock_students.return_value.exists.return_value = True
        tap = {"entry": [{"changes": [{"value": {"messages": [
            {"from": "2348012345678", "id": "wamid.TAP1", "type": "button",
             "button": {"text": "Attendance", "payload": "Attendance"}},
        ]}}]}]}
        response = self.client.post(self.URL + "?token=s3cret", tap, format="json")
        self.assertEqual(response.json()["processed"], [{"from": "2348012345678", "action": "attendance"}])
        mock_send.assert_called_once()

    @override_settings(BAHASHA_WEBHOOK_SECRET="s3cret", WHATSAPP_REPORT_CARD_PDF=True)
    @patch("finance.views.run_in_background")
    @patch("finance.views.students_for_parent_phone")
    @patch("finance.views.send_whatsapp_message")
    @patch("finance.views.parent_topic_reply")
    def test_a_results_reply_queues_the_report_card_pdfs_after_the_text(self, mock_reply, mock_send, mock_students, mock_bg):
        mock_students.return_value.exists.return_value = True

        def reply(phone, topic, report_cards=None):
            report_cards.append({"label": "Ade Tunde", "url": "https://schooldom.test/r/abc123"})
            return "Results text with link"

        mock_reply.side_effect = reply
        response = self.client.post(self.URL + "?token=s3cret", self._payload(text="results"), format="json")

        self.assertEqual(response.json()["processed"], [{"from": "2348012345678", "action": "results"}])
        mock_send.assert_called_once_with("2348012345678", "Results text with link")
        mock_bg.assert_called_once()
        self.assertEqual(mock_bg.call_args.kwargs["name"], "whatsapp-report-card-pdf")

    @override_settings(BAHASHA_WEBHOOK_SECRET="s3cret", WHATSAPP_REPORT_CARD_PDF=False)
    @patch("finance.views.run_in_background")
    @patch("finance.views.students_for_parent_phone")
    @patch("finance.views.send_whatsapp_message")
    @patch("finance.views.parent_topic_reply")
    def test_no_pdf_is_queued_while_the_switch_is_off(self, mock_reply, mock_send, mock_students, mock_bg):
        mock_students.return_value.exists.return_value = True

        def reply(phone, topic, report_cards=None):
            report_cards.append({"label": "Ade Tunde", "url": "https://schooldom.test/r/abc123"})
            return "Results text with link"

        mock_reply.side_effect = reply
        self.client.post(self.URL + "?token=s3cret", self._payload(text="results"), format="json")
        mock_send.assert_called_once()
        mock_bg.assert_not_called()

    @override_settings(BAHASHA_WEBHOOK_SECRET="s3cret")
    @patch("finance.views.students_for_parent_phone")
    @patch("finance.views.send_whatsapp_message")
    @patch("finance.views.parent_topic_reply", return_value="Fee statement text")
    def test_the_fee_statement_button_sends_the_statement(self, mock_reply, mock_send, mock_students):
        mock_students.return_value.exists.return_value = True
        tap = {"entry": [{"changes": [{"value": {"messages": [
            {"from": "2348012345678", "id": "wamid.STMT1", "type": "button",
             "button": {"text": "Fee statement", "payload": "Fee statement"}},
        ]}}]}]}
        response = self.client.post(self.URL + "?token=s3cret", tap, format="json")
        self.assertEqual(response.json()["processed"], [{"from": "2348012345678", "action": "statement"}])
        mock_reply.assert_called_once_with("2348012345678", "statement", report_cards=[])
        mock_send.assert_called_once_with("2348012345678", "Fee statement text")

    @override_settings(BAHASHA_WEBHOOK_SECRET="s3cret")
    @patch("finance.views.students_for_parent_phone")
    @patch("finance.views.send_parent_menu")
    def test_a_greeting_from_a_parent_gets_the_menu(self, mock_menu, mock_students):
        mock_students.return_value.exists.return_value = True
        response = self.client.post(self.URL + "?token=s3cret", self._payload(text="Hi"), format="json")
        self.assertEqual(response.json()["processed"], [{"from": "2348012345678", "action": "menu"}])
        mock_menu.assert_called_once_with("2348012345678")

    @override_settings(BAHASHA_WEBHOOK_SECRET="s3cret")
    @patch("finance.views.students_for_parent_phone")
    @patch("finance.views.send_whatsapp_message")
    @patch("finance.views.parent_ai_understand", return_value={"intent": "question", "answer": "School closes at 2pm."})
    def test_a_general_question_gets_the_ai_answer(self, mock_ai, mock_send, mock_students):
        mock_students.return_value.exists.return_value = True
        question = "what time does school close?"
        response = self.client.post(self.URL + "?token=s3cret", self._payload(text=question), format="json")
        self.assertEqual(response.json()["processed"], [{"from": "2348012345678", "action": "ai_answer"}])
        mock_ai.assert_called_once_with("2348012345678", question)
        mock_send.assert_called_once_with("2348012345678", "School closes at 2pm.")

    @override_settings(BAHASHA_WEBHOOK_SECRET="s3cret")
    @patch("finance.views.students_for_parent_phone")
    @patch("finance.views.send_whatsapp_message")
    @patch("finance.views.parent_topic_reply", return_value="Recent payments ...")
    @patch("finance.views.parent_ai_understand", return_value={"intent": "receipts", "answer": ""})
    def test_a_loosely_worded_request_for_the_childs_data_is_just_answered(self, _ai, mock_reply, mock_send, mock_students):
        # "give me reciept for my payhment" must not come back as "please type RECEIPT".
        mock_students.return_value.exists.return_value = True
        response = self.client.post(
            self.URL + "?token=s3cret", self._payload(text="give me reciept for my payhment"), format="json",
        )
        self.assertEqual(response.json()["processed"], [{"from": "2348012345678", "action": "receipts"}])
        mock_reply.assert_called_once_with("2348012345678", "receipts", report_cards=[])
        mock_send.assert_called_once_with("2348012345678", "Recent payments ...")

    @override_settings(BAHASHA_WEBHOOK_SECRET="s3cret")
    @patch("finance.views.students_for_parent_phone")
    @patch("finance.views.send_parent_menu")
    @patch("finance.views.parent_ai_understand", return_value=None)
    def test_the_menu_is_the_fallback_when_the_ai_is_unavailable(self, _ai, mock_menu, mock_students):
        mock_students.return_value.exists.return_value = True
        response = self.client.post(
            self.URL + "?token=s3cret", self._payload(text="can you tell me about the fees schedule"), format="json",
        )
        self.assertEqual(response.json()["processed"], [{"from": "2348012345678", "action": "menu"}])
        mock_menu.assert_called_once()

    @override_settings(BAHASHA_WEBHOOK_SECRET="s3cret")
    @patch("finance.views.students_for_parent_phone")
    @patch("finance.views.send_whatsapp_message")
    @patch("finance.views.parent_topic_reply", side_effect=RuntimeError("lookup exploded"))
    def test_a_failed_lookup_still_tells_the_parent_instead_of_going_silent(self, _reply, mock_send, mock_students):
        mock_students.return_value.exists.return_value = True
        response = self.client.post(self.URL + "?token=s3cret", self._payload(text="receipt"), format="json")
        self.assertEqual(response.status_code, 200)
        self.assertIn("error", response.json()["processed"][0])
        mock_send.assert_called_once()
        self.assertIn("couldn't get that", mock_send.call_args.args[1])

    @override_settings(BAHASHA_WEBHOOK_SECRET="s3cret")
    def test_delivery_status_events_are_accepted(self):
        payload = {"entry": [{"changes": [{"value": {"statuses": [
            {"id": "wamid.X", "status": "failed", "recipient_id": "2348012345678",
             "errors": [{"code": 131026, "title": "Message undeliverable"}]},
        ]}}]}]}
        response = self.client.post(self.URL + "?token=s3cret", payload, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["processed"], [])


class ReceiptPageTermTests(TestCase):
    """The public /r/<code> page says which term a payment receipt, bill or
    invoice belongs to: the school's current term, unless the document already
    names its own."""

    def setUp(self):
        from datetime import timedelta
        from academic.models import AcademicYear, Term

        self.school = SchoolTenant.objects.create(name="Receipt Term School", schema_name="receipt_term_school", is_active=True)
        self.legacy = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        today = timezone.localdate()
        self.year = AcademicYear.objects.create(
            tenant=self.legacy, name="2026/2027", start_date=today - timedelta(days=60),
            end_date=today + timedelta(days=300), is_active=True,
        )
        self.term = Term.objects.create(
            tenant=self.legacy, name="First Term", academic_year=self.year,
            start_date=today - timedelta(days=30), end_date=today + timedelta(days=60), is_active=True,
        )

    def _link(self, data, receipt_type, tenant=None):
        from finance.services import create_receipt_link
        create_receipt_link(data, tenant=tenant or self.school, receipt_type=receipt_type)
        return PaymentReceiptLink.objects.filter(receipt_type=receipt_type).latest("created_at")

    def test_payment_receipt_page_names_the_current_term(self):
        link = self._link(
            {"student_name": "Ada Obi", "class_name": "JSS 1", "amount_paid": "5000", "reference": "REF-TERM-1"}, "receipt",
        )

        self.assertEqual(link.data["term_name"], "First Term")
        page = self.client.get(f"/r/{link.short_code}")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "First Term")
        self.assertContains(page, "2026/2027")

    def test_existing_payment_receipt_link_uses_the_recorded_received_date(self):
        payment = BankPayment.objects.create(
            tenant=self.school,
            amount=Decimal("5000.00"),
            narration="Cash payment",
            bank_reference="CSH-OLD-RECEIPT",
            receipt_number="RCT-OLD-RECEIPT",
            status=BankPayment.STATUS_CONFIRMED,
            metadata={"recorded_by": "admin@school.test", "received_on": "2026-05-15"},
        )
        link = self._link(
            {"reference": payment.receipt_number, "payment_date": "29 Sep 2026", "amount_paid": "5000"},
            "receipt",
        )

        response = self.client.get(f"/r/{link.short_code}")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "15 May 2026")

    def test_a_term_the_document_already_names_is_never_overwritten(self):
        link = self._link({"student_name": "Ada Obi", "term_name": "Second Term", "amount_paid": "5000"}, "receipt")

        self.assertEqual(link.data["term_name"], "Second Term")
        page = self.client.get(f"/r/{link.short_code}")
        self.assertContains(page, "Second Term")
        self.assertNotContains(page, "First Term")

    def test_a_bill_link_is_stamped_and_shows_the_term(self):
        link = self._link({"student_name": "Ada Obi", "class_name": "JSS 1", "fees": [{"title": "Tuition", "amount": "9000", "balance": "9000"}]}, "bill")

        self.assertEqual(link.data["term_name"], "First Term")
        self.assertContains(self.client.get(f"/r/{link.short_code}"), "First Term")

    def test_an_invoice_with_no_term_falls_back_to_the_current_one(self):
        link = self._link({"invoice_number": "INV-1", "student_name": "Ada Obi", "term": "", "academic_year": ""}, "invoice")

        self.assertEqual((link.data["term"], link.data["academic_year"]), ("First Term", "2026/2027"))
        self.assertContains(self.client.get(f"/r/{link.short_code}"), "2026/2027 First Term")

    def test_an_invoice_keeps_its_own_term(self):
        link = self._link({"invoice_number": "INV-2", "term": "Third Term", "academic_year": "2025/2026"}, "invoice")

        self.assertEqual((link.data["term"], link.data["academic_year"]), ("Third Term", "2025/2026"))
        self.assertNotIn("term_name", link.data)

    def test_payslips_and_report_cards_are_not_stamped_with_the_current_term(self):
        payslip = self._link({"staff_name": "Mr Ade", "net_salary": "150000"}, "payslip")
        report_card = self._link({"student_name": "Ada Obi", "term_name": ""}, "report_card")

        self.assertNotIn("term_name", payslip.data)
        self.assertEqual(report_card.data["term_name"], "")  # results' own term (unknown here), not today's

    def test_no_active_term_means_no_term_line_and_no_error(self):
        from academic.models import Term
        Term.objects.filter(pk=self.term.pk).update(is_active=False)

        link = self._link({"student_name": "Ada Obi", "amount_paid": "5000"}, "receipt")

        self.assertNotIn("term_name", link.data)
        self.assertEqual(self.client.get(f"/r/{link.short_code}").status_code, 200)

    def test_another_schools_term_is_never_used(self):
        from academic.models import Term
        Term.objects.filter(pk=self.term.pk).update(is_active=False)
        other = SchoolTenant.objects.create(name="Someone Else School", schema_name="someone_else_receipt", is_active=True)
        other_legacy = Tenant.objects.create(name=other.name, slug=other.schema_name)
        Term.objects.create(
            tenant=other_legacy, name="Their Term", start_date=timezone.localdate(),
            end_date=timezone.localdate(), is_active=True,
        )

        link = self._link({"student_name": "Ada Obi", "amount_paid": "5000"}, "receipt")

        self.assertNotIn("term_name", link.data)


class ParentVirtualAccountProvisioningTests(TestCase):
    """Virtual accounts are never provisioned automatically any more - an
    admin has to ask for one, per parent or in bulk from a student search,
    from the Finance page (or back-fill via the provision_parent_dva
    management command)."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(name="DVA School", schema_name="dva_school", is_active=True)

    def _parent(self, email="parent@dva.edu"):
        return User.objects.create_user(
            email=email, password="ParentPass123", role="parent",
            tenant=self.school, is_active=True, is_verified=True,
        )

    @patch("finance.services.provision_parent_virtual_account")
    @patch("core.background.run_in_background")
    def test_creating_a_parent_or_student_never_auto_provisions(self, mock_background, mock_provision):
        with self.captureOnCommitCallbacks(execute=True):
            self._parent()
            User.objects.create_user(
                email="pupil@dva.edu", password="StudentPass123", role="student",
                tenant=self.school, is_active=True, is_verified=True,
            )

        mock_background.assert_not_called()
        mock_provision.assert_not_called()

    @patch("finance.services.provision_parent_virtual_account")
    def test_a_school_without_a_paystack_subaccount_is_skipped_not_retried(self, mock_provision):
        parent = self._parent()
        mock_provision.side_effect = RuntimeError("School has no Paystack subaccount yet.")

        result = provision_parent_dva(str(parent.id))

        self.assertEqual(result["status"], "skipped")
        self.assertIn("no Paystack subaccount", result["reason"])

    @patch("finance.services.provision_parent_virtual_account", side_effect=RuntimeError("Paystack returned 502"))
    def test_any_other_failure_is_left_to_the_caller_to_retry(self, _mock_provision):
        parent = self._parent()

        with self.assertRaises(RuntimeError):
            provision_parent_dva(str(parent.id))

    @patch("finance.services.provision_parent_virtual_account")
    def test_a_parent_who_already_has_an_account_is_left_alone(self, mock_provision):
        parent = self._parent()
        ParentVirtualAccount.objects.create(
            parent=parent, tenant=self.school, account_number="0123456789",
            bank_name="Wema Bank", account_name="Parent", is_active=True,
        )

        result = provision_parent_dva(str(parent.id))

        self.assertEqual(result, {"status": "skipped", "reason": "already_has_dva"})
        mock_provision.assert_not_called()

    @patch("finance.services.create_paystack_dedicated_account")
    @patch("finance.services.get_or_create_paystack_dva_split_code", return_value="SPL_test")
    @patch("finance.services.create_paystack_customer", return_value={"customer_code": "CUS_test"})
    def test_a_parent_with_a_made_up_email_is_registered_at_paystack_under_a_valid_one(self, mock_customer, _mock_split, mock_dedicated):
        """Paystack refuses @schooldom.local ('"email" must be a valid email'), which
        every parent added without a guardian email is stored under."""
        from finance.services import provision_parent_virtual_account

        mock_dedicated.return_value = {"account_number": "0123456789", "bank": {"name": "Wema Bank"}, "account_name": "Parent Example"}
        parent = self._parent("parent2348011112222.abc123@schooldom.local")

        vac, created = provision_parent_virtual_account(parent)

        self.assertTrue(created)
        self.assertEqual(mock_customer.call_args.kwargs["email"], "parent2348011112222.abc123@schooldom.academy")
        parent.refresh_from_db()
        self.assertEqual(parent.email, "parent2348011112222.abc123@schooldom.local")  # the stored address is not changed
        self.assertEqual(vac.account_number, "0123456789")

    @patch("finance.services.create_paystack_dedicated_account")
    @patch("finance.services.get_or_create_paystack_dva_split_code", return_value="SPL_test")
    @patch("finance.services.create_paystack_customer", return_value={"customer_code": "CUS_test"})
    def test_a_real_guardian_email_is_sent_to_paystack_unchanged(self, mock_customer, _mock_split, mock_dedicated):
        from finance.services import provision_parent_virtual_account

        mock_dedicated.return_value = {"account_number": "0123456780", "bank": {"name": "Wema Bank"}, "account_name": "Parent Example"}
        parent = self._parent("real.parent@example.com")

        provision_parent_virtual_account(parent)

        self.assertEqual(mock_customer.call_args.kwargs["email"], "real.parent@example.com")

    def test_the_placeholder_domain_can_be_changed_and_only_the_placeholder_is_touched(self):
        from finance.services import paystack_customer_email

        self.assertEqual(paystack_customer_email("parent1.abc@SchoolDom.LOCAL"), "parent1.abc@schooldom.academy")
        with override_settings(PAYSTACK_PLACEHOLDER_EMAIL_DOMAIN="parents.example"):
            self.assertEqual(paystack_customer_email("parent1.abc@schooldom.local"), "parent1.abc@parents.example")
        self.assertEqual(paystack_customer_email("mum@schooldom.local.example.com"), "mum@schooldom.local.example.com")
        self.assertEqual(paystack_customer_email("mum@gmail.com"), "mum@gmail.com")
        self.assertEqual(paystack_customer_email(""), "")

    def test_a_missing_user_is_skipped(self):
        self.assertEqual(provision_parent_dva(str(uuid.uuid4()))["status"], "skipped")

    @patch("finance.services.provision_parent_dva")
    def test_the_backfill_command_provisions_directly_without_celery(self, mock_provision):
        from io import StringIO

        from django.core.management import call_command

        first, second = self._parent("one@dva.edu"), self._parent("two@dva.edu")
        mock_provision.return_value = {"status": "ok"}
        out = StringIO()

        with patch("finance.tasks.provision_parent_dva_task.delay") as mock_delay:
            call_command("provision_parent_dva", stdout=out)

        mock_delay.assert_not_called()
        self.assertEqual({call.args[0] for call in mock_provision.call_args_list}, {str(first.id), str(second.id)})
        self.assertIn("Provisioned 2, skipped 0, failed 0.", out.getvalue())

    @patch("finance.services.provision_parent_dva")
    def test_the_backfill_command_reports_failures_and_carries_on(self, mock_provision):
        from io import StringIO

        from django.core.management import call_command

        self._parent("one@dva.edu")
        self._parent("two@dva.edu")
        mock_provision.side_effect = [RuntimeError("paystack down"), {"status": "ok"}]
        out, err = StringIO(), StringIO()

        call_command("provision_parent_dva", stdout=out, stderr=err)

        self.assertEqual(mock_provision.call_count, 2)
        self.assertIn("paystack down", err.getvalue())
        self.assertIn("Provisioned 1, skipped 0, failed 1.", out.getvalue())


class BulkProvisionVirtualAccountsTests(TestCase):
    """The admin Finance page provisions by searching for and selecting
    students, not parents directly - this exercises that whole path: the
    list endpoint surfacing students without one, and the bulk endpoint
    provisioning their guardians."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(name="Bulk DVA School", schema_name="bulk_dva_school", is_active=True)
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        self.admin = User.objects.create_user(
            email="admin@bulkdva.edu", password="AdminPass123", role="school_admin",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.school_class = Class.objects.create(tenant=self.legacy_tenant, name="JSS", section="1")
        self.client = APIClient()
        self.client.force_authenticate(user=self.admin)

    def _student_with_parent(self, label, parent_user=None):
        student_user = User.objects.create_user(
            email=f"{label}@bulkdva.edu", password="StudentPass123", role="student",
            tenant=self.school, is_active=True, is_verified=True,
        )
        student = StudentProfile.objects.create(
            user=student_user, student_id=f"BDV-{label}", admission_number=f"ADM-{label}",
            admission_date=timezone.localdate(), guardian_name="Guardian", guardian_relation="Parent",
            current_class=self.school_class,
        )
        if parent_user is None:
            parent_user = User.objects.create_user(
                email=f"parent-{label}@bulkdva.edu", password="ParentPass123", role="parent",
                tenant=self.school, is_active=True, is_verified=True,
            )
        parent_profile, _ = ParentProfile.objects.get_or_create(user=parent_user)
        parent_profile.children.add(student)
        return student, parent_user

    def test_list_surfaces_students_whose_guardian_has_no_account_yet(self):
        provisioned_student, provisioned_parent = self._student_with_parent("has")
        ParentVirtualAccount.objects.create(
            parent=provisioned_parent, tenant=self.school, account_number="0123456789",
            bank_name="Wema Bank", account_name="Parent", is_active=True,
        )
        pending_student, pending_parent = self._student_with_parent("pending")

        response = self.client.get("/api/finance/admin/virtual-accounts/")

        self.assertEqual(response.status_code, 200)
        rows = {row["student_id"]: row for row in response.data["students_without_account"]}
        self.assertNotIn(str(provisioned_student.id), rows)
        self.assertIn(str(pending_student.id), rows)
        self.assertEqual(rows[str(pending_student.id)]["parent_id"], str(pending_parent.id))

    @patch("finance.services.create_paystack_dedicated_account")
    @patch("finance.services.get_or_create_paystack_dva_split_code", return_value="SPL_test")
    @patch("finance.services.create_paystack_customer", return_value={"customer_code": "CUS_test"})
    def test_bulk_provision_two_students_with_different_guardians(self, _mock_customer, _mock_split, mock_dedicated):
        mock_dedicated.side_effect = [
            {"account_number": "1111111111", "bank": {"name": "Wema Bank"}, "account_name": "Parent One"},
            {"account_number": "2222222222", "bank": {"name": "Wema Bank"}, "account_name": "Parent Two"},
        ]
        first_student, _ = self._student_with_parent("first")
        second_student, _ = self._student_with_parent("second")

        response = self.client.post(
            "/api/finance/admin/virtual-accounts/bulk-provision/",
            {"student_ids": [str(first_student.id), str(second_student.id)]},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["provisioned"], 2)
        self.assertEqual(response.data["failed"], 0)
        self.assertEqual(ParentVirtualAccount.objects.filter(tenant=self.school).count(), 2)

    @patch("finance.services.create_paystack_dedicated_account")
    @patch("finance.services.get_or_create_paystack_dva_split_code", return_value="SPL_test")
    @patch("finance.services.create_paystack_customer", return_value={"customer_code": "CUS_test"})
    def test_siblings_sharing_a_guardian_only_provision_once(self, _mock_customer, _mock_split, mock_dedicated):
        mock_dedicated.return_value = {"account_number": "3333333333", "bank": {"name": "Wema Bank"}, "account_name": "Parent"}
        shared_parent = User.objects.create_user(
            email="shared-parent@bulkdva.edu", password="ParentPass123", role="parent",
            tenant=self.school, is_active=True, is_verified=True,
        )
        older, _ = self._student_with_parent("older", parent_user=shared_parent)
        younger, _ = self._student_with_parent("younger", parent_user=shared_parent)

        response = self.client.post(
            "/api/finance/admin/virtual-accounts/bulk-provision/",
            {"student_ids": [str(older.id), str(younger.id)]},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["provisioned"], 1)
        self.assertEqual(mock_dedicated.call_count, 1)
        self.assertEqual(ParentVirtualAccount.objects.filter(parent=shared_parent).count(), 1)

    def test_a_students_ids_from_another_school_are_not_provisioned(self):
        other_school = SchoolTenant.objects.create(name="Other Bulk School", schema_name="other_bulk_dva", is_active=True)
        other_legacy = Tenant.objects.create(name=other_school.name, slug=other_school.schema_name)
        other_class = Class.objects.create(tenant=other_legacy, name="JSS", section="1")
        other_student_user = User.objects.create_user(
            email="other-pupil@bulkdva.edu", password="StudentPass123", role="student",
            tenant=other_school, is_active=True, is_verified=True,
        )
        other_student = StudentProfile.objects.create(
            user=other_student_user, student_id="OTHER-1", admission_number="ADM-OTHER-1",
            admission_date=timezone.localdate(), guardian_name="Guardian", guardian_relation="Parent",
            current_class=other_class,
        )

        response = self.client.post(
            "/api/finance/admin/virtual-accounts/bulk-provision/",
            {"student_ids": [str(other_student.id)]},
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(ParentVirtualAccount.objects.filter(tenant=other_school).exists())


class ClassFeeEditPreservesPartiallyPaidInvoicesTests(TestCase):
    """sync_class_fee_for_student must consult the real ledger, like
    sync_bill_invoices already does - checking only status != PAID missed a
    PARTIAL invoice (and any other ledger-recorded payment that never
    flipped status), so editing a ClassFee's amount/title/due_date silently
    overwrote a fee the parent had already part-paid, retroactively over or
    under-charging them relative to what was actually collected."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(
            name="ClassFee Edit School", schema_name="classfee_edit_school", is_active=True
        )
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        self.admin_user = User.objects.create_user(
            email="admin@classfeeedit.edu", password="AdminPass123", role="school_admin",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.school_class = Class.objects.create(tenant=self.legacy_tenant, name="JSS", section="1")
        student_user = User.objects.create_user(
            email="pupil@classfeeedit.edu", password="StudentPass123", role="student",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.student = StudentProfile.objects.create(
            user=student_user, student_id="CFE001", admission_number="ADM-CFE-001",
            admission_date=timezone.localdate(), guardian_name="Guardian", guardian_relation="Parent",
            current_class=self.school_class,
        )
        self.class_fee = ClassFee.objects.create(
            school_class=self.school_class, title="Levy", amount=Decimal("10000.00"), due_date=timezone.localdate(),
        )

    def test_a_partially_paid_fee_is_not_overwritten_when_the_class_fee_changes(self):
        from finance.services import sync_class_fee_for_student

        fee = sync_class_fee_for_student(self.student, self.class_fee, actor=self.admin_user)
        fee.amount_paid = Decimal("4000.00")
        fee.status = SchoolFee.STATUS_PARTIAL
        fee.save(update_fields=["amount_paid", "status"])

        self.class_fee.amount = Decimal("15000.00")
        self.class_fee.title = "Levy (revised)"
        self.class_fee.save(update_fields=["amount", "title"])
        sync_class_fee_for_student(self.student, self.class_fee, actor=self.admin_user)

        fee.refresh_from_db()
        self.assertEqual(fee.amount, Decimal("10000.00"))
        self.assertEqual(fee.title, "Levy")
        self.assertEqual(fee.amount_paid, Decimal("4000.00"))

    def test_a_ledger_recorded_payment_with_no_status_flip_still_blocks_the_overwrite(self):
        """Paid via the cash/bank ledger (FeeAllocation), not the amount_paid
        column - the old status != PAID check alone would have missed this."""
        from finance.services import sync_class_fee_for_student

        fee = sync_class_fee_for_student(self.student, self.class_fee, actor=self.admin_user)
        record_cash_payment(self.student, Decimal("3000.00"), actor=self.admin_user)
        fee.refresh_from_db()
        self.assertNotEqual(fee.status, SchoolFee.STATUS_PAID)

        self.class_fee.amount = Decimal("20000.00")
        self.class_fee.save(update_fields=["amount"])
        sync_class_fee_for_student(self.student, self.class_fee, actor=self.admin_user)

        fee.refresh_from_db()
        self.assertEqual(fee.amount, Decimal("10000.00"))

    def test_an_unpaid_fee_is_still_updated_normally(self):
        from finance.services import sync_class_fee_for_student

        fee = sync_class_fee_for_student(self.student, self.class_fee, actor=self.admin_user)

        self.class_fee.amount = Decimal("15000.00")
        self.class_fee.save(update_fields=["amount"])
        sync_class_fee_for_student(self.student, self.class_fee, actor=self.admin_user)

        fee.refresh_from_db()
        self.assertEqual(fee.amount, Decimal("15000.00"))

    def test_a_customized_fee_is_still_protected_regardless_of_payment(self):
        from finance.services import sync_class_fee_for_student

        fee = sync_class_fee_for_student(self.student, self.class_fee, actor=self.admin_user)
        fee.is_customized = True
        fee.save(update_fields=["is_customized"])

        self.class_fee.amount = Decimal("15000.00")
        self.class_fee.save(update_fields=["amount"])
        sync_class_fee_for_student(self.student, self.class_fee, actor=self.admin_user)

        fee.refresh_from_db()
        self.assertEqual(fee.amount, Decimal("10000.00"))


class DuplicateVirtualAccountNumberGuardTests(TestCase):
    """account_number has no DB-level uniqueness constraint, so nothing used
    to stop an admin typo/copy-paste from assigning the same virtual account
    to two parents - a real payment landing on it then raised
    MultipleObjectsReturned in process_virtual_account_payment and the money
    was never allocated to anyone."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(name="VA Guard School", schema_name="va_guard_school", is_active=True)
        self.admin_user = User.objects.create_user(
            email="admin@vaguard.edu", password="AdminPass123", role="school_admin",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.parent_one = User.objects.create_user(
            email="parent1@vaguard.edu", password="ParentPass123", role="parent",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.parent_two = User.objects.create_user(
            email="parent2@vaguard.edu", password="ParentPass123", role="parent",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.admin_user)

    def _assign(self, parent, account_number):
        return self.client.post(
            f"/api/finance/admin/virtual-accounts/{parent.id}/",
            {"account_number": account_number, "bank_name": "Test Bank", "account_name": parent.get_full_name() or parent.email},
            format="json",
        )

    def test_assigning_an_already_used_number_to_a_different_parent_is_rejected(self):
        first = self._assign(self.parent_one, "0123456789")
        self.assertEqual(first.status_code, 200, first.data)

        second = self._assign(self.parent_two, "0123456789")

        self.assertEqual(second.status_code, 400, second.data)
        self.assertFalse(ParentVirtualAccount.objects.filter(parent=self.parent_two).exists())

    def test_reassigning_the_same_number_to_the_same_parent_is_allowed(self):
        from django.core.cache import cache

        self._assign(self.parent_one, "0123456789")
        cache.clear()  # identical body/path would otherwise replay from the 10s idempotency cache
        response = self._assign(self.parent_one, "0123456789")
        self.assertEqual(response.status_code, 200, response.data)

    def test_a_number_freed_by_deactivation_can_be_reused(self):
        self._assign(self.parent_one, "0123456789")
        self.client.delete(f"/api/finance/admin/virtual-accounts/{self.parent_one.id}/")

        response = self._assign(self.parent_two, "0123456789")

        self.assertEqual(response.status_code, 200, response.data)


class SubaccountChangeStepUpTests(TestCase):
    """Changing the settlement bank account on an already-live Paystack
    subaccount needs the admin's password and an emailed OTP - creating the
    first one does not, since nothing is routed anywhere yet."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(
            name="Step Up School", schema_name="step_up_school", is_active=True,
        )
        self.admin_user = User.objects.create_user(
            email="admin@stepup.edu", password="AdminPass123", first_name="Admin", last_name="User",
            role="school_admin", tenant=self.school, is_active=True, is_verified=True,
        )
        self.client = APIClient()
        self.client.force_authenticate(self.admin_user)

    def _request_otp(self):
        import re

        from django.core.cache import cache

        cache.clear()  # otherwise an identical repeat POST replays from the 10s idempotency cache
        response = self.client.post("/api/finance/admin/paystack/split/request-otp/")
        self.assertEqual(response.status_code, 200, response.data)
        # send_admin_otp sets a transient _admin_otp_debug_code on the User
        # instance it was handed - that's a *different* instance than
        # self.admin_user (DRF auth re-loads the user per request), so pull
        # the real code out of the email it actually sent instead.
        match = re.search(r"\b(\d{6})\b", mail.outbox[-1].body)
        self.assertIsNotNone(match, "OTP email didn't contain a 6-digit code")
        return response.data["otp_challenge"], match.group(1)

    @patch("finance.views.create_paystack_subaccount")
    def test_first_time_creation_needs_no_password_or_otp(self, mock_create):
        mock_create.return_value = {"subaccount_code": "ACCT_new"}

        response = self.client.post("/api/finance/admin/paystack/split/setup/", {
            "account_number": "0123456789", "bank_code": "058", "account_name": "Step Up School",
        })

        self.assertEqual(response.status_code, 200, response.data)
        mock_create.assert_called_once()

    @patch("finance.views.sync_school_subaccount_with_paystack")
    def test_changing_an_existing_subaccount_without_step_up_is_rejected(self, mock_sync):
        AdminWallet.objects.create(tenant=self.school, subaccount_code="ACCT_existing")

        response = self.client.post("/api/finance/admin/paystack/split/setup/", {
            "account_number": "9999999999", "bank_code": "058", "account_name": "New Bank Name",
        })

        self.assertEqual(response.status_code, 400, response.data)
        mock_sync.assert_not_called()
        wallet = AdminWallet.objects.get(tenant=self.school)
        self.assertEqual(wallet.bank_account_number, "")  # never persisted - step-up never passed

    @patch("finance.views.sync_school_subaccount_with_paystack")
    def test_changing_an_existing_subaccount_with_wrong_password_is_rejected(self, mock_sync):
        AdminWallet.objects.create(tenant=self.school, subaccount_code="ACCT_existing")
        challenge, _code = self._request_otp()

        response = self.client.post("/api/finance/admin/paystack/split/setup/", {
            "account_number": "9999999999", "bank_code": "058", "account_name": "New Bank Name",
            "current_password": "WrongPassword", "otp_code": "000000", "otp_challenge": challenge,
        })

        self.assertEqual(response.status_code, 400, response.data)
        mock_sync.assert_not_called()

    @patch("finance.views.update_paystack_subaccount")
    @patch("finance.views.sync_school_subaccount_with_paystack")
    def test_changing_an_existing_subaccount_with_valid_step_up_succeeds(self, mock_sync, mock_update):
        mock_sync.return_value = {"cleared": False}
        AdminWallet.objects.create(tenant=self.school, subaccount_code="ACCT_existing")
        challenge, code = self._request_otp()

        response = self.client.post("/api/finance/admin/paystack/split/setup/", {
            "account_number": "9999999999", "bank_code": "058", "account_name": "New Bank Name",
            "current_password": "AdminPass123", "otp_code": code, "otp_challenge": challenge,
        })

        self.assertEqual(response.status_code, 200, response.data)
        mock_update.assert_called_once_with("ACCT_existing", "058", "9999999999")
        wallet = AdminWallet.objects.get(tenant=self.school)
        self.assertEqual(wallet.bank_account_number, "9999999999")

    @patch("finance.views.update_paystack_subaccount")
    @patch("finance.views.sync_school_subaccount_with_paystack")
    def test_otp_code_cannot_be_reused_for_a_second_change(self, mock_sync, mock_update):
        mock_sync.return_value = {"cleared": False}
        AdminWallet.objects.create(tenant=self.school, subaccount_code="ACCT_existing")
        challenge, code = self._request_otp()
        payload = {
            "account_number": "9999999999", "bank_code": "058", "account_name": "New Bank Name",
            "current_password": "AdminPass123", "otp_code": code, "otp_challenge": challenge,
        }
        first = self.client.post("/api/finance/admin/paystack/split/setup/", payload)
        self.assertEqual(first.status_code, 200, first.data)

        from django.core.cache import cache
        cache.clear()  # otherwise the idempotency middleware replays `first`'s response verbatim
        second = self.client.post("/api/finance/admin/paystack/split/setup/", payload)

        self.assertEqual(second.status_code, 400, second.data)


class FinanceLedgerTermFilterTests(TestCase):
    """The Finance Ledger Log used to always be the newest 100 rows with no
    way to reach anything older - admin/finance-ledger/ adds a ?term_id
    filter (by date range, since the ledger predates per-term reporting) so
    an admin can pull up an old term's activity instead of only ever seeing
    whatever's most recent."""

    def setUp(self):
        from datetime import timedelta
        self.client = APIClient()
        self.school = SchoolTenant.objects.create(name="Ledger School", schema_name="ledger_school", is_active=True)
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        self.admin = User.objects.create_user(
            email="admin@ledger.edu", password="AdminPass123", first_name="Ada", last_name="Min",
            role="school_admin", tenant=self.school, is_active=True, is_verified=True,
        )
        self.year = AcademicYear.objects.create(
            tenant=self.legacy_tenant, name="2025/2026",
            start_date=timezone.localdate() - timedelta(days=200), end_date=timezone.localdate() + timedelta(days=165), is_active=True,
        )
        self.old_term = Term.objects.create(
            tenant=self.legacy_tenant, name="First Term", academic_year=self.year, is_active=False,
            start_date=timezone.localdate() - timedelta(days=100), end_date=timezone.localdate() - timedelta(days=10),
        )
        self.current_term = Term.objects.create(
            tenant=self.legacy_tenant, name="Second Term", academic_year=self.year, is_active=True,
            start_date=timezone.localdate() - timedelta(days=9), end_date=timezone.localdate() + timedelta(days=80),
        )

        def make_log(description, when):
            log = FinanceLedgerLog.objects.create(tenant=self.school, action="bill_created", description=description, amount=Decimal("1000.00"))
            FinanceLedgerLog.objects.filter(id=log.id).update(created_at=when)
            return log

        self.old_term_log = make_log("Old term fee", timezone.now() - timedelta(days=50))
        self.current_term_log = make_log("Current term fee", timezone.now() - timedelta(days=2))

        self.client.force_authenticate(user=self.admin)

    def test_no_term_id_returns_everything_newest_first_capped_at_100(self):
        response = self.client.get("/api/finance/admin/finance-ledger/")
        self.assertEqual(response.status_code, 200, response.data)
        descriptions = [row["description"] for row in response.data["logs"]]
        self.assertIn("Old term fee", descriptions)
        self.assertIn("Current term fee", descriptions)
        self.assertIsNone(response.data["term"])

    def test_old_term_id_returns_only_that_terms_logs(self):
        response = self.client.get(f"/api/finance/admin/finance-ledger/?term_id={self.old_term.id}")
        self.assertEqual(response.status_code, 200, response.data)
        descriptions = [row["description"] for row in response.data["logs"]]
        self.assertEqual(descriptions, ["Old term fee"])
        self.assertEqual(response.data["term"]["id"], self.old_term.id)

    def test_current_term_id_returns_only_that_terms_logs(self):
        response = self.client.get(f"/api/finance/admin/finance-ledger/?term_id={self.current_term.id}")
        self.assertEqual(response.status_code, 200, response.data)
        descriptions = [row["description"] for row in response.data["logs"]]
        self.assertEqual(descriptions, ["Current term fee"])

    def test_non_finance_role_is_forbidden(self):
        teacher = User.objects.create_user(
            email="teacher@ledger.edu", password="TeacherPass123", role="teacher",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.client.force_authenticate(user=teacher)
        response = self.client.get("/api/finance/admin/finance-ledger/")
        self.assertEqual(response.status_code, 403)


class CloseTermFinanceTests(TestCase):
    """close_term_finance: an unpaid balance on a closing term must carry
    forward as one consolidated arrears fee per student, and the closing
    term's own fees must stop being separately counted afterward - the
    automated backstop behind "close term 1's finance, start afresh for
    term 2" (academic.models.check_and_advance_term_transition calls this
    automatically; see CheckAndAdvanceTermTransitionClosesFinanceTests below
    for that wiring)."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(name="Arrears School", schema_name="arrears_school", is_active=True)
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)

        self.term1 = Term.objects.create(
            tenant=self.legacy_tenant, name="Term 1", start_date=date(2026, 9, 1),
            end_date=date(2026, 12, 1), is_active=False,
        )
        self.term2 = Term.objects.create(
            tenant=self.legacy_tenant, name="Term 2", start_date=date(2027, 1, 5),
            end_date=date(2027, 4, 1), is_active=True,
        )

        self.school_class = Class.objects.create(tenant=self.legacy_tenant, name="Basic 1", section="A")

        self.student_user = User.objects.create_user(
            email="student@arrears.edu", password="StudentPass123", first_name="Stu", last_name="Dent",
            role="student", tenant=self.school, is_active=True, is_verified=True,
        )
        self.student = StudentProfile.objects.create(
            user=self.student_user, student_id="ARR001", admission_number="ADM-ARR-001",
            admission_date=timezone.localdate(), guardian_name="Guardian", guardian_relation="Parent",
            current_class=self.school_class,
        )

        # ClassFee's post_save signal (finance/signals.py) already fans this
        # out to every student in the class via sync_class_fee_assignments -
        # creating a SchoolFee by hand here too would double it up.
        self.class_fee = ClassFee.objects.create(
            school_class=self.school_class, title="Term 1 Tuition", amount=Decimal("40000.00"),
            due_date=date(2026, 9, 10), term=self.term1, is_active=True,
        )
        self.tuition_fee = SchoolFee.objects.get(student=self.student, class_fee=self.class_fee)

    def test_unpaid_class_fee_carries_forward_as_arrears(self):
        result = close_term_finance(self.term1, self.term2)

        self.assertEqual(result["students_with_arrears"], 1)
        self.assertEqual(result["total_arrears"], Decimal("40000.00"))
        self.assertEqual(result["class_fees_deactivated"], 1)

        arrears = SchoolFee.objects.get(student=self.student, term=self.term2)
        self.assertEqual(arrears.amount, Decimal("40000.00"))
        self.assertEqual(arrears.due_date, self.term2.start_date)
        self.assertTrue(arrears.auto_deduct)
        self.assertIn("Term 1", arrears.title)

        self.class_fee.refresh_from_db()
        self.assertFalse(self.class_fee.is_active)

        # The original fee is untouched history, not deleted or rewritten.
        self.tuition_fee.refresh_from_db()
        self.assertEqual(self.tuition_fee.status, SchoolFee.STATUS_PENDING)
        self.assertEqual(self.tuition_fee.amount, Decimal("40000.00"))

    def test_fully_paid_student_gets_no_arrears(self):
        self.tuition_fee.status = SchoolFee.STATUS_PAID
        self.tuition_fee.amount_paid = Decimal("40000.00")
        self.tuition_fee.save(update_fields=["status", "amount_paid"])

        result = close_term_finance(self.term1, self.term2)

        self.assertEqual(result["students_with_arrears"], 0)
        self.assertFalse(SchoolFee.objects.filter(student=self.student, term=self.term2).exists())
        # "Start afresh" still happens regardless of whether anyone owed anything.
        self.class_fee.refresh_from_db()
        self.assertFalse(self.class_fee.is_active)

    def test_bill_sourced_fee_also_carries_forward_and_stops_double_counting(self):
        bill = Bill.objects.create(
            tenant=self.school, title="Term 1 Trip Fee", term=self.term1, status=Bill.STATUS_PUBLISHED,
        )
        BillItem.objects.create(bill=bill, description="Trip", amount=Decimal("5000.00"))
        bill_fee = SchoolFee.objects.create(
            student=self.student, bill=bill, title="Term 1 Trip Fee", amount=Decimal("5000.00"),
            due_date=date(2026, 9, 15), term=self.term1, status=SchoolFee.STATUS_PENDING, auto_deduct=False,
        )

        result = close_term_finance(self.term1, self.term2)
        # 40000 tuition + 5000 bill, consolidated into one fee.
        self.assertEqual(result["total_arrears"], Decimal("45000.00"))
        self.assertEqual(SchoolFee.objects.filter(student=self.student, term=self.term2).count(), 1)

        bill_fee.refresh_from_db()
        self.assertIsNotNone(bill_fee.closed_at)

        # fee_totals_by_student must not double-count the now-closed bill fee
        # alongside the new arrears fee it became (class_fee is deactivated
        # too, so the old tuition fee doesn't double-count either).
        per_student, _ = fee_totals_by_student([self.student], [self.school_class.id])
        expected, _paid = per_student[self.student.id]
        self.assertEqual(expected, Decimal("45000.00"))

    def test_dry_run_writes_nothing(self):
        result = close_term_finance(self.term1, self.term2, dry_run=True)

        self.assertEqual(result["students_with_arrears"], 1)
        self.assertFalse(SchoolFee.objects.filter(student=self.student, term=self.term2).exists())
        self.class_fee.refresh_from_db()
        self.assertTrue(self.class_fee.is_active)

    def test_running_twice_does_not_duplicate_arrears(self):
        close_term_finance(self.term1, self.term2)
        second_result = close_term_finance(self.term1, self.term2)

        self.assertEqual(second_result["students_with_arrears"], 0)
        self.assertEqual(SchoolFee.objects.filter(student=self.student, term=self.term2).count(), 1)


class FeeTermStampingTests(TestCase):
    """New ClassFee/SchoolFee/Bill-sourced fees must inherit the term they
    were generated under, so close_term_finance (and any future term-scoped
    reporting) has real data to work from."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(name="Stamp School", schema_name="stamp_school", is_active=True)
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        self.term = Term.objects.create(
            tenant=self.legacy_tenant, name="Term 1", start_date=date(2026, 9, 1),
            end_date=date(2026, 12, 1), is_active=True,
        )
        self.school_class = Class.objects.create(tenant=self.legacy_tenant, name="Basic 2", section="A")
        self.student_user = User.objects.create_user(
            email="student@stamp.edu", password="StudentPass123", first_name="Stu", last_name="Dent",
            role="student", tenant=self.school, is_active=True, is_verified=True,
        )
        self.student = StudentProfile.objects.create(
            user=self.student_user, student_id="STM001", admission_number="ADM-STM-001",
            admission_date=timezone.localdate(), guardian_name="Guardian", guardian_relation="Parent",
            current_class=self.school_class,
        )

    def test_class_fee_sync_stamps_generated_fee_with_its_term(self):
        # The post_save signal already fans this out via
        # sync_class_fee_assignments -> sync_class_fee_for_student the
        # instant the ClassFee is created.
        class_fee = ClassFee.objects.create(
            school_class=self.school_class, title="Books", amount=Decimal("5000.00"),
            due_date=date(2026, 9, 20), term=self.term, is_active=True,
        )
        fee = SchoolFee.objects.get(student=self.student, class_fee=class_fee)
        self.assertEqual(fee.term_id, self.term.id)

        # sync_tenant_class_fees (the bulk path) must agree it's already in
        # sync rather than creating a second fee for the same pair.
        count = sync_tenant_class_fees(self.school)
        self.assertEqual(count, 0)

    def test_bill_sync_stamps_generated_invoice_with_its_term(self):
        bill = Bill.objects.create(tenant=self.school, title="Trip", term=self.term, status=Bill.STATUS_PUBLISHED)
        BillItem.objects.create(bill=bill, description="Trip", amount=Decimal("3000.00"))
        bill.classes.add(self.school_class)

        sync_bill_invoices(bill)

        fee = SchoolFee.objects.get(student=self.student, bill=bill)
        self.assertEqual(fee.term_id, self.term.id)


class TenantSyncBackbillingGuardTests(TestCase):
    """sync_tenant_class_fees - the batched path that runs on every Finance
    dashboard load, not just at student creation - must never backbill a
    brand-new student for a ClassFee that was already due before they ever
    admitted, exactly like sync_student_class_fees already guards for the
    per-student path."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(name="Backbill School", schema_name="backbill_school", is_active=True)
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        self.school_class = Class.objects.create(tenant=self.legacy_tenant, name="Basic 4", section="A")
        # A fee from months ago, still is_active - exactly the kind of row
        # a non-K12 school (no termly close to retire it) accumulates.
        self.old_fee = ClassFee.objects.create(
            school_class=self.school_class, title="September Feeding Fee", amount=Decimal("5000.00"),
            due_date=date(2026, 9, 1), is_active=True,
        )

    def test_new_student_is_not_backbilled_for_a_fee_due_before_admission(self):
        new_student_user = User.objects.create_user(
            email="newcomer@backbill.edu", password="StudentPass123", first_name="New", last_name="Comer",
            role="student", tenant=self.school, is_active=True, is_verified=True,
        )
        new_student = StudentProfile.objects.create(
            user=new_student_user, student_id="BKB001", admission_number="ADM-BKB-001",
            admission_date=date(2026, 12, 1), guardian_name="Guardian", guardian_relation="Parent",
            current_class=self.school_class,
        )

        sync_tenant_class_fees(self.school)

        self.assertFalse(SchoolFee.objects.filter(student=new_student, class_fee=self.old_fee).exists())

    def test_existing_student_still_gets_a_fee_due_after_their_admission(self):
        existing_student_user = User.objects.create_user(
            email="existing@backbill.edu", password="StudentPass123", first_name="Ex", last_name="Isting",
            role="student", tenant=self.school, is_active=True, is_verified=True,
        )
        existing_student = StudentProfile.objects.create(
            user=existing_student_user, student_id="BKB002", admission_number="ADM-BKB-002",
            admission_date=date(2026, 1, 1), guardian_name="Guardian", guardian_relation="Parent",
            current_class=self.school_class,
        )

        sync_tenant_class_fees(self.school)

        self.assertTrue(SchoolFee.objects.filter(student=existing_student, class_fee=self.old_fee).exists())


class CheckAndAdvanceTermTransitionClosesFinanceTests(TestCase):
    """academic.models.check_and_advance_term_transition must actually call
    close_term_finance the moment it flips a school into its next term - the
    whole point is this requires no separate admin action."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(name="Transition School", schema_name="transition_school", is_active=True)
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)

        self.term1 = Term.objects.create(
            tenant=self.legacy_tenant, name="Term 1", start_date=date(2026, 1, 1),
            end_date=timezone.localdate() - timezone.timedelta(days=1), is_active=True,
        )
        self.term2 = Term.objects.create(
            tenant=self.legacy_tenant, name="Term 2", start_date=timezone.localdate(),
            end_date=timezone.localdate() + timezone.timedelta(days=90), is_active=False,
        )

        self.school_class = Class.objects.create(tenant=self.legacy_tenant, name="Basic 3", section="A")
        self.student_user = User.objects.create_user(
            email="student@transition.edu", password="StudentPass123", first_name="Stu", last_name="Dent",
            role="student", tenant=self.school, is_active=True, is_verified=True,
        )
        self.student = StudentProfile.objects.create(
            user=self.student_user, student_id="TRN001", admission_number="ADM-TRN-001",
            admission_date=timezone.localdate(), guardian_name="Guardian", guardian_relation="Parent",
            current_class=self.school_class,
        )
        # ClassFee's post_save signal fans this out to the student automatically.
        self.class_fee = ClassFee.objects.create(
            school_class=self.school_class, title="Term 1 Tuition", amount=Decimal("25000.00"),
            due_date=date(2026, 2, 1), term=self.term1, is_active=True,
        )

    def test_term_transition_closes_finance_and_carries_arrears(self):
        from academic.models import check_and_advance_term_transition

        check_and_advance_term_transition(self.legacy_tenant)

        self.term1.refresh_from_db()
        self.term2.refresh_from_db()
        self.assertFalse(self.term1.is_active)
        self.assertTrue(self.term2.is_active)

        arrears = SchoolFee.objects.get(student=self.student, term=self.term2)
        self.assertEqual(arrears.amount, Decimal("25000.00"))

        self.class_fee.refresh_from_db()
        self.assertFalse(self.class_fee.is_active)


class StudentFeesByClassExportTests(TestCase):
    """admin_student_fees_by_class_pdf/csv - the class-filterable fee export
    added to the Student Payment Records table in AdminScreens.jsx. Must
    reconcile with student_payment_rows (same fee_totals_by_student numbers)
    and never leak another tenant's or another class's students into the
    filtered download."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(name="Fee Export School", schema_name="fee_export_school", is_active=True)
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        self.admin = User.objects.create_user(
            email="admin@feeexport.edu", password="AdminPass123", role="school_admin",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.class_a = Class.objects.create(tenant=self.legacy_tenant, name="JSS1", section="A")
        self.class_b = Class.objects.create(tenant=self.legacy_tenant, name="JSS1", section="B")

        def make_student(email, student_id, school_class):
            user = User.objects.create_user(
                email=email, password="StudentPass123", first_name="Stu", last_name=student_id,
                role="student", tenant=self.school, is_active=True, is_verified=True,
            )
            return StudentProfile.objects.create(
                user=user, student_id=student_id, admission_number=f"ADM-{student_id}",
                admission_date=timezone.localdate(), guardian_name="Guardian", guardian_relation="Parent",
                current_class=school_class,
            )

        self.student_a = make_student("pupil.a@feeexport.edu", "FEA001", self.class_a)
        self.student_b = make_student("pupil.b@feeexport.edu", "FEB001", self.class_b)
        ClassFee.objects.create(school_class=self.class_a, title="Tuition", amount=Decimal("5000.00"), due_date=timezone.localdate())
        ClassFee.objects.create(school_class=self.class_b, title="Tuition", amount=Decimal("7000.00"), due_date=timezone.localdate())

        self.client = APIClient()
        self.client.force_authenticate(user=self.admin)

    def test_csv_export_with_no_class_filter_includes_every_class(self):
        response = self.client.get("/api/finance/admin/student-fees/by-class.csv")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "text/csv")
        body = response.content.decode("utf-8")
        self.assertIn("FEA001", body)
        self.assertIn("FEB001", body)
        self.assertIn("5000.00", body)
        self.assertIn("7000.00", body)

    def test_csv_export_filtered_by_class_excludes_the_other_class(self):
        response = self.client.get(f"/api/finance/admin/student-fees/by-class.csv?class_id={self.class_a.id}")
        self.assertEqual(response.status_code, 200)
        body = response.content.decode("utf-8")
        self.assertIn("FEA001", body)
        self.assertNotIn("FEB001", body)

    def test_pdf_export_filtered_by_class_renders_successfully(self):
        response = self.client.get(f"/api/finance/admin/student-fees/by-class.pdf?class_id={self.class_b.id}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")

    def test_a_non_numeric_class_id_is_a_clean_404_not_a_server_error(self):
        response = self.client.get("/api/finance/admin/student-fees/by-class.csv?class_id=not-a-number")
        self.assertEqual(response.status_code, 404)

    def test_a_class_id_from_another_tenant_is_also_a_clean_404(self):
        other_school = SchoolTenant.objects.create(name="Other School", schema_name="other_fee_export_school", is_active=True)
        other_legacy_tenant = Tenant.objects.create(name=other_school.name, slug=other_school.schema_name)
        other_class = Class.objects.create(tenant=other_legacy_tenant, name="JSS2", section="A")

        response = self.client.get(f"/api/finance/admin/student-fees/by-class.csv?class_id={other_class.id}")
        self.assertEqual(response.status_code, 404)

    def test_non_finance_role_is_forbidden(self):
        teacher = User.objects.create_user(
            email="teacher@feeexport.edu", password="TeacherPass123", role="teacher",
            tenant=self.school, is_active=True, is_verified=True,
        )
        client = APIClient()
        client.force_authenticate(user=teacher)
        response = client.get("/api/finance/admin/student-fees/by-class.csv")
        self.assertEqual(response.status_code, 403)
