import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useTranslation } from "react-i18next";
import { X, User, MapPin, Users, GraduationCap, Heart, Lock, Activity, ShieldAlert, ChevronDown, Download, Clock, Copy, Briefcase, CalendarClock, Wallet, UserCheck, CheckCircle2, XCircle, Banknote, Eye, EyeOff, Smartphone, Building2 } from "lucide-react";
import {
  API_BASE_URL,
  ID_CARD_VERIFY_PATH,
  NON_TEACHING_STAFF_ROLES,
  RECOMMENDED_SUBJECT_GROUPS,
  SUPPORT_EMAIL,
} from "./appConstants";
import {
  MultiSelectBox,
  PhoneCountryInput,
  requestJson,
  formatDate,
  DateOfBirthInput,
  userDisplayName,
  userInitials,
  userRoleLabel,
  resolveSchoolBrand,
  academicGroupLabels,
  SchoolBrand,
  roleLabel,
  DashboardIcon,
  FilterIcon,
  MetricCard,
  MessageInboxPanel,
  OngoingMeetingsBanner,
  ScreenState,
  Spinner,
  DEFAULT_DOCUMENT_THEME,
  resolveDocumentTheme,
  themeToCssVars,
  documentStylesForExport,
  openPrintableDocument,
  downloadPrintablePng,
  OfficialDocHeader,
  ReportCardSheet,
  Popup,
  describeReceiptOutcome,
  useCurrentTerm,
  writeStoredSession,
  traitSelectionToMap,
  traitMapToEntries,
} from "./AppShared";
import { TeacherExamBuilder, TheoryGradingPanel, ExamGroupBuilder, ClassMessageComposer } from "./TeacherExamPanels";
import { TeacherResultsPanel } from "./App";
import { PageHeader, SectionCard, MetricTile, EmptyState, useAdminStudioScope } from "./teacher/TeacherKit";
import { getLastActiveExamId, clearLastActiveExamId } from "./examBuilderDraft";
import SignaturePad from "./components/SignaturePad";
import { SmsTransactionHistoryModal, SmsWalletStatusPill, useSmsWalletReceipt } from "./SmsWalletHistory";
import { FinanceHistoryModal } from "./FinanceHistoryModal";
import ExamSubmissionModal from "./components/ExamSubmissionModal";
import ResultBatchReviewModal from "./components/ResultBatchReviewModal";
import StudentImportModal from "./components/StudentImportModal";
import TimetableBoard from "./components/timetable/TimetableBoard";
import TimetableEntryDialog from "./components/timetable/TimetableEntryDialog";
import ClassTimetableDialog from "./components/timetable/ClassTimetableDialog";
import TimetableSettingsDialog from "./components/timetable/TimetableSettingsDialog";

// `secondaryLabel` adds a third button between Cancel and the confirm button
// (see useConfirm: it resolves "secondary", where confirm resolves true).
function ConfirmModal({ open, title, message, confirmLabel = "Confirm", secondaryLabel = "", danger = false, onConfirm, onSecondary, onCancel }) {
  return (
    <Popup
      open={open}
      onClose={onCancel}
      overlayClassName="cfm-overlay"
      cardClassName="cfm-card"
      role="alertdialog"
      labelledBy="cfm-title"
    >
      <div className={`cfm-icon ${danger ? "cfm-icon--danger" : "cfm-icon--neutral"}`}>
        {danger
          ? <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M10.29 3.86L1.82 18a2 2 0 001.71 3h16.94a2 2 0 001.71-3L13.71 3.86a2 2 0 00-3.42 0z"/><line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/></svg>
          : <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><circle cx="12" cy="12" r="10"/><path d="M9.09 9a3 3 0 015.83 1c0 2-3 3-3 3"/><line x1="12" y1="17" x2="12.01" y2="17"/></svg>
        }
      </div>
      <h3 className="cfm-title" id="cfm-title">{title}</h3>
      {message && <p className="cfm-message">{message}</p>}
      <div className={`cfm-actions${secondaryLabel ? " cfm-actions--wrap" : ""}`}>
        <button type="button" className="cfm-btn cfm-btn--cancel" onClick={onCancel}>Cancel</button>
        {secondaryLabel ? (
          <button type="button" className="cfm-btn cfm-btn--secondary" onClick={onSecondary}>{secondaryLabel}</button>
        ) : null}
        <button type="button" className={`cfm-btn cfm-btn--ok${danger ? " cfm-btn--danger" : " cfm-btn--neutral"}`} onClick={onConfirm}>{confirmLabel}</button>
      </div>
    </Popup>
  );
}

/** School-wide "a term/session just ended" confirmation, driven by
 * screenData["/dashboard"]?.term_transition (see backend/users/app_views.py
 * dashboard_snapshot's term_transition key). Not dismissible via backdrop
 * click or Escape when a next term already exists - it's a once-per-transition
 * confirmation, not a casual notice, and it clears for every admin at the
 * school the moment any one of them confirms it (see term_transition_resolve
 * on the backend). The next_term_missing case is the exception: configuring
 * the next term isn't necessarily this admin's job (e.g. a principal/teacher
 * account that isn't the one who sets up terms), so it offers a "Not now"
 * escape hatch instead of trapping them out of their own dashboard. */
function TermTransitionPopup({ data, session, onResolved, onNavigate }) {
  const [summary, setSummary] = useState(null);
  const [summaryError, setSummaryError] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  // Also set by the "Not now" button for the next_term_missing case - either
  // way, there's no matching reset: the backend hasn't resolved anything yet
  // (that needs an actual next term), so this stays dismissed for the session
  // - a full reload (or the term actually getting configured) brings it back.
  const [dismissedForSettings, setDismissedForSettings] = useState(false);

  useEffect(() => {
    if (!data || data.next_term_missing) {
      setSummary(null);
      return undefined;
    }
    let cancelled = false;
    setSummary(null);
    setSummaryError("");
    requestJson(session, "GET", "/api/app/term-transition/summary/")
      .then((result) => {
        if (!cancelled) setSummary(result?.summary || null);
      })
      .catch((err) => {
        if (!cancelled) setSummaryError(err.message || "Could not load the previous term's summary.");
      });
    return () => {
      cancelled = true;
    };
  }, [data, session]);

  if (!data || dismissedForSettings) return null;

  const handleConfirm = async () => {
    setBusy(true);
    setError("");
    try {
      await requestJson(session, "POST", "/api/app/term-transition/resolve/", {});
      onResolved?.();
    } catch (err) {
      setError(err.message || "Could not confirm the term transition.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <Popup
      open
      onClose={() => {}}
      closeOnBackdrop={false}
      labelledBy="term-transition-title"
      role="alertdialog"
      extraCardClassName="term-transition-card"
    >
      <div className="term-transition-head">
        <span className="term-transition-icon" aria-hidden="true">
          <CalendarClock size={22} />
        </span>
        <h3 id="term-transition-title">
          {data.next_term_missing
            ? "A term has ended"
            : data.session_also_ended
            ? "The academic session has ended"
            : "A new term has begun"}
        </h3>
      </div>

      {data.next_term_missing ? (
        <>
          <p className="term-transition-body">
            <strong>{data.ended_term?.name || "The active term"}</strong> has ended and no next term is set up yet.
            Configure the next term/session, then this notice will clear on its own.
          </p>
          <div className="panel-form-actions term-transition-actions">
            <button
              type="button"
              className="btn-primary"
              onClick={() => {
                setDismissedForSettings(true);
                onNavigate?.("/settings");
              }}
            >
              Open Term Settings
            </button>
            <button
              type="button"
              className="btn-secondary"
              onClick={() => setDismissedForSettings(true)}
            >
              Not now - let me use my dashboard
            </button>
          </div>
        </>
      ) : (
        <>
          <p className="term-transition-body">
            <strong>{data.ended_term?.name || "The previous term"}</strong> has ended
            {data.session_also_ended ? " and so has the academic session." : "."}
          </p>
          {summary ? (
            <div className="metric-grid term-transition-summary">
              <MetricCard label="Students" value={summary.student_count} />
              <MetricCard label="Results Published" value={summary.results_published} />
              <MetricCard
                label="Attendance"
                value={summary.attendance_percentage != null ? `${summary.attendance_percentage}%` : "—"}
              />
              <MetricCard label="Fees Collected" value={`${NAIRA_SYMBOL}${Number(summary.fees_collected || 0).toLocaleString()}`} />
            </div>
          ) : summaryError ? (
            <p className="form-feedback error">{summaryError}</p>
          ) : (
            <p className="panel-empty compact">Loading previous term summary...</p>
          )}
          {data.session_also_ended ? (
            <div className="panel-form-actions term-transition-actions">
              <button type="button" className="btn-secondary" onClick={() => onNavigate?.("/classes")}>
                Review Student Promotion
              </button>
            </div>
          ) : null}
          {error ? <p className="form-feedback error">{error}</p> : null}
          <div className="panel-form-actions term-transition-actions">
            <button type="button" className="btn-primary" onClick={handleConfirm} disabled={busy}>
              {busy ? <><Spinner size={12} /> Confirming...</> : "Confirm and continue"}
            </button>
          </div>
        </>
      )}
    </Popup>
  );
}

/** Non-blocking slide-in nudge for an admin whose phone is unverified - see
 * dashboard_snapshot's phone_verification_needed (backend/users/app_views.py).
 * Unlike TermTransitionPopup this is explicitly dismissible and never blocks
 * the rest of the app: it re-appears on the next full page load if the admin
 * dismissed it without actually verifying, but never traps them mid-task. */
function PhoneVerificationBanner({ visible, onGoToSettings }) {
  const [dismissed, setDismissed] = useState(false);
  useEffect(() => {
    setDismissed(false);
  }, [visible]);

  if (!visible || dismissed) return null;

  return (
    <div className="phone-verify-banner" role="status">
      <span className="phone-verify-banner-icon" aria-hidden="true">
        <Smartphone size={18} />
      </span>
      <div className="phone-verify-banner-body">
        <strong>Confirm your phone number</strong>
        <span>Add and verify a phone number so you can be reached and recover your account by SMS.</span>
      </div>
      <div className="phone-verify-banner-actions">
        <button type="button" className="btn-primary" onClick={onGoToSettings}>
          Add phone number
        </button>
        <button type="button" className="phone-verify-banner-dismiss" onClick={() => setDismissed(true)} aria-label="Dismiss">
          <X size={14} />
        </button>
      </div>
    </div>
  );
}

/** Only renders anything once a school has created a second branch (see
 * users.branch_views) - invisible for the overwhelming majority of schools,
 * which never touch this feature. Switching re-issues tokens scoped to the
 * chosen branch and reloads the page outright, rather than trying to
 * refresh every already-loaded screen in place, so nothing keeps rendering
 * data fetched under the branch the admin just left. */
function BranchSwitcher({ session }) {
  const role = session?.user?.role;
  const eligible = role === "school_admin" || role === "principal";
  const [branches, setBranches] = useState(null);
  const [open, setOpen] = useState(false);
  const [switching, setSwitching] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!session || !eligible) return undefined;
    let cancelled = false;
    requestJson(session, "GET", "/api/app/branches/")
      .then((result) => {
        if (!cancelled) setBranches(result?.branches || []);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [session, eligible]);

  if (!eligible || !branches || branches.length < 2) return null;
  const active = branches.find((branch) => branch.is_active) || branches[0];

  const handleSwitch = async (branchId) => {
    if (branchId === active.id || switching) return;
    setSwitching(true);
    setError("");
    try {
      const result = await requestJson(session, "POST", "/api/app/branches/switch/", { tenant_id: branchId });
      session.access = result.access;
      session.refresh = result.refresh;
      writeStoredSession(session);
      window.location.reload();
    } catch (err) {
      setError(err.message || "Could not switch branch.");
      setSwitching(false);
    }
  };

  return (
    <div className="branch-switcher">
      <button
        type="button"
        className="topbar-icon-btn branch-switcher-trigger"
        onClick={() => setOpen((prev) => !prev)}
        disabled={switching}
        aria-haspopup="menu"
        aria-expanded={open}
      >
        <Building2 size={16} />
        <span>{active.branch_label || active.name}</span>
        <ChevronDown size={14} />
      </button>
      {open ? (
        <div className="branch-switcher-menu" role="menu">
          {branches.map((branch) => (
            <button
              key={branch.id}
              type="button"
              role="menuitem"
              className={`branch-switcher-option${branch.is_active ? " active" : ""}`}
              onClick={() => {
                setOpen(false);
                handleSwitch(branch.id);
              }}
              disabled={switching}
            >
              <span>{branch.branch_label || branch.name}</span>
              {branch.is_active ? <CheckCircle2 size={14} /> : null}
            </button>
          ))}
        </div>
      ) : null}
      {error ? <p className="form-feedback error branch-switcher-error">{error}</p> : null}
    </div>
  );
}

function useConfirm() {
  const [state, setState] = useState(null);
  const [open, setOpen] = useState(false);
  const resolveRef = useRef(null);
  const confirm = useCallback((options) => new Promise((resolve) => {
    resolveRef.current = resolve;
    setState(options);
    setOpen(true);
  }), []);
  const handleConfirm = useCallback(() => { setOpen(false); resolveRef.current?.(true); }, []);
  const handleSecondary = useCallback(() => { setOpen(false); resolveRef.current?.("secondary"); }, []);
  const handleCancel = useCallback(() => { setOpen(false); resolveRef.current?.(false); }, []);
  const dialog = state ? <ConfirmModal {...state} open={open} onConfirm={handleConfirm} onSecondary={handleSecondary} onCancel={handleCancel} /> : null;
  return [confirm, dialog];
}

const NAIRA_SYMBOL = "\u20A6";
const FINANCE_TABLE_PREVIEW_COUNT = 3;
const ACTIVITY_MONTHS = [
  "January",
  "February",
  "March",
  "April",
  "May",
  "June",
  "July",
  "August",
  "September",
  "October",
  "November",
  "December",
];

const clampPercent = (value) => Math.max(0, Math.min(100, Number(value || 0)));
const heatTone = (status) => (status === "strong" ? "strong" : status === "watch" ? "watch" : "weak");
const formatAnalyticsAmount = (value) =>
  `${NAIRA_SYMBOL}${Number(value || 0).toLocaleString(undefined, { maximumFractionDigits: 0 })}`;
const escapeHtml = (value) =>
  String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#039;");

export function CbtStatusPill({ tone = "info", children }) {
  return <span className={`cbt-status-pill tone-${tone}`}>{children}</span>;
}

function EyeIcon({ closed = false }) {
  return (
    <svg className="inline-icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
      {closed ? (
        <>
          <path d="M3 3l18 18" />
          <path d="M10.6 10.6a2 2 0 0 0 2.8 2.8" />
          <path d="M9.9 5.2A8.5 8.5 0 0 1 12 5c5 0 8.5 4.5 9.5 7a12.3 12.3 0 0 1-2.6 3.8" />
          <path d="M6.4 6.4A12.7 12.7 0 0 0 2.5 12c1 2.5 4.5 7 9.5 7 1.5 0 2.8-.4 4-1" />
        </>
      ) : (
        <>
          <path d="M2.5 12c1-2.5 4.5-7 9.5-7s8.5 4.5 9.5 7c-1 2.5-4.5 7-9.5 7s-8.5-4.5-9.5-7Z" />
          <circle cx="12" cy="12" r="2.5" />
        </>
      )}
    </svg>
  );
}

function SchoolDomCbtDesktop({ exams = [], results = [], downloads = {}, school = {}, session = null }) {
  const brand = resolveSchoolBrand(school, session?.school);
  const schoolCode = brand.code || school?.school_code || school?.schema_name || session?.user?.school_code || session?.user?.tenant?.schema_name || "";
  const adminAppDownloadUrl = `${API_BASE_URL}/api/app/admin-desktop/download/${schoolCode ? `?school_code=${encodeURIComponent(schoolCode)}` : ""}`;
  const [downloadNotice, setDownloadNotice] = useState(false);
  const [downloadState, setDownloadState] = useState({ error: "", message: "" });
  const [preparingDownload, setPreparingDownload] = useState(false);
  const publishedExams = exams.filter((exam) => Boolean(exam.is_published));
  const openExams = publishedExams.filter((exam) => {
    const now = Date.now();
    const starts = new Date(exam.start_date || exam.startDate || 0).getTime();
    const ends = new Date(exam.end_date || exam.endDate || 0).getTime();
    return starts <= now && (!ends || now <= ends);
  });
  const recentExams = [...publishedExams]
    .sort((a, b) => new Date(b.start_date || b.created_at || 0) - new Date(a.start_date || a.created_at || 0))
    .slice(0, 6);

  const downloadAdminSeed = () => {
    if (!schoolCode) return;
    const seed = {
      serverUrl: API_BASE_URL,
      schoolCode,
      school_code: schoolCode,
      school: {
        name: school?.name || session?.school?.name || "",
        school_code: schoolCode,
        logo: school?.logo || school?.logo_url || "",
        email: school?.email || "",
        phone: school?.phone || "",
        address: school?.address || "",
      },
    };
    const blob = new Blob([JSON.stringify(seed, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = "SchoolDomAdmin.schooldom.json";
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
  };

  const downloadAdminApp = () => {
    setDownloadNotice(true);
    setDownloadState({ error: "", message: "Download started. Check your browser downloads." });
    downloadAdminSeed();
    window.location.assign(adminAppDownloadUrl);
  };

  const handleAdminAppDownload = (event) => {
    event.preventDefault();
    if (preparingDownload) return;
    setPreparingDownload(true);
    window.setTimeout(() => {
      downloadAdminApp();
      setPreparingDownload(false);
    }, 700);
  };

  return (
    <section className="cbt-desktop-app">
      <header className="cbt-desktop-hero">
        <div>
          <p className="quiz-kicker">Desktop CBT deployment</p>
          <h2>{brand.name} Admin App</h2>
          <p>Install the admin app for school-branded CBT setup, then install the student exam app from inside it.</p>
        </div>
      </header>

      <div className="metric-grid cbt-metric-grid">
        <MetricCard label="Exams Ready" value={publishedExams.length} trend="Available to eligible students" icon="exam" tone="violet" />
        <MetricCard label="Open Now" value={openExams.length} trend="Within scheduled exam time" icon="overview" tone="emerald" />
      </div>

      <div className="cbt-admin-layout">
        <article className="app-panel cbt-server-panel">
          <div className="panel-head">
            <h3>{brand.name} Admin installer</h3>
            <small>Install this Windows admin app first, then install the student CBT app from inside it.</small>
          </div>
          <div className="cbt-server-card">
            <div>
              <span>Admin application</span>
              <strong>{brand.name} Admin</strong>
              <small>Download the admin app here. Inside the app, use Install CBT App for student computers.</small>
            </div>
            <CbtStatusPill tone="success">No JWT token needed</CbtStatusPill>
          </div>
          <div className="cbt-action-row">
            <a
              className={`cbt-download-button cbt-download-button--featured${preparingDownload ? " is-preparing" : ""}`}
              href={adminAppDownloadUrl}
              onClick={handleAdminAppDownload}
              aria-busy={preparingDownload}
            >
              <span className="cbt-download-button-sheen" aria-hidden="true" />
              <span className="cbt-download-button-content">
                {preparingDownload ? (
                  <>
                    <span className="cbt-download-spinner" aria-hidden="true" />
                    Preparing Download…
                  </>
                ) : (
                  <>
                    <Download size={16} aria-hidden="true" />
                    Download Admin App
                  </>
                )}
              </span>
            </a>
          </div>
          <div className="cbt-security-grid">
            {[
              ["School Branding", "The admin app shows the school name, details, and uploaded school logo."],
              ["CBT Installer", "Admins install the student CBT app directly from inside the admin app."],
              ["No Token Copying", "The admin app reads public school details from the configured school server."],
              ["Exam Writing", "Students still use the separate CBT app for exams only."],
            ].map(([title, detail]) => (
              <div key={title}>
                <strong>{title}</strong>
                <span>{detail}</span>
              </div>
            ))}
          </div>
        </article>

        <article className="app-panel cbt-session-panel">
          <div className="panel-head">
            <h3>Published CBT exams</h3>
            <small>Only real exams from the database are shown here.</small>
          </div>
          <div className="cbt-session-list">
            {recentExams.length ? recentExams.map((exam) => (
              <div key={exam.id || exam.exam_id} className="cbt-real-session">
                <span>
                  <strong>{exam.title || exam.name || `Exam ${exam.id || exam.exam_id}`}</strong>
                  <small>{exam.class_name || exam.class || "All classes"} - {exam.duration_minutes || exam.duration || "-"} mins</small>
                </span>
                <CbtStatusPill tone={openExams.some((item) => String(item.id || item.exam_id) === String(exam.id || exam.exam_id)) ? "success" : "info"}>
                  {openExams.some((item) => String(item.id || item.exam_id) === String(exam.id || exam.exam_id)) ? "Open" : "Scheduled"}
                </CbtStatusPill>
              </div>
            )) : (
              <p className="panel-empty">Publish a CBT exam to make it available in the student desktop app.</p>
            )}
          </div>
        </article>
      </div>
      {downloadNotice ? (
        <div className="cbt-download-modal" role="dialog" aria-modal="true" aria-labelledby="cbt-download-title">
          <div className="cbt-download-card">
            <div className="cbt-download-check" aria-hidden="true">
              <span />
            </div>
            <p className="cbt-info-kicker">Download requested</p>
            <h3 id="cbt-download-title">{brand.name} Admin App is starting</h3>
            <p>{downloadState.error || downloadState.message || "The download should begin automatically."}</p>
            <div className="cbt-download-actions">
              <button type="button" className="cbt-download-button" onClick={downloadAdminApp}>
                Download Again
              </button>
              <button type="button" onClick={() => setDownloadNotice(false)}>Close</button>
            </div>
          </div>
        </div>
      ) : null}
    </section>
  );
}

function AdminDashboardScreen({ user, data, loading, error, onRetry, onBroadcastMessage, onNavigate }) {
  const metrics = data?.metrics || {};
  const dashboardSchool = resolveSchoolBrand(data?.school, user?.school, user);
  const displayRole = userRoleLabel(user);
  const complianceStatus = data?.school?.compliance_status || "";
  const complianceDaysRemaining = data?.school?.compliance_days_remaining;
  const announcements = data?.announcements || [];
  const alerts = data?.alerts || [];
  const recentStudents = data?.recent_students || [];
  const [recentStudentsOpen, setRecentStudentsOpen] = useState(false);
  const [recentStudentWindow, setRecentStudentWindow] = useState("7d");
  const [broadcastForm, setBroadcastForm] = useState({ subject: "", body: "" });
  const [broadcastBusy, setBroadcastBusy] = useState(false);
  const [broadcastFeedback, setBroadcastFeedback] = useState("");
  const [broadcastError, setBroadcastError] = useState("");
  const recentStudentFilters = [
    ["24h", "Last 24 hrs"],
    ["7d", "Last 7 days"],
    ["30d", "Last 30 days"],
  ];
  const filterRecentStudents = (windowKey) => {
    const now = Date.now();
    const days = windowKey === "24h" ? 1 : windowKey === "30d" ? 30 : 7;
    const threshold = now - days * 24 * 60 * 60 * 1000;
    return recentStudents.filter((student) => {
      const createdTime = new Date(student.created_at || student.createdAt || 0).getTime();
      return !Number.isNaN(createdTime) && createdTime >= threshold;
    });
  };
  const selectedRecentStudents = filterRecentStudents(recentStudentWindow);
  const recentStudentsCount = recentStudents.length || metrics.new_students_7d || 0;

  const handleBroadcastSubmit = async (event) => {
    event.preventDefault();
    const body = broadcastForm.body.trim();
    if (!body) {
      setBroadcastError("Write a broadcast message first.");
      return;
    }
    setBroadcastBusy(true);
    setBroadcastFeedback("");
    setBroadcastError("");
    try {
      const result = await onBroadcastMessage?.({
        target: "school_broadcast",
        subject: broadcastForm.subject.trim(),
        body,
      });
      setBroadcastFeedback(result?.message || "Broadcast sent to staff, students, and teachers.");
      setBroadcastForm({ subject: "", body: "" });
    } catch (actionError) {
      setBroadcastError(actionError.message || "Could not send broadcast.");
    } finally {
      setBroadcastBusy(false);
    }
  };

  return (
    <section className="screen-grid">
      <div className="screen-hero">
        <div className="screen-hero-title-row">
          <h2>Welcome back to {dashboardSchool.name}</h2>
          {complianceStatus && complianceStatus !== "approved" ? (
            <button
              type="button"
              className={`compliance-badge tone-${complianceStatus === "submitted" ? "pending" : "unverified"}`}
              onClick={() => onNavigate?.("/compliance")}
              title="Click to complete your school's compliance details"
            >
              <ShieldAlert size={13} className="compliance-badge-icon" />
              {complianceStatus === "submitted" ? "Pending Review" : "Unverified"}
              {complianceStatus !== "submitted" && typeof complianceDaysRemaining === "number" ? (
                <span className="compliance-badge-days">
                  &bull; {complianceDaysRemaining} day{complianceDaysRemaining === 1 ? "" : "s"} left
                </span>
              ) : null}
            </button>
          ) : null}
        </div>
        <p>{displayRole} - {userDisplayName(user)}. Live summary from your school data endpoints.</p>
      </div>

      {alerts.map((alert) => (
        <div
          key={alert.type}
          role="alert"
          style={{
            display: "flex",
            alignItems: "center",
            gap: 10,
            background: "#fef2f2",
            border: "1px solid #fecaca",
            color: "#b91c1c",
            borderRadius: 10,
            padding: "12px 16px",
            marginBottom: 16,
            fontSize: 13.5,
            fontWeight: 500,
          }}
        >
          <ShieldAlert size={18} style={{ flexShrink: 0 }} />
          <span>{alert.message}</span>
        </div>
      ))}

      <ScreenState loading={loading && !data} error={error} onRetry={onRetry} />

      {data ? (
        <>
          <OngoingMeetingsBanner meetings={data?.ongoing_meetings || []} />

          <div className="metric-grid">
            <MetricCard
              label="Active Students"
              value={metrics.active_students ?? 0}
              trend={`${metrics.new_students_7d ?? 0} new in last 7 days`}
            />
            <MetricCard
              label="Total Classes"
              value={metrics.classes ?? 0}
              trend={`${metrics.upcoming_exams ?? 0} upcoming exams`}
            />
            <MetricCard
              label="Pending Submissions"
              value={metrics.pending_submissions ?? 0}
              trend="Exam attempts awaiting submission"
            />
            <MetricCard
              label="Unread Notices"
              value={metrics.unread_notifications ?? 0}
              trend="Notifications still unread"
            />
          </div>

          <div className="panel-grid">
            <button
              type="button"
              className="metric-card tone-emerald dashboard-click-card"
              onClick={() => setRecentStudentsOpen(true)}
            >
              <div className="metric-card-head">
                <span className="metric-icon">
                  <DashboardIcon name="students" className="inline-icon" />
                </span>
                <p className="metric-label">Recently Registered Students</p>
              </div>
              <p className="metric-value">{recentStudentsCount}</p>
              <p className="metric-trend">Click to filter by registration date</p>
            </button>

            <article className="app-panel">
              <h3>Broadcast Message</h3>
              <form className="panel-form" onSubmit={handleBroadcastSubmit}>
                <div className="panel-form-grid">
                  <label className="panel-field">
                    Subject
                    <input
                      value={broadcastForm.subject}
                      onChange={(event) => setBroadcastForm((prev) => ({ ...prev, subject: event.target.value }))}
                      placeholder="Optional headline"
                    />
                  </label>
                  <label className="panel-field full">
                    Message
                    <textarea
                      value={broadcastForm.body}
                      onChange={(event) => setBroadcastForm((prev) => ({ ...prev, body: event.target.value }))}
                      placeholder="This will appear in the notification popup for staff, students, and teachers."
                      required
                    />
                  </label>
                </div>
                {broadcastError ? <p className="form-feedback error">{broadcastError}</p> : null}
                {broadcastFeedback ? <p className="form-feedback success">{broadcastFeedback}</p> : null}
                <div className="panel-form-actions">
                  <button type="submit" disabled={broadcastBusy || !onBroadcastMessage}>
                    {broadcastBusy ? <><Spinner /> Sending...</> : "Send Broadcast"}
                  </button>
                </div>
              </form>
            </article>

            <article className="app-panel admin-announcements-panel">
              <h3>Recent Announcements</h3>
              {announcements.length > 0 ? (
                <ul className="panel-list">
                  {announcements.map((item) => (
                    <li key={item.id}>
                      {item.title} ({formatDate(item.published_at)})
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="panel-empty">No announcements yet.</p>
              )}
            </article>
          </div>

          {recentStudentsOpen ? (
            <div className="notification-drawer-overlay" role="presentation" onClick={() => setRecentStudentsOpen(false)}>
              <aside className="notification-drawer" role="dialog" aria-modal="true" aria-label="Recently registered students" onClick={(event) => event.stopPropagation()}>
                <section className="screen-grid notification-popup-center">
                  <header className="notification-center-hero">
                    <div>
                      <p className="topbar-kicker">Student registrations</p>
                      <h2>Recently Registered Students</h2>
                    </div>
                    <button type="button" className="notification-close-button" onClick={() => setRecentStudentsOpen(false)}>
                      Close
                    </button>
                  </header>
                  <article className="app-panel">
                    <div className="segmented-control">
                      {recentStudentFilters.map(([key, label]) => (
                        <button key={key} type="button" className={recentStudentWindow === key ? "active" : ""} onClick={() => setRecentStudentWindow(key)}>
                          {label}
                        </button>
                      ))}
                    </div>
                    <p className="field-note">{selectedRecentStudents.length} student(s) found.</p>
                    {selectedRecentStudents.length > 0 ? (
                      <div className="person-list">
                        {selectedRecentStudents.map((student) => (
                          <div key={student.id} className="person-row">
                            <div className="person-details">
                              <p>{student.name}</p>
                              <span>
                                {student.student_id} - {student.class_name}
                              </span>
                            </div>
                            <small>{formatDate(student.created_at)}</small>
                          </div>
                        ))}
                      </div>
                    ) : (
                      <p className="panel-empty">No student registrations found for this period.</p>
                    )}
                  </article>
                </section>
              </aside>
            </div>
          ) : null}
        </>
      ) : null}
    </section>
  );
}

function HeatMetric({ label, value, suffix = "%", status = "watch", detail = "" }) {
  return (
    <article className={`heat-metric-card tone-${heatTone(status)}`}>
      <span>{label}</span>
      <strong>{value}{suffix}</strong>
      {detail ? <small>{detail}</small> : null}
    </article>
  );
}

function HeatBar({ label, value, status, meta = "", right = "" }) {
  const percent = clampPercent(value);
  return (
    <div className={`heat-bar-row tone-${heatTone(status)}`}>
      <div className="heat-bar-label">
        <strong>{label}</strong>
        {meta ? <small>{meta}</small> : null}
      </div>
      <div className="heat-bar-track" aria-hidden="true">
        <i style={{ width: `${percent}%` }} />
      </div>
      <b>{right || `${percent}%`}</b>
    </div>
  );
}

function MiniTrend({ rows = [] }) {
  const maxAmount = Math.max(...rows.map((item) => Number(item.amount || 0)), 1);
  return (
    <div className="heat-mini-trend" aria-label="Fee payment transaction trend">
      {rows.slice(-18).map((item, index) => {
        const height = Math.max(8, Math.round((Number(item.amount || 0) / maxAmount) * 100));
        return (
          <span
            key={`${item.date}-${index}`}
            className={String(item.status || "").toLowerCase().includes("success") ? "paid" : "pending"}
            style={{ height: `${height}%` }}
            title={`${item.date}: ${formatAnalyticsAmount(item.amount)}`}
          />
        );
      })}
    </div>
  );
}

function AdminPerformanceHeatmapScreen({ data = {}, loading, error, onRetry }) {
  if (loading || error) {
    return <ScreenState loading={loading} error={error} onRetry={onRetry} />;
  }

  const summary = data.summary || {};
  const weakSubjects = data.weak_subjects || [];
  const lowClasses = data.low_classes || [];
  const attendanceRows = data.attendance_decline || [];
  const feeTrends = data.fee_trends || {};
  const examStats = data.examination_statistics || {};
  const departments = data.departmental_performance || [];
  const generatedAt = data.generated_at
    ? new Date(data.generated_at).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" })
    : "Live";

  return (
    <section className="performance-heatmap-screen">
      <header className="performance-heatmap-hero">
        <div>
          <p className="topbar-kicker">Real-time analytics</p>
          <h1>School Data Analytics</h1>
          <p>Color-coded signals for academics, attendance, fees, examinations, and departments.</p>
        </div>
        <div className={`heat-risk-orb tone-${heatTone(summary.risk_status)}`}>
          <span>Risk</span>
          <strong>{Number(summary.risk_score || 0).toFixed(1)}%</strong>
          <small>Updated {generatedAt}</small>
        </div>
      </header>

      <div className="heat-metric-grid">
        <HeatMetric label="Weak Subjects" value={summary.weak_subjects ?? 0} suffix="" status={summary.weak_subjects > 0 ? "weak" : "strong"} detail={`${summary.score_entries ?? 0} score entries`} />
        <HeatMetric label="Low Classes" value={summary.low_classes ?? 0} suffix="" status={summary.low_classes > 0 ? "weak" : "strong"} detail={`${summary.students ?? 0} students tracked`} />
        <HeatMetric label="Attendance" value={Number(summary.attendance_current || 0).toFixed(1)} status={summary.attendance_current >= 70 ? "strong" : summary.attendance_current >= 50 ? "watch" : "weak"} detail="Current 14-day rate" />
        <HeatMetric label="Fee Collection" value={Number(summary.fee_collection_rate || 0).toFixed(1)} status={summary.fee_collection_rate >= 70 ? "strong" : summary.fee_collection_rate >= 50 ? "watch" : "weak"} detail="All active fee bills" />
        <HeatMetric label="Exam Average" value={Number(summary.exam_average || 0).toFixed(1)} status={summary.exam_average >= 70 ? "strong" : summary.exam_average >= 50 ? "watch" : "weak"} detail={`${summary.exam_completion ?? 0}% completion`} />
      </div>

      <div className="heatmap-layout">
        <article className="app-panel heat-panel">
          <div className="panel-head">
            <h3>Weak Subject Signals</h3>
            <small>Lowest averages across published result entries.</small>
          </div>
          <div className="heat-bar-list">
            {weakSubjects.length ? weakSubjects.map((item) => (
              <HeatBar
                key={`${item.name}-${item.code}`}
                label={item.name}
                value={item.average}
                status={item.status}
                meta={`${item.entries} entries • ${item.class_count} classes`}
              />
            )) : <p className="panel-empty">No subject scores are available yet.</p>}
          </div>
        </article>

        <article className="app-panel heat-panel">
          <div className="panel-head">
            <h3>Low-Performing Classes</h3>
            <small>Classes sorted by lowest academic average.</small>
          </div>
          <div className="heat-tile-grid">
            {lowClasses.length ? lowClasses.map((item) => (
              <div key={item.name} className={`heat-class-tile tone-${heatTone(item.status)}`}>
                <strong>{item.name}</strong>
                <span>{item.average}%</span>
                <small>{item.subject_count} subjects • {item.entries} entries</small>
              </div>
            )) : <p className="panel-empty">No class performance data yet.</p>}
          </div>
        </article>

        <article className="app-panel heat-panel">
          <div className="panel-head">
            <h3>Attendance Decline</h3>
            <small>Current 14 days compared with the previous 14 days.</small>
          </div>
          <div className="heat-bar-list">
            {attendanceRows.length ? attendanceRows.map((item) => (
              <HeatBar
                key={item.class_name}
                label={item.class_name}
                value={item.current_rate}
                status={item.status}
                meta={`${item.decline > 0 ? "-" : "+"}${Math.abs(Number(item.decline || 0)).toFixed(1)} pts vs previous`}
              />
            )) : <p className="panel-empty">No recent attendance records yet.</p>}
          </div>
        </article>

        <article className="app-panel heat-panel">
          <div className="panel-head">
            <h3>Fee Payment Trends</h3>
            <small>{formatAnalyticsAmount(feeTrends.paid)} collected of {formatAnalyticsAmount(feeTrends.expected)}.</small>
          </div>
          <MiniTrend rows={feeTrends.monthly_transactions || []} />
          <div className="heat-bar-list compact">
            {(feeTrends.class_trends || []).length ? feeTrends.class_trends.map((item) => (
              <HeatBar
                key={item.class_name}
                label={item.class_name}
                value={item.collection_rate}
                status={item.status}
                meta={`${formatAnalyticsAmount(item.paid)} paid`}
              />
            )) : <p className="panel-empty">No fee bills or payment transactions yet.</p>}
          </div>
        </article>

        <article className="app-panel heat-panel">
          <div className="panel-head">
            <h3>Examination Statistics</h3>
            <small>{examStats.attempts ?? 0} attempts this month.</small>
          </div>
          <div className="exam-stat-strip">
            <HeatMetric label="Completion" value={Number(examStats.completion_rate || 0).toFixed(1)} status={examStats.completion_rate >= 70 ? "strong" : "watch"} />
            <HeatMetric label="Average" value={Number(examStats.average || 0).toFixed(1)} status={examStats.average >= 70 ? "strong" : examStats.average >= 50 ? "watch" : "weak"} />
            <HeatMetric label="Auto-submit" value={Number(examStats.auto_submit_rate || 0).toFixed(1)} status={examStats.auto_submit_rate > 20 ? "weak" : examStats.auto_submit_rate > 5 ? "watch" : "strong"} />
          </div>
          <div className="heat-bar-list compact">
            {(examStats.subjects || []).map((item) => (
              <HeatBar key={item.name} label={item.name} value={item.average} status={item.status} meta={`${item.attempts} attempts`} />
            ))}
          </div>
        </article>

        <article className="app-panel heat-panel">
          <div className="panel-head">
            <h3>Departmental Performance</h3>
            <small>Subject clusters grouped for leadership review.</small>
          </div>
          <div className="department-heat-grid">
            {departments.length ? departments.map((item) => (
              <div key={item.name} className={`department-heat-card tone-${heatTone(item.status)}`}>
                <span>{item.name}</span>
                <strong>{item.average}%</strong>
                <small>{item.subject_count} subjects • {item.entries} scores</small>
              </div>
            )) : <p className="panel-empty">No departmental performance data yet.</p>}
          </div>
        </article>
      </div>
    </section>
  );
}

function invoiceNaira(value) {
  return `₦${Number(value || 0).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

const BILL_STATUS_LABELS = {
  draft: "Draft",
  published: "Published",
  sent: "Sent",
  viewed: "Viewed",
  partial: "Partially Paid",
  paid: "Paid",
  overdue: "Overdue",
  cancelled: "Cancelled",
};

function billStatusLabel(status) {
  return BILL_STATUS_LABELS[status] || status || "Draft";
}

const INVOICE_COLOR_PRESETS = [
  { label: "Teal", value: "#0f766e" },
  { label: "Navy", value: "#1e3a8a" },
  { label: "Emerald", value: "#16a34a" },
  { label: "Purple", value: "#7c3aed" },
  { label: "Crimson", value: "#b91c1c" },
  { label: "Amber", value: "#c2410c" },
];

function InvoiceDocument({ id, school, bill, student, parent, invoiceNumber, virtualAccount, amountPaid = 0, paymentStatus = "published", theme }) {
  const brand = resolveSchoolBrand(school);
  const docTheme = theme || resolveDocumentTheme(school);
  const items = bill.items?.length ? bill.items : [{ description: "", amount: "" }];
  const subtotal = items.reduce((sum, item) => sum + Number(item.amount || 0), 0);
  const discount = Number(bill.discount_amount || 0);
  const tax = Number(bill.tax_amount || 0);
  const total = Math.max(subtotal - discount + tax, 0);
  const paid = Number(amountPaid || 0);
  const balance = Math.max(total - paid, 0);
  const today = new Date().toISOString().slice(0, 10);
  const accentColor = bill.accent_color || docTheme.accent_color;
  const term = [bill.academic_year_name, bill.term_name].filter(Boolean).join(" ") || "-";

  return (
    <article id={id} className="official-document invoice-document" style={{ ...themeToCssVars(docTheme), "--invoice-accent": accentColor }}>
      <header className="invoice-doc-header">
        <div className="invoice-doc-brand">
          <div className="invoice-doc-logo">
            {brand.logo ? <img src={brand.logo} alt={`${brand.name} logo`} /> : <span>{brand.initials}</span>}
          </div>
          <div>
            <strong>{brand.name}</strong>
            {brand.address ? <span>{brand.address}</span> : null}
            {brand.phone ? <span>{brand.phone}</span> : null}
            {brand.email ? <span>{brand.email}</span> : null}
          </div>
        </div>
        <div className="invoice-doc-title-block">
          <h2>BILL / INVOICE</h2>
          <table className="invoice-doc-meta-table">
            <tbody>
              <tr><td>Bill No.</td><td>{invoiceNumber || "Preview"}</td></tr>
              <tr><td>Bill Date</td><td>{formatDate(today)}</td></tr>
              <tr><td>Due Date</td><td>{bill.due_date ? formatDate(bill.due_date) : "-"}</td></tr>
              <tr><td>Academic Term</td><td>{term}</td></tr>
            </tbody>
          </table>
        </div>
      </header>

      <section className="invoice-doc-cards">
        <div className="invoice-doc-card">
          <div className="invoice-doc-card-head">Billed To</div>
          <div className="invoice-doc-card-body">
            <div><label>Student Name</label><strong>{student?.name || "Sample Student"}</strong></div>
            <div><label>Student ID</label><strong>{student?.student_id || "-"}</strong></div>
            <div><label>Class</label><strong>{student?.class_name || "-"}</strong></div>
            <div><label>Parent/Guardian</label><strong>{parent?.name || student?.parent_name || "-"}</strong></div>
            <div><label>Phone</label><strong>{parent?.phone || "-"}</strong></div>
            <div><label>Email</label><strong>{parent?.email || "-"}</strong></div>
          </div>
        </div>
        <div className="invoice-doc-card summary">
          <div className="invoice-doc-card-head accent">Bill Summary</div>
          <div className="invoice-doc-card-body">
            <div className="invoice-doc-summary-total"><span>Total Payable</span><strong>{invoiceNaira(total)}</strong></div>
            <div className="row"><span>Total Amount</span><span>{invoiceNaira(total)}</span></div>
            <div className="row"><span>Amount Paid</span><span>{invoiceNaira(paid)}</span></div>
            <div className="row balance"><span>Balance Due</span><span>{invoiceNaira(balance)}</span></div>
          </div>
        </div>
      </section>

      <table className="document-table invoice-doc-items">
        <thead><tr><th>S/N</th><th>Description</th><th>Qty</th><th>Unit Price (₦)</th><th>Amount (₦)</th></tr></thead>
        <tbody>
          {items.map((item, idx) => (
            <tr key={idx}>
              <td>{idx + 1}</td>
              <td>{item.description || "Untitled item"}</td>
              <td>1</td>
              <td>{invoiceNaira(item.amount)}</td>
              <td>{invoiceNaira(item.amount)}</td>
            </tr>
          ))}
        </tbody>
        <tfoot>
          <tr className="invoice-doc-total-row">
            <td colSpan="4">Total Payable</td>
            <td>{invoiceNaira(total)}</td>
          </tr>
        </tfoot>
      </table>
      {(discount > 0 || tax > 0) ? (
        <div className="invoice-totals">
          <div className="row"><span>Subtotal</span><span>{invoiceNaira(subtotal)}</span></div>
          {discount > 0 ? <div className="row discount"><span>Discount</span><span>-{invoiceNaira(discount)}</span></div> : null}
          {tax > 0 ? <div className="row tax"><span>Tax</span><span>+{invoiceNaira(tax)}</span></div> : null}
        </div>
      ) : null}

      <section className="invoice-doc-cards">
        <div className="invoice-doc-panel">
          <div className="invoice-doc-panel-head">Payment Information</div>
          {virtualAccount?.number ? (
            <div className="invoice-doc-panel-body">
              <div><label>Parent/Guardian Name</label><strong>{parent?.name || "-"}</strong></div>
              <div><label>Bank Name</label><strong>{virtualAccount.bank}</strong></div>
              <div><label>Account Name</label><strong>{virtualAccount.name}</strong></div>
              <div><label>Virtual Account Number</label><strong className="invoice-account-number">{virtualAccount.number}</strong></div>
              <a className="invoice-doc-portal-link" href="https://schooldom.academy">Pay online via SchoolDom Parent Portal</a>
            </div>
          ) : (
            <div className="invoice-doc-panel-body muted">
              <p>Each parent's own SchoolDom virtual account (bank, account name, and number) appears here automatically once the invoice is sent.</p>
            </div>
          )}
        </div>
        <div className="invoice-doc-panel note">
          <div className="invoice-doc-panel-head">Please Note</div>
          <div className="invoice-doc-panel-body">
            <ul>
              {bill.due_date ? <li>Payment is due on or before {formatDate(bill.due_date)}.</li> : null}
              <li>Please include the Bill No. as payment reference.</li>
              {bill.payment_instructions ? <li>{bill.payment_instructions}</li> : null}
            </ul>
            <p className="invoice-doc-thanks">Thank you for your prompt payment.</p>
          </div>
        </div>
      </section>

      <footer className="invoice-doc-signoff">
        <div className="invoice-doc-signature">
          {brand.signature ? <img src={brand.signature} alt="Authorised signature" className="doc-signature-img" /> : <span className="invoice-doc-signature-blank" />}
          <span>Bursar / Authorised Signatory</span>
          <strong>{brand.name}</strong>
        </div>
      </footer>

      {bill.footer_note ? <p className="document-note">{bill.footer_note}</p> : null}
    </article>
  );
}

function BillDesignerModal({ bill, school, classOptions, onClose, onSave, onPublish, defaultTitle = "", activeTermLabel = "" }) {
  const isEdit = Boolean(bill?.id);
  const isPublished = bill?.status === "published";
  // A new bill starts titled with the active term ("First Term 2026/2027").
  // It is only a starting point: once the admin types in the field it is
  // theirs, and the term arriving late (it is fetched) never overwrites it.
  const titleTouched = useRef(false);
  const [form, setForm] = useState({
    title: bill?.title || (isEdit ? "" : defaultTitle),
    class_ids: (bill?.classes || []).map(String),
    due_date: bill?.due_date || "",
    discount_amount: bill?.discount_amount || "0",
    tax_amount: bill?.tax_amount || "0",
    payment_instructions: bill?.payment_instructions || "",
    footer_note: bill?.footer_note || "",
    accent_color: bill?.accent_color || "#0f766e",
  });
  const [items, setItems] = useState(
    bill?.items?.length ? bill.items.map((item) => ({ description: item.description, amount: item.amount })) : [{ description: "", amount: "" }]
  );
  const [saving, setSaving] = useState("");
  const [error, setError] = useState("");
  const [savedBillId, setSavedBillId] = useState(bill?.id || "");

  useEffect(() => {
    if (isEdit || titleTouched.current || !defaultTitle) return;
    setForm((current) => (current.title ? current : { ...current, title: defaultTitle }));
  }, [defaultTitle, isEdit]);

  const previewBill = {
    title: form.title,
    due_date: form.due_date,
    discount_amount: form.discount_amount,
    tax_amount: form.tax_amount,
    payment_instructions: form.payment_instructions,
    footer_note: form.footer_note,
    accent_color: form.accent_color,
    academic_year_name: bill?.academic_year_name,
    term_name: bill?.term_name,
    items,
  };

  const updateItem = (index, field, value) => {
    setItems((current) => current.map((item, i) => (i === index ? { ...item, [field]: value } : item)));
  };
  const addItem = () => setItems((current) => [...current, { description: "", amount: "" }]);
  const removeItem = (index) => setItems((current) => current.filter((_, i) => i !== index));

  const validItems = () => items.filter((item) => item.description.trim() && Number(item.amount) > 0);

  const buildPayload = () => ({
    id: savedBillId || undefined,
    title: form.title.trim(),
    class_ids: form.class_ids,
    due_date: form.due_date || null,
    discount_amount: form.discount_amount || "0",
    tax_amount: form.tax_amount || "0",
    accent_color: form.accent_color,
    payment_instructions: form.payment_instructions,
    footer_note: form.footer_note,
    items: validItems(),
  });

  const validate = () => {
    if (!form.title.trim()) return "Give this bill a title.";
    if (!form.class_ids.length) return "Select at least one class.";
    if (!validItems().length) return "Add at least one fee item with a description and amount.";
    return "";
  };

  const handleSaveDraft = async () => {
    const validationError = validate();
    if (validationError) { setError(validationError); return; }
    setError("");
    setSaving("draft");
    try {
      const result = await onSave(buildPayload());
      if (result?.bill?.id) setSavedBillId(result.bill.id);
      onClose(true);
    } catch (err) {
      setError(err.message || "Could not save bill.");
    } finally {
      setSaving("");
    }
  };

  const handlePublish = async () => {
    const validationError = validate();
    if (validationError) { setError(validationError); return; }
    setError("");
    setSaving("publish");
    try {
      const result = await onSave(buildPayload());
      const id = result?.bill?.id || savedBillId;
      if (id) await onPublish(id);
      onClose(true);
    } catch (err) {
      setError(err.message || "Could not publish bill.");
    } finally {
      setSaving("");
    }
  };

  return createPortal(
    <div className="cfm-overlay" onClick={(e) => { if (e.target === e.currentTarget) onClose(false); }}>
      <div className="bill-designer-card" role="dialog" aria-modal="true" aria-labelledby="bill-designer-title">
        <div className="edit-modal-head">
          <div>
            <h3 id="bill-designer-title">{isEdit ? "Edit Bill" : "Generate Bill"}</h3>
            <p className="panel-sub">Design a tuition invoice, preview it, then publish to generate one per student.</p>
          </div>
          <button type="button" className="edit-modal-close" onClick={() => onClose(false)} aria-label="Close"><X size={16} /></button>
        </div>

        <div className="bill-designer-layout">
          <div className="bill-designer-form">
            <label className="panel-field full">
              Bill title
              <input value={form.title} onChange={(e) => { titleTouched.current = true; setForm((c) => ({ ...c, title: e.target.value })); }} placeholder="e.g. First Term School Fees" disabled={isPublished} />
            </label>
            <label className="panel-field">
              Term
              <select value="current" disabled>
                <option value="current">{isEdit ? (bill?.term_name || "—") : (activeTermLabel || "Current term")}</option>
              </select>
              <small className="field-note">
                {isEdit ? "A bill's term is fixed once created." : "Bills always charge the current term - switch terms in Settings first if this is wrong."}
              </small>
            </label>
            <label className="panel-field full">
              Classes
              <MultiSelectBox
                options={classOptions.map((item) => ({ id: item.id || item.value || item.school_class || item.name, label: item.label || item.name || item.class_label || item.value }))}
                selected={form.class_ids}
                onChange={(ids) => setForm((c) => ({ ...c, class_ids: ids }))}
                labelForOption={(opt) => opt.label}
              />
            </label>
            <label className="panel-field">
              Due date (optional)
              <input type="date" value={form.due_date || ""} onChange={(e) => setForm((c) => ({ ...c, due_date: e.target.value }))} />
            </label>
            <label className="panel-field">
              Discount (optional)
              <input type="number" min="0" step="0.01" value={form.discount_amount} onChange={(e) => setForm((c) => ({ ...c, discount_amount: e.target.value }))} disabled={isPublished} />
            </label>
            <label className="panel-field">
              Tax (optional)
              <input type="number" min="0" step="0.01" value={form.tax_amount} onChange={(e) => setForm((c) => ({ ...c, tax_amount: e.target.value }))} disabled={isPublished} />
            </label>

            <label className="panel-field full">
              Template color
              <div className="invoice-color-picker">
                {INVOICE_COLOR_PRESETS.map((preset) => (
                  <button
                    key={preset.value}
                    type="button"
                    className={`invoice-color-swatch ${form.accent_color === preset.value ? "active" : ""}`}
                    style={{ "--swatch": preset.value }}
                    title={preset.label}
                    aria-label={preset.label}
                    onClick={() => setForm((c) => ({ ...c, accent_color: preset.value }))}
                  />
                ))}
                <label className="invoice-color-custom" title="Custom brand color">
                  <input
                    type="color"
                    value={form.accent_color}
                    onChange={(e) => setForm((c) => ({ ...c, accent_color: e.target.value }))}
                  />
                  Custom
                </label>
              </div>
            </label>

            <div className="bill-designer-items">
              <div className="panel-head"><h4>Description of Charges</h4></div>
              {isPublished ? (
                <p className="panel-sub">
                  This bill is published — saving will update every unpaid invoice immediately. Students who already paid in full are left untouched.
                </p>
              ) : null}
              {items.map((item, index) => (
                <div className="bill-designer-item-row" key={index}>
                  <input value={item.description} onChange={(e) => updateItem(index, "description", e.target.value)} placeholder="e.g. Tuition Fee" />
                  <input type="number" min="0" step="0.01" value={item.amount} onChange={(e) => updateItem(index, "amount", e.target.value)} placeholder="0.00" />
                  {items.length > 1 ? (
                    <button type="button" className="table-action danger" onClick={() => removeItem(index)}>Remove</button>
                  ) : null}
                </div>
              ))}
              <button type="button" className="btn-secondary" onClick={addItem}>+ Add fee item</button>
            </div>

            <label className="panel-field full">
              Payment instructions (optional)
              <textarea rows="2" value={form.payment_instructions} onChange={(e) => setForm((c) => ({ ...c, payment_instructions: e.target.value }))} placeholder="e.g. Pay via the account number shown below before the due date." />
            </label>
            <label className="panel-field full">
              Footer note (optional)
              <textarea rows="2" value={form.footer_note} onChange={(e) => setForm((c) => ({ ...c, footer_note: e.target.value }))} placeholder="e.g. Contact the bursary for any billing questions." />
            </label>

            {error ? <p className="form-feedback error">{error}</p> : null}

            <div className="panel-form-actions">
              <button type="button" onClick={handleSaveDraft} disabled={Boolean(saving)}>
                {saving === "draft" ? <><Spinner /> Saving...</> : isEdit ? "Save changes" : "Save as draft"}
              </button>
              <button type="button" className="btn-primary" onClick={handlePublish} disabled={Boolean(saving)}>
                {saving === "publish" ? <><Spinner /> Publishing...</> : isPublished ? "Regenerate invoices" : "Publish bill"}
              </button>
            </div>
          </div>

          <div className="bill-designer-preview">
            <p className="panel-sub">Live preview</p>
            <InvoiceDocument id="bill-designer-preview-doc" school={school} bill={previewBill} paymentStatus={bill?.status || "draft"} />
          </div>
        </div>
      </div>
    </div>,
    document.body
  );
}

function BillSendPanel({ bill, classOptions, onLoadRecipients, onSend, onClose }) {
  const billClassIds = (bill.classes || []).map(String);
  const [scope, setScope] = useState("class");
  const [classId, setClassId] = useState(billClassIds[0] || "");
  const [parents, setParents] = useState([]);
  const [selectedIds, setSelectedIds] = useState(new Set());
  const [loading, setLoading] = useState(true);
  const [channels, setChannels] = useState({ sms: true, email: false });
  const [sending, setSending] = useState(false);
  const [result, setResult] = useState(null);
  const [error, setError] = useState("");

  useEffect(() => {
    let active = true;
    setLoading(true);
    onLoadRecipients(bill.id)
      .then((list) => { if (active) setParents(list || []); })
      .catch(() => { if (active) setParents([]); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [bill.id, onLoadRecipients]);

  const toggleParent = (id) => {
    setSelectedIds((current) => {
      const next = new Set(current);
      if (next.has(id)) next.delete(id); else next.add(id);
      return next;
    });
  };

  const selectAll = () => setSelectedIds(new Set(parents.filter((p) => p.phone || p.email).map((p) => p.user_id)));

  const handleSend = async () => {
    setError("");
    const activeChannels = Object.entries(channels).filter(([, on]) => on).map(([key]) => key);
    if (!activeChannels.length) { setError("Select at least one channel."); return; }
    if (scope === "selected" && !selectedIds.size) { setError("Select at least one parent."); return; }
    setSending(true);
    try {
      const payload = scope === "class"
        ? { scope: "class", class_id: classId, channels: activeChannels }
        : { scope: "selected", parent_ids: Array.from(selectedIds), channels: activeChannels };
      const res = await onSend(bill.id, payload);
      setResult(res);
    } catch (err) {
      setError(err.message || "Could not send bill.");
    } finally {
      setSending(false);
    }
  };

  return createPortal(
    <div className="cfm-overlay" onClick={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="bill-send-card" role="dialog" aria-modal="true" aria-labelledby="bill-send-title">
        <div className="edit-modal-head">
          <div>
            <h3 id="bill-send-title">Send &quot;{bill.title}&quot;</h3>
            <p className="panel-sub">Each parent receives a personalized invoice with their own virtual account number.</p>
          </div>
          <button type="button" className="edit-modal-close" onClick={onClose} aria-label="Close"><X size={16} /></button>
        </div>

        <div className="bill-send-scope">
          <label><input type="radio" checked={scope === "class"} onChange={() => setScope("class")} /> Send to all parents in a class</label>
          <label><input type="radio" checked={scope === "selected"} onChange={() => setScope("selected")} /> Send to selected parents</label>
        </div>

        {scope === "class" ? (
          <label className="panel-field full">
            Class
            <select value={classId} onChange={(e) => setClassId(e.target.value)}>
              {billClassIds.map((id) => {
                const match = classOptions.find((c) => String(c.id || c.value) === id);
                return <option key={id} value={id}>{match?.label || match?.name || id}</option>;
              })}
            </select>
          </label>
        ) : (
          <div className="bill-send-parent-list">
            <div className="table-actions-inline"><button type="button" className="table-action" onClick={selectAll}>Select all</button></div>
            {loading ? <p className="panel-empty">Loading parents...</p> : parents.length ? parents.map((parent) => (
              <label key={parent.user_id} className={`bill-send-parent-row ${!parent.phone && !parent.email ? "disabled" : ""}`}>
                <input
                  type="checkbox"
                  checked={selectedIds.has(parent.user_id)}
                  onChange={() => toggleParent(parent.user_id)}
                  disabled={!parent.phone && !parent.email}
                />
                <span>{parent.name}<small>{(parent.children || []).map((c) => c.name).join(", ")}</small></span>
                <small>{parent.has_virtual_account ? "Has account" : "Will auto-provision"}</small>
              </label>
            )) : <p className="panel-empty">No parents found for this bill's classes.</p>}
          </div>
        )}

        <div className="panel-field-row">
          <label><input type="checkbox" checked={channels.sms} onChange={(e) => setChannels((c) => ({ ...c, sms: e.target.checked }))} /> SMS link</label>
          <label><input type="checkbox" checked={channels.email} onChange={(e) => setChannels((c) => ({ ...c, email: e.target.checked }))} /> Email</label>
        </div>

        {error ? <p className="form-feedback error">{error}</p> : null}
        {result ? (
          <p className="form-feedback success">
            Sent {result.sent}, failed {result.failed}, skipped {result.skipped}
            {result.provisioned ? `, auto-provisioned ${result.provisioned} account(s)` : ""}.
          </p>
        ) : null}

        <div className="panel-form-actions">
          <button type="button" onClick={handleSend} disabled={sending}>{sending ? <><Spinner /> Sending...</> : "Send"}</button>
          <button type="button" className="btn-secondary" onClick={onClose}>Close</button>
        </div>
      </div>
    </div>,
    document.body
  );
}

/* The Finance page splits into three: what the school's money looks like, what
   the admin can do about it, and what has already happened. An action and its
   own history are deliberately kept in separate sections - an admin looking for
   a form should never have to scroll past a hundred-row table to reach it. */
const FINANCE_SECTIONS = [
  { key: "overview", label: "Overview" },
  { key: "actions", label: "Actions" },
  { key: "records", label: "Records" },
];

/* Each record type names the action that produces it, so the two halves stay
   findable from each other without being interleaved on screen. */
const FINANCE_RECORD_TABS = [
  { key: "cash-payments", label: "Payments", action: "cash-payment" },
  { key: "dva-payments", label: "DVA" },
  { key: "student-payments", label: "Student Payments" },
  { key: "student-fees", label: "Student Fees" },
  { key: "class-fees", label: "Fee Schedule", action: "generate-bill" },
  { key: "recurring-billing", label: "Recurring Billing", action: "recurring-plan" },
  { key: "transactions", label: "Transactions" },
  { key: "token-activity", label: "Token Activity", action: "assign-tokens" },
  { key: "token-purchases", label: "Token Purchases", action: "buy-tokens" },
  { key: "virtual-accounts", label: "Virtual Accounts", action: "virtual-accounts" },
  { key: "ledger", label: "Ledger Log" },
];

const FINANCE_ACTION_LABELS = {
  "cash-payment": "Record Payment",
  "generate-bill": "Generate Bill",
  "recurring-plan": "Create Recurring Bill",
  "one-time-charge": "Create One-Time Bill",
  "assign-tokens": "Assign Tokens",
  "buy-tokens": "Buy Tokens",
  "virtual-accounts": "Provision Virtual Accounts",
  "settlement-account": "Settlement Bank Account",
};

/* Matches finance.services.RECORDABLE_PAYMENT_METHODS on the backend - the
   only methods the Record Payment form can log in person. */
const RECORDABLE_PAYMENT_METHODS = [
  { value: "cash", label: "Cash" },
  { value: "bank_transfer", label: "Bank Transfer" },
  { value: "pos", label: "POS" },
];
const PAYMENT_METHOD_LABELS = {
  cash: "Cash payment",
  bank_transfer: "Bank transfer payment",
  pos: "POS payment",
};

const formatFinanceHistoryDate = (receivedOn, fallback) => {
  if (/^\d{4}-\d{2}-\d{2}$/.test(String(receivedOn || ""))) {
    const date = new Date(`${receivedOn}T00:00:00`);
    if (!Number.isNaN(date.getTime())) {
      return date.toLocaleDateString([], { year: "numeric", month: "short", day: "numeric" });
    }
  }
  return formatDate(fallback || receivedOn);
};

/* An action stays collapsed until asked for. Several of these forms are long,
   and open-by-default is what made the page feel endless. */
function FinanceActionCard({ id, title, description, icon, open, onToggle, children }) {
  return (
    <article className={`finance-action-card${open ? " is-open" : ""}`}>
      <button
        type="button"
        className="finance-action-head"
        onClick={() => onToggle(open ? "" : id)}
        aria-expanded={open}
        aria-controls={`finance-action-body-${id}`}
      >
        <span className="finance-action-icon" aria-hidden="true">
          <DashboardIcon name={icon} className="inline-icon" />
        </span>
        <span className="finance-action-text">
          <strong>{title}</strong>
          <small>{description}</small>
        </span>
        <ChevronDown size={18} className="finance-action-chevron" aria-hidden="true" />
      </button>
      <div className="finance-action-body" id={`finance-action-body-${id}`} hidden={!open}>
        {children}
      </div>
    </article>
  );
}

const LIVE_FEED_POLL_MS = 30000;
const LIVE_FEED_ROWS = 8;

/* Money arriving in near-real time, on the Overview where an admin is already
   looking. Polls the finance endpoint silently, and only while this is the
   visible section and the browser tab is in front - a background tab hammering
   the server every 30s for a panel nobody is reading is pure waste. */
function LiveTransactionFeed({ transactions, onRefresh, onViewAll, formatAmount, active }) {
  const [lastUpdated, setLastUpdated] = useState(null);
  const [refreshing, setRefreshing] = useState(false);
  const seenIds = useRef(null);
  const inFlight = useRef(false);
  const [newIds, setNewIds] = useState(() => new Set());

  const rows = (transactions || []).slice(0, LIVE_FEED_ROWS);

  const refresh = useCallback(async () => {
    if (!onRefresh || inFlight.current) return;
    inFlight.current = true;
    setRefreshing(true);
    try {
      await onRefresh();
      setLastUpdated(new Date());
    } catch {
      // A missed poll is not worth surfacing - the next tick retries, and the
      // rows already on screen stay valid.
    } finally {
      inFlight.current = false;
      setRefreshing(false);
    }
  }, [onRefresh]);

  // The refresh callback gets a new identity after every load (it closes over
  // the screen cache), so the interval reads it through a ref. Depending on it
  // directly would tear the timer down and rebuild it on each tick.
  const refreshRef = useRef(refresh);
  useEffect(() => { refreshRef.current = refresh; }, [refresh]);

  const canPoll = active && Boolean(onRefresh);
  useEffect(() => {
    if (!canPoll) return undefined;
    const timer = setInterval(() => {
      if (typeof document !== "undefined" && document.hidden) return;
      refreshRef.current?.();
    }, LIVE_FEED_POLL_MS);
    return () => clearInterval(timer);
  }, [canPoll]);

  // Flag arrivals so they can announce themselves, but never on the first
  // render - everything is "new" then, and flashing the whole list is noise.
  useEffect(() => {
    const ids = rows.map((row) => row.id || row.reference).filter(Boolean);
    if (seenIds.current === null) {
      seenIds.current = new Set(ids);
      return;
    }
    const arrivals = ids.filter((id) => !seenIds.current.has(id));
    seenIds.current = new Set(ids);
    if (arrivals.length) {
      setNewIds(new Set(arrivals));
      const timer = setTimeout(() => setNewIds(new Set()), 6000);
      return () => clearTimeout(timer);
    }
    return undefined;
  }, [transactions]); // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <article className="app-panel live-feed-panel">
      <div className="panel-head">
        <h3>
          <span className={`live-dot${active ? " is-live" : ""}`} aria-hidden="true" />
          Live Transaction History
        </h3>
        <small>
          {refreshing
            ? "Refreshing..."
            : lastUpdated
            ? `Updated ${lastUpdated.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" })}`
            : "Updates every 30 seconds"}
        </small>
      </div>
      <div className="live-feed-list">
        {rows.length ? rows.map((item) => {
          const id = item.id || item.reference;
          return (
            <div key={id || item.description} className={`live-feed-row${newIds.has(id) ? " is-new" : ""}`}>
              <div className="live-feed-main">
                <strong>{item.narration || item.description || item.tx_type || item.type || item.reference || "School finance transaction"}</strong>
                <small>{formatFinanceHistoryDate(item.received_on, item.created_at || item.date)}{item.reference ? ` · ${item.reference}` : ""}</small>
              </div>
              <div className="live-feed-meta">
                <span className={`finance-status status-${item.status || "pending"}`}>{item.status || "pending"}</span>
                <strong>{formatAmount(item.amount || item.value)}</strong>
              </div>
            </div>
          );
        }) : <p className="panel-empty">No transactions yet.</p>}
      </div>
      {/* Same btn-secondary as every View More, but this one navigates to the
          Transactions record instead of opening a popup - the feed is a glance
          at the newest rows, not a second window onto the same history. */}
      <div className="live-feed-actions">
        <button type="button" className="btn-secondary" onClick={refresh} disabled={refreshing || !onRefresh}>
          {refreshing ? <><Spinner size={12} /> Refreshing...</> : "Refresh now"}
        </button>
        <button type="button" className="btn-secondary" onClick={onViewAll}>View all transactions</button>
      </div>
    </article>
  );
}

const RECEIPT_CHANNEL_LABELS = {
  sent: "Sent",
  failed: "Failed",
  pending: "Pending",
  skipped: "No contact",
};

/* Whether the parent actually got their receipt, per channel. Receipts go out
   automatically on every recorded payment, so this column exists to answer the
   one question the admin still has afterwards: did it arrive? */
function ReceiptDeliveryCell({ payment, onResend, busy = false, disabled = false }) {
  // `busy` is only for THIS payment's own send (its spinner). `disabled` is for
  // every other row while some other action is running: it greys the button
  // out without pretending that row is sending. (They used to be one flag, so
  // clicking Resend on one payment showed "Sending..." on all of them.)
  const overall = payment.receipt_notification_status || "pending";
  const sms = payment.receipt_sms_status || "pending";
  const email = payment.receipt_email_status || "pending";
  // Offered whenever a channel hasn't delivered - including one skipped for a
  // missing phone or email, which is exactly the case an admin fixes on the
  // student record and then wants to retry. Already-delivered channels are
  // skipped server-side, so pressing this can't double-notify.
  const canResend = Boolean(onResend) && payment.student && (sms !== "sent" || email !== "sent");

  return (
    <div className="receipt-delivery">
      <span className={`finance-status status-${overall}`}>
        {overall === "sent" ? "Receipt sent" : RECEIPT_CHANNEL_LABELS[overall] || overall}
      </span>
      <small className="receipt-delivery-channels">
        SMS: {RECEIPT_CHANNEL_LABELS[sms] || sms} &middot; Email: {RECEIPT_CHANNEL_LABELS[email] || email}
      </small>
      {payment.receipt_notification_error ? (
        <small className="receipt-delivery-error" title={payment.receipt_notification_error}>
          {payment.receipt_notification_error}
        </small>
      ) : null}
      {payment.receipt_link_url ? (
        <a className="receipt-delivery-link" href={payment.receipt_link_url} target="_blank" rel="noreferrer">
          View receipt
        </a>
      ) : null}
      {canResend ? (
        <button type="button" className="table-action" onClick={() => onResend(payment)} disabled={busy || disabled}>
          {busy ? <><Spinner size={12} /> Sending...</> : "Resend"}
        </button>
      ) : null}
    </div>
  );
}

function ReceiptChannelPreview({ label, channel, children }) {
  const willSend = Boolean(channel.will_send);
  const delivered = channel.status === "sent";
  return (
    <section className={`receipt-preview-channel${willSend ? "" : " is-inactive"}`}>
      <header>
        <strong>{label}</strong>
        <span className={`finance-status status-${willSend ? "pending" : delivered ? "sent" : "skipped"}`}>
          {willSend ? "Will be sent" : delivered ? "Already delivered" : "Can't be sent"}
        </span>
      </header>
      <p className="receipt-preview-to">To: <strong>{channel.to || "-"}</strong></p>
      {!willSend && channel.reason ? (
        <p className={`receipt-preview-note${delivered ? " is-info" : ""}`}>{channel.reason}</p>
      ) : null}
      {children}
    </section>
  );
}

/* Opens when an admin clicks Resend: the actual SMS and email that would go
   out, so nothing is sent blind. The preview comes from a read-only endpoint
   (it sends nothing and creates no receipt link); "Send now" is what sends. */
function ReceiptPreviewDialog({ state, sending, onSend, onClose }) {
  // Keep the last content on screen while the dialog animates closed.
  const lastState = useRef(null);
  if (state) lastState.current = state;
  const shown = state || lastState.current;
  const preview = shown?.data;
  const summary = shown?.summary;
  const nothingToSend = Boolean(preview) && !preview.sms.will_send && !preview.email.will_send;

  return (
    <Popup
      open={Boolean(state)}
      onClose={sending ? () => {} : onClose}
      closeOnBackdrop={!sending}
      labelledBy="receipt-preview-title"
      extraCardClassName="receipt-preview-card"
    >
      <div className="edit-modal-head">
        <div>
          <h3 id="receipt-preview-title">Resend receipt</h3>
          <p className="panel-sub">
            {summary
              ? `${summary.student_name} - ${summary.reference} - ${NAIRA_SYMBOL}${Number(summary.amount || 0).toLocaleString()}`
              : "Review the message before it is sent."}
          </p>
        </div>
        <button type="button" className="edit-modal-close" onClick={onClose} disabled={sending} aria-label="Close">
          <X size={16} />
        </button>
      </div>

      {shown?.loading ? (
        <p className="panel-empty"><Spinner size={12} /> Preparing the message...</p>
      ) : shown?.error ? (
        <p className="form-feedback error">{shown.error}</p>
      ) : preview ? (
        <div className="receipt-preview">
          <ReceiptChannelPreview label="SMS" channel={preview.sms}>
            <div className="receipt-preview-message" aria-label="SMS text">{preview.sms.message}</div>
            <small className="receipt-preview-count">
              {preview.sms.characters} / {preview.sms.character_limit} characters
            </small>
          </ReceiptChannelPreview>

          <ReceiptChannelPreview label="Email" channel={preview.email}>
            <p className="receipt-preview-subject"><span>Subject</span>{preview.email.subject}</p>
            <div className="receipt-preview-message" aria-label="Email text">{preview.email.body}</div>
            <small className="receipt-preview-count">The full receipt is attached to the email.</small>
          </ReceiptChannelPreview>

          {preview.link_pending ? (
            <p className="receipt-preview-note">
              The receipt link shown here is a placeholder - the real one is created when the message is sent.
            </p>
          ) : null}
          {nothingToSend ? (
            <p className="form-feedback">
              There is nothing to send: every channel has either delivered already or has no phone number or email on file.
              Add the parent's contact on the student's record, then try again.
            </p>
          ) : null}
        </div>
      ) : null}

      <div className="panel-form-actions">
        <button type="button" onClick={onClose} disabled={sending}>Cancel</button>
        {preview && !nothingToSend ? (
          <button type="button" className="primary" onClick={onSend} disabled={sending}>
            {sending ? <><Spinner size={12} /> Sending...</> : "Send now"}
          </button>
        ) : null}
      </div>
    </Popup>
  );
}

function AdminFinanceScreen({
  data,
  school,
  loading,
  error,
  onRetry,
  onWithdraw,
  onClassFeeSave,
  onClassFeeDelete,
  onBillsLoad,
  onBillSave,
  onBillPublish,
  onBillDuplicate,
  onBillDelete,
  onBillRecipientsLoad,
  onBillSend,
  onRecurringPlansLoad,
  onRecurringPlanSave,
  onRecurringPlanDelete,
  onRecurringPlanEnroll,
  onOneTimeChargesLoad,
  onOneTimeChargeSave,
  onOneTimeChargeDelete,
  onOneTimeChargeApply,
  onStudentFeeSave,
  onApplyWalletCredit,
  onPaymentAccountSave,
  onPaystackSubaccountSetup,
  onRequestSubaccountOtp,
  onPurchaseCredits,
  onVerifyCredits,
  onAssignCredits,
  onCreditSettings,
  onRunAutoCredits,
  onIncludeCredit,
  onBankPaymentsIngest,
  onCashPaymentRecord,
  onPaymentReceiptPreview,
  onPaymentReceiptResend,
  onLiveRefresh,
  statementState,
  onStatementStateChange,
  session,
}) {
  const finance = data?.finance_overview || data || {};
  const schoolBrand = resolveSchoolBrand(finance?.school, data?.school, school, finance?.tenant, data?.tenant);
  const documentTheme = resolveDocumentTheme(finance?.school, data?.school, school);
  const groupLabels = academicGroupLabels(schoolBrand);
  // Generate Bill (a shared school-wide due date) is the K-12 billing model;
  // Non-K12 bills each student off their own enrollment anniversary instead
  // (Recurring Bill), so Generate Bill is K-12-only and Recurring Bill is
  // Non-K12-only. One-Time Bill fits both and stays available to everyone.
  // Existing records of either kind stay visible in Finance Records either
  // way - this only hides the action to create a new one.
  const isNonK12School = schoolBrand.school_type === "non_k12";
  const adminWallet = finance?.admin_wallet || {};
  const classFees = finance?.class_fee_rows || [];
  const studentFeeRows = finance?.student_fee_rows || [];
  const classOptions = finance?.class_options || [];
  const billTermOptions = finance?.term_options || [];
  // What a new bill is titled by default: the active term, e.g. "First Term 2026/2027".
  const { term: activeTerm, year: activeYear } = useCurrentTerm(session);
  const defaultBillTitle = activeTerm?.name ? [activeTerm.name, activeYear?.name].filter(Boolean).join(" ") : "";
  const paymentRows = finance?.student_payment_rows || [];
  const [paymentClassFilter, setPaymentClassFilter] = useState("");
  const filteredPaymentRows = useMemo(() => {
    if (!paymentClassFilter) return paymentRows;
    return paymentRows.filter((row) => String(row.school_class || "") === paymentClassFilter);
  }, [paymentRows, paymentClassFilter]);
  const creditPool = finance?.activation_credit_pool || {};
  const creditSummary = finance?.activation_credit_summary || {};
  const creditRows = finance?.activation_credit_rows || [];
  const creditPurchaseHistory = finance?.activation_credit_purchase_history || [];
  const bankPaymentRows = finance?.bank_payment_rows || [];
  // Payments logged in person via the Record Payment form (cash, bank
  // transfer, or POS) - distinct from a bank transfer auto-matched by
  // webhook, which never carries recorded_by even though it can share the
  // same "bank_transfer" payment_method label.
  const cashPaymentRows = bankPaymentRows.filter((payment) => payment.recorded_by);
  const transactionHistory = finance?.transaction_history || [];
  // A parent's own dedicated virtual account (Paystack DVA) settles straight
  // into their children's fees as a Transaction, not a BankPayment - it never
  // appears in cashPaymentRows above. finance.services.process_virtual_account_payment
  // tags every one of these with reference=generate_reference("DVA") (a "DVA"
  // prefix is never produced by any other payment path, e.g. "SPL" for a
  // regular checkout split payment), so that prefix is what tells them apart
  // here from everything else already mixed into transaction_history.
  const dvaPaymentRows = transactionHistory.filter((item) => String(item.reference || "").startsWith("DVA"));
  const [ledgerTermId, setLedgerTermId] = useState("");
  const [ledgerTermRows, setLedgerTermRows] = useState(null);
  const [ledgerTermOptions, setLedgerTermOptions] = useState([]);
  const [ledgerTermLoading, setLedgerTermLoading] = useState(false);
  const { term: ledgerActiveTerm } = useCurrentTerm(session);

  useEffect(() => {
    let cancelled = false;
    requestJson(session, "GET", "/api/app/terms/past-summary/")
      .then((result) => { if (!cancelled) setLedgerTermOptions(result?.past_terms || []); })
      .catch(() => { if (!cancelled) setLedgerTermOptions([]); });
    return () => { cancelled = true; };
  }, [session]);

  const handleLedgerTermChange = (value) => {
    setLedgerTermId(value);
    if (!value) {
      setLedgerTermRows(null);
      return;
    }
    setLedgerTermLoading(true);
    requestJson(session, "GET", `/api/finance/admin/finance-ledger/?term_id=${encodeURIComponent(value)}`)
      .then((result) => setLedgerTermRows(result?.logs || []))
      .catch(() => setLedgerTermRows([]))
      .finally(() => setLedgerTermLoading(false));
  };

  const financeLedgerRows = ledgerTermRows !== null ? ledgerTermRows : (finance?.finance_ledger_logs || []);
  const [withdrawForm, setWithdrawForm] = useState({
    amount: "",
    account_number: "",
    bank_name: "",
    account_name: "",
  });
  const [paymentAccountForm, setPaymentAccountForm] = useState({
    bank_account_name: "",
    bank_account_number: "",
    bank_name: "",
  });
  const [classFeeForm, setClassFeeForm] = useState({
    school_class: "",
    title: "",
    amount: "",
    due_date: "",
  });
  const [editingClassFeeId, setEditingClassFeeId] = useState("");
  const [bills, setBills] = useState([]);
  const [billsLoading, setBillsLoading] = useState(false);
  const [billsError, setBillsError] = useState("");
  const [billFilters, setBillFilters] = useState({ status: "", class_id: "", title: "", payment_status: "", term_id: "" });
  const [showBillDesigner, setShowBillDesigner] = useState(false);
  const [editingBill, setEditingBill] = useState(null);
  const [sendingBill, setSendingBill] = useState(null);
  const [billActionBusyId, setBillActionBusyId] = useState("");
  const [recurringPlans, setRecurringPlans] = useState([]);
  const [recurringPlansLoading, setRecurringPlansLoading] = useState(false);
  const [recurringPlansError, setRecurringPlansError] = useState("");
  const [oneTimeCharges, setOneTimeCharges] = useState([]);
  const [oneTimeChargesLoading, setOneTimeChargesLoading] = useState(false);
  const [oneTimeChargesError, setOneTimeChargesError] = useState("");
  const [recurringPlanForm, setRecurringPlanForm] = useState({
    title: "", description: "", amount: "", class_ids: [], applies_to_all_classes: false,
    effective_start_date: "", effective_end_date: "", auto_apply_to_new_students: true,
  });
  const [oneTimeChargeForm, setOneTimeChargeForm] = useState({
    title: "", description: "", amount: "", class_ids: [], applies_to_all_classes: false,
    effective_start_date: "", expiry_date: "", due_in_days: "0", auto_apply_to_new_students: true,
  });
  const [billActionError, setBillActionError] = useState("");
  const [studentFeeForm, setStudentFeeForm] = useState({
    title: "",
    amount: "",
    due_date: "",
    status: "pending",
    auto_deduct: true,
  });
  const [editingStudentFeeId, setEditingStudentFeeId] = useState("");
  const [feeEditorSearch, setFeeEditorSearch] = useState("");
  const [feeEditorClass, setFeeEditorClass] = useState("");
  const [bankPaymentForm, setBankPaymentForm] = useState({ amount: "", narration: "", bank_reference: "" });
  const [cashPaymentForm, setCashPaymentForm] = useState({ student_id: "", amount: "", note: "", payment_method: "cash", received_on: new Date().toISOString().slice(0, 10) });
  const [cashPaymentStudentPicked, setCashPaymentStudentPicked] = useState(false);
  // Lifted to the parent app shell (see statementState/onStatementStateChange)
  // so a loaded statement survives this lazy-loaded screen unmounting when the
  // admin navigates away and back - thin setter shims below keep every other
  // read/write in this component unchanged.
  const { query: statementStudentQuery, picked: statementStudentPicked, range: statementRange, data: statementData, error: statementError } = statementState;
  const setStatementStudentQuery = useCallback((value) => onStatementStateChange({ query: value }), [onStatementStateChange]);
  const setStatementStudentPicked = useCallback((value) => onStatementStateChange({ picked: value }), [onStatementStateChange]);
  const setStatementRange = useCallback(
    (updater) => onStatementStateChange({ range: typeof updater === "function" ? updater(statementRange) : updater }),
    [onStatementStateChange, statementRange]
  );
  const setStatementData = useCallback((value) => onStatementStateChange({ data: value }), [onStatementStateChange]);
  const setStatementError = useCallback((value) => onStatementStateChange({ error: value }), [onStatementStateChange]);
  const [waiverForm, setWaiverForm] = useState({ title: "", amount: "", status: "authorized", reason: "" });
  const [waiverBusy, setWaiverBusy] = useState(false);
  const [waiverDeleteBusyId, setWaiverDeleteBusyId] = useState("");
  const [creditPurchaseForm, setCreditPurchaseForm] = useState({ credits: "" });
  const [creditPurchaseReference, setCreditPurchaseReference] = useState("");
  const [creditPurchaseUrl, setCreditPurchaseUrl] = useState("");
  const [creditAssignForm, setCreditAssignForm] = useState({ scope: "student", months: "1", student_id: "" });
  const [creditStudentSearch, setCreditStudentSearch] = useState("");
  const [creditSettingsForm, setCreditSettingsForm] = useState({
    enabled: false,
    scope: "all",
  });
  // Which of Overview / Actions / Records is on screen, which record type is
  // being viewed, and which single action card is expanded ("" = all collapsed).
  const [financeSection, setFinanceSection] = useState("overview");
  const [recordSection, setRecordSection] = useState("cash-payments");
  const [openActionCard, setOpenActionCard] = useState("");
  const [historyTable, setHistoryTable] = useState("");
  const [feedback, setFeedback] = useState("");
  const [formError, setFormError] = useState("");
  const [vaAccounts, setVaAccounts] = useState([]);
  const [vaStudentsWithoutAccount, setVaStudentsWithoutAccount] = useState([]);
  const [vaListLoading, setVaListLoading] = useState(false);
  const [vaListError, setVaListError] = useState("");
  const [vaSearch, setVaSearch] = useState("");
  const [vaProvisionSearch, setVaProvisionSearch] = useState("");
  const [vaSelectedStudentIds, setVaSelectedStudentIds] = useState(() => new Set());
  const [vaBulkProvisioning, setVaBulkProvisioning] = useState(false);
  const [vaBulkResult, setVaBulkResult] = useState(null);
  const [vaBusyParentId, setVaBusyParentId] = useState("");
  const [vaActionMessage, setVaActionMessage] = useState("");
  const [vaActionError, setVaActionError] = useState("");
  const [subaccountForm, setSubaccountForm] = useState({ account_number: "", bank_code: "", account_name: "" });
  const [subaccountBankQuery, setSubaccountBankQuery] = useState("");
  const [subaccountBanks, setSubaccountBanks] = useState([]);
  const [subaccountBanksLoading, setSubaccountBanksLoading] = useState(false);
  // Shared across all of this screen's action buttons: while any one action is
  // in flight, every other button disables too, so a second click can't fire
  // a second request before the first finishes. busyAction identifies which
  // single-instance action is running (for its own spinner); resendBusyId
  // does the same for the per-row "Resend" button in the payment tables.
  const [busyAction, setBusyAction] = useState("");
  const [resendBusyId, setResendBusyId] = useState("");
  // The Resend confirmation: { payment, loading, error, data, summary } or null.
  const [receiptPreview, setReceiptPreview] = useState(null);
  // "Record this payment anyway?" - see handleCashPaymentSubmit.
  const [confirm, confirmDialog] = useConfirm();
  const [subaccountMessage, setSubaccountMessage] = useState("");
  const [subaccountError, setSubaccountError] = useState("");
  // Changing an already-live settlement account (not the first-time setup)
  // needs the admin's password plus an emailed OTP - see
  // handleSubaccountSetupSubmit / handleRequestSubaccountOtp.
  const [subaccountPassword, setSubaccountPassword] = useState("");
  const [subaccountOtpCode, setSubaccountOtpCode] = useState("");
  const [subaccountOtpChallenge, setSubaccountOtpChallenge] = useState("");
  const [subaccountOtpSending, setSubaccountOtpSending] = useState(false);
  const [subaccountOtpMessage, setSubaccountOtpMessage] = useState("");
  // Hides the ₦ figures on the Overview tab (shoulder-surfing protection) -
  // always starts hidden on entering the Finance page; the admin can reveal
  // it for this visit via the toggle, but the next visit hides it again.
  const [hideOverviewAmounts, setHideOverviewAmounts] = useState(true);
  const anyBusy = Boolean(busyAction) || Boolean(resendBusyId) || vaListLoading || Boolean(vaBusyParentId) || vaBulkProvisioning;
  const [resolveLoading, setResolveLoading] = useState(false);
  const [resolveError, setResolveError] = useState("");
  const tokenPurchaseRef = useRef(null);

  const loadVirtualAccountsList = useCallback(async () => {
    if (!session) return;
    setVaListLoading(true);
    setVaListError("");
    try {
      const result = await requestJson(session, "GET", "/api/finance/admin/virtual-accounts/");
      setVaAccounts(result?.virtual_accounts || []);
      setVaStudentsWithoutAccount(result?.students_without_account || []);
    } catch (err) {
      setVaListError(err.message || "Could not load virtual accounts.");
    } finally {
      setVaListLoading(false);
    }
  }, [session]);

  useEffect(() => {
    loadVirtualAccountsList();
  }, [loadVirtualAccountsList]);

  const handleProvisionVirtualAccount = async (parentId) => {
    if (!parentId) return;
    setVaBusyParentId(parentId);
    setVaActionMessage("");
    setVaActionError("");
    try {
      const result = await requestJson(session, "POST", `/api/finance/admin/virtual-accounts/${parentId}/provision/`);
      setVaActionMessage(result?.message || "Virtual account provisioned.");
      await loadVirtualAccountsList();
    } catch (err) {
      setVaActionError(err.message || "Could not provision virtual account.");
    } finally {
      setVaBusyParentId("");
    }
  };

  const normalizedVaProvisionSearch = vaProvisionSearch.trim().toLowerCase();
  const filteredVaStudentsWithoutAccount = vaStudentsWithoutAccount.filter((row) => {
    if (!normalizedVaProvisionSearch) return true;
    return [row.student_name, row.admission_number, row.class_name, row.parent_name, row.parent_email]
      .filter(Boolean)
      .join(" ")
      .toLowerCase()
      .includes(normalizedVaProvisionSearch);
  });
  const allVaStudentsSelected =
    filteredVaStudentsWithoutAccount.length > 0 &&
    filteredVaStudentsWithoutAccount.every((row) => vaSelectedStudentIds.has(row.student_id));

  const toggleVaStudentSelected = (studentId) => {
    setVaSelectedStudentIds((prev) => {
      const next = new Set(prev);
      if (next.has(studentId)) next.delete(studentId);
      else next.add(studentId);
      return next;
    });
  };

  const toggleSelectAllVaStudents = () => {
    setVaSelectedStudentIds((prev) => {
      const next = new Set(prev);
      if (allVaStudentsSelected) {
        filteredVaStudentsWithoutAccount.forEach((row) => next.delete(row.student_id));
      } else {
        filteredVaStudentsWithoutAccount.forEach((row) => next.add(row.student_id));
      }
      return next;
    });
  };

  const handleBulkProvisionVirtualAccounts = async () => {
    if (vaSelectedStudentIds.size === 0) return;
    setVaBulkProvisioning(true);
    setVaBulkResult(null);
    setVaActionMessage("");
    setVaActionError("");
    try {
      const result = await requestJson(session, "POST", "/api/finance/admin/virtual-accounts/bulk-provision/", {
        student_ids: Array.from(vaSelectedStudentIds),
      });
      setVaBulkResult(result);
      setVaActionMessage(result?.message || "Virtual accounts provisioned.");
      setVaSelectedStudentIds(new Set());
      await loadVirtualAccountsList();
    } catch (err) {
      setVaActionError(err.message || "Could not provision virtual accounts.");
    } finally {
      setVaBulkProvisioning(false);
    }
  };

  const normalizedVaSearch = vaSearch.trim().toLowerCase();
  const filteredVaAccounts = vaAccounts.filter((row) => {
    if (!normalizedVaSearch) return true;
    return [row.parent_name, row.parent_email, row.account_number, row.bank_name]
      .filter(Boolean)
      .join(" ")
      .toLowerCase()
      .includes(normalizedVaSearch);
  });
  const financeCurrency = "NGN";
  const formatFinanceAmount = (value) =>
    `${NAIRA_SYMBOL}${Number(value || 0).toLocaleString(undefined, {
      minimumFractionDigits: 2,
      maximumFractionDigits: 2,
    })}`;
  const financeSummary = finance?.finance_summary || {};
  const expectedAmount = Number(financeSummary.expected_fees || 0);
  const receivedAmount = Number(financeSummary.fees_collected || 0);
  const outstandingAmount = Number(financeSummary.outstanding || 0);
  const totalOutflowAmount = Number(financeSummary.total_outflow || 0);
  const spendingPercentage = Math.min(100, Math.round(Number(financeSummary.spending_percentage || 0)));
  const receivedPercent = expectedAmount > 0 ? Math.min(100, Math.round((receivedAmount / expectedAmount) * 100)) : 0;
  const outstandingPercent = expectedAmount > 0 ? Math.min(100, Math.round((outstandingAmount / expectedAmount) * 100)) : 0;
  const requestedCreditCount = Number(creditPurchaseForm.credits || 0);
  const tokenUnitPrice = Number(creditSummary.price_per_credit ?? creditPool.price_per_credit ?? 200);
  const tokenDurationMonths = Number(creditSummary.duration_months_per_token ?? (schoolBrand.school_type === "non_k12" ? 1 : 3));
  const tokenDurationDays = Number(creditSummary.duration_days_per_token ?? (schoolBrand.school_type === "non_k12" ? 0 : 15));
  const tokenDurationText = `1 token = ${tokenDurationMonths} month${tokenDurationMonths === 1 ? "" : "s"}${tokenDurationDays ? ` ${tokenDurationDays} days` : ""}`;
  const bonusCreditCount = Math.floor(requestedCreditCount / 100) * 10;
  const totalCreditCount = requestedCreditCount + bonusCreditCount;
  const selectedStudentFee = studentFeeRows.find((fee) => fee.id === editingStudentFeeId);
  const renderCashPaymentRow = (payment) => (
                    <tr key={payment.id}>
                      <td>
                        <div className="table-row-person">
                          <span className="table-row-avatar">
                            {payment.profile_picture ? <img src={payment.profile_picture} alt="" /> : <span>{userInitials({ full_name: payment.student_name })}</span>}
                          </span>
                          <span>{payment.student_name || "-"}<small>{payment.student_id || ""}</small></span>
                        </div>
                      </td>
                      <td>{payment.receipt_number || payment.bank_reference || "-"}</td>
                      <td>{PAYMENT_METHOD_LABELS[payment.payment_method]?.replace(" payment", "") || (payment.payment_method || "-").replace("_", " ")}</td>
                      <td>{payment.note || "-"}</td>
                      <td>{formatFinanceAmount(payment.amount)}</td>
                      <td>{formatFinanceAmount(payment.applied_amount)}</td>
                      <td><span className={`finance-status status-${payment.status || "pending"}`}>{payment.status || "pending"}</span></td>
                      <td>
                        <ReceiptDeliveryCell
                          payment={payment}
                          onResend={onPaymentReceiptResend ? openReceiptPreview : null}
                          busy={resendBusyId === payment.id}
                          disabled={anyBusy && resendBusyId !== payment.id}
                        />
                      </td>
                      <td>{formatFinanceHistoryDate(payment.received_on, payment.matched_at || payment.created_at)}</td>
                      <td>
                        <button type="button" className="table-action" onClick={() => handlePrintCashPaymentReceipt(payment)}>
                          Print Receipt
                        </button>
                      </td>
                    </tr>
                  );
  const renderDvaPaymentRow = (item) => (
                    <tr key={item.id || item.reference}>
                      <td>{formatFinanceHistoryDate(item.received_on, item.created_at)}</td>
                      <td>{item.narration || "Virtual account payment"}</td>
                      <td>{item.reference || "-"}</td>
                      <td>{formatFinanceAmount(item.amount)}</td>
                      <td><span className={`finance-status status-${item.status || "pending"}`}>{item.status || "pending"}</span></td>
                      <td>
                        <button type="button" className="table-action" onClick={() => handlePrintTransactionReceipt(item)}>
                          Receipt
                        </button>
                      </td>
                    </tr>
                  );
  const renderStudentPersonCell = (profilePicture, name) => (
    <span className="table-row-avatar">
      {profilePicture ? <img src={profilePicture} alt="" /> : <span>{userInitials({ full_name: name })}</span>}
    </span>
  );
  const renderStudentPaymentRow = (row) => (<tr key={row.id}><td><div className="table-row-person">{renderStudentPersonCell(row.profile_picture, row.name)}<span>{row.name}<small>{row.student_id}</small>{Number(row.outstanding_bill_amount || 0) > 0 ? <small>Includes {formatFinanceAmount(row.outstanding_bill_amount)} outstanding bill{row.outstanding_bill_from ? ` from ${row.outstanding_bill_from}` : ""}</small> : null}</span></div></td><td>{row.class_name}</td><td><span className={`finance-status status-${row.payment_status}`}>{row.payment_status}</span></td><td>{formatFinanceAmount(row.expected_amount)}</td><td>{formatFinanceAmount(row.amount_paid)}</td><td>{formatFinanceAmount(row.remaining_balance)}</td></tr>);
  const renderStudentFeeRow = (fee) => (<tr key={fee.id}><td><div className="table-row-person">{renderStudentPersonCell(fee.profile_picture, fee.student_name)}<span>{fee.student_name}<small>{fee.student_identifier}</small></span></div></td><td>{fee.class_label}</td><td>{fee.title}{fee.is_outstanding_bill ? <small>Outstanding bill{fee.outstanding_from ? ` from ${fee.outstanding_from}` : ""}</small> : null}</td><td>{formatFinanceAmount(fee.amount)}</td><td>{formatFinanceAmount(fee.amount_paid)}</td><td>{formatFinanceAmount(fee.remaining_balance)}</td><td><span className={`finance-status status-${fee.payment_status || fee.status}`}>{fee.payment_status || fee.status}</span></td><td><button type="button" className="table-action" onClick={() => startEditStudentFee(fee)}>Edit</button></td></tr>);
  const renderClassFeeRow = (fee) => (<tr key={fee.id}><td>{fee.class_label}</td><td>{fee.title}<small>{formatFinanceAmount(fee.amount)}</small></td><td>{fee.student_count}</td><td>{formatFinanceAmount(fee.expected_amount)}</td><td>{formatFinanceAmount(fee.amount_received)}</td><td>{formatDate(fee.due_date)}</td><td><div className="table-actions-inline"><button type="button" className="table-action" onClick={() => startEditClassFee(fee)}>Edit</button><button type="button" className="table-action danger" onClick={() => handleDeactivateClassFee(fee.id)}>Deactivate</button></div></td></tr>);
  const renderTokenActivityRow = (row) => (<tr key={row.id}><td><div className="table-row-person">{renderStudentPersonCell(row.profile_picture, row.student_name)}<span>{row.student_name}<small>{row.student_id}</small></span></div></td><td><span className={`finance-status status-${row.active_until ? "paid" : "pending"}`}>{row.active_until ? "active" : "inactive"}</span></td><td>{row.credits_assigned}</td><td>{formatDate(row.active_until)}</td><td>{formatDate(row.inactive_since)}</td><td>{row.is_excluded_from_auto_deductions ? "Yes" : "No"}</td></tr>);
  const renderTokenPurchaseRow = (row) => (<tr key={row.id || row.reference}><td>{formatDate(row.created_at)}</td><td>{row.reference}</td><td>{Number(row.total_credits || row.credits || 0).toLocaleString()}<small>{Number(row.bonus_credits || 0) ? `${row.bonus_credits} bonus` : ""}</small></td><td>{formatFinanceAmount(row.amount)}</td><td><span className={`finance-status status-${row.status || "pending"}`}>{row.status || "pending"}</span></td></tr>);
  const renderLedgerRow = (item) => (
                    <tr key={item.id}>
                      <td>{formatDate(item.created_at)}</td>
                      <td>{item.action}</td>
                      <td>{item.description}</td>
                      <td>{formatFinanceAmount(item.amount)}</td>
                      <td>{item.reference || "-"}</td>
                      <td>{item.actor_name || "System"}</td>
                    </tr>
                  );
  const visibleClassFees = classFees.slice(0, FINANCE_TABLE_PREVIEW_COUNT);
  const visibleStudentFeeRows = studentFeeRows.slice(0, FINANCE_TABLE_PREVIEW_COUNT);
  const visiblePaymentRows = filteredPaymentRows.slice(0, FINANCE_TABLE_PREVIEW_COUNT);
  const inactiveCreditRows = creditRows.filter((row) => !row.has_login_credit && !row.is_excluded_from_auto_deductions);
  const excludedCreditRows = creditRows.filter((row) => row.is_excluded_from_auto_deductions);
  const normalizedCreditStudentSearch = creditStudentSearch.trim().toLowerCase();
  const filteredInactiveCreditRows = inactiveCreditRows.filter((row) => {
    if (!normalizedCreditStudentSearch) {
      return true;
    }
    const searchable = [
      row.student_name,
      row.student_email,
      row.student_identifier,
      row.student_id,
      row.class_name,
    ]
      .filter(Boolean)
      .join(" ")
      .toLowerCase();
    return searchable.includes(normalizedCreditStudentSearch);
  });
  // Client-side search over the already-loaded student_fee_rows (never
  // truncated server-side, unlike most finance lists) - fast, and every fee
  // is a candidate to override regardless of which class fee generated it.
  // Built from the class_label values actually present, same as the
  // FinanceHistoryModal class filter, so it never offers an empty class.
  const feeEditorClassOptions = Array.from(new Set(studentFeeRows.map((fee) => fee.class_label).filter(Boolean))).sort();
  const normalizedFeeEditorSearch = feeEditorSearch.trim().toLowerCase();
  const feeEditorMatches = (normalizedFeeEditorSearch.length < 2 && !feeEditorClass) ? [] : studentFeeRows.filter((fee) => {
    if (feeEditorClass && fee.class_label !== feeEditorClass) return false;
    if (!normalizedFeeEditorSearch) return true;
    const searchable = [fee.student_name, fee.student_identifier, fee.class_label, fee.title]
      .filter(Boolean)
      .join(" ")
      .toLowerCase();
    return searchable.includes(normalizedFeeEditorSearch);
  }).slice(0, 30);
  // Record Payment only takes an exact student_id/admission_number/email on
  // submit - this is a name-search convenience over the roster the screen
  // already loaded (student_payment_rows, every student in the tenant), so
  // picking a match fills the field with the exact id the backend needs.
  // Suppressed once a match has been picked, so the dropdown doesn't keep
  // reappearing under the id/email it just filled in.
  const normalizedCashPaymentSearch = cashPaymentForm.student_id.trim().toLowerCase();
  // Names show surname first, so match each typed word on its own: "Ada Obi"
  // finds "Obi Ada" as well as "Obi Ada" does.
  const cashPaymentSearchTerms = normalizedCashPaymentSearch.split(/\s+/).filter(Boolean);
  const cashPaymentStudentMatches = (cashPaymentStudentPicked || normalizedCashPaymentSearch.length < 2) ? [] : paymentRows.filter((row) => {
    const searchable = [row.name, row.student_id, row.class_name].filter(Boolean).join(" ").toLowerCase();
    return cashPaymentSearchTerms.every((term) => searchable.includes(term));
  }).slice(0, 8);
  const normalizedStatementSearch = statementStudentQuery.trim().toLowerCase();
  const statementSearchTerms = normalizedStatementSearch.split(/\s+/).filter(Boolean);
  const statementStudentMatches = (statementStudentPicked || normalizedStatementSearch.length < 2) ? [] : paymentRows.filter((row) => {
    const searchable = [row.name, row.student_id, row.class_name].filter(Boolean).join(" ").toLowerCase();
    return statementSearchTerms.every((term) => searchable.includes(term));
  }).slice(0, 8);
  const visibleCreditRows = creditRows.slice(0, FINANCE_TABLE_PREVIEW_COUNT);
  const visibleCashPaymentRows = cashPaymentRows.slice(0, FINANCE_TABLE_PREVIEW_COUNT);
  const visibleDvaPaymentRows = dvaPaymentRows.slice(0, FINANCE_TABLE_PREVIEW_COUNT);
  const visibleCreditPurchaseHistory = creditPurchaseHistory.slice(0, FINANCE_TABLE_PREVIEW_COUNT);
  const visibleFinanceLedgerRows = financeLedgerRows.slice(0, FINANCE_TABLE_PREVIEW_COUNT);
  /* What each "View More" popup shows. Columns and renderRow are the same ones
     the preview table uses, so the popup can never drift out of step with it;
     searchText/dateOf/statusOf simply say which fields the popup may filter on. */
  const financeHistoryTables = {
    cashPaymentHistory: {
      title: "Payments",
      description: "Every payment recorded at the front desk (cash, bank transfer, or POS), newest first.",
      columns: ["Student", "Receipt", "Method", "Note", "Amount", "Applied", "Status", "Receipt Delivery", "Date", "Print"],
      rows: cashPaymentRows,
      renderRow: renderCashPaymentRow,
      searchText: (row) => [row.student_name, row.student_id, row.receipt_number, row.bank_reference, row.note],
      dateOf: (row) => row.received_on || row.matched_at || row.created_at,
      statusOf: (row) => row.status,
      methodOf: (row) => row.payment_method,
    },
    dvaPaymentHistory: {
      title: "DVA",
      description: "Payments parents sent straight to their own dedicated virtual account (DVA), newest first.",
      columns: ["Date", "Parent", "Reference", "Amount", "Status", "Receipt"],
      rows: dvaPaymentRows,
      renderRow: renderDvaPaymentRow,
      searchText: (row) => [row.narration, row.reference],
      dateOf: (row) => row.received_on || row.created_at,
      statusOf: (row) => row.status,
    },
    studentPayments: {
      title: "Student Payment Records",
      description: "What every student is expected to pay, and what has been received.",
      columns: ["Student", groupLabels.singular, "Status", "Expected", "Paid", "Balance"],
      rows: paymentRows,
      renderRow: renderStudentPaymentRow,
      searchText: (row) => [row.name, row.student_id, row.class_name],
      statusOf: (row) => row.payment_status,
      classOf: (row) => row.class_name,
    },
    studentFees: {
      title: "Student Fees",
      description: "Every fee generated for a student.",
      columns: ["Student", groupLabels.singular, "Fee", "Amount", "Paid", "Balance", "Status", "Edit"],
      rows: studentFeeRows,
      renderRow: renderStudentFeeRow,
      searchText: (row) => [row.student_name, row.student_identifier, row.class_label, row.title],
      dateOf: (row) => row.due_date,
      statusOf: (row) => row.payment_status || row.status,
      classOf: (row) => row.class_label,
    },
    classFees: {
      title: `${groupLabels.fee} Schedule`,
      description: `Every ${groupLabels.fee.toLowerCase()} configured for a ${groupLabels.singular.toLowerCase()}.`,
      columns: [groupLabels.singular, "Fee", "Students", "Expected", "Received", "Due", "Action"],
      rows: classFees,
      renderRow: renderClassFeeRow,
      searchText: (row) => [row.class_label, row.title],
      dateOf: (row) => row.due_date,
    },
    activationAlerts: {
      title: "Token Activity",
      description: "Activation state for every student.",
      columns: ["Student", "Status", "Assigned", "Active Until", "Inactive Since", "Excluded"],
      rows: creditRows,
      renderRow: renderTokenActivityRow,
      searchText: (row) => [row.student_name, row.student_id, row.student_email],
      dateOf: (row) => row.active_until,
    },
    creditHistory: {
      title: "Token Purchases",
      description: "Every activation token purchase, newest first.",
      columns: ["Date", "Reference", "Tokens", "Amount", "Status"],
      rows: creditPurchaseHistory,
      renderRow: renderTokenPurchaseRow,
      searchText: (row) => [row.reference, row.narration, row.created_by],
      dateOf: (row) => row.created_at,
      statusOf: (row) => row.status,
    },
    financeLedger: {
      title: "Finance Ledger Log",
      description: "Append-only record of financial activity, newest first.",
      columns: ["Date", "Action", "Description", "Amount", "Reference", "Actor"],
      rows: financeLedgerRows,
      renderRow: renderLedgerRow,
      searchText: (row) => [row.action, row.description, row.reference, row.actor_name],
      dateOf: (row) => row.created_at,
    },
  };
  const activeHistoryTable = historyTable ? financeHistoryTables[historyTable] : null;

  // Every record table offers the same "View More" popup the SMS wallet uses,
  // rather than growing a hundred rows in place under the preview.
  const renderFinanceMoreButton = (tableKey, rowCount) => {
    if (rowCount <= FINANCE_TABLE_PREVIEW_COUNT) {
      return null;
    }
    return (
      <div className="finance-table-actions">
        <small className="finance-table-count">Showing {FINANCE_TABLE_PREVIEW_COUNT} of {rowCount}</small>
        <button type="button" className="btn-secondary" onClick={() => setHistoryTable(tableKey)}>
          View More
        </button>
      </div>
    );
  };
  // Jumping between the two halves: a summary card opens the action that
  // changes it, and a record opens the action that produced it. Keeping them in
  // separate sections only works if moving between them is one click.
  const openFinanceAction = (actionId) => {
    setFinanceSection("actions");
    setOpenActionCard(actionId);
    setFeedback("");
    setFormError("");
  };
  const openFinanceRecords = (sectionKey) => {
    setFinanceSection("records");
    setRecordSection(sectionKey);
  };
  const activeRecordTab = FINANCE_RECORD_TABS.find((tab) => tab.key === recordSection);
  // The Available Tokens card is a shortcut into the action that changes it.
  // Section state has to land before the scroll, or the target is still unmounted.
  const scrollToTokenPurchase = () => {
    openFinanceAction("buy-tokens");
    requestAnimationFrame(() => {
      tokenPurchaseRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
    });
  };

  useEffect(() => {
    setCreditSettingsForm({
      enabled: Boolean(creditPool.auto_assign_enabled),
      scope: creditPool.auto_assign_scope || "all",
    });
  }, [creditPool.auto_assign_enabled, creditPool.auto_assign_scope]);

  useEffect(() => {
    setPaymentAccountForm({
      bank_account_name: adminWallet.bank_account_name || "",
      bank_account_number: adminWallet.bank_account_number || "",
      bank_name: adminWallet.bank_name || adminWallet.bank_code || "",
    });
    setWithdrawForm((current) => ({
      ...current,
      account_name: current.account_name || adminWallet.bank_account_name || "",
      account_number: current.account_number || adminWallet.bank_account_number || "",
      bank_name: current.bank_name || adminWallet.bank_name || adminWallet.bank_code || "",
    }));
  }, [adminWallet.bank_account_name, adminWallet.bank_account_number, adminWallet.bank_code, adminWallet.bank_name]);

  const handlePaymentAccountSubmit = async (event) => {
    event.preventDefault();
    setFeedback("");
    setFormError("");
    try {
      await onPaymentAccountSave(paymentAccountForm);
      setFeedback("School fee receiving account saved. Students will see it on their fees page.");
    } catch (err) {
      setFormError(err.message || "Unable to save receiving account.");
    }
  };

  useEffect(() => {
    setSubaccountForm((current) => ({
      account_number: current.account_number || adminWallet.bank_account_number || "",
      bank_code: current.bank_code || adminWallet.bank_code || "",
      account_name: current.account_name || adminWallet.bank_account_name || "",
    }));
  }, [adminWallet.bank_account_number, adminWallet.bank_code, adminWallet.bank_account_name]);

  useEffect(() => {
    if (!session) return;
    setSubaccountBanksLoading(true);
    requestJson(session, "GET", "/api/finance/admin/paystack/banks/")
      .then((result) => setSubaccountBanks(result?.banks || []))
      .catch(() => {})
      .finally(() => setSubaccountBanksLoading(false));
  }, [session]);

  useEffect(() => {
    if (!subaccountBankQuery && subaccountForm.bank_code && subaccountBanks.length) {
      const matched = subaccountBanks.find((bank) => bank.code === subaccountForm.bank_code);
      if (matched) setSubaccountBankQuery(matched.name);
    }
  }, [subaccountBanks, subaccountForm.bank_code, subaccountBankQuery]);

  const handleSubaccountBankQueryChange = (value) => {
    setSubaccountBankQuery(value);
    const matched = subaccountBanks.find((bank) => bank.name.toLowerCase() === value.trim().toLowerCase());
    setSubaccountForm((current) => ({ ...current, bank_code: matched ? matched.code : "", account_name: "" }));
    setResolveError("");
  };

  useEffect(() => {
    const acct = subaccountForm.account_number.replace(/\D/g, "");
    const code = subaccountForm.bank_code;
    if (acct.length !== 10 || !code) return;
    let cancelled = false;
    setResolveLoading(true);
    setResolveError("");
    requestJson(session, "GET", `/api/finance/admin/paystack/resolve-account/?account_number=${acct}&bank_code=${code}`)
      .then((result) => {
        if (cancelled) return;
        if (result?.success && result.account_name) {
          setSubaccountForm((current) => ({ ...current, account_name: result.account_name }));
        } else {
          setResolveError(result?.message || "Could not resolve account.");
        }
      })
      .catch((err) => {
        if (!cancelled) setResolveError(err.message || "Could not resolve account.");
      })
      .finally(() => { if (!cancelled) setResolveLoading(false); });
    return () => { cancelled = true; };
  }, [subaccountForm.account_number, subaccountForm.bank_code, session]);

  const handleRequestSubaccountOtp = async () => {
    setSubaccountOtpMessage("");
    setSubaccountError("");
    setSubaccountOtpSending(true);
    try {
      const result = await onRequestSubaccountOtp();
      setSubaccountOtpChallenge(result?.otp_challenge || "");
      setSubaccountOtpMessage(result?.message || "Verification code sent to your email.");
    } catch (err) {
      setSubaccountError(err.message || "Could not send a verification code.");
    } finally {
      setSubaccountOtpSending(false);
    }
  };

  const handleSubaccountSetupSubmit = async (event) => {
    event.preventDefault();
    setSubaccountMessage("");
    setSubaccountError("");
    if (!subaccountForm.bank_code) {
      setSubaccountError("Select a valid bank from the list.");
      return;
    }
    // Changing an already-live settlement account needs the step-up; the
    // very first setup doesn't, since nothing is routed anywhere yet.
    const isChangingExisting = Boolean(adminWallet.subaccount_code);
    if (isChangingExisting && (!subaccountPassword || !subaccountOtpCode || !subaccountOtpChallenge)) {
      setSubaccountError("Enter your password and the emailed verification code first.");
      return;
    }
    setBusyAction("subaccount");
    try {
      const payload = isChangingExisting
        ? {
            ...subaccountForm,
            current_password: subaccountPassword,
            otp_code: subaccountOtpCode,
            otp_challenge: subaccountOtpChallenge,
          }
        : subaccountForm;
      const result = await onPaystackSubaccountSetup(payload);
      setSubaccountMessage(result?.message || "Subaccount created.");
      // Never leave a password or a (now-consumed) OTP sitting in state.
      setSubaccountPassword("");
      setSubaccountOtpCode("");
      setSubaccountOtpChallenge("");
      setSubaccountOtpMessage("");
    } catch (err) {
      setSubaccountError(err.message || "Unable to create subaccount.");
    } finally {
      setBusyAction("");
    }
  };

  const handleWithdrawSubmit = async (event) => {
    event.preventDefault();
    setFeedback("");
    setFormError("");
    try {
      const result = await onWithdraw({
        ...withdrawForm,
        amount: Number(withdrawForm.amount),
      });
      setFeedback(result?.message || "Withdrawal initiated.");
      setWithdrawForm({ amount: "", account_number: "", bank_name: "", account_name: "" });
    } catch (err) {
      setFormError(err.message || "Unable to withdraw.");
    }
  };

  const handleClassFeeSubmit = async (event) => {
    event.preventDefault();
    setFeedback("");
    setFormError("");
    setBusyAction("classFee");
    try {
      const result = await onClassFeeSave({
        id: editingClassFeeId,
        ...classFeeForm,
        amount: Number(classFeeForm.amount),
      });
      setFeedback(result?.message || (editingClassFeeId ? "Class fee updated." : "Class fee set and synced."));
      setEditingClassFeeId("");
      setClassFeeForm({ school_class: "", title: "", amount: "", due_date: "" });
    } catch (err) {
      setFormError(err.message || "Unable to save class fee.");
    } finally {
      setBusyAction("");
    }
  };

  const startEditClassFee = (fee) => {
    setEditingClassFeeId(fee.id);
    setClassFeeForm({
      school_class: fee.school_class || "",
      title: fee.title || "",
      amount: fee.amount || "",
      due_date: fee.due_date || "",
    });
  };

  const handleDeactivateClassFee = async (feeId) => {
    setFeedback("");
    setFormError("");
    try {
      await onClassFeeDelete(feeId);
      setFeedback("Class fee deactivated.");
    } catch (err) {
      setFormError(err.message || "Unable to deactivate class fee.");
    }
  };

  const loadBills = useCallback(async () => {
    if (!onBillsLoad) return;
    setBillsLoading(true);
    setBillsError("");
    try {
      const list = await onBillsLoad(billFilters);
      setBills(list);
    } catch (err) {
      setBillsError(err.message || "Could not load bills.");
    } finally {
      setBillsLoading(false);
    }
  }, [onBillsLoad, billFilters]);

  useEffect(() => {
    // Bills render inside the Fee Schedule tab (class-fees), alongside Class
    // Fees, rather than as their own record tab.
    if (financeSection === "records" && recordSection === "class-fees") {
      loadBills();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [financeSection, recordSection, loadBills]);

  const loadRecurringPlans = useCallback(async () => {
    if (!onRecurringPlansLoad) return;
    setRecurringPlansLoading(true);
    setRecurringPlansError("");
    try {
      setRecurringPlans(await onRecurringPlansLoad());
    } catch (err) {
      setRecurringPlansError(err.message || "Could not load recurring plans.");
    } finally {
      setRecurringPlansLoading(false);
    }
  }, [onRecurringPlansLoad]);

  const loadOneTimeCharges = useCallback(async () => {
    if (!onOneTimeChargesLoad) return;
    setOneTimeChargesLoading(true);
    setOneTimeChargesError("");
    try {
      setOneTimeCharges(await onOneTimeChargesLoad());
    } catch (err) {
      setOneTimeChargesError(err.message || "Could not load one-time charges.");
    } finally {
      setOneTimeChargesLoading(false);
    }
  }, [onOneTimeChargesLoad]);

  useEffect(() => {
    if (financeSection === "records" && recordSection === "recurring-billing") {
      loadRecurringPlans();
      loadOneTimeCharges();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [financeSection, recordSection, loadRecurringPlans, loadOneTimeCharges]);

  const handleRecurringPlanFormChange = (field, value) => {
    setRecurringPlanForm((current) => ({ ...current, [field]: value }));
  };

  const handleCreateRecurringPlan = async (event) => {
    event.preventDefault();
    setFeedback("");
    setFormError("");
    try {
      await onRecurringPlanSave({
        title: recurringPlanForm.title,
        description: recurringPlanForm.description,
        amount: Number(recurringPlanForm.amount),
        class_ids: recurringPlanForm.applies_to_all_classes ? [] : recurringPlanForm.class_ids,
        applies_to_all_classes: recurringPlanForm.applies_to_all_classes,
        effective_start_date: recurringPlanForm.effective_start_date,
        effective_end_date: recurringPlanForm.effective_end_date || null,
        auto_apply_to_new_students: recurringPlanForm.auto_apply_to_new_students,
      });
      setFeedback("Recurring plan created.");
      setRecurringPlanForm({
        title: "", description: "", amount: "", class_ids: [], applies_to_all_classes: false,
        effective_start_date: "", effective_end_date: "", auto_apply_to_new_students: true,
      });
      loadRecurringPlans();
    } catch (err) {
      setFormError(err.message || "Unable to create recurring plan.");
    }
  };

  const handleArchiveRecurringPlan = async (planId) => {
    setFeedback("");
    setFormError("");
    try {
      await onRecurringPlanDelete(planId);
      setFeedback("Recurring plan archived.");
      loadRecurringPlans();
    } catch (err) {
      setFormError(err.message || "Unable to archive recurring plan.");
    }
  };

  const handleOneTimeChargeFormChange = (field, value) => {
    setOneTimeChargeForm((current) => ({ ...current, [field]: value }));
  };

  const handleCreateOneTimeCharge = async (event) => {
    event.preventDefault();
    setFeedback("");
    setFormError("");
    try {
      await onOneTimeChargeSave({
        title: oneTimeChargeForm.title,
        description: oneTimeChargeForm.description,
        amount: Number(oneTimeChargeForm.amount),
        class_ids: oneTimeChargeForm.applies_to_all_classes ? [] : oneTimeChargeForm.class_ids,
        applies_to_all_classes: oneTimeChargeForm.applies_to_all_classes,
        effective_start_date: oneTimeChargeForm.effective_start_date,
        expiry_date: oneTimeChargeForm.expiry_date || null,
        due_in_days: Number(oneTimeChargeForm.due_in_days || 0),
        auto_apply_to_new_students: oneTimeChargeForm.auto_apply_to_new_students,
      });
      setFeedback("One-time charge created.");
      setOneTimeChargeForm({
        title: "", description: "", amount: "", class_ids: [], applies_to_all_classes: false,
        effective_start_date: "", expiry_date: "", due_in_days: "0", auto_apply_to_new_students: true,
      });
      loadOneTimeCharges();
    } catch (err) {
      setFormError(err.message || "Unable to create one-time charge.");
    }
  };

  const handleArchiveOneTimeCharge = async (chargeId) => {
    setFeedback("");
    setFormError("");
    try {
      await onOneTimeChargeDelete(chargeId);
      setFeedback("One-time charge archived.");
      loadOneTimeCharges();
    } catch (err) {
      setFormError(err.message || "Unable to archive one-time charge.");
    }
  };

  const handleApplyOneTimeCharge = async (chargeId) => {
    setFeedback("");
    setFormError("");
    try {
      const result = await onOneTimeChargeApply(chargeId, []);
      setFeedback(result?.message || "One-time charge applied.");
      loadOneTimeCharges();
    } catch (err) {
      setFormError(err.message || "Unable to apply one-time charge.");
    }
  };

  const handleOpenNewBill = () => { setEditingBill(null); setShowBillDesigner(true); };
  const handleOpenEditBill = (bill) => { setEditingBill(bill); setShowBillDesigner(true); };
  const handleCloseBillDesigner = (didChange) => {
    setShowBillDesigner(false);
    setEditingBill(null);
    if (didChange) loadBills();
  };

  const handleBillPublish = async (billId) => {
    setBillActionBusyId(billId);
    setBillActionError("");
    try {
      await onBillPublish(billId);
      await loadBills();
    } catch (err) {
      setBillActionError(err.message || "Could not publish bill.");
    } finally {
      setBillActionBusyId("");
    }
  };

  const handleBillDuplicate = async (billId) => {
    setBillActionBusyId(billId);
    setBillActionError("");
    try {
      await onBillDuplicate(billId);
      await loadBills();
    } catch (err) {
      setBillActionError(err.message || "Could not duplicate bill.");
    } finally {
      setBillActionBusyId("");
    }
  };

  const handleBillDelete = async (billId) => {
    if (!window.confirm("Delete this bill permanently? Already-generated invoices and payments are kept, but this bill record itself cannot be recovered.")) return;
    setBillActionBusyId(billId);
    setBillActionError("");
    try {
      await onBillDelete(billId);
      await loadBills();
    } catch (err) {
      setBillActionError(err.message || "Could not delete bill.");
    } finally {
      setBillActionBusyId("");
    }
  };

  const [printingBill, setPrintingBill] = useState(null);

  useEffect(() => {
    if (!printingBill) return;
    const timer = setTimeout(() => {
      const { bill } = printingBill;
      const title = `Invoice - ${bill.title}`;
      Promise.resolve(openPrintableDocument("bill-history-print-doc", title, documentTheme))
        .catch((err) => setBillActionError(err.message || "Could not open the printable invoice."))
        .finally(() => setPrintingBill(null));
    }, 60);
    return () => clearTimeout(timer);
  }, [printingBill]);

  const handlePrintBillDocument = (bill) => setPrintingBill({ bill });

  const startEditStudentFee = (fee) => {
    setFeedback("");
    setFormError("");
    setEditingStudentFeeId(fee.id);
    setStudentFeeForm({
      title: fee.title || "",
      amount: fee.amount || "",
      due_date: fee.due_date || "",
      status: fee.status || "pending",
      auto_deduct: fee.auto_deduct !== false,
    });
  };

  const resetStudentFeeForm = () => {
    setEditingStudentFeeId("");
    setStudentFeeForm({ title: "", amount: "", due_date: "", status: "pending", auto_deduct: true });
    setFeeEditorSearch("");
    setFeeEditorClass("");
  };

  const handleStudentFeeSubmit = async (event) => {
    event.preventDefault();
    if (!editingStudentFeeId) return;
    setFeedback("");
    setFormError("");
    setBusyAction("studentFee");
    try {
      await onStudentFeeSave({
        id: editingStudentFeeId,
        ...studentFeeForm,
        amount: Number(studentFeeForm.amount),
      });
      setFeedback("Student fee updated.");
      resetStudentFeeForm();
    } catch (err) {
      setFormError(err.message || "Unable to update student fee.");
    } finally {
      setBusyAction("");
    }
  };

  const handleApplyWalletCredit = async () => {
    if (!editingStudentFeeId || !onApplyWalletCredit) return;
    setFeedback("");
    setFormError("");
    setBusyAction("applyWalletCredit");
    try {
      const result = await onApplyWalletCredit(editingStudentFeeId);
      setFeedback(result?.message || "Wallet credit applied.");
      resetStudentFeeForm();
    } catch (err) {
      setFormError(err.message || "Could not apply wallet credit to this fee.");
    } finally {
      setBusyAction("");
    }
  };

  const handleCreditPurchaseSubmit = async (event) => {
    event.preventDefault();
    setFeedback("");
    setFormError("");
    setBusyAction("creditPurchase");
    try {
      const result = await onPurchaseCredits({ credits: Number(creditPurchaseForm.credits) });
      setCreditPurchaseReference(result?.reference || "");
      const checkoutUrl = result?.authorization_url || result?.link || "";
      setCreditPurchaseUrl(checkoutUrl);
      const providerLabel = result?.provider ? result.provider.charAt(0).toUpperCase() + result.provider.slice(1) : "Payment";
      setFeedback(
        `${providerLabel} checkout initialized. ${Number(result?.total_credits || totalCreditCount).toLocaleString()} tokens will be added after payment.`
      );
      if (checkoutUrl) {
        window.open(checkoutUrl, "_blank", "noopener");
      }
    } catch (err) {
      setFormError(err.message || "Unable to start token payment.");
    } finally {
      setBusyAction("");
    }
  };

  useEffect(() => {
    if (!creditPurchaseReference) return undefined;
    let cancelled = false;
    const confirmCreditPurchase = async () => {
      try {
        await onVerifyCredits({ reference: creditPurchaseReference });
        if (cancelled) return;
        setFeedback("Activation token payment confirmed and tokens added.");
        setFormError("");
        setCreditPurchaseReference("");
        setCreditPurchaseUrl("");
        setCreditPurchaseForm({ credits: "" });
      } catch {
        if (!cancelled) {
          setFormError("");
        }
      }
    };
    const intervalId = window.setInterval(confirmCreditPurchase, 5000);
    confirmCreditPurchase();
    return () => {
      cancelled = true;
      window.clearInterval(intervalId);
    };
  }, [creditPurchaseReference, onVerifyCredits]);

  const handleCreditVerifySubmit = async (event) => {
    event.preventDefault();
    if (!creditPurchaseReference || !onVerifyCredits) return;
    setBusyAction("creditVerify");
    try {
      await onVerifyCredits({ reference: creditPurchaseReference });
    } catch {
      // Silent - the polling useEffect above surfaces the real outcome once it succeeds.
    } finally {
      setBusyAction("");
    }
  };

  const handleCreditAssignSubmit = async (event) => {
    event.preventDefault();
    setFeedback("");
    setFormError("");
    if (creditAssignForm.scope === "student" && !creditAssignForm.student_id) {
      setFormError("Select an inactive student before assigning tokens.");
      return;
    }
    setBusyAction("creditAssign");
    try {
      const result = await onAssignCredits({
        scope: creditAssignForm.scope,
        months: Number(creditAssignForm.months),
        student_id: creditAssignForm.scope === "student" ? creditAssignForm.student_id : undefined,
      });
      setFeedback(`${result.assigned || 0} student accounts activated.`);
    } catch (err) {
      setFormError(err.message || "Unable to assign activation tokens.");
    } finally {
      setBusyAction("");
    }
  };

  const handleCreditSettingsSubmit = async (event) => {
    event.preventDefault();
    setFeedback("");
    setFormError("");
    setBusyAction("creditSettings");
    try {
      await onCreditSettings(creditSettingsForm);
      setFeedback("Auto-assignment settings saved.");
    } catch (err) {
      setFormError(err.message || "Unable to save token settings.");
    } finally {
      setBusyAction("");
    }
  };

  const handleRunAutoCredits = async () => {
    setFeedback("");
    setFormError("");
    setBusyAction("creditAutoAssign");
    try {
      const result = await onRunAutoCredits();
      setFeedback(`${result.assigned || 0} student accounts activated by auto-assignment.`);
    } catch (err) {
      setFormError(err.message || "Unable to run auto-assignment.");
    } finally {
      setBusyAction("");
    }
  };

  const handleIncludeExcludedStudent = async (studentId) => {
    setFeedback("");
    setFormError("");
    setBusyAction(`includeCredit:${studentId}`);
    try {
      await onIncludeCredit({ student_id: studentId });
      setFeedback("Student included back for activation token assignment.");
    } catch (err) {
      setFormError(err.message || "Unable to include this student.");
    } finally {
      setBusyAction("");
    }
  };

  const handleBankPaymentSubmit = async (event) => {
    event.preventDefault();
    setFeedback("");
    setFormError("");
    try {
      await onBankPaymentsIngest({ ...bankPaymentForm, currency: financeCurrency });
      setFeedback("Bank transaction checked and matched.");
      setBankPaymentForm({ amount: "", narration: "", bank_reference: "" });
    } catch (err) {
      setFormError(err.message || "Unable to process bank transaction.");
    }
  };

  // The student a Record Payment entry points at, found in the roster the
  // screen already loaded. The form takes a student ID, admission number or
  // email (the same three the server accepts), so match on any of them.
  const findPaymentRowForEntry = (entry) => {
    const needle = String(entry || "").trim().toLowerCase();
    if (!needle) return null;
    return paymentRows.find((row) =>
      [row.student_id, row.admission_number, row.student_email, row.id].some(
        (value) => String(value || "").trim().toLowerCase() === needle
      )
    ) || null;
  };

  const handleCashPaymentSubmit = async (event) => {
    event.preventDefault();
    setFeedback("");
    setFormError("");

    // Money that goes beyond what the student owes never reduces a fee: the
    // server keeps the excess as prepaid credit on the student's wallet, which
    // is not shown on the Overview. A payment recorded for a student who owes
    // nothing looks like it vanished, so ask before recording one.
    const entered = Number(cashPaymentForm.amount);
    const studentRow = findPaymentRowForEntry(cashPaymentForm.student_id);
    if (studentRow && entered > 0) {
      const owed = Math.max(Number(studentRow.remaining_balance || 0), 0);
      if (entered - owed > 0.005) {
        const who = studentRow.name || "This student";
        if (owed <= 0) {
          // Nothing to pay against: the usual reason is that the student has no
          // bill yet, so offer to make one instead of parking the money.
          const choice = await confirm({
            title: "No outstanding fees",
            message: `${who} has no outstanding fees, so ${formatFinanceAmount(entered)} would not reduce any fee - it would be kept as prepaid credit on the student's wallet. Create a bill for the student first, or record the payment anyway.`,
            confirmLabel: "Create bill",
            secondaryLabel: "Record anyway",
          });
          if (choice === true) {
            handleOpenNewBill();
            return;
          }
          if (choice !== "secondary") return;
        } else {
          const proceed = await confirm({
            title: "Payment is more than what is owed",
            message: `${who} only owes ${formatFinanceAmount(owed)}. ${formatFinanceAmount(entered - owed)} of this ${formatFinanceAmount(entered)} payment will not reduce any fee - it will be kept as prepaid credit on the student's wallet. Record it anyway?`,
            confirmLabel: "Record anyway",
            danger: true,
          });
          if (!proceed) return;
        }
      }
    }

    setBusyAction("cashPayment");
    try {
      const result = await onCashPaymentRecord(cashPaymentForm);
      // The receipt is sent during the request, so the response already knows
      // whether the parent got it - say so instead of assuming it did.
      const receipt = describeReceiptOutcome(result?.payment);
      setFeedback(`${PAYMENT_METHOD_LABELS[cashPaymentForm.payment_method] || "Payment"} recorded and applied. ${receipt.text}`);
      setCashPaymentForm({ student_id: "", amount: "", note: "", payment_method: "cash", received_on: new Date().toISOString().slice(0, 10) });
      setCashPaymentStudentPicked(false);
    } catch (err) {
      setFormError(err.message || "Unable to record payment.");
    } finally {
      setBusyAction("");
    }
  };

  const handleLoadStatement = async () => {
    if (!statementStudentPicked) return;
    setStatementError("");
    setStatementData(null);
    setBusyAction("statement");
    try {
      const params = new URLSearchParams();
      if (statementRange.from) params.set("from", statementRange.from);
      if (statementRange.to) params.set("to", statementRange.to);
      const query = params.toString();
      const result = await requestJson(
        session, "GET",
        `/api/finance/admin/students/${statementStudentPicked.id}/statement/${query ? `?${query}` : ""}`,
      );
      setStatementData(result);
    } catch (err) {
      setStatementError(err.message || "Could not load this student's statement.");
    } finally {
      setBusyAction("");
    }
  };

  const handleGrantWaiver = async (event) => {
    event.preventDefault();
    if (!statementStudentPicked || !waiverForm.title.trim() || !waiverForm.amount) return;
    setWaiverBusy(true);
    setStatementError("");
    try {
      await requestJson(session, "POST", `/api/finance/admin/students/${statementStudentPicked.id}/waivers/`, {
        title: waiverForm.title.trim(),
        amount: waiverForm.amount,
        status: waiverForm.status,
        reason: waiverForm.reason.trim(),
      });
      setWaiverForm({ title: "", amount: "", status: "authorized", reason: "" });
      await handleLoadStatement();
    } catch (err) {
      setStatementError(err.message || "Could not grant this waiver.");
    } finally {
      setWaiverBusy(false);
    }
  };

  const handleDeleteWaiver = async (waiverId) => {
    setWaiverDeleteBusyId(waiverId);
    setStatementError("");
    try {
      await requestJson(session, "DELETE", `/api/finance/admin/waivers/${waiverId}/`);
      await handleLoadStatement();
    } catch (err) {
      setStatementError(err.message || "Could not remove this waiver.");
    } finally {
      setWaiverDeleteBusyId("");
    }
  };

  const handleDownloadStatement = () => {
    if (!statementData) return;
    const { student, fees, bank_payments: bankPayments, online_payments: onlinePayments, waivers = [], totals, date_from: dateFrom, date_to: dateTo } = statementData;
    const authorizedWaivers = waivers.filter((w) => w.status === "authorized");
    const memoedWaivers = waivers.filter((w) => w.status === "memoed");
    // Mirrors a real college billing statement's own section order:
    // previous balance (can be a credit, shown as-is) -> current charges
    // -> current payments -> current billed balance (before aid) ->
    // authorized/memoed financial aid -> total amount due.
    const tableRows = [
      ["Previous Balance", formatFinanceAmount(totals.previous_balance)],
      ["— Current Charges —", ""],
      ...fees.map((fee) => [`${fee.title} (Due ${formatDate(fee.due_date)})`, formatFinanceAmount(fee.amount)]),
      ["— Current Payments —", ""],
      ...bankPayments.map((payment) => [
        `${payment.payment_method || "Bank transfer"} - ${payment.reference_code || payment.bank_reference} (${formatDate(payment.received_on || payment.created_at)})`,
        `-${formatFinanceAmount(payment.amount)}`,
      ]),
      ...onlinePayments.map((payment) => [
        `Online payment - ${payment.reference} (${formatDate(payment.created_at)})`,
        `-${formatFinanceAmount(payment.amount)}`,
      ]),
      ["Current Billed Balance", formatFinanceAmount(totals.current_billed_balance)],
      ...(authorizedWaivers.length || memoedWaivers.length
        ? [
            ["— Financial Aid / Waivers —", ""],
            ...authorizedWaivers.map((w) => [`${w.title} (Authorized)`, `-${formatFinanceAmount(w.amount)}`]),
            ...memoedWaivers.map((w) => [`${w.title} (Memoed - not yet applied)`, formatFinanceAmount(w.amount)]),
          ]
        : []),
    ];
    openFinancePrintout({
      title: "Account Statement",
      reference: `${student.student_id || student.name}-statement`,
      metaRows: [
        ["Student", `${student.name}${student.student_id ? ` (${student.student_id})` : ""}`],
        [groupLabels.singular, student.class_name || "-"],
        ["Period", (dateFrom || dateTo) ? `${dateFrom || "Start"} to ${dateTo || "Now"}` : "Full history"],
        ["Previous Balance", formatFinanceAmount(totals.previous_balance)],
        ["Current Balance", formatFinanceAmount(totals.current_billed_balance)],
      ],
      tableRows,
      totalLabel: "Total Amount Due",
      total: totals.total_amount_due,
      footer: "This statement reflects fees, payments, and financial aid recorded in SchoolDom as of the date generated.",
    });
  };

  // Clicking Resend shows the message first; "Send now" in the dialog sends it.
  const openReceiptPreview = async (payment) => {
    setFeedback("");
    setFormError("");
    if (!onPaymentReceiptPreview) {
      // No preview available (older host screen): keep the direct resend.
      handleResendReceipt(payment.id);
      return;
    }
    setReceiptPreview({ payment, loading: true, error: "", data: null, summary: null });
    try {
      const result = await onPaymentReceiptPreview(payment.id);
      setReceiptPreview((current) =>
        current && current.payment.id === payment.id
          ? { ...current, loading: false, data: result?.preview || null, summary: result?.payment || null }
          : current
      );
    } catch (err) {
      setReceiptPreview((current) =>
        current && current.payment.id === payment.id
          ? { ...current, loading: false, error: err.message || "Could not load the message preview." }
          : current
      );
    }
  };

  const confirmReceiptResend = async () => {
    if (!receiptPreview) return;
    await handleResendReceipt(receiptPreview.payment.id);
    setReceiptPreview(null);
  };

  const handleResendReceipt = async (paymentId) => {
    if (!onPaymentReceiptResend) return;
    setFeedback("");
    setFormError("");
    setResendBusyId(paymentId);
    try {
      const result = await onPaymentReceiptResend(paymentId);
      // Say what really happened, per channel, rather than a generic "attempted".
      const receipt = describeReceiptOutcome(result?.payment);
      if (receipt.ok) {
        setFeedback(receipt.text);
      } else {
        setFormError(receipt.text);
      }
    } catch (err) {
      setFormError(err.message || "Unable to re-send the receipt.");
    } finally {
      setResendBusyId("");
    }
  };

  const openFinancePrintout = ({ title, reference, metaRows = [], tableRows = [], totalLabel = "Total", total = 0, footer = "" }) => {
    const printWindow = window.open("", "_blank", "width=900,height=1100");
    if (!printWindow) {
      setFormError("Allow popups to print this document.");
      return;
    }
    const metaMarkup = metaRows
      .map(([label, value]) => `<div><strong>${escapeHtml(label)}:</strong> ${escapeHtml(value || "-")}</div>`)
      .join("");
    const rowMarkup = tableRows
      .map(([label, value]) => `<tr><td>${escapeHtml(label)}</td><td>${escapeHtml(value)}</td></tr>`)
      .join("");
    const footerText = footer === "" ? "" : footer || "Generated from SchoolDom Finance.";
    const footerMarkup = footerText ? `<p class="footer">${escapeHtml(footerText)}</p>` : "";
    const schoolLogoMarkup = schoolBrand.logo
      ? `<img src="${escapeHtml(schoolBrand.logo)}" alt="${escapeHtml(schoolBrand.name)} logo" />`
      : `<span>${escapeHtml(schoolBrand.initials || "S")}</span>`;
    const signatureMarkup = schoolBrand.signature
      ? `<img src="${escapeHtml(schoolBrand.signature)}" alt="Authorised signature" class="doc-signature-img" />`
      : `<span class="invoice-doc-signature-blank"></span>`;
    printWindow.document.write(`
      <!doctype html>
      <html>
        <head>
          <title>${escapeHtml(reference || title)}</title>
          <style>${documentStylesForExport(documentTheme)}
            .sheet{width:min(100%,900px);margin:14px auto;background:#fff;padding:34px 42px;border:1px solid #d8e0ea;font-family:var(--doc-font-family),Arial,sans-serif}.brand{display:flex;align-items:center;gap:12px;margin-bottom:28px}.brand-logo{width:56px;height:56px;border:1px solid #d8e0ea;border-radius:12px;display:grid;place-items:center;overflow:hidden;background:#fff;color:var(--doc-secondary);font-weight:900}.brand-logo img{width:100%;height:100%;object-fit:contain}.brand strong{display:block;font-size:20px}.doc-title{font-size:38px;letter-spacing:0;text-transform:uppercase;margin:0 0 18px;color:var(--doc-secondary)}.meta{display:grid;grid-template-columns:1fr 1fr;gap:10px 22px;margin-bottom:20px;font-size:12px}.sheet table{width:100%;border-collapse:collapse;margin:12px 0 18px}.sheet th,.sheet td{border-bottom:1px dashed #9ca3af;padding:10px;text-align:left}.sheet th{text-transform:uppercase;font-size:11px}.sheet td:last-child,.sheet th:last-child{text-align:right}.total{display:flex;justify-content:flex-end;gap:34px;font-size:20px;font-weight:900;margin-top:14px;color:var(--doc-accent)}.footer{border-top:1px dashed #9ca3af;margin-top:28px;padding-top:12px;text-align:center;color:#64748b;font-size:11px}@media print{body{background:#fff}.sheet{width:100%;margin:0;border:none;padding:18px 22px}}
          </style>
        </head>
        <body>
          <main class="sheet">
            <header class="brand">
              <div class="brand-logo">${schoolLogoMarkup}</div>
              <strong>${escapeHtml(schoolBrand.name)}</strong>
            </header>
            <h1 class="doc-title">${escapeHtml(title)}</h1>
            <section class="meta">${metaMarkup}</section>
            <table>
              <thead><tr><th>Description</th><th>Amount</th></tr></thead>
              <tbody>${rowMarkup}</tbody>
            </table>
            <div class="total"><span>${escapeHtml(totalLabel)}</span><span>${escapeHtml(formatFinanceAmount(total))}</span></div>
            <footer class="invoice-doc-signoff">
              <div class="invoice-doc-signature">
                ${signatureMarkup}
                <span>Bursar / Authorised Signatory</span>
                <strong>${escapeHtml(schoolBrand.name)}</strong>
              </div>
            </footer>
            ${footerMarkup}
          </main>
          <script>window.onload=function(){window.print();};</script>
        </body>
      </html>
    `);
    printWindow.document.close();
  };

  const handlePrintCashPaymentReceipt = (payment) => {
    const reference = payment.receipt_number || payment.bank_reference || payment.id || `RCPT-${Date.now()}`;
    const methodLabel = PAYMENT_METHOD_LABELS[payment.payment_method]?.replace(" payment", "") || (payment.payment_method || "-").replace("_", " ");
    openFinancePrintout({
      title: "Receipt",
      reference,
      metaRows: [
        ["Receipt No", reference],
        ["Student", `${payment.student_name || "-"}${payment.student_id ? ` (${payment.student_id})` : ""}`],
        ["Date", formatFinanceHistoryDate(payment.received_on, payment.matched_at || payment.created_at)],
        ["Payment Method", methodLabel],
        ["Status", payment.status || "pending"],
      ],
      tableRows: [[payment.note || payment.narration || "Payment received", formatFinanceAmount(payment.applied_amount || payment.amount)]],
      totalLabel: "Amount Paid",
      total: payment.applied_amount || payment.amount,
      footer: "This receipt confirms the recorded payment.",
    });
  };

  const handlePrintTransactionReceipt = (item) => {
    const reference = item.reference || item.bank_reference || item.id || `RCPT-${Date.now()}`;
    openFinancePrintout({
      title: "Receipt",
      reference,
      metaRows: [
        ["Receipt No", reference],
        ["Date", formatFinanceHistoryDate(item.received_on, item.created_at || item.matched_at || item.date)],
        ["Status", item.status || "pending"],
        ["Type", item.tx_type || item.type || "School finance transaction"],
      ],
      tableRows: [[item.narration || item.description || item.reference || "Payment received", formatFinanceAmount(item.amount || item.value)]],
      totalLabel: "Amount Paid",
      total: item.amount || item.value,
      footer: "This receipt confirms the recorded finance transaction.",
    });
  };

  const classStats = classFees.map((fee) => {
    const expected = Number(fee.expected_amount || 0);
    const received = Number(fee.amount_received || 0);
    return {
      ...fee,
      collectionRate: expected > 0 ? Math.min(100, Math.round((received / expected) * 100)) : 0,
    };
  });
  const topClassStats = classStats.slice(0, 6);
  const recentTransactions = transactionHistory.slice(0, 6);
  const payrollRows = data?.hr_snapshot?.payroll || [];
  const pendingPayroll = payrollRows.filter((item) => item.status !== "paid").length;

  return (
    <section className="screen-grid finance-dashboard">
      <div className="school-finance-hero">
        <div>
          <p>SchoolDom Finance</p>
          <h2>Finance Dashboard</h2>
          <span>School fees, class collections, expenses, payroll, student payments, and reports in one workspace.</span>
        </div>
        <div className="school-finance-hero-stat">
          <small>Collection Rate</small>
          <strong>{receivedPercent}%</strong>
          <span>{formatFinanceAmount(receivedAmount)} collected</span>
        </div>
      </div>
      <ScreenState loading={loading && !data} error={error} onRetry={onRetry} />
      {data ? (
        <>
          <nav className="finance-section-nav" aria-label="Finance sections">
            {FINANCE_SECTIONS.map((section) => (
              <button
                key={section.key}
                type="button"
                className={`finance-section-tab${financeSection === section.key ? " active" : ""}`}
                onClick={() => setFinanceSection(section.key)}
                aria-current={financeSection === section.key ? "page" : undefined}
              >
                {section.label}
              </button>
            ))}
          </nav>

          {feedback ? <p className="form-feedback success">{feedback}</p> : null}
          {formError ? <p className="form-feedback error">{formError}</p> : null}

          {financeSection === "overview" ? (
          <>
          <div className="finance-overview-head">
            <h3>Overview</h3>
            <button
              type="button"
              className="finance-visibility-toggle"
              onClick={() => setHideOverviewAmounts((current) => !current)}
              aria-pressed={hideOverviewAmounts}
              title={hideOverviewAmounts ? "Show amounts" : "Hide amounts"}
            >
              {hideOverviewAmounts ? <EyeOff size={16} /> : <Eye size={16} />}
              {hideOverviewAmounts ? "Show amounts" : "Hide amounts"}
            </button>
          </div>
          <div className="finance-summary-grid">
            <article className="finance-summary-card tone-expected">
              <div className="finance-summary-icon" aria-hidden="true">
                <DashboardIcon name="currency-naira" className="inline-icon" />
              </div>
              <div>
                <p>Expected Fees</p>
                <strong>{hideOverviewAmounts ? `${NAIRA_SYMBOL}••••••` : formatFinanceAmount(expectedAmount)}</strong>
              </div>
            </article>
            <article className="finance-summary-card tone-received">
              <div className="finance-summary-icon" aria-hidden="true">
                <DashboardIcon name="check" className="inline-icon" />
              </div>
              <div>
                <p>Fees Collected</p>
                <strong>{hideOverviewAmounts ? `${NAIRA_SYMBOL}••••••` : formatFinanceAmount(receivedAmount)}</strong>
              </div>
            </article>
            <article className="finance-summary-card tone-outstanding">
              <div className="finance-summary-icon" aria-hidden="true">
                <DashboardIcon name="pending" className="inline-icon" />
              </div>
              <div>
                <p>Outstanding</p>
                <strong>{hideOverviewAmounts ? `${NAIRA_SYMBOL}••••••` : formatFinanceAmount(outstandingAmount)}</strong>
              </div>
            </article>
            <article className="finance-summary-card tone-outstanding" title="Sum of settled expense records">
              <div className="finance-summary-icon" aria-hidden="true">
                <DashboardIcon name="money" className="inline-icon" />
              </div>
              <div>
                <p>Total Outflow</p>
                <strong>{hideOverviewAmounts ? `${NAIRA_SYMBOL}••••••` : formatFinanceAmount(totalOutflowAmount)}</strong>
              </div>
            </article>
            <article
              className="finance-summary-card tone-received dashboard-click-card"
              role="button"
              tabIndex="0"
              onClick={scrollToTokenPurchase}
              onKeyDown={(event) => {
                if (event.key === "Enter" || event.key === " ") {
                  event.preventDefault();
                  scrollToTokenPurchase();
                }
              }}
              title="Buy activation tokens"
            >
              <div className="finance-summary-icon" aria-hidden="true">
                <DashboardIcon name="check" className="inline-icon" />
              </div>
              <div>
                <p>Available Tokens</p>
                <strong>{Number(creditSummary.available_credits ?? creditPool.balance ?? 0).toLocaleString()}</strong>
              </div>
            </article>
            <article className="finance-summary-card tone-outstanding">
              <div className="finance-summary-icon" aria-hidden="true">
                <DashboardIcon name="requests" className="inline-icon" />
              </div>
              <div>
                <p>Inactive Students</p>
                <strong>{Number(creditSummary.inactive_students || 0).toLocaleString()}</strong>
              </div>
            </article>
          </div>

          <div className="finance-analytics-grid">
            <article className="app-panel finance-chart-panel">
              <div className="panel-head">
                <h3>Fee Analytics</h3>
                <small>{finance?.pending_payments ?? 0} pending student payments</small>
              </div>
              <div className="finance-chart-bars" aria-label="School fee collection analytics">
                <div>
                  <span>Received</span>
                  <strong>{receivedPercent}%</strong>
                  <div className="finance-chart-track"><i style={{ width: `${receivedPercent}%` }} /></div>
                </div>
                <div>
                  <span>Outstanding</span>
                  <strong>{outstandingPercent}%</strong>
                  <div className="finance-chart-track warning"><i style={{ width: `${outstandingPercent}%` }} /></div>
                </div>
                <div>
                  <span>Spending</span>
                  <strong>{spendingPercentage}%</strong>
                  <div className="finance-chart-track warning"><i style={{ width: `${spendingPercentage}%` }} /></div>
                </div>
              </div>
            </article>

            <article className="app-panel">
              <div className="panel-head">
                <h3>{groupLabels.singular} Finance Statistics</h3>
                <small>{classFees.length} fee schedules</small>
              </div>
              <div className="class-finance-stat-list">
                {topClassStats.length ? topClassStats.map((fee) => (
                  <div key={fee.id} className="class-finance-stat">
                    <div>
                      <strong>{fee.class_label}</strong>
                      <span>{fee.title} - {fee.student_count || 0} students</span>
                    </div>
                    <div className="class-finance-meter"><i style={{ width: `${fee.collectionRate}%` }} /></div>
                    <small>{fee.collectionRate}% collected</small>
                  </div>
                )) : <p className="panel-empty">No {groupLabels.fee.toLowerCase()} statistics yet.</p>}
              </div>
            </article>
          </div>

          <LiveTransactionFeed
            transactions={transactionHistory}
            onRefresh={onLiveRefresh}
            onViewAll={() => openFinanceRecords("transactions")}
            formatAmount={formatFinanceAmount}
            active={financeSection === "overview"}
          />

          </>
          ) : null}

          {financeSection === "actions" ? (
          <section className="finance-actions-section" ref={tokenPurchaseRef}>
            <header className="finance-section-head">
              <h3>Finance Actions</h3>
              <p>Everything you can start from here. Each card stays collapsed until you open it, so the page shows only the form you are working in.</p>
            </header>

            <FinanceActionCard
              id="cash-payment"
              title="Record Payment"
              description="Log a payment taken at the front desk by cash, bank transfer, or POS. The parent is texted and emailed a receipt automatically."
              icon="currency-naira"
              open={openActionCard === "cash-payment"}
              onToggle={setOpenActionCard}
            >
              <form className="panel-form-grid" onSubmit={handleCashPaymentSubmit}>
                <label className="panel-field" style={{ position: "relative" }}>
                  Student ID / Admission No. / Email
                  <input
                    value={cashPaymentForm.student_id}
                    onChange={(event) => {
                      setCashPaymentStudentPicked(false);
                      setCashPaymentForm((current) => ({ ...current, student_id: event.target.value }));
                    }}
                    placeholder="e.g. STU0012 or Jane Doe"
                    autoComplete="off"
                    required
                  />
                  {cashPaymentStudentMatches.length ? (
                    <ul className="search-typeahead">
                      {cashPaymentStudentMatches.map((row) => (
                        <li key={row.id}>
                          <button
                            type="button"
                            onClick={() => {
                              setCashPaymentForm((current) => ({ ...current, student_id: row.student_id || row.id }));
                              setCashPaymentStudentPicked(true);
                            }}
                          >
                            <strong>{row.name || "Unnamed student"}</strong>
                            <small>{[row.student_id, row.class_name].filter(Boolean).join(" · ")}</small>
                          </button>
                        </li>
                      ))}
                    </ul>
                  ) : null}
                </label>
                <label className="panel-field">
                  Payment Method
                  <select
                    value={cashPaymentForm.payment_method}
                    onChange={(event) => setCashPaymentForm((current) => ({ ...current, payment_method: event.target.value }))}
                  >
                    {RECORDABLE_PAYMENT_METHODS.map((method) => (
                      <option key={method.value} value={method.value}>{method.label}</option>
                    ))}
                  </select>
                </label>
                <label className="panel-field">
                  Amount
                  <input
                    type="number"
                    min="1"
                    step="0.01"
                    value={cashPaymentForm.amount}
                    onChange={(event) => setCashPaymentForm((current) => ({ ...current, amount: event.target.value }))}
                    required
                  />
                </label>
                <label className="panel-field">
                  Payment received on
                  <input
                    type="date"
                    value={cashPaymentForm.received_on}
                    onChange={(event) => setCashPaymentForm((current) => ({ ...current, received_on: event.target.value }))}
                    required
                  />
                </label>
                <label className="panel-field full">
                  Note (optional)
                  <input
                    value={cashPaymentForm.note}
                    onChange={(event) => setCashPaymentForm((current) => ({ ...current, note: event.target.value }))}
                    placeholder="e.g. Term 2 fees, paid at the front desk"
                  />
                </label>
                <div className="panel-form-actions">
                  <button type="submit" disabled={!onCashPaymentRecord || anyBusy}>
                    {busyAction === "cashPayment" ? <><Spinner /> Recording...</> : "Record Payment"}
                  </button>
                </div>
              </form>
            </FinanceActionCard>

            <FinanceActionCard
              id="account-statement"
              title="Account Statement"
              description="Look up one student's full fee and payment history, optionally for a specific period, and download it as a statement."
              icon="results"
              open={openActionCard === "account-statement"}
              onToggle={setOpenActionCard}
            >
              <div className="panel-form-grid">
                <label className="panel-field" style={{ position: "relative" }}>
                  Student
                  <input
                    value={statementStudentQuery}
                    onChange={(event) => {
                      setStatementStudentPicked(null);
                      setStatementData(null);
                      setStatementError("");
                      setStatementStudentQuery(event.target.value);
                    }}
                    placeholder="Search by name, ID, or class"
                    autoComplete="off"
                  />
                  {statementStudentMatches.length ? (
                    <ul className="search-typeahead">
                      {statementStudentMatches.map((row) => (
                        <li key={row.id}>
                          <button
                            type="button"
                            onClick={() => {
                              setStatementStudentPicked(row);
                              setStatementStudentQuery(row.name || "");
                              setStatementData(null);
                              setStatementError("");
                            }}
                          >
                            <strong>{row.name || "Unnamed student"}</strong>
                            <small>{[row.student_id, row.class_name].filter(Boolean).join(" · ")}</small>
                          </button>
                        </li>
                      ))}
                    </ul>
                  ) : null}
                </label>
                <label className="panel-field">
                  From (optional)
                  <input
                    type="date"
                    value={statementRange.from}
                    onChange={(event) => setStatementRange((current) => ({ ...current, from: event.target.value }))}
                  />
                </label>
                <label className="panel-field">
                  To (optional)
                  <input
                    type="date"
                    value={statementRange.to}
                    onChange={(event) => setStatementRange((current) => ({ ...current, to: event.target.value }))}
                  />
                </label>
                <div className="panel-form-actions">
                  <button type="button" onClick={handleLoadStatement} disabled={!statementStudentPicked || anyBusy}>
                    {busyAction === "statement" ? <><Spinner /> Loading...</> : "Load Statement"}
                  </button>
                </div>
              </div>
              {statementError ? <p className="form-feedback error">{statementError}</p> : null}
              {statementData ? (
                <div className="finance-statement-result">
                  <div className="finance-statement-summary">
                    <div><small>Previous Balance</small><strong>{formatFinanceAmount(statementData.totals.previous_balance)}</strong></div>
                    <div><small>Total Billed</small><strong>{formatFinanceAmount(statementData.totals.total_billed)}</strong></div>
                    <div><small>Total Paid</small><strong>{formatFinanceAmount(statementData.totals.total_paid)}</strong></div>
                    <div><small>Current Billed Balance</small><strong>{formatFinanceAmount(statementData.totals.current_billed_balance)}</strong></div>
                    <div><small>Total Amount Due</small><strong>{formatFinanceAmount(statementData.totals.total_amount_due)}</strong></div>
                  </div>
                  <table className="finance-statement-table">
                    <thead><tr><th>Fee</th><th>Due</th><th>Amount</th><th>Paid</th><th>Status</th></tr></thead>
                    <tbody>
                      {statementData.fees.map((fee) => (
                        <tr key={fee.id}>
                          <td>{fee.title}</td>
                          <td>{formatDate(fee.due_date)}</td>
                          <td>{formatFinanceAmount(fee.amount)}</td>
                          <td>{formatFinanceAmount(fee.amount_paid)}</td>
                          <td>{fee.payment_status}</td>
                        </tr>
                      ))}
                      {!statementData.fees.length ? <tr><td colSpan={5}>No fees in this period.</td></tr> : null}
                    </tbody>
                  </table>
                  {(statementData.subscriptions || []).length ? (
                    <table className="finance-statement-table">
                      <thead><tr><th>Subscription</th><th>Next Billing</th><th>Cycles Billed</th><th>Status</th></tr></thead>
                      <tbody>
                        {statementData.subscriptions.map((subscription) => (
                          <tr key={subscription.id}>
                            <td>{subscription.plan_title}</td>
                            <td>{formatDate(subscription.next_billing_date)}</td>
                            <td>{subscription.cycles_billed}</td>
                            <td>{subscription.status}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  ) : null}
                  <table className="finance-statement-table">
                    <thead><tr><th>Payment</th><th>Date</th><th>Amount</th></tr></thead>
                    <tbody>
                      {statementData.bank_payments.map((payment) => (
                        <tr key={payment.id}>
                          <td>{(payment.payment_method || "Bank transfer")} - {payment.reference_code || payment.bank_reference}</td>
                          <td>{formatDate(payment.received_on || payment.created_at)}</td>
                          <td>{formatFinanceAmount(payment.amount)}</td>
                        </tr>
                      ))}
                      {statementData.online_payments.map((payment) => (
                        <tr key={payment.id}>
                          <td>Online payment - {payment.reference}</td>
                          <td>{formatDate(payment.created_at)}</td>
                          <td>{formatFinanceAmount(payment.amount)}</td>
                        </tr>
                      ))}
                      {!statementData.bank_payments.length && !statementData.online_payments.length ? (
                        <tr><td colSpan={3}>No payments in this period.</td></tr>
                      ) : null}
                    </tbody>
                  </table>
                  <table className="finance-statement-table">
                    <thead><tr><th>Financial Aid / Waiver</th><th>Status</th><th>Amount</th><th>Granted by</th><th><span className="visually-hidden">Actions</span></th></tr></thead>
                    <tbody>
                      {statementData.waivers.map((waiver) => (
                        <tr key={waiver.id}>
                          <td>{waiver.title}{waiver.reason ? <small> — {waiver.reason}</small> : null}</td>
                          <td>{waiver.status === "authorized" ? "Authorized" : "Memoed (pending)"}</td>
                          <td>{formatFinanceAmount(waiver.amount)}</td>
                          <td>{waiver.granted_by || "-"}</td>
                          <td className="table-action-cell">
                            <button
                              type="button"
                              className="table-action danger"
                              disabled={waiverDeleteBusyId === waiver.id}
                              onClick={() => handleDeleteWaiver(waiver.id)}
                            >
                              {waiverDeleteBusyId === waiver.id ? <><Spinner size={12} /> Removing...</> : "Remove"}
                            </button>
                          </td>
                        </tr>
                      ))}
                      {!statementData.waivers.length ? <tr><td colSpan={5}>No discounts or waivers granted in this period.</td></tr> : null}
                    </tbody>
                  </table>
                  <form className="panel-form-grid" onSubmit={handleGrantWaiver}>
                    <label className="panel-field">
                      Grant a discount/waiver
                      <input
                        type="text"
                        placeholder="e.g. Sibling discount"
                        value={waiverForm.title}
                        onChange={(event) => setWaiverForm((current) => ({ ...current, title: event.target.value }))}
                      />
                    </label>
                    <label className="panel-field">
                      Amount
                      <input
                        type="number"
                        min="0"
                        step="0.01"
                        value={waiverForm.amount}
                        onChange={(event) => setWaiverForm((current) => ({ ...current, amount: event.target.value }))}
                      />
                    </label>
                    <label className="panel-field">
                      Status
                      <select
                        value={waiverForm.status}
                        onChange={(event) => setWaiverForm((current) => ({ ...current, status: event.target.value }))}
                      >
                        <option value="authorized">Authorized (reduces amount due now)</option>
                        <option value="memoed">Memoed (pending, shown but not yet applied)</option>
                      </select>
                    </label>
                    <label className="panel-field full">
                      Reason (optional)
                      <input
                        type="text"
                        value={waiverForm.reason}
                        onChange={(event) => setWaiverForm((current) => ({ ...current, reason: event.target.value }))}
                      />
                    </label>
                    <div className="panel-form-actions">
                      <button type="submit" disabled={waiverBusy || !waiverForm.title.trim() || !waiverForm.amount}>
                        {waiverBusy ? <><Spinner size={12} /> Granting...</> : "Grant"}
                      </button>
                    </div>
                  </form>
                  <div className="panel-form-actions">
                    <button type="button" onClick={handleDownloadStatement}>Download Statement</button>
                  </div>
                </div>
              ) : null}
            </FinanceActionCard>

            {!isNonK12School ? (
            <FinanceActionCard
              id="generate-bill"
              title="Generate Bill"
              description="Design a branded tuition invoice with line items, due date, discount and tax, then publish it to whole classes."
              icon="money"
              open={openActionCard === "generate-bill"}
              onToggle={setOpenActionCard}
            >
              <p className="finance-action-note">Opens the bill designer, where you pick classes, add line items, set a due date, and publish.</p>
              <div className="panel-form-actions">
                <button type="button" onClick={handleOpenNewBill} disabled={!onBillSave}>Open bill designer</button>
                <button type="button" className="btn-secondary" onClick={() => openFinanceRecords("class-fees")}>View generated bills</button>
              </div>
            </FinanceActionCard>
            ) : null}

            {isNonK12School ? (
            <FinanceActionCard
              id="recurring-plan"
              title="Create Recurring Bill"
              description="A monthly charge billed on each student's own enrollment anniversary - never a shared, school-wide due date. Changing the amount later only affects cycles not yet billed."
              icon="money"
              open={openActionCard === "recurring-plan"}
              onToggle={setOpenActionCard}
            >
              <form onSubmit={handleCreateRecurringPlan}>
                <div className="panel-form-grid">
                  <label className="panel-field">Title<input value={recurringPlanForm.title} onChange={(event) => handleRecurringPlanFormChange("title", event.target.value)} placeholder="Monthly Feeding Fee" required /></label>
                  <label className="panel-field">Amount<input type="number" min="0" step="0.01" value={recurringPlanForm.amount} onChange={(event) => handleRecurringPlanFormChange("amount", event.target.value)} required /></label>
                  <label className="panel-field">Effective from<input type="date" value={recurringPlanForm.effective_start_date} onChange={(event) => handleRecurringPlanFormChange("effective_start_date", event.target.value)} required /></label>
                  <label className="panel-field">Ends on (optional)<input type="date" value={recurringPlanForm.effective_end_date} onChange={(event) => handleRecurringPlanFormChange("effective_end_date", event.target.value)} /></label>
                  <label className="panel-field full">
                    Classes
                    <div className="class-checkbox-list">
                      <label className="class-checkbox-row class-checkbox-all">
                        <input
                          type="checkbox"
                          checked={recurringPlanForm.applies_to_all_classes}
                          onChange={(event) => handleRecurringPlanFormChange("applies_to_all_classes", event.target.checked)}
                        />
                        All Classes
                      </label>
                      {classOptions.map((item) => {
                        const classId = item.id || item.value;
                        return (
                          <label className="class-checkbox-row" key={classId}>
                            <input
                              type="checkbox"
                              disabled={recurringPlanForm.applies_to_all_classes}
                              checked={recurringPlanForm.class_ids.includes(classId)}
                              onChange={(event) => {
                                const checked = event.target.checked;
                                handleRecurringPlanFormChange(
                                  "class_ids",
                                  checked
                                    ? [...recurringPlanForm.class_ids, classId]
                                    : recurringPlanForm.class_ids.filter((id) => id !== classId)
                                );
                              }}
                            />
                            {item.label || item.name}
                          </label>
                        );
                      })}
                    </div>
                  </label>
                  <label className="panel-field">Description (optional)<textarea value={recurringPlanForm.description} onChange={(event) => handleRecurringPlanFormChange("description", event.target.value)} /></label>
                </div>
                <div className="panel-field-row">
                  <label><input type="checkbox" checked={recurringPlanForm.auto_apply_to_new_students} onChange={(event) => handleRecurringPlanFormChange("auto_apply_to_new_students", event.target.checked)} /> Auto-enroll new students</label>
                </div>
                <div className="panel-form-actions">
                  <button type="submit" disabled={!onRecurringPlanSave}>Create bill</button>
                  <button type="button" className="btn-secondary" onClick={() => openFinanceRecords("recurring-billing")}>View recurring bills</button>
                </div>
              </form>
            </FinanceActionCard>
            ) : null}

            <FinanceActionCard
              id="one-time-charge"
              title="Create One-Time Bill"
              description="A single bill (registration, exam fee) applied once per eligible student, never recurring."
              icon="money"
              open={openActionCard === "one-time-charge"}
              onToggle={setOpenActionCard}
            >
              <form onSubmit={handleCreateOneTimeCharge}>
                <div className="panel-form-grid">
                  <label className="panel-field">Title<input value={oneTimeChargeForm.title} onChange={(event) => handleOneTimeChargeFormChange("title", event.target.value)} placeholder="Registration Fee" required /></label>
                  <label className="panel-field">Amount<input type="number" min="0" step="0.01" value={oneTimeChargeForm.amount} onChange={(event) => handleOneTimeChargeFormChange("amount", event.target.value)} required /></label>
                  <label className="panel-field">Effective from<input type="date" value={oneTimeChargeForm.effective_start_date} onChange={(event) => handleOneTimeChargeFormChange("effective_start_date", event.target.value)} required /></label>
                  <label className="panel-field">Expires on (optional)<input type="date" value={oneTimeChargeForm.expiry_date} onChange={(event) => handleOneTimeChargeFormChange("expiry_date", event.target.value)} /></label>
                  <label className="panel-field">Due in (days)<input type="number" min="0" step="1" value={oneTimeChargeForm.due_in_days} onChange={(event) => handleOneTimeChargeFormChange("due_in_days", event.target.value)} /></label>
                  <label className="panel-field full">
                    Classes
                    <div className="class-checkbox-list">
                      <label className="class-checkbox-row class-checkbox-all">
                        <input
                          type="checkbox"
                          checked={oneTimeChargeForm.applies_to_all_classes}
                          onChange={(event) => handleOneTimeChargeFormChange("applies_to_all_classes", event.target.checked)}
                        />
                        All Classes
                      </label>
                      {classOptions.map((item) => {
                        const classId = item.id || item.value;
                        return (
                          <label className="class-checkbox-row" key={classId}>
                            <input
                              type="checkbox"
                              disabled={oneTimeChargeForm.applies_to_all_classes}
                              checked={oneTimeChargeForm.class_ids.includes(classId)}
                              onChange={(event) => {
                                const checked = event.target.checked;
                                handleOneTimeChargeFormChange(
                                  "class_ids",
                                  checked
                                    ? [...oneTimeChargeForm.class_ids, classId]
                                    : oneTimeChargeForm.class_ids.filter((id) => id !== classId)
                                );
                              }}
                            />
                            {item.label || item.name}
                          </label>
                        );
                      })}
                    </div>
                  </label>
                  <label className="panel-field">Description (optional)<textarea value={oneTimeChargeForm.description} onChange={(event) => handleOneTimeChargeFormChange("description", event.target.value)} /></label>
                </div>
                <div className="panel-field-row">
                  <label><input type="checkbox" checked={oneTimeChargeForm.auto_apply_to_new_students} onChange={(event) => handleOneTimeChargeFormChange("auto_apply_to_new_students", event.target.checked)} /> Auto-apply to new students</label>
                </div>
                <div className="panel-form-actions">
                  <button type="submit" disabled={!onOneTimeChargeSave}>Create bill</button>
                  <button type="button" className="btn-secondary" onClick={() => openFinanceRecords("recurring-billing")}>View one-time bills</button>
                </div>
              </form>
            </FinanceActionCard>

            <FinanceActionCard
              id="edit-student-fee"
              title="Edit Student Fee"
              description="Override one student's fee after the class fee is already set - for a scholarship, discount, or a different payment plan. Future class-fee or bill changes won't touch it again."
              icon="money"
              open={openActionCard === "edit-student-fee"}
              onToggle={setOpenActionCard}
            >
              <p className="finance-action-note">Search for the student, or pick a class to browse everyone in it, then pick which fee to adjust.</p>
              <div className="panel-form-grid">
                <label className="panel-field" style={{ position: "relative" }}>
                  Student name or ID
                  <input
                    value={feeEditorSearch}
                    onChange={(event) => setFeeEditorSearch(event.target.value)}
                    placeholder="e.g. Jane Doe or STU0012"
                    autoComplete="off"
                  />
                  {feeEditorMatches.length ? (
                    <ul className="search-typeahead">
                      {feeEditorMatches.map((fee) => (
                        <li key={fee.id}>
                          <button type="button" onClick={() => startEditStudentFee(fee)}>
                            <strong>{fee.student_name || "Unnamed student"}{fee.is_customized ? " · Customized" : ""}</strong>
                            <small>{[fee.student_identifier, fee.class_label, fee.title, formatFinanceAmount(fee.amount)].filter(Boolean).join(" · ")}</small>
                          </button>
                        </li>
                      ))}
                    </ul>
                  ) : null}
                </label>
                <label className="panel-field">
                  Class
                  <select value={feeEditorClass} onChange={(event) => setFeeEditorClass(event.target.value)}>
                    <option value="">All classes</option>
                    {feeEditorClassOptions.map((label) => (
                      <option key={label} value={label}>{label}</option>
                    ))}
                  </select>
                </label>
              </div>
              {(normalizedFeeEditorSearch.length >= 2 || feeEditorClass) && !feeEditorMatches.length ? (
                <p className="form-hint">No student fee matches that search.</p>
              ) : null}
              <div className="panel-form-actions">
                <button type="button" className="btn-secondary" onClick={() => openFinanceRecords("student-fees")}>View all student fees</button>
              </div>
            </FinanceActionCard>

            <FinanceActionCard
              id="assign-tokens"
              title="Assign Tokens"
              description="Activate student logins - one student, everyone inactive, or only those who have paid at least half."
              icon="check"
              open={openActionCard === "assign-tokens"}
              onToggle={setOpenActionCard}
            >
                <form className="panel-form" onSubmit={handleCreditAssignSubmit}>
                  <div className="panel-form-grid">
                    <label className="panel-field">Scope<select value={creditAssignForm.scope} onChange={(event) => setCreditAssignForm((current) => ({ ...current, scope: event.target.value, student_id: event.target.value === "student" ? current.student_id : "" }))}><option value="student">Selected inactive student</option><option value="all">All inactive students ({creditSummary.eligible_all || 0})</option><option value="paid_50">Paid 50% and above ({creditSummary.eligible_paid_50 || 0})</option></select></label>
                    <label className="panel-field">Tokens to assign<input type="number" min="1" value={creditAssignForm.months} onChange={(event) => setCreditAssignForm((current) => ({ ...current, months: event.target.value }))} /></label>
                    {creditAssignForm.scope === "student" && (
                      <>
                        <label className="panel-field">Search inactive student<input value={creditStudentSearch} onChange={(event) => setCreditStudentSearch(event.target.value)} placeholder="Name, email, or student ID" /></label>
                        <label className="panel-field">Assign to inactive student<select value={creditAssignForm.student_id} onChange={(event) => setCreditAssignForm((current) => ({ ...current, student_id: event.target.value }))}><option value="">Select inactive student</option>{filteredInactiveCreditRows.map((row) => (<option key={row.student_id} value={row.student_id}>{row.student_name || "Unnamed student"}{row.student_identifier ? ` - ${row.student_identifier}` : ""}{row.student_email ? ` - ${row.student_email}` : ""}</option>))}</select></label>
                      </>
                    )}
                  </div>
                  {creditAssignForm.scope === "student" && !filteredInactiveCreditRows.length && (
                    <p className="form-hint">No inactive student matches that search.</p>
                  )}
                  <div className="panel-form-actions">
                    <button type="submit" disabled={!onAssignCredits || anyBusy}>
                      {busyAction === "creditAssign" ? <><Spinner /> Assigning...</> : "Assign tokens"}
                    </button>
                    <button type="button" className="table-action" onClick={handleRunAutoCredits} disabled={!onRunAutoCredits || anyBusy}>
                      {busyAction === "creditAutoAssign" ? <><Spinner size={12} /> Running...</> : "Run auto assign"}
                    </button>
                  </div>
                </form>
                {excludedCreditRows.length > 0 && (
                  <div className="inactive-students-list" style={{ marginTop: "0.75rem" }}>
                    <p className="finance-action-note">Excluded from token assignment (inactive 15+ days with no login credit):</p>
                    {excludedCreditRows.map((row) => (
                      <div className="inactive-student-row" key={row.student_id}>
                        <div className="inactive-student-details">
                          <p>{row.student_name || "Unnamed student"}</p>
                          <span>
                            {row.student_identifier ? `${row.student_identifier} - ` : ""}
                            {row.class_name}
                          </span>
                        </div>
                        <button
                          type="button"
                          className="table-action"
                          onClick={() => handleIncludeExcludedStudent(row.student_id)}
                          disabled={!onIncludeCredit || busyAction === `includeCredit:${row.student_id}`}
                        >
                          {busyAction === `includeCredit:${row.student_id}` ? <Spinner size={12} /> : "Include back"}
                        </button>
                      </div>
                    ))}
                  </div>
                )}
                <form className="panel-form" onSubmit={handleCreditSettingsSubmit}>
                  <div className="panel-form-grid">
                    <label className="panel-field">Auto assignment<select value={creditSettingsForm.enabled ? "on" : "off"} onChange={(event) => setCreditSettingsForm((current) => ({ ...current, enabled: event.target.value === "on" }))}><option value="off">Off</option><option value="on">On</option></select></label>
                    <label className="panel-field">Auto scope<select value={creditSettingsForm.scope} onChange={(event) => setCreditSettingsForm((current) => ({ ...current, scope: event.target.value }))}><option value="all">All inactive students</option><option value="paid_50">Paid 50% and above</option></select></label>
                  </div>
                  <div className="panel-form-actions">
                    <button type="submit" disabled={!onCreditSettings || anyBusy}>
                      {busyAction === "creditSettings" ? <><Spinner /> Saving...</> : "Save token settings"}
                    </button>
                  </div>
                </form>
            </FinanceActionCard>

            <FinanceActionCard
              id="buy-tokens"
              title="Buy Tokens"
              description="Top up the school's activation token balance, then verify the payment reference."
              icon="money"
              open={openActionCard === "buy-tokens"}
              onToggle={setOpenActionCard}
            >
                <div className="activation-credit-summary">
                  <span>Balance <strong>{Number(creditSummary.available_credits ?? creditPool.balance ?? 0).toLocaleString()}</strong></span>
                  <span>Active <strong>{Number(creditSummary.active_students || 0).toLocaleString()}</strong></span>
                  <span>Inactive <strong>{Number(creditSummary.inactive_students || 0).toLocaleString()}</strong></span>
                  <span>Excluded <strong>{Number(creditSummary.excluded_students || 0).toLocaleString()}</strong></span>
                </div>
                <form className="panel-form" onSubmit={handleCreditPurchaseSubmit}>
                  <div className="panel-form-grid">
                    <label className="panel-field">Tokens to buy<input type="number" min="1" value={creditPurchaseForm.credits} onChange={(event) => setCreditPurchaseForm({ credits: event.target.value })} placeholder="100" /></label>
                    <label className="panel-field">Estimated total<input value={formatFinanceAmount(Math.max(requestedCreditCount, 0) * tokenUnitPrice)} readOnly /></label>
                    <label className="panel-field">Bonus tokens<input value={bonusCreditCount ? `${bonusCreditCount} bonus` : "No bonus"} readOnly /></label>
                  </div>
                  <div className="panel-form-actions">
                    <button type="submit" disabled={!onPurchaseCredits || requestedCreditCount < 1 || anyBusy}>
                      {busyAction === "creditPurchase" ? <><Spinner /> Starting...</> : "Buy tokens"}
                    </button>
                    {creditPurchaseUrl ? <a className="table-action" href={creditPurchaseUrl} target="_blank" rel="noreferrer">Open checkout</a> : null}
                  </div>
                </form>
                <form className="panel-form inline-credit-form" onSubmit={handleCreditVerifySubmit}>
                  <label className="panel-field full">Payment reference<input value={creditPurchaseReference} onChange={(event) => setCreditPurchaseReference(event.target.value)} placeholder="Flutterwave reference" /></label>
                  <button type="submit" disabled={!onVerifyCredits || !creditPurchaseReference || anyBusy}>
                    {busyAction === "creditVerify" ? <><Spinner /> Verifying...</> : "Verify payment"}
                  </button>
                </form>
            </FinanceActionCard>

            <FinanceActionCard
              id="virtual-accounts"
              title="Provision Virtual Accounts"
              description="Give each parent a dedicated account number so their bank transfers reconcile on their own."
              icon="requests"
              open={openActionCard === "virtual-accounts"}
              onToggle={setOpenActionCard}
            >
              {vaActionMessage ? <p className="form-feedback success">{vaActionMessage}</p> : null}
              {vaActionError ? <p className="form-feedback error">{vaActionError}</p> : null}
              {vaListError ? <p className="form-feedback error">{vaListError}</p> : null}
              {vaStudentsWithoutAccount.length ? (
                <>
                  <div className="panel-form-actions" style={{ margin: "0 0 0.75rem" }}>
                    <input
                      type="text"
                      placeholder="Search for a student, class, or guardian"
                      value={vaProvisionSearch}
                      onChange={(event) => setVaProvisionSearch(event.target.value)}
                      style={{ maxWidth: "320px" }}
                    />
                  </div>
                  <div className="bulk-controls-row">
                    <label className="bulk-select-label">
                      <input type="checkbox" checked={allVaStudentsSelected} onChange={toggleSelectAllVaStudents} />
                      Select all ({filteredVaStudentsWithoutAccount.length})
                    </label>
                    <span className="bulk-selected-count">{vaSelectedStudentIds.size} selected</span>
                    <button
                      type="button"
                      className="table-action active"
                      disabled={anyBusy || vaSelectedStudentIds.size === 0}
                      onClick={handleBulkProvisionVirtualAccounts}
                    >
                      {vaBulkProvisioning ? <><Spinner size={12} /> Provisioning...</> : `Provision selected (${vaSelectedStudentIds.size})`}
                    </button>
                  </div>
                  <div className="table-scroll">
                    <table className="data-table">
                      <thead>
                        <tr>
                          <th style={{ width: "2.5rem", textAlign: "center" }}>
                            <input type="checkbox" title="Select all visible" checked={allVaStudentsSelected} onChange={toggleSelectAllVaStudents} />
                          </th>
                          <th>Student (no account yet)</th>
                          <th>Class</th>
                          <th>Guardian</th>
                          <th>Email</th>
                          <th>Action</th>
                        </tr>
                      </thead>
                      <tbody>
                        {filteredVaStudentsWithoutAccount.map((row) => (
                          <tr key={row.student_id} className={vaSelectedStudentIds.has(row.student_id) ? "bulk-row-selected" : undefined}>
                            <td style={{ textAlign: "center" }}>
                              <input
                                type="checkbox"
                                checked={vaSelectedStudentIds.has(row.student_id)}
                                onChange={() => toggleVaStudentSelected(row.student_id)}
                              />
                            </td>
                            <td>{row.student_name}</td>
                            <td>{row.class_name}</td>
                            <td>{row.parent_name}</td>
                            <td>{row.parent_email}</td>
                            <td>
                              <button
                                type="button"
                                className="table-action active"
                                onClick={() => handleProvisionVirtualAccount(row.parent_id)}
                                disabled={anyBusy}
                              >
                                {vaBusyParentId === row.parent_id ? <><Spinner size={12} /> Provisioning...</> : "Provision Account"}
                              </button>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                  {vaBulkResult?.results?.some((item) => item.status !== "ok") ? (
                    <div className="bulk-result error">
                      <ul>
                        {vaBulkResult.results
                          .filter((item) => item.status !== "ok")
                          .map((item, index) => (
                            <li key={index}>{item.student_name}: {item.message}</li>
                          ))}
                      </ul>
                    </div>
                  ) : null}
                </>
              ) : (
                <p className="panel-empty">Every guardian on file already has a virtual account.</p>
              )}
              <div className="panel-form-actions">
                <button type="button" className="btn-secondary" onClick={() => openFinanceRecords("virtual-accounts")}>View assigned accounts</button>
              </div>
            </FinanceActionCard>

            <FinanceActionCard
              id="settlement-account"
              title="Settlement Bank Account"
              description="The account parents' transfers settle into. Required before virtual accounts can be provisioned."
              icon="currency-naira"
              open={openActionCard === "settlement-account"}
              onToggle={setOpenActionCard}
            >
                {subaccountMessage ? <p className="form-feedback success">{subaccountMessage}</p> : null}
                {subaccountError ? <p className="form-feedback error">{subaccountError}</p> : null}
                <form className="panel-form" onSubmit={handleSubaccountSetupSubmit}>
                  <div className="panel-form-grid">
                    <label className="panel-field full">
                      Settlement bank
                      <input
                        list="settlement-bank-options"
                        value={subaccountBankQuery}
                        onChange={(event) => handleSubaccountBankQueryChange(event.target.value)}
                        placeholder={subaccountBanksLoading ? "Loading banks..." : "Start typing to search banks"}
                        autoComplete="off"
                        required
                      />
                      <datalist id="settlement-bank-options">
                        {subaccountBanks.map((bank) => (
                          <option key={bank.code} value={bank.name} />
                        ))}
                      </datalist>
                      {subaccountBankQuery && !subaccountForm.bank_code ? (
                        <small className="field-note">No matching bank - pick one from the suggestions.</small>
                      ) : null}
                    </label>
                    <label className="panel-field">
                      Account number
                      <input
                        value={subaccountForm.account_number}
                        onChange={(event) => setSubaccountForm((current) => ({ ...current, account_number: event.target.value.replace(/\D/g, "").slice(0, 10), account_name: "" }))}
                        placeholder="0123456789"
                        maxLength={10}
                        inputMode="numeric"
                        required
                      />
                    </label>
                    <label className="panel-field">
                      Account name
                      <input
                        value={resolveLoading ? "" : subaccountForm.account_name}
                        onChange={(event) => setSubaccountForm((current) => ({ ...current, account_name: event.target.value }))}
                        placeholder={resolveLoading ? "Fetching account name…" : "Auto-filled after account number"}
                        readOnly={resolveLoading}
                        required
                      />
                      {resolveError ? <small className="field-note" style={{ color: "#ef4444" }}>{resolveError}</small> : null}
                    </label>
                  </div>

                  {adminWallet.subaccount_code ? (
                    <div className="panel-form-grid subaccount-step-up">
                      <p className="panel-form-note">
                        Changing the account fees already settle into needs your password and a one-time code sent to your email.
                      </p>
                      <label className="panel-field">
                        Your password
                        <input
                          type="password"
                          value={subaccountPassword}
                          onChange={(event) => setSubaccountPassword(event.target.value)}
                          placeholder="Current password"
                          autoComplete="current-password"
                          required
                        />
                      </label>
                      <label className="panel-field">
                        Verification code
                        <div className="panel-field-inline">
                          <input
                            value={subaccountOtpCode}
                            onChange={(event) => setSubaccountOtpCode(event.target.value.replace(/\D/g, "").slice(0, 6))}
                            placeholder="6-digit code"
                            inputMode="numeric"
                            maxLength={6}
                            required
                          />
                          <button
                            type="button"
                            className="btn-secondary"
                            onClick={handleRequestSubaccountOtp}
                            disabled={!onRequestSubaccountOtp || subaccountOtpSending || anyBusy}
                          >
                            {subaccountOtpSending ? <Spinner size={12} /> : subaccountOtpChallenge ? "Resend code" : "Send code"}
                          </button>
                        </div>
                        {subaccountOtpMessage ? <small className="field-note">{subaccountOtpMessage}</small> : null}
                      </label>
                    </div>
                  ) : null}

                  <div className="panel-form-actions">
                    <button type="submit" disabled={!onPaystackSubaccountSetup || anyBusy}>
                      {busyAction === "subaccount" ? <><Spinner /> Saving...</> : adminWallet.subaccount_code ? "Update bank account" : "Create subaccount"}
                    </button>
                  </div>
                </form>
            </FinanceActionCard>

          </section>
          ) : null}

          {financeSection === "records" ? (
          <section className="finance-records-section">
            <header className="finance-section-head">
              <h3>Finance Records</h3>
              <p>Everything already saved. Pick a record type - each shows the most recent entries, with More to open the full history.</p>
            </header>

            <nav className="finance-record-nav" aria-label="Record types">
              {FINANCE_RECORD_TABS.map((tab) => (
                <button
                  key={tab.key}
                  type="button"
                  className={`finance-record-tab${recordSection === tab.key ? " active" : ""}`}
                  onClick={() => setRecordSection(tab.key)}
                  aria-current={recordSection === tab.key ? "true" : undefined}
                >
                  {tab.label}
                </button>
              ))}
            </nav>

            {activeRecordTab?.action
              && (activeRecordTab.action !== "generate-bill" || !isNonK12School)
              && (activeRecordTab.action !== "recurring-plan" || isNonK12School) ? (
              <p className="finance-record-crosslink">
                Need to add one?{" "}
                <button type="button" className="link-button" onClick={() => openFinanceAction(activeRecordTab.action)}>
                  Go to {FINANCE_ACTION_LABELS[activeRecordTab.action]}
                </button>
              </p>
            ) : null}

            {recordSection === "cash-payments" ? (
              <article className="app-panel finance-record-panel">
                <div className="mobile-section-head">
                  <h3>Payments</h3>
                  <small>{cashPaymentRows.length} payment record{cashPaymentRows.length === 1 ? "" : "s"}</small>
                </div>
              <div className="table-scroll">
                <table className="data-table">
                  <thead><tr><th>Student</th><th>Receipt</th><th>Method</th><th>Note</th><th>Amount</th><th>Applied</th><th>Status</th><th>Receipt Delivery</th><th>Date</th><th>Print</th></tr></thead>
                  <tbody>{cashPaymentRows.length ? visibleCashPaymentRows.map(renderCashPaymentRow) : <tr><td colSpan="10">No payments recorded yet.</td></tr>}</tbody>
                </table>
                {renderFinanceMoreButton("cashPaymentHistory", cashPaymentRows.length)}
              </div>
              </article>
            ) : null}

            {recordSection === "dva-payments" ? (
              <article className="app-panel finance-record-panel">
                <div className="mobile-section-head">
                  <h3>DVA</h3>
                  <small>{dvaPaymentRows.length} payment record{dvaPaymentRows.length === 1 ? "" : "s"}</small>
                </div>
              <div className="table-scroll">
                <table className="data-table">
                  <thead><tr><th>Date</th><th>Parent</th><th>Reference</th><th>Amount</th><th>Status</th><th>Receipt</th></tr></thead>
                  <tbody>{dvaPaymentRows.length ? visibleDvaPaymentRows.map(renderDvaPaymentRow) : <tr><td colSpan="6">No DVA payments recorded yet.</td></tr>}</tbody>
                </table>
                {renderFinanceMoreButton("dvaPaymentHistory", dvaPaymentRows.length)}
              </div>
              </article>
            ) : null}

            {recordSection === "student-payments" ? (
              <article className="app-panel finance-record-panel">
                <div className="mobile-section-head">
                  <h3>Student Payment Records</h3>
                  <small>{filteredPaymentRows.length} students</small>
                </div>
              <div className="table-scroll">
                <div className="bill-history-filters">
                  <select value={paymentClassFilter} onChange={(event) => setPaymentClassFilter(event.target.value)}>
                    <option value="">All classes</option>
                    {classOptions.map((item) => (
                      <option key={item.id} value={String(item.id)}>{item.label}</option>
                    ))}
                  </select>
                </div>
                <AttendanceReportExportButtons
                  session={session}
                  pdfEndpoint={`/api/finance/admin/student-fees/by-class.pdf${paymentClassFilter ? `?class_id=${paymentClassFilter}` : ""}`}
                  csvEndpoint={`/api/finance/admin/student-fees/by-class.csv${paymentClassFilter ? `?class_id=${paymentClassFilter}` : ""}`}
                  filenameBase={`student-fees-${paymentClassFilter ? (classOptions.find((item) => String(item.id) === paymentClassFilter)?.label || "class") : "all-classes"}`}
                />
                <table className="data-table">
                  <thead><tr><th>Student</th><th>{groupLabels.singular}</th><th>Status</th><th>Expected</th><th>Paid</th><th>Balance</th></tr></thead>
                  <tbody>{filteredPaymentRows.length ? visiblePaymentRows.map(renderStudentPaymentRow) : <tr><td colSpan="6">No student payments found.</td></tr>}</tbody>
                </table>
                {renderFinanceMoreButton("studentPayments", filteredPaymentRows.length)}
              </div>
              </article>
            ) : null}

            {recordSection === "student-fees" ? (
              <article className="app-panel finance-record-panel">
                <div className="mobile-section-head">
                  <h3>Student Fees</h3>
                  <small>{studentFeeRows.length} fees generated</small>
                </div>
              <div className="table-scroll">
                <table className="data-table">
                  <thead><tr><th>Student</th><th>{groupLabels.singular}</th><th>Fee</th><th>Amount</th><th>Paid</th><th>Balance</th><th>Status</th><th>Edit</th></tr></thead>
                  <tbody>{studentFeeRows.length ? visibleStudentFeeRows.map(renderStudentFeeRow) : <tr><td colSpan="8">No student fees generated yet.</td></tr>}</tbody>
                </table>
                {renderFinanceMoreButton("studentFees", studentFeeRows.length)}
              </div>
              </article>
            ) : null}

            {recordSection === "class-fees" ? (
              <article className="app-panel finance-record-panel">
                <div className="mobile-section-head">
                  <h3>{`${groupLabels.fee} Schedule`}</h3>
                  <small>{classFees.length} fee schedules</small>
                </div>
              <div className="table-scroll">
                <table className="data-table">
                  <thead><tr><th>{groupLabels.singular}</th><th>Fee</th><th>Students</th><th>Expected</th><th>Received</th><th>Due</th><th>Action</th></tr></thead>
                  <tbody>{classFees.length ? visibleClassFees.map(renderClassFeeRow) : <tr><td colSpan="7">No {groupLabels.fee.toLowerCase()} configured yet.</td></tr>}</tbody>
                </table>
                {renderFinanceMoreButton("classFees", classFees.length)}
              </div>
              </article>
            ) : null}

            {recordSection === "class-fees" ? (
              <article className="app-panel finance-record-panel">
                <div className="mobile-section-head">
                  <h3>Generated Bills</h3>
                  <small>{bills.length} bills</small>
                </div>
              <div className="table-scroll">
                <div className="bill-history-filters">
                  <input
                    placeholder="Search by title"
                    value={billFilters.title}
                    onChange={(event) => setBillFilters((current) => ({ ...current, title: event.target.value }))}
                  />
                  <select value={billFilters.class_id} onChange={(event) => setBillFilters((current) => ({ ...current, class_id: event.target.value }))}>
                    <option value="">All classes</option>
                    {classOptions.map((item) => (
                      <option key={item.id || item.value || item.name} value={item.id || item.value || item.school_class || item.name}>{item.label || item.name || item.class_label || item.value}</option>
                    ))}
                  </select>
                  <select value={billFilters.status} onChange={(event) => setBillFilters((current) => ({ ...current, status: event.target.value }))}>
                    <option value="">All statuses</option>
                    <option value="draft">Draft</option>
                    <option value="published">Published</option>
                    <option value="cancelled">Cancelled</option>
                  </select>
                  <select value={billFilters.payment_status} onChange={(event) => setBillFilters((current) => ({ ...current, payment_status: event.target.value }))}>
                    <option value="">Any payment status</option>
                    <option value="sent">Sent</option>
                    <option value="viewed">Viewed</option>
                    <option value="partial">Partially Paid</option>
                    <option value="paid">Paid</option>
                    <option value="overdue">Overdue</option>
                  </select>
                  {billTermOptions.length ? (
                    <select value={billFilters.term_id} onChange={(event) => setBillFilters((current) => ({ ...current, term_id: event.target.value }))}>
                      <option value="">All terms</option>
                      {billTermOptions.map((item) => (
                        <option key={item.id} value={item.id}>{item.name}</option>
                      ))}
                    </select>
                  ) : null}
                  <button type="button" className="table-action" onClick={loadBills} disabled={billsLoading}>
                    {billsLoading ? <><Spinner size={12} /> Loading...</> : "Search"}
                  </button>
                </div>
                {billsError ? <p className="form-feedback error">{billsError}</p> : null}
                {billActionError ? <p className="form-feedback error">{billActionError}</p> : null}
                <table className="data-table">
                  <thead><tr><th>Title</th><th>Classes</th><th>Total</th><th>Invoices</th><th>Status</th><th>Due</th><th>Action</th></tr></thead>
                  <tbody>
                    {bills.length ? bills.map((bill) => (
                      <tr key={bill.id}>
                        <td>{bill.title}</td>
                        <td>{(bill.class_labels || []).join(", ") || "-"}</td>
                        <td>{formatFinanceAmount(bill.total)}</td>
                        <td>{bill.invoice_count || 0}</td>
                        <td><span className={`finance-status status-${bill.invoice_status}`}>{billStatusLabel(bill.invoice_status)}</span></td>
                        <td>{bill.due_date ? formatDate(bill.due_date) : "-"}</td>
                        <td>
                          <div className="table-actions-inline">
                            {bill.status !== "cancelled" ? (
                              <button type="button" className="table-action" onClick={() => handleOpenEditBill(bill)}>Edit</button>
                            ) : null}
                            {bill.status === "draft" ? (
                              <button type="button" className="table-action" onClick={() => handleBillPublish(bill.id)} disabled={billActionBusyId === bill.id}>
                                {billActionBusyId === bill.id ? <><Spinner size={12} /> Working...</> : "Publish"}
                              </button>
                            ) : null}
                            {bill.status === "published" ? (
                              <button type="button" className="table-action" onClick={() => setSendingBill(bill)}>{bill.invoice_status === "sent" || bill.invoice_status === "viewed" ? "Resend" : "Send"}</button>
                            ) : null}
                            <button type="button" className="table-action" onClick={() => handleBillDuplicate(bill.id)} disabled={billActionBusyId === bill.id}>
                              {billActionBusyId === bill.id ? <><Spinner size={12} /> Working...</> : "Duplicate"}
                            </button>
                            <button type="button" className="table-action" onClick={() => handlePrintBillDocument(bill)}>Print</button>
                            <button type="button" className="table-action danger" onClick={() => handleBillDelete(bill.id)} disabled={billActionBusyId === bill.id}>
                              {billActionBusyId === bill.id ? <><Spinner size={12} /> Working...</> : "Delete"}
                            </button>
                          </div>
                        </td>
                      </tr>
                    )) : <tr><td colSpan="7">{billsLoading ? "Loading bills..." : "No bills generated yet."}</td></tr>}
                  </tbody>
                </table>
              </div>
              </article>
            ) : null}

            {recordSection === "recurring-billing" ? (
              <article className="app-panel finance-record-panel">
                <div className="mobile-section-head">
                  <h3>Recurring Bills</h3>
                  <small>{recurringPlans.length} bill{recurringPlans.length === 1 ? "" : "s"}</small>
                </div>
                {recurringPlansError ? <p className="form-feedback error">{recurringPlansError}</p> : null}
                <div className="table-scroll">
                  <table className="data-table">
                    <thead><tr><th>Title</th><th>Amount</th><th>Classes</th><th>Starts</th><th>Auto-apply</th><th>Subscribers</th><th>Status</th><th>Action</th></tr></thead>
                    <tbody>
                      {recurringPlans.length ? recurringPlans.map((plan) => (
                        <tr key={plan.id}>
                          <td>{plan.title}</td>
                          <td>{formatFinanceAmount(plan.amount)}</td>
                          <td>{plan.applies_to_all_classes ? "All classes" : (plan.class_labels || []).join(", ") || "-"}</td>
                          <td>{formatDate(plan.effective_start_date)}</td>
                          <td>{plan.auto_apply_to_new_students ? "Yes" : "No"}</td>
                          <td>{plan.subscriber_count || 0}</td>
                          <td><span className={`finance-status status-${plan.status}`}>{plan.status}</span></td>
                          <td>
                            {plan.status !== "archived" ? (
                              <button type="button" className="table-action danger" onClick={() => handleArchiveRecurringPlan(plan.id)}>Archive</button>
                            ) : null}
                          </td>
                        </tr>
                      )) : <tr><td colSpan="8">{recurringPlansLoading ? "Loading..." : "No recurring bills yet."}</td></tr>}
                    </tbody>
                  </table>
                </div>
              </article>
            ) : null}

            {recordSection === "recurring-billing" ? (
              <article className="app-panel finance-record-panel">
                <div className="mobile-section-head">
                  <h3>One-Time Bills</h3>
                  <small>{oneTimeCharges.length} bill{oneTimeCharges.length === 1 ? "" : "s"}</small>
                </div>
                {oneTimeChargesError ? <p className="form-feedback error">{oneTimeChargesError}</p> : null}
                <div className="table-scroll">
                  <table className="data-table">
                    <thead><tr><th>Title</th><th>Amount</th><th>Classes</th><th>Starts</th><th>Due in</th><th>Applied</th><th>Status</th><th>Action</th></tr></thead>
                    <tbody>
                      {oneTimeCharges.length ? oneTimeCharges.map((charge) => (
                        <tr key={charge.id}>
                          <td>{charge.title}</td>
                          <td>{formatFinanceAmount(charge.amount)}</td>
                          <td>{charge.applies_to_all_classes ? "All classes" : (charge.class_labels || []).join(", ") || "-"}</td>
                          <td>{formatDate(charge.effective_start_date)}</td>
                          <td>{charge.due_in_days} day{charge.due_in_days === 1 ? "" : "s"}</td>
                          <td>{charge.applied_count || 0}</td>
                          <td><span className={`finance-status status-${charge.status}`}>{charge.status}</span></td>
                          <td>
                            <div className="table-actions-inline">
                              <button type="button" className="table-action" onClick={() => handleApplyOneTimeCharge(charge.id)}>Apply to classes</button>
                              {charge.status !== "archived" ? (
                                <button type="button" className="table-action danger" onClick={() => handleArchiveOneTimeCharge(charge.id)}>Archive</button>
                              ) : null}
                            </div>
                          </td>
                        </tr>
                      )) : <tr><td colSpan="8">{oneTimeChargesLoading ? "Loading..." : "No one-time bills yet."}</td></tr>}
                    </tbody>
                  </table>
                </div>
              </article>
            ) : null}

            {recordSection === "transactions" ? (
              <article className="app-panel finance-record-panel">
                <div className="mobile-section-head">
                  <h3>Transaction History</h3>
                  <small>{recentTransactions.length} recent transactions</small>
                </div>
              <div className="table-scroll">
                <table className="data-table">
                  <thead><tr><th>Date</th><th>Description</th><th>Status</th><th>Amount</th><th>Action</th></tr></thead>
                  <tbody>{recentTransactions.length ? recentTransactions.map((item) => (<tr key={item.id || item.reference || item.description}><td>{formatFinanceHistoryDate(item.received_on, item.created_at || item.date)}</td><td>{item.narration || item.description || item.tx_type || item.type || item.reference || "School finance transaction"}</td><td><span className={`finance-status status-${item.status || "pending"}`}>{item.status || "pending"}</span></td><td>{formatFinanceAmount(item.amount || item.value)}</td><td><button type="button" className="table-action" onClick={() => handlePrintTransactionReceipt(item)}>Receipt</button></td></tr>)) : <tr><td colSpan="5">No transactions yet.</td></tr>}</tbody>
                </table>
              </div>
              </article>
            ) : null}

            {recordSection === "token-activity" ? (
              <article className="app-panel finance-record-panel">
                <div className="mobile-section-head">
                  <h3>Token Activity</h3>
                  <small>{creditRows.length} student token records</small>
                </div>
              <div className="table-scroll">
                <table className="data-table">
                  <thead><tr><th>Student</th><th>Status</th><th>Assigned</th><th>Active Until</th><th>Inactive Since</th><th>Excluded</th></tr></thead>
                  <tbody>{creditRows.length ? visibleCreditRows.map(renderTokenActivityRow) : <tr><td colSpan="6">No activation token records yet.</td></tr>}</tbody>
                </table>
                {renderFinanceMoreButton("activationAlerts", creditRows.length)}
              </div>
              </article>
            ) : null}

            {recordSection === "token-purchases" ? (
              <article className="app-panel finance-record-panel">
                <div className="mobile-section-head">
                  <h3>Token Purchases</h3>
                  <small>{creditPurchaseHistory.length} purchases</small>
                </div>
              <div className="table-scroll">
                <table className="data-table">
                  <thead><tr><th>Date</th><th>Reference</th><th>Tokens</th><th>Amount</th><th>Status</th></tr></thead>
                  <tbody>{creditPurchaseHistory.length ? visibleCreditPurchaseHistory.map(renderTokenPurchaseRow) : <tr><td colSpan="5">No token purchases yet.</td></tr>}</tbody>
                </table>
                {renderFinanceMoreButton("creditHistory", creditPurchaseHistory.length)}
              </div>
              </article>
            ) : null}

            {recordSection === "virtual-accounts" ? (
              <article className="app-panel finance-record-panel">
                <div className="mobile-section-head">
                  <h3>Virtual Accounts</h3>
                  <small>{filteredVaAccounts.length} assigned accounts</small>
                </div>
              <div className="panel-form-actions" style={{ margin: "0.5rem 0 0.75rem" }}>
                <input
                  type="text"
                  placeholder="Search by parent, email, or account number"
                  value={vaSearch}
                  onChange={(event) => setVaSearch(event.target.value)}
                  style={{ maxWidth: "320px" }}
                />
                <button type="button" onClick={loadVirtualAccountsList} disabled={anyBusy}>
                  {vaListLoading ? <><Spinner size={12} /> Refreshing...</> : "Refresh"}
                </button>
              </div>
              <div className="table-scroll">
                <table className="data-table">
                  <thead><tr><th>Parent</th><th>Account Number</th><th>Bank</th><th>Provider</th><th>Status</th><th>Action</th></tr></thead>
                  <tbody>
                    {filteredVaAccounts.length ? filteredVaAccounts.map((row) => (
                      <tr key={row.parent_id}>
                        <td>{row.parent_name}<small>{row.parent_email}</small></td>
                        <td>{row.account_number}</td>
                        <td>{row.bank_name}</td>
                        <td>{row.provider === "paystack" ? "Automated" : row.provider}</td>
                        <td><span className={`finance-status status-${row.is_active ? "paid" : "pending"}`}>{row.is_active ? "active" : "inactive"}</span></td>
                        <td>
                          {row.provider === "paystack" ? (
                            <button
                              type="button"
                              className="table-action"
                              onClick={() => handleProvisionVirtualAccount(row.parent_id)}
                              disabled={anyBusy}
                            >
                              {vaBusyParentId === row.parent_id ? <><Spinner size={12} /> Working...</> : "Re-provision"}
                            </button>
                          ) : (
                            <small>Manually assigned</small>
                          )}
                        </td>
                      </tr>
                    )) : <tr><td colSpan="6">No virtual accounts assigned yet.</td></tr>}
                  </tbody>
                </table>
              </div>
              </article>
            ) : null}

            {recordSection === "ledger" ? (
              <article className="app-panel finance-record-panel">
                <div className="mobile-section-head">
                  <div>
                    <h3>Finance Ledger Log</h3>
                    <small>{ledgerTermId ? "Full record for the selected term" : "Append-only record of financial activity (most recent)"}</small>
                  </div>
                  <label className="panel-field">
                    Term
                    <select value={ledgerTermId} onChange={(event) => handleLedgerTermChange(event.target.value)}>
                      <option value="">Recent (all terms)</option>
                      {ledgerActiveTerm?.id ? <option value={ledgerActiveTerm.id}>{ledgerActiveTerm.name} (current)</option> : null}
                      {ledgerTermOptions.map((item) => (
                        <option key={item.id} value={item.id}>{item.name}</option>
                      ))}
                    </select>
                  </label>
                </div>
              <div className="table-scroll">
                {ledgerTermLoading ? (
                  <p className="panel-empty">Loading...</p>
                ) : (
                  <table className="data-table">
                    <thead><tr><th>Date</th><th>Action</th><th>Description</th><th>Amount</th><th>Reference</th><th>Actor</th></tr></thead>
                    <tbody>{financeLedgerRows.length ? visibleFinanceLedgerRows.map(renderLedgerRow) : <tr><td colSpan="6">No finance activity logged yet.</td></tr>}</tbody>
                  </table>
                )}
                {renderFinanceMoreButton("financeLedger", financeLedgerRows.length)}
              </div>
              </article>
            ) : null}

          </section>
          ) : null}

          {editingClassFeeId ? (
            <div className="modal-overlay" role="dialog" aria-modal="true" aria-labelledby="class-fee-form-title" onClick={(e) => { if (e.target === e.currentTarget) { setEditingClassFeeId(""); setClassFeeForm({ school_class: "", title: "", amount: "", due_date: "" }); } }}>
              <article className="app-panel edit-modal-card class-fee-edit-modal">
                <div className="edit-modal-head">
                  <div>
                    <h3 id="class-fee-form-title">{`Update ${groupLabels.fee}`}</h3>
                    <p className="panel-sub">{`Update this school-focused bill for its ${groupLabels.singular.toLowerCase()}.`}</p>
                  </div>
                  <button type="button" className="edit-modal-close" onClick={() => { setEditingClassFeeId(""); setClassFeeForm({ school_class: "", title: "", amount: "", due_date: "" }); }} aria-label="Close"><X size={16} /></button>
                </div>
              <form className="panel-form" onSubmit={handleClassFeeSubmit}>
                <div className="panel-form-grid">
                  <label className="panel-field full">{groupLabels.singular}<select value={classFeeForm.school_class} onChange={(event) => setClassFeeForm((current) => ({ ...current, school_class: event.target.value }))} required><option value="">{groupLabels.select}</option>{classOptions.map((item) => (<option key={item.id || item.value || item.name} value={item.id || item.value || item.school_class || item.name}>{item.label || item.name || item.class_label || item.value}</option>))}</select></label>
                  <label className="panel-field">Fee title<input value={classFeeForm.title} onChange={(event) => setClassFeeForm((current) => ({ ...current, title: event.target.value }))} placeholder="Term school fees" required /></label>
                  <label className="panel-field">Amount<input type="number" min="0" step="0.01" value={classFeeForm.amount} onChange={(event) => setClassFeeForm((current) => ({ ...current, amount: event.target.value }))} required /></label>
                  <label className="panel-field">Due date<input type="date" value={classFeeForm.due_date} onChange={(event) => setClassFeeForm((current) => ({ ...current, due_date: event.target.value }))} required /></label>
                </div>
                <div className="panel-form-actions">
                  <button type="submit" disabled={!onClassFeeSave || anyBusy}>
                    {busyAction === "classFee" ? <><Spinner /> Saving...</> : `Update ${groupLabels.fee.toLowerCase()}`}
                  </button>
                  <button type="button" className="btn-secondary" onClick={() => { setEditingClassFeeId(""); setClassFeeForm({ school_class: "", title: "", amount: "", due_date: "" }); }}>Cancel</button>
                </div>
              </form>
              </article>
            </div>
          ) : null}

          {editingStudentFeeId ? (
            <div className="modal-overlay" role="dialog" aria-modal="true" aria-labelledby="student-fee-edit-title" onClick={(e) => { if (e.target === e.currentTarget) resetStudentFeeForm(); }}>
              <article className="app-panel edit-modal-card student-fee-modal">
                <div className="edit-modal-head">
                  <div>
                    <h3 id="student-fee-edit-title">Edit Payment Record</h3>
                    <p>{selectedStudentFee?.student_name || "Selected student"}{selectedStudentFee?.student_identifier ? ` · ${selectedStudentFee.student_identifier}` : ""}</p>
                  </div>
                  <button type="button" className="edit-modal-close" onClick={resetStudentFeeForm} aria-label="Close"><X size={16} /></button>
                </div>
                <form className="modal-form-wrap" onSubmit={handleStudentFeeSubmit}>
                  <div className="form-section">
                    <div className="panel-form-grid">
                      <label className="panel-field">Fee title<input value={studentFeeForm.title} onChange={(e) => setStudentFeeForm((c) => ({ ...c, title: e.target.value }))} required /></label>
                      <label className="panel-field">Amount<input type="number" min="0" step="0.01" value={studentFeeForm.amount} onChange={(e) => setStudentFeeForm((c) => ({ ...c, amount: e.target.value }))} required /></label>
                      <label className="panel-field">Due date<input type="date" value={studentFeeForm.due_date} onChange={(e) => setStudentFeeForm((c) => ({ ...c, due_date: e.target.value }))} required /></label>
                      <label className="panel-field">Status<select value={studentFeeForm.status} onChange={(e) => setStudentFeeForm((c) => ({ ...c, status: e.target.value }))}><option value="pending">Pending</option><option value="paid">Paid</option><option value="overdue">Overdue</option></select></label>
                    </div>
                  </div>
                  <div className="panel-form-actions" style={{margin:"0.75rem 1.5rem 0",paddingTop:"1rem",borderTop:"1px solid #f1f5f9"}}>
                    <button type="submit" disabled={!onStudentFeeSave || anyBusy}>
                      {busyAction === "studentFee" ? <><Spinner /> Updating...</> : "Update record"}
                    </button>
                    {onApplyWalletCredit && studentFeeForm.status !== "paid" ? (
                      <button
                        type="button"
                        className="table-action"
                        onClick={handleApplyWalletCredit}
                        disabled={anyBusy}
                        title="Settle as much of this fee as the student's own wallet credit (e.g. a prior overpayment) currently covers."
                      >
                        {busyAction === "applyWalletCredit" ? <><Spinner size={12} /> Applying...</> : "Apply wallet credit"}
                      </button>
                    ) : null}
                    <button type="button" className="btn-secondary" onClick={resetStudentFeeForm}>Cancel</button>
                  </div>
                </form>
              </article>
            </div>
          ) : null}

        </>
      ) : null}

      {showBillDesigner ? (
        <BillDesignerModal
          bill={editingBill}
          school={schoolBrand}
          classOptions={classOptions}
          onClose={handleCloseBillDesigner}
          onSave={onBillSave}
          onPublish={onBillPublish}
          defaultTitle={defaultBillTitle}
          activeTermLabel={activeTerm?.name ? [activeTerm.name, activeYear?.name].filter(Boolean).join(" · ") : ""}
        />
      ) : null}

      {sendingBill ? (
        <BillSendPanel
          bill={sendingBill}
          classOptions={classOptions}
          onLoadRecipients={onBillRecipientsLoad}
          onSend={async (billId, payload) => {
            const result = await onBillSend(billId, payload);
            return result;
          }}
          onClose={() => { setSendingBill(null); loadBills(); }}
        />
      ) : null}

      {activeHistoryTable ? (
        <FinanceHistoryModal
          title={activeHistoryTable.title}
          description={activeHistoryTable.description}
          columns={activeHistoryTable.columns}
          rows={activeHistoryTable.rows}
          renderRow={activeHistoryTable.renderRow}
          searchText={activeHistoryTable.searchText}
          dateOf={activeHistoryTable.dateOf}
          statusOf={activeHistoryTable.statusOf}
          classOf={activeHistoryTable.classOf}
          methodOf={activeHistoryTable.methodOf}
          onClose={() => setHistoryTable("")}
        />
      ) : null}

      <ReceiptPreviewDialog
        state={receiptPreview}
        sending={Boolean(resendBusyId)}
        onSend={confirmReceiptResend}
        onClose={() => setReceiptPreview(null)}
      />

      {confirmDialog}

      {printingBill ? (
        <div style={{ position: "fixed", top: 0, left: "-9999px", zIndex: -1 }}>
          <InvoiceDocument
            id="bill-history-print-doc"
            school={schoolBrand}
            theme={documentTheme}
            bill={printingBill.bill}
            paymentStatus={printingBill.bill.invoice_status || printingBill.bill.status}
          />
        </div>
      ) : null}
    </section>
  );

}

function AdminGradingSystemPanel({ onLoad, onSave, onDelete }) {
  const emptyForm = { id: null, letter: "", min_percentage: "", max_percentage: "", remark: "", grade_point: "", is_active: true };
  const [scales, setScales] = useState([]);
  const [loading, setLoading] = useState(true);
  const [form, setForm] = useState(emptyForm);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [feedback, setFeedback] = useState("");
  const [deleteBusyId, setDeleteBusyId] = useState("");

  const load = async () => {
    setLoading(true);
    setError("");
    try {
      const result = await onLoad?.();
      setScales(result?.grades || []);
    } catch (loadError) {
      setError(loadError.message || "Could not load grading scales.");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const handleSubmit = async (event) => {
    event.preventDefault();
    setError("");
    setFeedback("");
    if (!form.letter.trim()) {
      setError("Letter is required.");
      return;
    }
    setSaving(true);
    try {
      const result = await onSave?.({
        letter: form.letter.trim().toUpperCase(),
        min_percentage: form.min_percentage,
        max_percentage: form.max_percentage,
        remark: form.remark.trim(),
        grade_point: form.grade_point || 0,
        is_active: form.is_active,
      });
      setScales(result?.grades || scales);
      setFeedback(result?.message || "Grade scale saved.");
      setForm(emptyForm);
    } catch (saveError) {
      setError(saveError.message || "Could not save grade scale.");
    } finally {
      setSaving(false);
    }
  };

  const handleEdit = (scale) => {
    setError("");
    setFeedback("");
    setForm({
      id: scale.id,
      letter: scale.letter,
      min_percentage: String(scale.min_percentage),
      max_percentage: String(scale.max_percentage),
      remark: scale.remark || "",
      grade_point: String(scale.grade_point ?? 0),
      is_active: scale.is_active,
    });
  };

  const handleDelete = async (scale) => {
    setError("");
    setFeedback("");
    setDeleteBusyId(scale.id);
    try {
      const result = await onDelete?.(scale.id);
      setFeedback(result?.message || `Grade ${scale.letter} deleted.`);
      setScales((prev) => prev.filter((item) => item.id !== scale.id));
      if (form.id === scale.id) setForm(emptyForm);
    } catch (deleteError) {
      setError(deleteError.message || "Could not delete grade scale.");
    } finally {
      setDeleteBusyId("");
    }
  };

  return (
    <article className="app-panel grading-system-panel">
      <div className="panel-head">
        <div>
          <h3>Grading System</h3>
          <small>School-wide grading scale, automatically used for CBT results, manual scores, report cards, broadsheets, and transcripts.</small>
        </div>
        <span className="pill muted">{scales.length} band{scales.length === 1 ? "" : "s"}</span>
      </div>

      <form className="panel-form" onSubmit={handleSubmit}>
        <div className="panel-form-grid">
          <label className="panel-field">
            Letter
            <input value={form.letter} onChange={(event) => setForm((prev) => ({ ...prev, letter: event.target.value.toUpperCase() }))} placeholder="A" maxLength={5} disabled={saving} />
          </label>
          <label className="panel-field">
            Minimum %
            <input type="number" min="0" max="100" step="0.01" value={form.min_percentage} onChange={(event) => setForm((prev) => ({ ...prev, min_percentage: event.target.value }))} disabled={saving} />
          </label>
          <label className="panel-field">
            Maximum %
            <input type="number" min="0" max="100" step="0.01" value={form.max_percentage} onChange={(event) => setForm((prev) => ({ ...prev, max_percentage: event.target.value }))} disabled={saving} />
          </label>
          <label className="panel-field">
            Grade Point
            <input type="number" min="0" step="0.01" value={form.grade_point} onChange={(event) => setForm((prev) => ({ ...prev, grade_point: event.target.value }))} placeholder="e.g. 5" disabled={saving} />
          </label>
          <label className="panel-field full">
            Remark
            <input value={form.remark} onChange={(event) => setForm((prev) => ({ ...prev, remark: event.target.value }))} placeholder="Excellent" disabled={saving} />
          </label>
          <label className="panel-field checkbox-field">
            <input type="checkbox" checked={form.is_active} onChange={(event) => setForm((prev) => ({ ...prev, is_active: event.target.checked }))} disabled={saving} />
            Active
          </label>
        </div>
        {error ? <p className="form-feedback error">{error}</p> : null}
        {feedback ? <p className="form-feedback success">{feedback}</p> : null}
        <div className="panel-form-actions">
          {form.id ? (
            <button type="button" className="btn-secondary" onClick={() => setForm(emptyForm)} disabled={saving}>Cancel Edit</button>
          ) : null}
          <button type="submit" disabled={saving}>{saving ? <><Spinner /> Saving...</> : form.id ? "Update Grade" : "Add Grade"}</button>
        </div>
      </form>

      {loading ? (
        <p className="panel-empty">Loading grading scales...</p>
      ) : scales.length ? (
        <div className="table-wrap">
          <table className="data-table">
            <thead>
              <tr>
                <th>Letter</th>
                <th>Min %</th>
                <th>Max %</th>
                <th>Remark</th>
                <th>Grade Point</th>
                <th>Status</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              {scales.map((scale) => (
                <tr key={scale.id}>
                  <td>{scale.letter}</td>
                  <td>{scale.min_percentage}%</td>
                  <td>{scale.max_percentage}%</td>
                  <td>{scale.remark || "-"}</td>
                  <td>{scale.grade_point}</td>
                  <td>{scale.is_active ? "Active" : "Inactive"}</td>
                  <td>
                    <button type="button" className="table-action" onClick={() => handleEdit(scale)}>Edit</button>
                    <button
                      type="button"
                      className="table-action danger"
                      onClick={() => handleDelete(scale)}
                      disabled={deleteBusyId === scale.id}
                    >
                      {deleteBusyId === scale.id ? <><Spinner size={12} /> Deleting...</> : "Delete"}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="panel-empty">No grade bands configured yet.</p>
      )}
    </article>
  );
}

function AdminExamResultsScreen({ data = {}, loading, error, onRetry, onUpload, onDeleteResult, onDeleteExam, session, onCreateExam, onUpdateExam, onCreateExamGroup, onLoadGradingScales, onSaveGradingScale, onDeleteGradingScale, onPublishAllPreview, onPublishAll }) {
  const results = data?.exam_results || data?.submitted_results || data?.cbt_results || data?.results || [];
  const autoSubmissions = data?.auto_submitted_exams || data?.auto_submissions || [];
  const exams = data?.exams || data?.available_exams || [];
  const examGroups = data?.exam_groups || [];
  const classOptions = data?.options?.classes || data?.classes || [];
  const subjectOptions = data?.options?.subjects || data?.subjects || [];
  const termOptions = data?.options?.terms || [];
  const broadsheetSchool = resolveSchoolBrand(data?.school, session?.school, session?.user?.school);
  const documentTheme = resolveDocumentTheme(data?.school, session?.school, session?.user?.school);
  // A Non K-12 school can switch grading off in School Settings; the session's
  // school (login + every settings save) carries the flag.
  const gradingEnabled = session?.school?.grading_enabled !== false;

  const [activeView, setActiveView] = useState("desktop");
  // TheoryGradingPanel is shared with the teacher dashboard, which shows it
  // with the full Teacher Studio treatment - see teacher-exams.css's own
  // note that it's "also rendered, unstyled by the Studio, on the admin
  // side". This opts admin into that same styling only while this one tab
  // is open.
  useAdminStudioScope(activeView === "theory-grading");
  const [editingExam, setEditingExam] = useState(null);
  const [editError, setEditError] = useState("");
  const [loadingExamId, setLoadingExamId] = useState("");
  const [search, setSearch] = useState("");
  const [classFilter, setClassFilter] = useState("all");
  const [subjectFilter, setSubjectFilter] = useState("all");
  const [examTermFilter, setExamTermFilter] = useState("all");
  const filteredExams = useMemo(
    () => (examTermFilter === "all" ? exams : exams.filter((item) => String(item.term_id) === String(examTermFilter))),
    [exams, examTermFilter]
  );
  const [sortKey, setSortKey] = useState("score");
  const [broadsheetExamId, setBroadsheetExamId] = useState("all");
  const [broadsheetClassName, setBroadsheetClassName] = useState("all");
  const [broadsheetType, setBroadsheetType] = useState("Examination broadsheet");
  const [uploadExamId, setUploadExamId] = useState(exams[0]?.id || exams[0]?.exam_id || "");
  const [uploadBusy, setUploadBusy] = useState(false);
  const [uploadFeedback, setUploadFeedback] = useState("");
  const [uploadError, setUploadError] = useState("");
  const [deleteBusyId, setDeleteBusyId] = useState("");
  const [deleteFeedback, setDeleteFeedback] = useState("");
  const [deleteError, setDeleteError] = useState("");
  const [pendingDeleteResult, setPendingDeleteResult] = useState(null);
  const [reviewingAttempt, setReviewingAttempt] = useState(null);
  const [examPins, setExamPins] = useState({});
  const [visiblePins, setVisiblePins] = useState({});
  const [pinBusyId, setPinBusyId] = useState("");
  const [pinFeedback, setPinFeedback] = useState("");
  const [pinError, setPinError] = useState("");
  const [groupPins, setGroupPins] = useState({});
  const [visibleGroupPins, setVisibleGroupPins] = useState({});
  const [groupPinBusyId, setGroupPinBusyId] = useState("");
  const [groupPinFeedback, setGroupPinFeedback] = useState("");
  const [groupPinError, setGroupPinError] = useState("");
  const [deleteExamBusyId, setDeleteExamBusyId] = useState("");
  const [deleteExamError, setDeleteExamError] = useState("");
  const [deleteExamFeedback, setDeleteExamFeedback] = useState("");
  const [publishAllExamId, setPublishAllExamId] = useState("all");
  const [publishAllPreview, setPublishAllPreview] = useState(null);
  const [publishAllBusy, setPublishAllBusy] = useState(false);
  const [publishAllError, setPublishAllError] = useState("");
  const [publishAllFeedback, setPublishAllFeedback] = useState("");
  const fileInputRef = useRef(null);
  const [confirm, confirmDialog] = useConfirm();
  const hasAttemptedDraftResumeRef = useRef(false);

  useEffect(() => {
    setUploadExamId((previous) => previous || exams[0]?.id || exams[0]?.exam_id || "");
  }, [exams]);

  const handleEditExam = async (examId) => {
    hasAttemptedDraftResumeRef.current = true;
    setLoadingExamId(examId);
    setEditError("");
    try {
      const result = await requestJson(session, "GET", `/api/app/exams/${examId}/`);
      setEditingExam(result.exam || null);
      setActiveView("builder");
    } catch (loadError) {
      setEditError(loadError.message || "Could not open exam.");
    } finally {
      setLoadingExamId("");
    }
  };

  // Resumes whatever draft the admin was last actively working on - see the
  // matching effect in App.jsx's TeacherWorkspace for the full rationale
  // (fixes "refreshing the builder creates a duplicate exam").
  useEffect(() => {
    if (activeView !== "builder" || editingExam || hasAttemptedDraftResumeRef.current) return;
    hasAttemptedDraftResumeRef.current = true;
    const userId = session?.user?.id;
    const pointerId = getLastActiveExamId(userId);
    if (!pointerId) return;
    (async () => {
      try {
        const result = await requestJson(session, "GET", `/api/app/exams/${pointerId}/`);
        const exam = result?.exam;
        if (exam && !exam.is_published) {
          setEditingExam(exam);
        } else {
          clearLastActiveExamId(userId);
        }
      } catch {
        clearLastActiveExamId(userId);
      }
    })();
  }, [activeView, editingExam, session]);

  const handleStartNewExam = useCallback(() => {
    clearLastActiveExamId(session?.user?.id);
    setEditingExam(null);
    setEditError("");
  }, [session]);

  const generateExamPin = async (exam) => {
    const examId = exam.id || exam.exam_id;
    if (!examId) return;
    setPinBusyId(String(examId));
    setPinFeedback("");
    setPinError("");
    try {
      const result = await requestJson(session, "POST", "/api/app/exams/pins/", {
        exam_id: examId,
        usage_policy: "reusable",
        expires_at: exam.end_date || exam.endDate || "",
      });
      const plainPin = result.plain_pin || "";
      setExamPins((previous) => ({
        ...previous,
        [examId]: {
          plain: result.pin?.plain_pin || plainPin,
          preview: result.pin?.pin_preview || plainPin.slice(-4),
        },
      }));
      setVisiblePins((previous) => ({ ...previous, [examId]: false }));
      setPinFeedback(`PIN generated for ${exam.title || exam.name || "exam"}.`);
      onRetry?.();
    } catch (pinGenerateError) {
      setPinError(pinGenerateError.message || "Could not generate PIN.");
    } finally {
      setPinBusyId("");
    }
  };

  const toggleExamPin = (examId) => {
    setVisiblePins((previous) => ({ ...previous, [examId]: !previous[examId] }));
  };

  const handlePinEyeClick = (examId, canReveal) => {
    if (!canReveal) {
      setPinError("This PIN was created before full PIN viewing was enabled. Generate a new PIN once to make it viewable anytime.");
      return;
    }
    setPinError("");
    toggleExamPin(examId);
  };

  const renderExamPinCell = (exam) => {
    const examId = exam.id || exam.exam_id;
    const generated = examPins[examId];
    const revealablePin = generated?.plain || exam.active_pin_plain || exam.plain_pin || "";
    const hasActivePin = Boolean(exam.pin_required || generated?.plain);
    const preview = generated?.preview || exam.active_pin_preview || "";
    const canReveal = Boolean(revealablePin);
    const isVisible = Boolean(visiblePins[examId] && canReveal);
    const displayValue = isVisible
      ? revealablePin
      : hasActivePin
        ? "\u2022".repeat(Math.max(6, String(preview || revealablePin || "").length || 6))
        : "No PIN";

    return (
      <div className="exam-pin-cell">
        <span className={`exam-pin-code ${hasActivePin ? "" : "empty"}`}>{displayValue}</span>
        {hasActivePin ? (
          <button
            type="button"
            className="exam-pin-eye"
            onClick={() => handlePinEyeClick(examId, canReveal)}
            title={canReveal ? (isVisible ? "Hide PIN" : "Show PIN") : "Regenerate this old PIN once to view it anytime"}
            aria-label={canReveal ? (isVisible ? "Hide PIN" : "Show PIN") : "PIN cannot be revealed yet"}
          >
            <EyeIcon closed={isVisible} />
          </button>
        ) : null}
        {exam.is_published ? (
          <button
            type="button"
            className={`table-action ${hasActivePin ? "active" : ""}`}
            onClick={() => generateExamPin(exam)}
            disabled={pinBusyId === String(examId)}
          >
            {pinBusyId === String(examId) ? <><Spinner size={12} /> Generating...</> : hasActivePin ? "New PIN" : "Generate"}
          </button>
        ) : (
          <small>Publish first</small>
        )}
      </div>
    );
  };

  const generateGroupPin = async (group) => {
    if (!group?.id) return;
    setGroupPinBusyId(String(group.id));
    setGroupPinFeedback("");
    setGroupPinError("");
    try {
      const result = await requestJson(session, "POST", "/api/app/exams/pins/", {
        group_id: group.id,
        usage_policy: "reusable",
        expires_at: group.end_date || "",
      });
      const plainPin = result.plain_pin || "";
      setGroupPins((previous) => ({
        ...previous,
        [group.id]: {
          plain: result.pin?.plain_pin || plainPin,
          preview: result.pin?.pin_preview || plainPin.slice(-4),
        },
      }));
      setVisibleGroupPins((previous) => ({ ...previous, [group.id]: false }));
      setGroupPinFeedback(`PIN generated for ${group.title || "exam group"}.`);
      onRetry?.();
    } catch (pinGenerateError) {
      setGroupPinError(pinGenerateError.message || "Could not generate PIN.");
    } finally {
      setGroupPinBusyId("");
    }
  };

  const toggleGroupPin = (groupId) => {
    setVisibleGroupPins((previous) => ({ ...previous, [groupId]: !previous[groupId] }));
  };

  const renderGroupPinCell = (group) => {
    const generated = groupPins[group.id];
    const revealablePin = generated?.plain || group.active_pin_plain || "";
    const hasActivePin = Boolean(group.pin_required || generated?.plain);
    const preview = generated?.preview || group.active_pin_preview || "";
    const canReveal = Boolean(revealablePin);
    const isVisible = Boolean(visibleGroupPins[group.id] && canReveal);
    const displayValue = isVisible
      ? revealablePin
      : hasActivePin
        ? "•".repeat(Math.max(6, String(preview || revealablePin || "").length || 6))
        : "No PIN";

    return (
      <div className="exam-pin-cell">
        <span className={`exam-pin-code ${hasActivePin ? "" : "empty"}`}>{displayValue}</span>
        {hasActivePin ? (
          <button
            type="button"
            className="exam-pin-eye"
            onClick={() => (canReveal ? toggleGroupPin(group.id) : setGroupPinError("This PIN was created before full PIN viewing was enabled. Generate a new PIN once to make it viewable anytime."))}
            title={canReveal ? (isVisible ? "Hide PIN" : "Show PIN") : "Regenerate this old PIN once to view it anytime"}
            aria-label={canReveal ? (isVisible ? "Hide PIN" : "Show PIN") : "PIN cannot be revealed yet"}
          >
            <EyeIcon closed={isVisible} />
          </button>
        ) : null}
        {group.is_published ? (
          <button
            type="button"
            className={`table-action ${hasActivePin ? "active" : ""}`}
            onClick={() => generateGroupPin(group)}
            disabled={groupPinBusyId === String(group.id)}
          >
            {groupPinBusyId === String(group.id) ? <><Spinner size={12} /> Generating...</> : hasActivePin ? "New PIN" : "Generate"}
          </button>
        ) : (
          <small>Publish first</small>
        )}
      </div>
    );
  };

  const handleDeleteExam = async (exam) => {
    const examId = exam.id || exam.exam_id;
    if (!examId || !onDeleteExam) return;
    const title = exam.title || exam.name || "this exam";
    const ok = await confirm({ title: "Delete Exam", message: `Delete "${title}"? Students will no longer see this exam.`, confirmLabel: "Delete", danger: true });
    if (!ok) {
      return;
    }
    setDeleteExamBusyId(String(examId));
    setDeleteExamError("");
    setDeleteExamFeedback("");
    try {
      const result = await onDeleteExam(examId);
      setDeleteExamFeedback(result?.message || "Exam deleted.");
      if (editingExam?.id === examId) {
        setEditingExam(null);
      }
    } catch (deleteError) {
      setDeleteExamError(deleteError.message || "Could not delete exam.");
    } finally {
      setDeleteExamBusyId("");
    }
  };

  const uniqueClasses = useMemo(() => {
    return Array.from(
      new Set(
        results
          .map((row) => row.class_name || row.class || row.class_label)
          .filter(Boolean)
      )
    );
  }, [results]);

  const uniqueSubjects = useMemo(() => {
    const subjects = new Set();
    results.forEach((row) => {
      if (Array.isArray(row.subjects)) {
        row.subjects.forEach((item) => subjects.add(item));
      } else if (row.subject) {
        subjects.add(row.subject);
      }
    });
    return Array.from(subjects);
  }, [results]);

  const filteredResults = useMemo(() => {
    const searchLower = search.trim().toLowerCase();
    return [...results]
      .filter((row) => {
        const matchesSearch =
          !searchLower ||
          `${row.student_name || ""}`.toLowerCase().includes(searchLower) ||
          `${row.reg_no || row.registration_no || ""}`.toLowerCase().includes(searchLower) ||
          `${row.exam_title || row.exam || ""}`.toLowerCase().includes(searchLower);

        const matchesClass =
          classFilter === "all" ||
          (row.class_name || row.class || "").toString().toLowerCase() === classFilter;

        const subjectSet = Array.isArray(row.subjects)
          ? row.subjects.map((item) => `${item}`.toLowerCase())
          : row.subject
            ? [`${row.subject}`.toLowerCase()]
            : [];
        const matchesSubject =
          subjectFilter === "all" ||
          subjectSet.includes(subjectFilter);

        return matchesSearch && matchesClass && matchesSubject;
      })
      .sort((a, b) => {
        if (sortKey === "name") {
          return (a.student_name || "").localeCompare(b.student_name || "");
        }
        if (sortKey === "time") {
          const aTime = parseFloat(a.total_time) || 0;
          const bTime = parseFloat(b.total_time) || 0;
          return bTime - aTime;
        }
        const aScore = parseFloat(a.score ?? a.obtained) || 0;
        const bScore = parseFloat(b.score ?? b.obtained) || 0;
        return bScore - aScore;
      });
  }, [classFilter, results, search, sortKey, subjectFilter]);

  const averageScore = useMemo(() => {
    if (!results.length) {
      return null;
    }
    const numeric = results
      .map((row) => parseFloat(row.score ?? row.obtained))
      .filter((value) => !Number.isNaN(value));
    if (!numeric.length) {
      return null;
    }
    return Math.round(numeric.reduce((sum, value) => sum + value, 0) / numeric.length);
  }, [results]);

  const topScore = useMemo(() => {
    const numeric = results
      .map((row) => parseFloat(row.score ?? row.obtained))
      .filter((value) => !Number.isNaN(value));
    return numeric.length ? Math.max(...numeric) : null;
  }, [results]);

  const broadsheetData = useMemo(() => {
    const selectedExam = String(broadsheetExamId || "all");
    const selectedClass = String(broadsheetClassName || "all").toLowerCase();
    const sourceRows = results.filter((row) => {
      const rowExamId = String(row.exam_id || row.examId || "");
      const rowClass = String(row.class_name || row.class || row.class_label || "").toLowerCase();
      const matchesExam = selectedExam === "all" || rowExamId === selectedExam;
      const matchesClass = selectedClass === "all" || rowClass === selectedClass;
      return matchesExam && matchesClass;
    });
    const subjects = new Set();
    const students = new Map();

    sourceRows.forEach((row) => {
      const studentId = row.student_id || row.admission_number || row.reg_no || row.registration_no || row.student_email || row.student_name || "Unknown";
      const key = String(studentId);
      const className = row.class_name || row.class || row.class_label || "";
      const department = row.department || row.stream || row.section || String(className).split("-").slice(1).join("-").trim() || "";
      if (!students.has(key)) {
        students.set(key, {
          studentId,
          name: row.student_name || row.name || "Student",
          className,
          department,
          scores: {},     // subject → { score, max }
          grade: "",
          percentage: 0,
        });
      }
      const student = students.get(key);

      // Resolve subject and score/max from this result row
      const breakdown = row.score_by_subject || row.correct_attempt_by_subject || row.attempt_by_subject;
      if (breakdown && typeof breakdown === "object" && !Array.isArray(breakdown)) {
        Object.entries(breakdown).forEach(([subject, value]) => {
          const label = String(subject || "Score").trim() || "Score";
          subjects.add(label);
          const scoreVal = typeof value === "object" ? (value.score ?? value.total ?? 0) : Number(value);
          const maxVal = typeof value === "object" ? (value.max ?? value.total_points ?? 0) : 0;
          student.scores[label] = { score: Number.isFinite(scoreVal) ? scoreVal : 0, max: Number.isFinite(maxVal) ? maxVal : 0 };
        });
      } else {
        const label = String(row.subject || (Array.isArray(row.subjects) ? row.subjects[0] : "") || "Score").trim() || "Score";
        subjects.add(label);
        const scoreVal = Number(row.score ?? row.obtained ?? 0);
        const maxVal = Number(row.total_points ?? row.total_marks ?? 0);
        student.scores[label] = { score: Number.isFinite(scoreVal) ? scoreVal : 0, max: Number.isFinite(maxVal) ? maxVal : 0 };
      }

      // Keep last result's grade/percentage (single-exam view is most common)
      if (row.grade_letter) student.grade = row.grade_letter;
      if (row.percentage != null) student.percentage = Number(row.percentage) || 0;
    });

    const subjectList = Array.from(subjects).sort((a, b) => a.localeCompare(b));
    const rows = Array.from(students.values())
      .map((student) => {
        let totalScore = 0, totalMax = 0;
        subjectList.forEach((subject) => {
          const d = student.scores[subject];
          if (d) { totalScore += d.score; totalMax += d.max; }
        });
        const percentage = totalMax > 0 ? Math.round((totalScore / totalMax) * 100) : student.percentage;
        return { ...student, totalScore, totalMax, percentage };
      })
      .sort((a, b) => String(a.className).localeCompare(String(b.className)) || String(a.name).localeCompare(String(b.name)));

    return { rows, subjects: subjectList };
  }, [broadsheetClassName, broadsheetExamId, results]);

  const broadsheetFileName = () => {
    const selectedExam = exams.find((exam) => String(exam.id || exam.exam_id) === String(broadsheetExamId));
    const examPart = selectedExam?.title || selectedExam?.name || (broadsheetExamId === "all" ? "all-exams" : "exam");
    const classPart = broadsheetClassName === "all" ? "all-classes" : broadsheetClassName;
    return `${String(examPart).replace(/[^a-z0-9]+/gi, "-")}-${String(classPart).replace(/[^a-z0-9]+/gi, "-")}-broadsheet`;
  };

  const fmtScore = (d) => {
    if (!d) return "-";
    return d.max > 0 ? `${d.score}/${d.max}` : String(d.score);
  };

  const openBroadsheet = () => {
    const printWindow = window.open("", "_blank", "width=1200,height=800");
    if (!printWindow) {
      setUploadError("Allow popups to open the broadsheet.");
      return;
    }
    const headers = ["Student ID", "Name", "Class", "Department", ...broadsheetData.subjects, "Total", "%", "Grade"];
    const rows = broadsheetData.rows.map((student) => [
      student.studentId,
      student.name,
      student.className,
      student.department || "-",
      ...broadsheetData.subjects.map((subject) => fmtScore(student.scores[subject])),
      student.totalMax > 0 ? `${student.totalScore}/${student.totalMax}` : String(student.totalScore),
      student.percentage != null ? `${student.percentage}%` : "-",
      student.grade || "-",
    ]);
    const tableHead = headers.map((header) => `<th>${escapeHtml(header)}</th>`).join("");
    const tableRows = rows.length
      ? rows.map((row) => `<tr>${row.map((cell) => `<td>${escapeHtml(cell)}</td>`).join("")}</tr>`).join("")
      : `<tr><td colspan="${headers.length}">No result records found for this selection.</td></tr>`;
    printWindow.document.write(`
      <!doctype html>
      <html>
        <head>
          <title>${escapeHtml(broadsheetType || "Exam Broadsheet")}</title>
          <style>${documentStylesForExport(documentTheme)}
            .sheet{width:max-content;min-width:100%;padding:24px;font-family:var(--doc-font-family),Arial,sans-serif}.paper{background:#fff;border:1px solid #cbd5e1;padding:24px;box-shadow:0 18px 45px rgba(15,23,42,.12)}.school-name{margin:0 0 4px;font-size:18px;font-weight:900;text-transform:uppercase;color:var(--doc-secondary)}.sheet h1{margin:0 0 6px;font-size:24px;text-transform:uppercase;color:var(--doc-secondary)}.sheet p{margin:0 0 18px;color:#475569}.sheet table{border-collapse:collapse;width:100%;font-size:12px}.sheet th,.sheet td{border:var(--doc-border-width) var(--doc-border-style) #94a3b8;padding:8px 10px;text-align:left;white-space:nowrap}.sheet th{background:#e8f2fb;text-transform:uppercase;font-size:11px}.sheet td:last-child,.sheet th:last-child{font-weight:900;background:#f8fafc}.actions{margin:0 0 14px;display:flex;gap:10px}.actions button{border:0;border-radius:8px;background:var(--doc-accent);color:#fff;padding:10px 14px;font-weight:800;cursor:pointer}@media print{body{background:#fff}.actions{display:none}.sheet{padding:0}.paper{box-shadow:none;border:0}}
          </style>
        </head>
        <body>
          <main class="sheet">
            <div class="paper">
              <div class="actions"><button onclick="window.print()">Print / Save PDF</button></div>
              <div class="school-name">${escapeHtml(broadsheetSchool.name)}</div>
              <h1>${escapeHtml(broadsheetType || "Exam Broadsheet")}</h1>
              <p>${escapeHtml(broadsheetData.rows.length)} student${broadsheetData.rows.length === 1 ? "" : "s"} shown</p>
              <table><thead><tr>${tableHead}</tr></thead><tbody>${tableRows}</tbody></table>
            </div>
          </main>
        </body>
      </html>
    `);
    printWindow.document.close();
  };

  const downloadBroadsheetCsv = () => {
    const headers = ["Student ID", "Name", "Class", "Department", ...broadsheetData.subjects, "Total", "Percentage", "Grade"];
    const csvEscape = (value) => `"${String(value ?? "").replace(/"/g, '""')}"`;
    const lines = [
      [broadsheetSchool.name],
      [broadsheetType || "Exam Broadsheet"],
      headers,
      ...broadsheetData.rows.map((student) => [
        student.studentId,
        student.name,
        student.className,
        student.department || "",
        ...broadsheetData.subjects.map((subject) => fmtScore(student.scores[subject])),
        student.totalMax > 0 ? `${student.totalScore}/${student.totalMax}` : String(student.totalScore),
        student.percentage != null ? `${student.percentage}%` : "",
        student.grade || "",
      ]),
    ].map((row) => row.map(csvEscape).join(","));
    const blob = new Blob([lines.join("\r\n")], { type: "text/csv;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `${broadsheetFileName()}.csv`;
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    URL.revokeObjectURL(url);
  };

  const handleUploadSubmit = async (event) => {
    event.preventDefault();
    if (!onUpload) {
      return;
    }
    const file = fileInputRef.current?.files?.[0];
    if (!file) {
      setUploadError("Attach a file first.");
      return;
    }
    if (!uploadExamId) {
      setUploadError("Select an exam before uploading.");
      return;
    }
    setUploadBusy(true);
    setUploadError("");
    setUploadFeedback("");
    try {
      await onUpload(uploadExamId, file);
      setUploadFeedback("Upload processed. Refreshing results...");
      fileInputRef.current.value = "";
    } catch (actionError) {
      setUploadError(actionError.message || "Upload failed.");
    } finally {
      setUploadBusy(false);
    }
  };

  const requestDeleteResult = (row) => {
    const attemptId = row.attempt_id || row.id;
    if (!attemptId) {
      setDeleteError("This result does not have a CBT attempt ID.");
      return;
    }
    setDeleteError("");
    setDeleteFeedback("");
    setPendingDeleteResult(row);
  };

  const confirmDeleteResult = async () => {
    const row = pendingDeleteResult;
    if (!row) return;
    const attemptId = row.attempt_id || row.id;
    const studentName = row.student_name || "this student";
    const examTitle = row.exam_title || row.exam || "this exam";
    setDeleteBusyId(String(attemptId));
    setDeleteError("");
    setDeleteFeedback("");
    try {
      const result = await onDeleteResult?.(attemptId);
      setDeleteFeedback(result?.message || "Result deleted. The student can retake the exam.");
      setPendingDeleteResult(null);
    } catch (actionError) {
      setDeleteError(actionError.message || "Could not delete result.");
    } finally {
      setDeleteBusyId("");
    }
  };

  const loadPublishAllPreview = async () => {
    setPublishAllBusy(true);
    setPublishAllError("");
    setPublishAllFeedback("");
    try {
      const result = await onPublishAllPreview?.(publishAllExamId === "all" ? null : publishAllExamId);
      setPublishAllPreview(result);
    } catch (previewError) {
      setPublishAllError(previewError.message || "Could not check unpublished results.");
      setPublishAllPreview(null);
    } finally {
      setPublishAllBusy(false);
    }
  };

  const handlePublishAllClick = async () => {
    if (!publishAllPreview) return;
    const examLabel = publishAllExamId === "all"
      ? "all exams"
      : (exams.find((exam) => String(exam.id || exam.exam_id) === String(publishAllExamId))?.title || "this exam");
    const ok = await confirm({
      title: "Publish All Results",
      message: `Publish ${publishAllPreview.ready_to_publish} result(s) for ${examLabel}? Every affected student will immediately see their score on their own dashboard, and it is added to their report card and broadsheet as a draft. There is no bulk undo - taking one back afterward means unpublishing it individually.`,
      confirmLabel: "Yes, publish all",
      danger: true,
    });
    if (!ok) return;
    setPublishAllBusy(true);
    setPublishAllError("");
    setPublishAllFeedback("");
    try {
      const result = await onPublishAll?.(publishAllExamId === "all" ? null : publishAllExamId);
      setPublishAllFeedback(result?.message || "Results published.");
      setPublishAllPreview(null);
      onRetry?.();
    } catch (publishAllActionError) {
      setPublishAllError(publishAllActionError.message || "Could not publish results.");
    } finally {
      setPublishAllBusy(false);
    }
  };

  const renderScoreBlock = (row) => {
    const rawScore = row.score ?? row.obtained;
    const scoreValue = typeof rawScore === "number" ? rawScore : rawScore || "-";
    const questionCount = row.question_count || row.questions || null;
    if (row.needs_theory_grading) {
      return (
        <div className="score-cell">
          <strong className="pending-grading-badge">Pending grading</strong>
          <small>Objective so far: {scoreValue}. See the Theory Grading tab.</small>
        </div>
      );
    }
    return (
      <div className="score-cell">
        <strong>{scoreValue}</strong>
        {questionCount ? <small>{questionCount} questions</small> : null}
      </div>
    );
  };

  const renderSubjectBreakdown = (value) => {
    if (!value) {
      return "-";
    }
    if (Array.isArray(value)) {
      return value.join(", ");
    }
    if (typeof value === "object") {
      return Object.entries(value)
        .map(([key, val]) => `${key}: ${val}`)
        .join("; ");
    }
    return value;
  };

  return (
    <section className="screen-grid">
      <div className="screen-hero">
        <h2>Exam Results</h2>
        <p>Set CBT exams, publish them, and review student submissions for exams you own or shared CBT bank exams.</p>
      </div>

      <ScreenState loading={loading && !results.length} error={error} onRetry={onRetry} />

      <div className="table-actions-inline">
        <button type="button" className={`table-action ${activeView === "desktop" ? "active" : ""}`} onClick={() => setActiveView("desktop")}>
          CBT Desktop
        </button>
        <button type="button" className={`table-action ${activeView === "builder" ? "active" : ""}`} onClick={() => setActiveView("builder")}>
          Set Exam
        </button>
        <button type="button" className={`table-action ${activeView === "exam-group" ? "active" : ""}`} onClick={() => setActiveView("exam-group")}>
          Exam Group
        </button>
        <button type="button" className={`table-action ${activeView === "results" ? "active" : ""}`} onClick={() => setActiveView("results")}>
          View Results
        </button>
        <button type="button" className={`table-action ${activeView === "auto-submissions" ? "active" : ""}`} onClick={() => setActiveView("auto-submissions")}>
          Auto Submissions
        </button>
        {gradingEnabled ? (
          <button type="button" className={`table-action ${activeView === "grading-system" ? "active" : ""}`} onClick={() => setActiveView("grading-system")}>
            Grading System
          </button>
        ) : null}
        <button type="button" className={`table-action ${activeView === "theory-grading" ? "active" : ""}`} onClick={() => setActiveView("theory-grading")}>
          Theory Grading
        </button>
      </div>

      {activeView === "desktop" ? <SchoolDomCbtDesktop exams={exams} results={results} downloads={data?.downloads || {}} school={broadsheetSchool} session={session} /> : null}

      {activeView === "builder" ? (
        <>
          <TeacherExamBuilder
            // See the matching key comment in App.jsx's TeacherWorkspace -
            // forces a clean remount (including the builder's own internal
            // exam id) when switching between a specific draft and a
            // brand-new one via "+ New Exam".
            key={editingExam?.id || "new-exam"}
            session={session}
            classOptions={classOptions}
            subjectOptions={subjectOptions}
            teacherName={userDisplayName(session?.user) || "Admin"}
            initialExam={editingExam}
            onCreateExam={onCreateExam}
            onUpdateExam={onUpdateExam}
            onStartNewExam={handleStartNewExam}
            onBackToList={() => {
              setEditingExam(null);
              setActiveView("results");
            }}
          />
          <article className="app-panel">
            <div className="panel-head">
              <div>
                <h3>Admin CBT exams</h3>
                <small>Continue a draft or open a published exam to update questions.</small>
              </div>
              {termOptions.length ? (
                <label className="panel-field" style={{ marginBottom: 0 }}>
                  Term
                  <select value={examTermFilter} onChange={(event) => setExamTermFilter(event.target.value)}>
                    <option value="all">All terms</option>
                    {termOptions.map((item) => (
                      <option key={item.id} value={item.id}>{item.name}</option>
                    ))}
                  </select>
                </label>
              ) : null}
              <button type="button" className="table-action" onClick={handleStartNewExam}>
                + New Exam
              </button>
            </div>
            {editError ? <p className="form-feedback error">{editError}</p> : null}
            {pinError ? <p className="form-feedback error">{pinError}</p> : null}
            {pinFeedback ? <p className="form-feedback success">{pinFeedback}</p> : null}
            {deleteExamError ? <p className="form-feedback error">{deleteExamError}</p> : null}
            {deleteExamFeedback ? <p className="form-feedback success">{deleteExamFeedback}</p> : null}
            {filteredExams.length ? (
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Exam</th>
                    <th>Class</th>
                    <th>Term</th>
                    <th>Questions</th>
                    <th>Status</th>
                    <th>PIN</th>
                    <th>Submissions</th>
                    <th>Action</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredExams.map((exam) => (
                    <tr key={exam.id || exam.exam_id}>
                      <td>{exam.title || exam.name || `Exam ${exam.id || exam.exam_id}`}</td>
                      <td>{exam.class_name || exam.class || "All classes"}</td>
                      <td>{exam.term_name || "—"}</td>
                      <td>{exam.question_count ?? "-"}</td>
                      <td>
                        <span className={`student-status-pill status-${exam.is_published ? "present" : "unmarked"}`}>
                          {exam.is_published ? "Published" : "Draft"}
                        </span>
                      </td>
                      <td>{renderExamPinCell(exam)}</td>
                      <td>{exam.submissions ?? 0}</td>
                      <td>
                        <button
                          type="button"
                          className="table-action"
                          disabled={String(loadingExamId) === String(exam.id || exam.exam_id)}
                          onClick={() => handleEditExam(exam.id || exam.exam_id)}
                        >
                          {String(loadingExamId) === String(exam.id || exam.exam_id)
                            ? <><Spinner size={12} /> Opening...</>
                            : exam.is_published ? "Open" : "Continue Editing"}
                        </button>
                        <button
                          type="button"
                          className="table-action danger"
                          disabled={deleteExamBusyId === String(exam.id || exam.exam_id)}
                          onClick={() => handleDeleteExam(exam)}
                        >
                          {deleteExamBusyId === String(exam.id || exam.exam_id) ? <><Spinner size={12} /> Deleting...</> : "Delete"}
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            ) : (
              <p className="panel-empty">{exams.length ? "No exams for the selected term." : "No admin CBT exams yet."}</p>
            )}
          </article>
        </>
      ) : null}

      {activeView === "exam-group" ? (
        <>
          <ExamGroupBuilder
            session={session}
            classOptions={classOptions}
            subjectOptions={subjectOptions}
            onCreateExamGroup={onCreateExamGroup}
            onBackToList={() => setActiveView("exam-group")}
          />
          <article className="app-panel">
            <div className="panel-head">
              <div>
                <h3>Existing Exam Groups</h3>
                <small>Each group bundles several subjects under one shared PIN.</small>
              </div>
            </div>
            {groupPinError ? <p className="form-feedback error">{groupPinError}</p> : null}
            {groupPinFeedback ? <p className="form-feedback success">{groupPinFeedback}</p> : null}
            {examGroups.length ? (
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Exam Group</th>
                    <th>Class</th>
                    <th>Subjects</th>
                    <th>Timing</th>
                    <th>Status</th>
                    <th>PIN</th>
                  </tr>
                </thead>
                <tbody>
                  {examGroups.map((group) => (
                    <tr key={group.id}>
                      <td>{group.title}</td>
                      <td>{group.class_name || "All classes"}</td>
                      <td>{(group.subjects || []).map((subject) => subject.subject).join(", ") || "-"}</td>
                      <td>{group.timing_mode === "per_subject" ? "Individual per subject" : `${group.duration_minutes || "-"} min (all subjects)`}</td>
                      <td>
                        <span className={`student-status-pill status-${group.is_published ? "present" : "unmarked"}`}>
                          {group.is_published ? "Published" : "Draft"}
                        </span>
                      </td>
                      <td>{renderGroupPinCell(group)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            ) : (
              <p className="panel-empty">No Exam Groups yet.</p>
            )}
          </article>
        </>
      ) : null}

      {activeView === "results" && Boolean(results.length) ? (
        <div className="metric-grid">
          <MetricCard
            label="Results Uploaded"
            value={results.length}
            trend="Rows currently available"
          />
          <MetricCard
            label="Average Score"
            value={averageScore !== null ? `${averageScore}%` : "-"}
            trend={averageScore !== null ? "Across all students" : "No scores yet"}
          />
          <MetricCard
            label="Top Score"
            value={topScore !== null ? `${topScore}%` : "-"}
            trend="Highest recent result"
          />
        </div>
      ) : null}

      {activeView === "results" ? <article className="app-panel">
        <div className="panel-head">
          <h3>Publish All Results</h3>
          <small>
            A submitted CBT result stays hidden from the student (and off their report card) until someone
            publishes it. Publish one at a time from the table below, or in bulk here.
          </small>
        </div>
        <div className="panel-form">
          <div className="panel-form-grid">
            <label className="panel-field">
              Exam
              <select
                value={publishAllExamId}
                onChange={(event) => {
                  setPublishAllExamId(event.target.value);
                  setPublishAllPreview(null);
                  setPublishAllFeedback("");
                  setPublishAllError("");
                }}
              >
                <option value="all">All exams</option>
                {exams.map((exam) => (
                  <option key={exam.id || exam.exam_id} value={exam.id || exam.exam_id}>
                    {exam.title || exam.name || `Exam ${exam.id || exam.exam_id}`} - {exam.class_name || "All classes"}
                  </option>
                ))}
              </select>
            </label>
          </div>
          {publishAllError ? <p className="form-feedback error">{publishAllError}</p> : null}
          {publishAllFeedback ? <p className="form-feedback success">{publishAllFeedback}</p> : null}
          {publishAllPreview ? (
            <>
              <p className="field-note">
                {publishAllPreview.total_unpublished} unpublished result{publishAllPreview.total_unpublished === 1 ? "" : "s"} found
                {publishAllExamId === "all" ? " across all exams" : " for this exam"}, {publishAllPreview.ready_to_publish} ready
                to publish now{publishAllPreview.needs_theory_grading ? `, ${publishAllPreview.needs_theory_grading} held back pending theory grading` : ""}.
              </p>
              {publishAllPreview.breakdown && publishAllPreview.breakdown.length ? (
                <div style={{ maxHeight: 260, overflowY: "auto", marginTop: 8 }}>
                  <table className="data-table">
                    <thead>
                      <tr>
                        <th>Exam</th>
                        <th>Class</th>
                        <th>Unpublished</th>
                        <th>Ready</th>
                        <th>Needs grading</th>
                      </tr>
                    </thead>
                    <tbody>
                      {publishAllPreview.breakdown.map((row) => (
                        <tr key={row.exam_id}>
                          <td>{row.exam_title}</td>
                          <td>{row.class_name}</td>
                          <td>{row.total_unpublished}</td>
                          <td>{row.ready_to_publish}</td>
                          <td>{row.needs_theory_grading || ""}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : null}
            </>
          ) : null}
          <div className="panel-form-actions">
            <button type="button" className="btn-secondary" onClick={loadPublishAllPreview} disabled={publishAllBusy}>
              {publishAllBusy ? <><Spinner size={14} /> Checking...</> : "Check unpublished results"}
            </button>
            <button
              type="button"
              onClick={handlePublishAllClick}
              disabled={publishAllBusy || !publishAllPreview || !publishAllPreview.ready_to_publish}
              title={publishAllPreview && !publishAllPreview.ready_to_publish ? "Nothing here is ready to publish" : undefined}
            >
              {publishAllBusy ? <><Spinner size={14} /> Working...</> : "Publish All"}
            </button>
          </div>
        </div>
      </article> : null}

      {activeView === "results" ? <article className="app-panel">
        <div className="panel-head">
          <h3>Download result broadsheet</h3>
          <small>Select an exam or class, add the broadsheet type, then open or download an Excel-friendly sheet.</small>
        </div>
        <div className="panel-form">
          <div className="panel-form-grid">
            <label className="panel-field">
              Exam
              {exams.length > 0 ? (
                <select value={broadsheetExamId} onChange={(event) => setBroadsheetExamId(event.target.value)}>
                  <option value="all">All exams</option>
                  {exams.map((exam) => (
                    <option key={exam.id || exam.exam_id} value={exam.id || exam.exam_id}>
                      {exam.title || exam.name || `Exam ${exam.id || exam.exam_id}`}
                    </option>
                  ))}
                </select>
              ) : (
                <input
                  value={broadsheetExamId}
                  onChange={(event) => setBroadsheetExamId(event.target.value)}
                  placeholder="Enter exam ID or use all"
                />
              )}
            </label>
            <label className="panel-field">
              Class
              <select value={broadsheetClassName} onChange={(event) => setBroadsheetClassName(event.target.value)}>
                <option value="all">All classes</option>
                {uniqueClasses.map((item) => (
                  <option key={item} value={item}>
                    {item}
                  </option>
                ))}
              </select>
            </label>
            <label className="panel-field full">
              Broadsheet type / nature
              <input
                value={broadsheetType}
                onChange={(event) => setBroadsheetType(event.target.value)}
                placeholder="e.g. 1st Term Exam Broadsheet, Mock Exam, Entrance Exam"
              />
            </label>
          </div>
          {uploadError ? <p className="form-feedback error">{uploadError}</p> : null}
          <p className="field-note">
            {broadsheetData.rows.length} student{broadsheetData.rows.length === 1 ? "" : "s"} and {broadsheetData.subjects.length} subject column{broadsheetData.subjects.length === 1 ? "" : "s"} will be included.
          </p>
          <div className="panel-form-actions">
            <button type="button" onClick={openBroadsheet}>
              Open broadsheet
            </button>
            <button type="button" onClick={downloadBroadsheetCsv}>
              Download result
            </button>
          </div>
        </div>
      </article> : null}

      {activeView === "results" ? <article className="app-panel">
        <div className="results-toolbar">
          <div className="results-filters">
            <input
              className="toolbar-input"
              type="search"
              value={search}
              placeholder="Search by student, reg no, or exam"
              onChange={(event) => setSearch(event.target.value)}
            />
            <select
              className="toolbar-select"
              value={classFilter}
              onChange={(event) => setClassFilter(event.target.value.toLowerCase())}
            >
              <option value="all">All classes</option>
              {uniqueClasses.map((item) => (
                <option key={item} value={item.toString().toLowerCase()}>
                  {item}
                </option>
              ))}
            </select>
            <select
              className="toolbar-select"
              value={subjectFilter}
              onChange={(event) => setSubjectFilter(event.target.value.toLowerCase())}
            >
              <option value="all">All subjects</option>
              {uniqueSubjects.map((item) => (
                <option key={item} value={item.toString().toLowerCase()}>
                  {item}
                </option>
              ))}
            </select>
            <select
              className="toolbar-select"
              value={sortKey}
              onChange={(event) => setSortKey(event.target.value)}
            >
              <option value="score">Sort by score</option>
              <option value="name">Sort by name</option>
              <option value="time">Sort by time</option>
            </select>
          </div>
          <div className="results-meta">
            <span className="pill">{filteredResults.length} shown</span>
            {results.length ? <span className="pill muted">{results.length} total</span> : null}
          </div>
        </div>
        {deleteError ? <p className="form-feedback error">{deleteError}</p> : null}
        {deleteFeedback ? <p className="form-feedback success">{deleteFeedback}</p> : null}

        {filteredResults.length > 0 ? (
          <table className="data-table">
            <thead>
              <tr>
                <th>Student</th>
                <th>Reg No</th>
                <th>Exam</th>
                <th>Class</th>
                <th>Score</th>
                <th>Total Time</th>
                <th>Subjects</th>
                <th>Breakdown</th>
                <th>Action</th>
              </tr>
            </thead>
            <tbody>
              {filteredResults.map((row, index) => {
                const subjectList = Array.isArray(row.subjects) ? row.subjects.join(", ") : row.subject || row.subjects || "-";
                const examTitle = row.exam_title || row.exam || row.title || `Exam ${index + 1}`;
                return (
                  <tr key={row.id || row.attempt_id || row.reg_no || index}>
                    <td>
                      <div className="stacked">
                        {/* The whole point of the row: open the submission it
                            summarises. Falls back to plain text when the row
                            carries no attempt id to open. */}
                        {row.attempt_id || row.id ? (
                          <button
                            type="button"
                            className="link-button submission-open"
                            onClick={() => setReviewingAttempt({ id: row.attempt_id || row.id, name: row.student_name })}
                          >
                            {row.student_name || "Student"}
                          </button>
                        ) : (
                          <strong>{row.student_name || "Student"}</strong>
                        )}
                        <small>{row.batch_no ? `Batch ${row.batch_no}` : ""}</small>
                      </div>
                    </td>
                    <td>{row.reg_no || row.registration_no || "-"}</td>
                    <td>{examTitle}</td>
                    <td>{row.class_name || row.class || "-"}</td>
                    <td>{renderScoreBlock(row)}</td>
                    <td>{row.total_time || row.duration || "-"}</td>
                    <td>{subjectList}</td>
                    <td>{renderSubjectBreakdown(row.score_by_subject || row.correct_attempt_by_subject || row.attempt_by_subject)}</td>
                    <td>
                      <button
                        type="button"
                        className="table-action danger"
                        onClick={() => requestDeleteResult(row)}
                        disabled={deleteBusyId === String(row.attempt_id || row.id)}
                      >
                        {deleteBusyId === String(row.attempt_id || row.id) ? <><Spinner size={12} /> Deleting...</> : "Delete"}
                      </button>
                      {row.attempt_id || row.id ? (
                        <button
                          type="button"
                          className="table-action"
                          onClick={() => setReviewingAttempt({ id: row.attempt_id || row.id, name: row.student_name })}
                        >
                          View
                        </button>
                      ) : null}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        ) : (
          <p className="panel-empty">{loading ? "Loading results..." : "No results match your filters."}</p>
        )}
      </article> : null}

      {reviewingAttempt ? (
        <ExamSubmissionModal
          session={session}
          attemptId={reviewingAttempt.id}
          studentName={reviewingAttempt.name}
          school={data?.school}
          documentTheme={documentTheme}
          onClose={() => setReviewingAttempt(null)}
          onPublishedChange={onRetry}
        />
      ) : null}

      {pendingDeleteResult ? (
        <div className="result-delete-modal" role="dialog" aria-modal="true" aria-labelledby="result-delete-title">
          <div className="result-delete-card">
            <div className="result-delete-icon" aria-hidden="true">
              <DashboardIcon name="exam" className="inline-icon" />
            </div>
            <p className="result-delete-kicker">Delete CBT result</p>
            <h3 id="result-delete-title">
              Delete {pendingDeleteResult.student_name || "this student's"} result?
            </h3>
            <p>
              This will remove the result for <strong>{pendingDeleteResult.exam_title || pendingDeleteResult.exam || "this exam"}</strong>.
              The student will be able to retake the exam.
            </p>
            {deleteError ? <p className="form-feedback error">{deleteError}</p> : null}
            <div className="result-delete-actions">
              <button
                type="button"
                className="table-action"
                onClick={() => setPendingDeleteResult(null)}
                disabled={deleteBusyId === String(pendingDeleteResult.attempt_id || pendingDeleteResult.id)}
              >
                Cancel
              </button>
              <button
                type="button"
                className="table-action danger"
                onClick={confirmDeleteResult}
                disabled={deleteBusyId === String(pendingDeleteResult.attempt_id || pendingDeleteResult.id)}
              >
                {deleteBusyId === String(pendingDeleteResult.attempt_id || pendingDeleteResult.id) ? <><Spinner size={12} /> Deleting...</> : "Delete result"}
              </button>
            </div>
          </div>
        </div>
      ) : null}

      {activeView === "auto-submissions" ? (
        <article className="app-panel">
          <div className="panel-head">
            <h3>Auto-submission monitoring</h3>
            <small>{autoSubmissions.length} recorded security or timer-triggered submission{autoSubmissions.length === 1 ? "" : "s"}</small>
          </div>
          {autoSubmissions.length ? (
            <div className="auto-submit-report-list">
              {autoSubmissions.map((item) => (
                <section key={item.attempt_id || item.id} className="auto-submit-report-card">
                  <div className="auto-submit-report-head">
                    <div>
                      <p className="quiz-kicker">{item.subject || "General"} - {item.class_name || "All classes"}</p>
                      <h4>{item.student_name || "Student"}: {item.exam_title || "Exam"}</h4>
                    </div>
                    <span className="pill danger">{item.reason || "Auto-submitted"}</span>
                  </div>
                  <div className="auto-submit-report-grid">
                    <div><span>Submitted</span><strong>{formatDate(item.submitted_at)}</strong></div>
                    <div><span>Warnings</span><strong>{item.warning_count ?? item.warning_history?.length ?? 0}</strong></div>
                    <div><span>Activity logs</span><strong>{item.activity_count ?? item.activity_logs?.length ?? 0}</strong></div>
                    <div><span>Student email</span><strong>{item.student_email || "-"}</strong></div>
                  </div>
                  {item.details ? <p className="field-note">{item.details}</p> : null}
                  <div className="auto-submit-log-columns">
                    <div>
                      <strong>Warning history</strong>
                      {(item.warning_history || []).length ? (
                        <ul>
                          {(item.warning_history || []).slice(0, 6).map((log, index) => (
                            <li key={`${item.attempt_id}-warning-${index}`}>
                              <span>{formatDate(log.time)}</span>
                              {log.message || log.reason || "-"}
                            </li>
                          ))}
                        </ul>
                      ) : (
                        <p className="panel-empty compact">No warning history was recorded.</p>
                      )}
                    </div>
                    <div>
                      <strong>Activity logs</strong>
                      {(item.activity_logs || []).length ? (
                        <ul>
                          {(item.activity_logs || []).slice(0, 8).map((log, index) => (
                            <li key={`${item.attempt_id}-activity-${index}`}>
                              <span>{formatDate(log.time)}</span>
                              {log.message || log.type || "-"}
                            </li>
                          ))}
                        </ul>
                      ) : (
                        <p className="panel-empty compact">No related activity logs were recorded.</p>
                      )}
                    </div>
                  </div>
                </section>
              ))}
            </div>
          ) : (
            <p className="panel-empty">{loading ? "Loading auto-submission report..." : "No auto-submitted exams have been recorded."}</p>
          )}
        </article>
      ) : null}
      {activeView === "grading-system" && gradingEnabled ? (
        <AdminGradingSystemPanel
          onLoad={onLoadGradingScales}
          onSave={onSaveGradingScale}
          onDelete={onDeleteGradingScale}
        />
      ) : null}
      {activeView === "theory-grading" ? (
        <div className="teacher-workspace-shell ts admin-grading-studio">
          <TheoryGradingPanel session={session} />
        </div>
      ) : null}
      {confirmDialog}
    </section>
  );
}

// Portrait dimensions (mm) for every page_size the Document Theme settings
// screen offers - keep in sync with the <select> in AdminDocumentCustomizationScreen.
const REPORT_PAGE_SIZES_MM = { A4: [210, 297], letter: [215.9, 279.4] };

/** Decides how the report card's subject table should be printed: which page
 * orientation actually fits its natural (unscrolled) width, and - if even
 * landscape isn't wide enough for a subject with every score component plus
 * a long remark - how much to scale the table down so it still lands fully
 * on the page instead of being cut off at the scroll container's edge. */
function computeReportPrintLayout(table, theme) {
  const [widthMm, heightMm] = REPORT_PAGE_SIZES_MM[theme.page_size] || REPORT_PAGE_SIZES_MM.A4;
  const marginMm = Number(theme.margin_mm) || 15;
  const mmToPx = (mm) => (mm / 25.4) * 96;
  // The print stylesheet pins the report to 11pt regardless of whatever
  // on-screen font size we're measuring the table at, so leave headroom
  // between the two rather than cutting the fit check exactly at the edge.
  const SAFETY = 0.92;
  const portraitContentPx = mmToPx(widthMm - marginMm * 2) * SAFETY;
  const landscapeContentPx = mmToPx(heightMm - marginMm * 2) * SAFETY;
  const naturalWidth = table?.scrollWidth || 0;

  if (!naturalWidth || naturalWidth <= portraitContentPx) {
    return { orientation: "portrait", scale: 1 };
  }
  if (naturalWidth <= landscapeContentPx) {
    return { orientation: "landscape", scale: 1 };
  }
  return { orientation: "landscape", scale: Math.max(0.55, landscapeContentPx / naturalWidth) };
}

function AdminResultsScreen({
  data = {}, loading, error, onRetry, onSearch, onReviewBatch, onDeleteBatch, onViewBatch, onEditBatchScore, onSendSms,
  onLoadBroadsheet, onLoadBroadsheetParents, onSendBroadsheet, session,
  onSubmitScore, onPushResults, onLoadResultsSnapshot, onLoadClassStudents,
}) {
  const summary = data?.summary || {};
  const documentTheme = resolveDocumentTheme(data?.school, session?.school);
  const batches = data?.result_batches || [];
  const classOptions = data?.options?.classes || [];
  const termOptions = data?.options?.terms || [];
  const [studentId, setStudentId] = useState("");
  const [singleReportTermId, setSingleReportTermId] = useState("");
  const [report, setReport] = useState(data?.report_card || null);
  const [busy, setBusy] = useState(false);
  const [reviewBusy, setReviewBusy] = useState("");
  const [viewBusy, setViewBusy] = useState("");
  const [deleteBusyId, setDeleteBusyId] = useState("");
  const [viewingBatchDetail, setViewingBatchDetail] = useState(null);
  const [feedback, setFeedback] = useState("");
  const [searchError, setSearchError] = useState("");
  const [showSmsModal, setShowSmsModal] = useState(false);
  const [adminTraitCatalog, setAdminTraitCatalog] = useState({ affective: [], psychomotor: [] });
  const [adminTraitSelected, setAdminTraitSelected] = useState({ affective: {}, psychomotor: {} });
  const [adminTraitLoading, setAdminTraitLoading] = useState(false);
  const [adminTraitSaving, setAdminTraitSaving] = useState(false);
  const [adminTraitFeedback, setAdminTraitFeedback] = useState("");
  const [adminTraitError, setAdminTraitError] = useState("");
  const [confirm, confirmDialog] = useConfirm();
  const [smsPhone, setSmsPhone] = useState("");
  const [smsBusy, setSmsBusy] = useState(false);
  const [smsFeedback, setSmsFeedback] = useState("");
  const [smsError, setSmsError] = useState("");

  const [reportClassId, setReportClassId] = useState("");
  const [classRoster, setClassRoster] = useState([]);
  const [classRosterLoading, setClassRosterLoading] = useState(false);

  const [viewMode, setViewMode] = useState("card");

  const [bsClassId, setBsClassId] = useState("");
  const [bsTermId, setBsTermId] = useState("");
  const [broadsheet, setBroadsheet] = useState(null);
  const [bsBusy, setBsBusy] = useState(false);
  const [bsError, setBsError] = useState("");

  // Class Results: saved-by-default replacement for the old whole-school
  // "Class Rankings" leaderboard. Picking a year + class reads whatever was
  // last saved for that pair (crSnapshot.exists tells the difference between
  // "nothing generated yet" and "generated, zero students") - generating is
  // its own explicit action, never triggered just by opening the filter.
  const academicYearOptions = data?.options?.academic_years || [];
  const [crYearId, setCrYearId] = useState("");
  const [crClassId, setCrClassId] = useState("");
  const [crSnapshot, setCrSnapshot] = useState(null);
  const [crLoading, setCrLoading] = useState(false);
  const [crGenerating, setCrGenerating] = useState(false);
  const [crError, setCrError] = useState("");

  // Default to the current session so the common case (checking this year's
  // results) needs zero clicks before the class picker - an admin can still
  // switch to a past year for historical results.
  useEffect(() => {
    if (crYearId || !academicYearOptions.length) return;
    const active = academicYearOptions.find((year) => year.is_active);
    if (active) setCrYearId(String(active.id));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [academicYearOptions]);

  useEffect(() => {
    if (!crYearId || !crClassId) {
      setCrSnapshot(null);
      setCrError("");
      return;
    }
    let cancelled = false;
    setCrLoading(true);
    setCrError("");
    (async () => {
      try {
        const result = await requestJson(
          session, "GET",
          `/api/app/results/class-snapshot/?class_id=${encodeURIComponent(crClassId)}&academic_year_id=${encodeURIComponent(crYearId)}`
        );
        if (!cancelled) setCrSnapshot(result);
      } catch (loadError) {
        if (!cancelled) {
          setCrSnapshot(null);
          setCrError(loadError.message || "Could not load saved class results.");
        }
      } finally {
        if (!cancelled) setCrLoading(false);
      }
    })();
    return () => { cancelled = true; };
  }, [session, crYearId, crClassId]);

  const handleGenerateClassResults = async () => {
    if (!crYearId || !crClassId) return;
    setCrGenerating(true);
    setCrError("");
    try {
      const result = await requestJson(session, "POST", "/api/app/results/class-snapshot/generate/", {
        class_id: crClassId, academic_year_id: crYearId,
      });
      setCrSnapshot(result);
    } catch (generateError) {
      setCrError(generateError.message || "Could not generate class results.");
    } finally {
      setCrGenerating(false);
    }
  };

  const [sharePanelOpen, setSharePanelOpen] = useState(false);
  const [bsParents, setBsParents] = useState([]);
  const [bsParentsLoading, setBsParentsLoading] = useState(false);
  const [bsSelectedIds, setBsSelectedIds] = useState(new Set());
  const [bsSending, setBsSending] = useState(false);
  const [bsSendResult, setBsSendResult] = useState(null);
  const [bsSendError, setBsSendError] = useState("");

  useEffect(() => {
    if (!reportClassId) {
      setClassRoster([]);
      return undefined;
    }
    let cancelled = false;
    setClassRosterLoading(true);
    (async () => {
      try {
        const result = await requestJson(
          session, "GET",
          `/api/app/attendance/class-students/?context=results&class_id=${encodeURIComponent(reportClassId)}`
        );
        if (!cancelled) setClassRoster(result?.students || []);
      } catch {
        if (!cancelled) setClassRoster([]);
      } finally {
        if (!cancelled) setClassRosterLoading(false);
      }
    })();
    return () => { cancelled = true; };
  }, [session, reportClassId]);

  const runSearch = async (idOverride) => {
    if (!onSearch) return;
    const trimmed = (idOverride ?? studentId).trim();
    if (!trimmed) {
      setSearchError("Enter a student ID to search.");
      return;
    }
    setBusy(true);
    setSearchError("");
    setFeedback("");
    setReport(null);
    try {
      const result = await onSearch(trimmed, singleReportTermId);
      const card = result?.report_card || result?.report || result?.reportCard || null;
      setReport(card);
      if (card) {
        setSmsPhone(card.student?.guardian_phone || "");
        setFeedback("Report card generated.");
      }
    } catch (actionError) {
      setSearchError(actionError.message || "Could not fetch report card.");
    } finally {
      setBusy(false);
    }
  };

  const handleSearch = (event) => {
    event.preventDefault();
    runSearch();
  };

  const handleSelectReportClass = (event) => {
    const value = event.target.value;
    setReportClassId(value);
    setStudentId("");
    setReport(null);
    setSearchError("");
  };

  const handleSelectReportStudent = (event) => {
    const value = event.target.value;
    setStudentId(value);
    setReport(null);
    if (value) runSearch(value);
  };

  const loadedStudentCode = report?.student?.student_id || "";

  useEffect(() => {
    if (!loadedStudentCode) {
      setAdminTraitCatalog({ affective: [], psychomotor: [] });
      setAdminTraitSelected({ affective: {}, psychomotor: {} });
      return undefined;
    }
    let cancelled = false;
    setAdminTraitLoading(true);
    setAdminTraitError("");
    setAdminTraitFeedback("");
    (async () => {
      try {
        const params = new URLSearchParams({ student_id: loadedStudentCode });
        if (singleReportTermId) params.set("term_id", singleReportTermId);
        const result = await requestJson(session, "GET", `/api/app/results/traits/?${params.toString()}`);
        if (cancelled) return;
        setAdminTraitCatalog(result?.catalog || { affective: [], psychomotor: [] });
        setAdminTraitSelected(traitSelectionToMap(result?.selected));
      } catch (loadError) {
        if (!cancelled) setAdminTraitError(loadError.message || "Could not load traits.");
      } finally {
        if (!cancelled) setAdminTraitLoading(false);
      }
    })();
    return () => { cancelled = true; };
  }, [session, loadedStudentCode, singleReportTermId]);

  const toggleAdminTrait = (category, name) => {
    setAdminTraitSelected((prev) => {
      const current = { ...prev[category] };
      if (Object.prototype.hasOwnProperty.call(current, name)) {
        delete current[name];
      } else {
        current[name] = "";
      }
      return { ...prev, [category]: current };
    });
  };

  const setAdminTraitRating = (category, name, rating) => {
    setAdminTraitSelected((prev) => ({ ...prev, [category]: { ...prev[category], [name]: rating } }));
  };

  const handleSaveAdminTraits = async () => {
    if (!loadedStudentCode) return;
    setAdminTraitSaving(true);
    setAdminTraitError("");
    setAdminTraitFeedback("");
    try {
      const payload = {
        student_id: loadedStudentCode,
        affective: traitMapToEntries(adminTraitSelected.affective),
        psychomotor: traitMapToEntries(adminTraitSelected.psychomotor),
      };
      if (singleReportTermId) payload.term_id = singleReportTermId;
      await requestJson(session, "POST", "/api/app/results/traits/save/", payload);
      setAdminTraitFeedback("Traits saved.");
      // Re-run the search so the printed report card below immediately
      // reflects the newly saved traits, instead of showing stale ones
      // until the admin manually regenerates it.
      runSearch(loadedStudentCode);
    } catch (saveError) {
      setAdminTraitError(saveError.message || "Could not save traits.");
    } finally {
      setAdminTraitSaving(false);
    }
  };

  const handleLoadBroadsheet = async () => {
    if (!onLoadBroadsheet || !bsClassId || !bsTermId) return;
    setBsBusy(true);
    setBsError("");
    setBroadsheet(null);
    try {
      const result = await onLoadBroadsheet(bsClassId, bsTermId);
      const sheet = result?.class_broadsheet || null;
      setBroadsheet(sheet);
      if (!sheet) setBsError("No broadsheet data returned for this class and term.");
    } catch (actionError) {
      setBsError(actionError.message || "Could not load class broadsheet.");
    } finally {
      setBsBusy(false);
    }
  };

  const handleOpenSharePanel = async () => {
    setSharePanelOpen(true);
    setBsSendResult(null);
    setBsSendError("");
    setBsSelectedIds(new Set());
    if (!onLoadBroadsheetParents || !bsClassId) return;
    setBsParentsLoading(true);
    try {
      const result = await onLoadBroadsheetParents(bsClassId);
      setBsParents(result?.parents || []);
    } catch (actionError) {
      setBsSendError(actionError.message || "Could not load parents for this class.");
    } finally {
      setBsParentsLoading(false);
    }
  };

  const eligibleParents = bsParents.filter((parent) => parent.phone);

  const handleSelectAllParents = (event) => {
    setBsSelectedIds(event.target.checked ? new Set(eligibleParents.map((parent) => parent.user_id)) : new Set());
  };

  const handleToggleParent = (userId) => {
    setBsSelectedIds((current) => {
      const next = new Set(current);
      if (next.has(userId)) next.delete(userId);
      else next.add(userId);
      return next;
    });
  };

  const handleSendBroadsheet = async () => {
    if (!onSendBroadsheet || bsSelectedIds.size === 0) return;
    setBsSending(true);
    setBsSendError("");
    setBsSendResult(null);
    try {
      const result = await onSendBroadsheet({ classId: bsClassId, termId: bsTermId, parentIds: Array.from(bsSelectedIds) });
      setBsSendResult(result);
    } catch (actionError) {
      setBsSendError(actionError.message || "Could not send class broadsheet.");
    } finally {
      setBsSending(false);
    }
  };

  const handlePrintReport = () => {
    const table = document.querySelector("#report-card-printable .report-subject-table");
    const { orientation, scale } = computeReportPrintLayout(table, documentTheme);
    const marginMm = Number(documentTheme.margin_mm) || 15;
    const scaleRule = scale < 1
      ? `#report-card-printable .report-table-scroll{transform:scale(${scale.toFixed(3)});transform-origin:top left;width:${(100 / scale).toFixed(2)}%}`
      : "";
    const pageRule = `@page{size:${documentTheme.page_size} ${orientation};margin:${marginMm}mm}`;
    let styleTag = document.getElementById("report-card-page-style");
    if (!styleTag) {
      styleTag = document.createElement("style");
      styleTag.id = "report-card-page-style";
      document.head.appendChild(styleTag);
    }
    // Scoped to @media print so it only ever affects the printed page, never
    // the live on-screen report card.
    styleTag.textContent = `${pageRule}@media print{#report-card-printable .report-table-scroll{overflow:visible !important}${scaleRule}}`;
    window.print();
  };

  const handleOpenSms = () => {
    setSmsPhone(report?.student?.guardian_phone || "");
    setSmsError("");
    setSmsFeedback("");
    setShowSmsModal(true);
  };

  const handleSendSms = async (event) => {
    event.preventDefault();
    // Split on commas/semicolons and strip internal spaces so "0801 234 5678" stays one number
    const phones = smsPhone.split(/[,;]+/).map((p) => p.replace(/\s+/g, "").trim()).filter(Boolean);
    if (!phones.length) {
      setSmsError("Enter at least one phone number.");
      return;
    }
    setSmsBusy(true);
    setSmsError("");
    setSmsFeedback("");
    try {
      const result = await onSendSms?.({ phones, report });
      setSmsFeedback(result?.message || "SMS sent successfully.");
    } catch (err) {
      setSmsError(err.message || "Could not send SMS.");
    } finally {
      setSmsBusy(false);
    }
  };

  const handleReviewBatch = async (batch, status) => {
    setReviewBusy(`${batch.id}:${status}`);
    setSearchError("");
    try {
      await onReviewBatch?.(batch.id, status);
    } catch (actionError) {
      setSearchError(actionError.message || "Could not update this result batch.");
    } finally {
      setReviewBusy("");
    }
  };

  const handleDeleteBatch = async (batch) => {
    const ok = await confirm({ title: "Delete Results Batch", message: `Delete "${batch.title}" and all ${batch.score_count || 0} score record(s)?`, confirmLabel: "Delete", danger: true });
    if (!ok) {
      return;
    }
    setDeleteBusyId(batch.id);
    setSearchError("");
    setFeedback("");
    try {
      const result = await onDeleteBatch?.(batch.id);
      setFeedback(result?.message || "Result batch deleted.");
    } catch (actionError) {
      setSearchError(actionError.message || "Could not delete result batch.");
    } finally {
      setDeleteBusyId("");
    }
  };

  const handleViewBatch = async (batch) => {
    setViewBusy(batch.id);
    setSearchError("");
    try {
      const result = await onViewBatch?.(batch.id);
      setViewingBatchDetail(result?.batch || null);
    } catch (actionError) {
      setSearchError(actionError.message || "Could not load this result submission.");
    } finally {
      setViewBusy("");
    }
  };

  return (
    <section className="screen-grid">
      <div className="screen-hero">
        <h2>Results &amp; Report Cards</h2>
        <p>Search by student ID, view subject scores, and export report details.</p>
      </div>

      <ScreenState loading={loading && !data} error={error} onRetry={onRetry} />

      <div className="metric-grid">
        <MetricCard label="Result Records" value={summary.total_records ?? 0} trend="Stored subject scores" />
        <MetricCard
          label="Students with Scores"
          value={summary.students_with_scores ?? 0}
          trend="Unique students graded"
        />
        <MetricCard label="Pending Review" value={summary.pending_batches ?? 0} trend="Teacher pushes awaiting admin" />
      </div>

      <article className="app-panel">
        <div className="panel-head"><h3>Result approval queue</h3><small>Review teacher submissions before publishing live.</small></div>
        {batches.length ? (
          <table className="data-table">
            <thead><tr><th>Batch</th><th>Class</th><th>Teacher</th><th>Scores</th><th>Status</th><th>Actions</th></tr></thead>
            <tbody>
              {batches.map((batch) => (
                <tr key={batch.id}>
                  <td>{batch.title}<br /><small>{formatDate(batch.submitted_at)}</small></td>
                  <td>{batch.class_name}</td>
                  <td>{batch.teacher || "-"}</td>
                  <td>{batch.score_count}</td>
                  <td>
                    <span className={`finance-status status-${batch.status}`}>
                      {batch.status === "published" ? <CheckCircle2 size={13} style={{ marginRight: "0.25rem", verticalAlign: "-2px" }} /> : null}
                      {batch.status}
                    </span>
                  </td>
                  <td>
                    <button type="button" className="table-action" onClick={() => handleViewBatch(batch)} disabled={Boolean(reviewBusy) || Boolean(viewBusy) || Boolean(deleteBusyId)}>
                      {viewBusy === batch.id ? <><Spinner size={12} /> Loading...</> : "View"}
                    </button>
                    <button type="button" className="table-action" onClick={() => handleReviewBatch(batch, "published")} disabled={Boolean(reviewBusy) || Boolean(viewBusy) || Boolean(deleteBusyId)}>
                      {reviewBusy === `${batch.id}:published` ? <><Spinner size={12} /> Publishing...</> : "Publish live"}
                    </button>
                    <button type="button" className="table-action danger" onClick={() => handleReviewBatch(batch, "rejected")} disabled={Boolean(reviewBusy) || Boolean(viewBusy) || Boolean(deleteBusyId)}>
                      {reviewBusy === `${batch.id}:rejected` ? <><Spinner size={12} /> Rejecting...</> : "Reject"}
                    </button>
                    <button type="button" className="table-action danger" onClick={() => handleDeleteBatch(batch)} disabled={Boolean(reviewBusy) || Boolean(viewBusy) || Boolean(deleteBusyId)}>
                      {deleteBusyId === batch.id ? <><Spinner size={12} /> Deleting...</> : "Delete"}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : <p className="panel-empty">No pushed result batches yet.</p>}
      </article>

      {onSubmitScore ? (
        <TeacherResultsPanel
          session={session}
          school={data?.school}
          subjects={data?.options?.subjects || []}
          classOptions={data?.options?.classes || []}
          cbtResults={data?.cbt_results || []}
          onSubmitScore={onSubmitScore}
          onLoadResults={onLoadResultsSnapshot}
          onLoadClassStudents={onLoadClassStudents}
          onPushResults={onPushResults}
          audience="admin"
        />
      ) : null}

      {viewingBatchDetail ? (
        <ResultBatchReviewModal
          batch={viewingBatchDetail}
          onClose={() => setViewingBatchDetail(null)}
          onPublish={(batchId) => onReviewBatch?.(batchId, "published")}
          onEditScore={(scoreId, payload) => onEditBatchScore?.(viewingBatchDetail.id, scoreId, payload)}
          onBatchUpdated={(freshBatch) => setViewingBatchDetail(freshBatch)}
          onDelete={(batchId) => onDeleteBatch?.(batchId)}
          confirmDelete={confirm}
        />
      ) : null}

      <div className="results-view-toggle">
        <button type="button" className={viewMode === "card" ? "is-active" : ""} onClick={() => setViewMode("card")}>
          Single Report Card
        </button>
        <button type="button" className={viewMode === "broadsheet" ? "is-active" : ""} onClick={() => setViewMode("broadsheet")}>
          Class Broadsheet
        </button>
      </div>

      {viewMode === "card" && (
      <>
      <article className="app-panel">
        <form className="panel-form" onSubmit={handleSearch}>
          <div className="panel-form-grid">
            <label className="panel-field">
              Class
              <select value={reportClassId} onChange={handleSelectReportClass}>
                <option value="">Select a class</option>
                {classOptions.map((item) => (
                  <option key={item.id} value={item.id}>{item.label}</option>
                ))}
              </select>
            </label>
            <label className="panel-field">
              Student
              <select value={studentId} onChange={handleSelectReportStudent} disabled={!reportClassId || classRosterLoading}>
                <option value="">
                  {!reportClassId ? "Select a class first" : classRosterLoading ? "Loading students..." : "Select a student"}
                </option>
                {classRoster.map((candidate) => (
                  <option key={candidate.id} value={candidate.student_id}>{candidate.name} ({candidate.student_id})</option>
                ))}
              </select>
            </label>
            {termOptions.length ? (
              <label className="panel-field">
                Term (optional)
                <select value={singleReportTermId} onChange={(event) => setSingleReportTermId(event.target.value)}>
                  <option value="">Current term</option>
                  {termOptions.map((item) => (
                    <option key={item.id} value={item.id}>{item.name}</option>
                  ))}
                </select>
              </label>
            ) : null}
          </div>
          {searchError ? <p className="form-feedback error">{searchError}</p> : null}
          {feedback ? <p className="form-feedback success">{feedback}</p> : null}
          <div className="panel-form-actions">
            <button type="submit" disabled={busy || !studentId}>
              {busy ? <><Spinner /> Searching...</> : "Generate report"}
            </button>
          </div>
        </form>
      </article>

      {report ? (
        <article className="app-panel report-card" id="report-card-printable" style={themeToCssVars(documentTheme)}>
          <div className="report-card-topbar no-print">
            <div className="report-school-brand">
              <SchoolBrand school={report.school} subtitle="Official report card" compact />
            </div>
            <div className="report-card-actions">
              <button type="button" className="btn-secondary report-action-btn" onClick={handleOpenSms}>
                <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>
                Send Report Card
              </button>
              <button type="button" className="btn-primary report-action-btn" onClick={handlePrintReport}>
                <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><polyline points="6 9 6 2 18 2 18 9"/><path d="M6 18H4a2 2 0 0 1-2-2v-5a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v5a2 2 0 0 1-2 2h-2"/><rect x="6" y="14" width="12" height="8"/></svg>
                Print Report
              </button>
            </div>
          </div>
          <ReportCardSheet report={report} gradeScales={data?.grade_scales || []} elementId="report-card-image-target" />
        </article>
      ) : null}

      {report ? (
        <article className="app-panel teacher-traits-card no-print">
          <div className="panel-head">
            <div>
              <h3>Affective Traits &amp; Psychomotor Skills</h3>
              <small>Tick whichever traits apply to {report.student?.name || "this student"} for this term - they print on the report card above. Add a figure or grade next to a ticked trait if you'd like one; it's optional.</small>
            </div>
          </div>
          {adminTraitLoading ? (
            <p className="panel-empty">Loading traits...</p>
          ) : (
            <>
              <div className="teacher-traits-grid">
                <div className="teacher-traits-col">
                  <h4>Affective Traits</h4>
                  {adminTraitCatalog.affective.map((name) => {
                    const checked = Object.prototype.hasOwnProperty.call(adminTraitSelected.affective, name);
                    return (
                      <label key={name} className="teacher-trait-row">
                        <input type="checkbox" checked={checked} onChange={() => toggleAdminTrait("affective", name)} />
                        <span>{name}</span>
                        <input
                          type="text"
                          className="teacher-trait-rating-input"
                          value={adminTraitSelected.affective[name] || ""}
                          onChange={(event) => setAdminTraitRating("affective", name, event.target.value)}
                          disabled={!checked}
                          placeholder="e.g. 5, A, Good"
                          maxLength={20}
                        />
                      </label>
                    );
                  })}
                </div>
                <div className="teacher-traits-col">
                  <h4>Psychomotor Skills</h4>
                  {adminTraitCatalog.psychomotor.map((name) => {
                    const checked = Object.prototype.hasOwnProperty.call(adminTraitSelected.psychomotor, name);
                    return (
                      <label key={name} className="teacher-trait-row">
                        <input type="checkbox" checked={checked} onChange={() => toggleAdminTrait("psychomotor", name)} />
                        <span>{name}</span>
                        <input
                          type="text"
                          className="teacher-trait-rating-input"
                          value={adminTraitSelected.psychomotor[name] || ""}
                          onChange={(event) => setAdminTraitRating("psychomotor", name, event.target.value)}
                          disabled={!checked}
                          placeholder="e.g. 5, A, Good"
                          maxLength={20}
                        />
                      </label>
                    );
                  })}
                </div>
              </div>
              {adminTraitError ? <p className="form-feedback error">{adminTraitError}</p> : null}
              {adminTraitFeedback ? <p className="form-feedback success">{adminTraitFeedback}</p> : null}
              <div className="panel-form-actions">
                <button type="button" onClick={handleSaveAdminTraits} disabled={adminTraitSaving}>
                  {adminTraitSaving ? <><Spinner size={12} /> Saving...</> : "Save traits"}
                </button>
              </div>
            </>
          )}
        </article>
      ) : null}

      {showSmsModal && report ? (
        <>
          <div className="modal-overlay-bg" onClick={() => setShowSmsModal(false)} />
          <article className="edit-modal-card">
            <div className="edit-modal-head">
              <div>
                <h3>Send Result via SMS</h3>
                <p>Send a link to {report.student?.name}&apos;s report card to their parent/guardian.</p>
              </div>
              <button type="button" className="edit-modal-close" onClick={() => setShowSmsModal(false)} aria-label="Close">
                <X size={18} />
              </button>
            </div>
            <div style={{ padding: "1rem 1.5rem 1.5rem" }}>
              <form onSubmit={handleSendSms}>
                <div className="panel-form-grid">
                  <label className="panel-field full">
                    Parent / Guardian phone number
                    <input
                      value={smsPhone}
                      onChange={(e) => setSmsPhone(e.target.value)}
                      placeholder="e.g. 08012345678"
                    />
                    <small className="field-note">Pre-filled from student record. SMS will be sent via Sendchamp.</small>
                  </label>
                  <div className="panel-field full">
                    <p style={{ margin: 0, fontSize: "0.83rem", color: "#64748b" }}>
                      <strong>Message preview:</strong> The SMS will contain the school name, student name, scores summary and a link to the full report card.
                    </p>
                  </div>
                </div>
                {smsError ? <p className="form-feedback error">{smsError}</p> : null}
                {smsFeedback ? <p className="form-feedback success">{smsFeedback}</p> : null}
                <div className="panel-form-actions">
                  <button type="button" className="btn-secondary" onClick={() => setShowSmsModal(false)}>Cancel</button>
                  <button type="submit" disabled={smsBusy}>{smsBusy ? <><Spinner /> Sending...</> : "Send SMS"}</button>
                </div>
              </form>
            </div>
          </article>
        </>
      ) : null}
      </>
      )}

      {viewMode === "broadsheet" && (
      <article className="app-panel">
        <div className="panel-head">
          <h3>Class Broadsheet</h3>
          <small>Every student in a class, side by side, for a selected term.</small>
        </div>
        <div className="panel-form-grid">
          <label className="panel-field">
            Class
            <select value={bsClassId} onChange={(event) => { setBsClassId(event.target.value); setBroadsheet(null); }}>
              <option value="">Select a class</option>
              {classOptions.map((item) => (
                <option key={item.id} value={item.id}>{item.label}</option>
              ))}
            </select>
          </label>
          <label className="panel-field">
            Term
            <select value={bsTermId} onChange={(event) => { setBsTermId(event.target.value); setBroadsheet(null); }}>
              <option value="">Select a term</option>
              {termOptions.map((item) => (
                <option key={item.id} value={item.id}>{item.name}</option>
              ))}
            </select>
          </label>
        </div>
        {bsError ? <p className="form-feedback error">{bsError}</p> : null}
        <div className="panel-form-actions">
          <button type="button" onClick={handleLoadBroadsheet} disabled={bsBusy || !bsClassId || !bsTermId}>
            {bsBusy ? <><Spinner /> Loading...</> : "View broadsheet"}
          </button>
          {broadsheet ? (
            <button type="button" className="btn-secondary" onClick={handleOpenSharePanel}>
              Share with Parents
            </button>
          ) : null}
        </div>

        {broadsheet ? (
          <div className="table-scroll" style={{ marginTop: "1rem" }}>
            <table className="data-table">
              <thead>
                <tr>
                  <th>#</th>
                  <th>Student</th>
                  {broadsheet.subjects.map((subject) => <th key={subject}>{subject}</th>)}
                  <th>Total</th>
                  <th>Average</th>
                </tr>
              </thead>
              <tbody>
                {broadsheet.rows.length ? broadsheet.rows.map((row) => (
                  <tr key={row.student_uuid}>
                    <td>{row.rank}</td>
                    <td>{row.student_name}<small>{row.student_id}</small></td>
                    {broadsheet.subjects.map((subject) => (
                      <td key={subject}>{row.scores?.[subject]?.score ?? "—"}</td>
                    ))}
                    <td>{row.total_score}</td>
                    <td>{row.average_score}</td>
                  </tr>
                )) : (
                  <tr><td colSpan={broadsheet.subjects.length + 4}>No students in this class yet.</td></tr>
                )}
              </tbody>
            </table>
          </div>
        ) : null}

        {sharePanelOpen ? (
          <>
            <div className="modal-overlay-bg" onClick={() => setSharePanelOpen(false)} />
            <article className="edit-modal-card">
              <div className="edit-modal-head">
                <div>
                  <h3>Share Class Broadsheet</h3>
                  <p>{broadsheet?.class_name} · {broadsheet?.term?.name}</p>
                </div>
                <button type="button" className="edit-modal-close" onClick={() => setSharePanelOpen(false)} aria-label="Close">
                  <X size={18} />
                </button>
              </div>
              <div style={{ padding: "1rem 1.5rem 1.5rem" }}>
                {bsParentsLoading ? (
                  <p className="panel-empty">Loading parents...</p>
                ) : bsParents.length ? (
                  <>
                    <label className="panel-field" style={{ flexDirection: "row", alignItems: "center", gap: "0.5rem" }}>
                      <input
                        type="checkbox"
                        checked={eligibleParents.length > 0 && bsSelectedIds.size === eligibleParents.length}
                        onChange={handleSelectAllParents}
                      />
                      Select All Parents ({bsSelectedIds.size} of {eligibleParents.length} selected)
                    </label>
                    <div className="table-scroll" style={{ maxHeight: "320px", overflowY: "auto" }}>
                      <table className="data-table">
                        <thead><tr><th></th><th>Parent</th><th>Child(ren) in Class</th></tr></thead>
                        <tbody>
                          {bsParents.map((parent) => (
                            <tr key={parent.user_id} style={!parent.phone ? { opacity: 0.5 } : undefined}>
                              <td>
                                <input
                                  type="checkbox"
                                  checked={bsSelectedIds.has(parent.user_id)}
                                  disabled={!parent.phone}
                                  onChange={() => handleToggleParent(parent.user_id)}
                                />
                              </td>
                              <td>
                                {parent.name}
                                {!parent.phone ? <small className="field-note">No phone on file</small> : null}
                              </td>
                              <td>{parent.children_in_class.map((child) => child.name).join(", ")}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </>
                ) : (
                  <p className="panel-empty">No parents found for this class.</p>
                )}
                {bsSendError ? <p className="form-feedback error">{bsSendError}</p> : null}
                {bsSendResult ? (
                  <>
                    <p className="form-feedback success">
                      Sent to {bsSendResult.sent}, failed {bsSendResult.failed}, skipped (no phone) {bsSendResult.skipped}.
                    </p>
                    {bsSendResult.errors && bsSendResult.errors.length ? (
                      <ul className="form-feedback error" style={{ paddingLeft: "1.1em", margin: "4px 0 0" }}>
                        {bsSendResult.errors.map((line, index) => (
                          <li key={index}>{line}</li>
                        ))}
                      </ul>
                    ) : null}
                  </>
                ) : null}
                <div className="panel-form-actions">
                  <button type="button" className="btn-secondary" onClick={() => setSharePanelOpen(false)}>Close</button>
                  <button type="button" onClick={handleSendBroadsheet} disabled={bsSending || bsSelectedIds.size === 0}>
                    {bsSending ? <><Spinner /> Sending...</> : `Send Broadsheet to ${bsSelectedIds.size} parent(s)`}
                  </button>
                </div>
              </div>
            </article>
          </>
        ) : null}
      </article>
      )}

      <article className="app-panel">
        <div className="panel-head">
          <h3>Class Results</h3>
          <small>Saved once generated - pick a year and class to view it, no regenerating needed just to check.</small>
        </div>
        <div className="panel-form-grid">
          <label className="panel-field">
            Academic Year
            <select value={crYearId} onChange={(event) => setCrYearId(event.target.value)}>
              <option value="">Select year</option>
              {academicYearOptions.map((year) => (
                <option key={year.id} value={year.id}>{year.name}</option>
              ))}
            </select>
          </label>
          <label className="panel-field">
            Class
            <select value={crClassId} onChange={(event) => setCrClassId(event.target.value)}>
              <option value="">Select class</option>
              {classOptions.map((item) => (
                <option key={item.id} value={item.id}>{item.label}</option>
              ))}
            </select>
          </label>
        </div>

        {!crYearId || !crClassId ? (
          <p className="panel-empty">Choose a year and a class to view its saved results.</p>
        ) : crLoading ? (
          <p className="panel-empty"><Spinner size={12} /> Checking for saved results...</p>
        ) : crError ? (
          <p className="form-feedback error">{crError}</p>
        ) : crSnapshot && !crSnapshot.exists ? (
          <>
            <p className="panel-empty">
              No saved results yet for {crSnapshot.class_name} in {crSnapshot.term?.name || "this term"}.
            </p>
            <div className="panel-form-actions">
              <button type="button" onClick={handleGenerateClassResults} disabled={crGenerating}>
                {crGenerating ? <><Spinner size={12} /> Generating...</> : "Generate Results"}
              </button>
            </div>
          </>
        ) : crSnapshot && crSnapshot.exists ? (
          <>
            <div className="mobile-section-head">
              <small>
                {crSnapshot.class_name} &bull; {crSnapshot.term?.name} &bull; {crSnapshot.class_size} student{crSnapshot.class_size === 1 ? "" : "s"}
                {crSnapshot.generated_at ? <> &bull; Generated {formatDate(crSnapshot.generated_at)}{crSnapshot.generated_by ? ` by ${crSnapshot.generated_by}` : ""}</> : null}
              </small>
              <button type="button" className="table-action" onClick={handleGenerateClassResults} disabled={crGenerating}>
                {crGenerating ? <><Spinner size={12} /> Regenerating...</> : "Regenerate"}
              </button>
            </div>
            {crSnapshot.rows?.length ? (
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Rank</th>
                    <th>Student</th>
                    <th>Total</th>
                    <th>Average</th>
                  </tr>
                </thead>
                <tbody>
                  {crSnapshot.rows.map((row) => (
                    <tr key={row.student_uuid}>
                      <td>#{row.rank}</td>
                      <td>{row.student_name}<small>{row.student_id}</small></td>
                      <td>{row.total_score}</td>
                      <td>{row.average_score}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            ) : (
              <p className="panel-empty">This class has no students on roll.</p>
            )}
          </>
        ) : null}
      </article>
      {confirmDialog}
    </section>
  );
}

function AdminTableScreen({ title, description, loading, error, onRetry, columns, rows }) {
  return (
    <section className="screen-grid">
      <div className="screen-hero">
        <h2>{title}</h2>
        <p>{description}</p>
      </div>

      <ScreenState loading={loading && !rows} error={error} onRetry={onRetry} />

          <article className="app-panel">
            {rows && rows.length > 0 ? (
          <table className="data-table">
            <thead>
              <tr>
                {columns.map((column) => (
                  <th key={column.key}>{column.label}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((row, index) => (
                <tr key={row.id || row.user_id || row.email || `${title}-${index}`}>
                  {columns.map((column) => (
                    <td key={column.key}>
                      {typeof column.render === "function" ? column.render(row) : row[column.key] ?? "-"}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        ) : (
          <p className="panel-empty">No records found.</p>
        )}
      </article>
    </section>
  );
}

const TIMETABLE_DAY_FALLBACK = [
  { value: 0, label: "Monday" },
  { value: 1, label: "Tuesday" },
  { value: 2, label: "Wednesday" },
  { value: 3, label: "Thursday" },
  { value: 4, label: "Friday" },
  { value: 5, label: "Saturday" },
];

// "Mon, Tue, Wed, Thu, Fri" -> "Mon–Fri"; anything else stays a plain list.
function summarizeSchoolDays(values) {
  const sorted = [...(values || [])].sort((a, b) => a - b);
  if (!sorted.length) return "no school days";
  const label = (value) => TIMETABLE_DAY_FALLBACK.find((day) => day.value === value)?.label.slice(0, 3) || String(value);
  const contiguous = sorted.every((value, index) => index === 0 || value === sorted[index - 1] + 1);
  if (sorted.length > 2 && contiguous) return `${label(sorted[0])}–${label(sorted[sorted.length - 1])}`;
  return sorted.map(label).join(", ");
}

function AdminTimetablesScreen({ data = {}, loading, error, onRetry, onCreate, onUpdate, onDelete, onDeleteClass, onSaveSettings, onGenerate }) {
  const entries = data?.entries || [];
  const classes = data?.classes || [];
  const subjects = data?.subjects || [];
  const teachers = data?.teachers || [];
  const days = data?.days?.length ? data.days : TIMETABLE_DAY_FALLBACK;
  const timeSlots = data?.time_slots || [];
  const settings = data?.settings || null;

  const [settingsOpen, setSettingsOpen] = useState(false);
  const [dialog, setDialog] = useState(null); // the add / edit popup
  const [dialogOpen, setDialogOpen] = useState(false);
  const [classView, setClassView] = useState(null); // the "view a class timetable" popup
  const [classViewOpen, setClassViewOpen] = useState(false);
  const [notice, setNotice] = useState(null);
  const [jumpTo, setJumpTo] = useState(null);
  const counter = useRef(0);
  const [confirm, confirmDialog] = useConfirm();

  // a confirmation message fades on its own so it never lingers over a later action
  useEffect(() => {
    if (!notice) return undefined;
    const timer = window.setTimeout(() => setNotice(null), 6000);
    return () => window.clearTimeout(timer);
  }, [notice]);

  const openDialog = (next) => {
    counter.current += 1;
    setDialog({ ...next, nonce: counter.current });
    setDialogOpen(true);
  };

  const handleSaved = (text, classId) => {
    setDialogOpen(false);
    counter.current += 1;
    setNotice({ id: counter.current, tone: "success", text });
    // follow a lesson added to another class on the board, but not while a class popup is open
    if (!classViewOpen) setJumpTo({ classId, nonce: counter.current });
  };

  const openClassView = (classId) => {
    counter.current += 1;
    setClassView({ id: classId, nonce: counter.current });
    setClassViewOpen(true);
  };

  // Delete a whole class timetable from the list under the grid (asks first).
  const handleDeleteClass = async ({ label, entryIds, count }) => {
    const ok = await confirm({
      title: `Delete the ${label} timetable?`,
      message: `All ${count} ${count === 1 ? "lesson" : "lessons"} for ${label} will be removed. You can rebuild it with Generate, but any lessons you added or changed by hand will be lost.`,
      confirmLabel: "Delete timetable",
      danger: true,
    });
    if (!ok) return;
    counter.current += 1;
    const id = counter.current;
    try {
      await onDeleteClass?.(entryIds);
      setNotice({ id, tone: "success", text: `Deleted the ${label} timetable (${count} ${count === 1 ? "lesson" : "lessons"}).` });
    } catch (actionError) {
      setNotice({ id, tone: "error", text: actionError?.message || `Could not delete the ${label} timetable.` });
    }
  };

  const handleSettingsSaved = (text) => {
    setSettingsOpen(false);
    counter.current += 1;
    setNotice({ id: counter.current, tone: "success", text });
  };

  const settingsSummary = settings
    ? `${settings.periods_per_day} periods a day · ${settings.period_duration_minutes} min each · starts ${settings.day_start_time} · ${summarizeSchoolDays(settings.school_days)}${
        settings.break_periods?.length ? ` · break after period ${settings.break_periods.join(", ")}` : ""
      }`
    : "Loading…";

  return (
    <section className="screen-grid">
      <div className="screen-hero">
        <h2>Timetables</h2>
        <p>Build and manage each class's weekly timetable. Teachers and students automatically see their relevant schedule.</p>
      </div>

      <ScreenState loading={loading && !entries.length} error={error} onRetry={onRetry} />

      <article className="app-panel tt-panel">
        <TimetableBoard
          entries={entries}
          classes={classes}
          days={days}
          timeSlots={timeSlots}
          notice={notice}
          jumpTo={jumpTo}
          onOpenEntry={(entry) => openDialog({ mode: "form", entry })}
          onOpenCell={({ entries: cellEntries, dayValue, start, end }) => openDialog({ mode: "cell", entries: cellEntries, cell: { dayValue, start, end } })}
          onAddAt={(slot) => openDialog({ mode: "form", prefill: slot })}
          onAddBlank={({ classId }) => openDialog({ mode: "form", prefill: { classId } })}
          onViewClass={openClassView}
          onDeleteClass={handleDeleteClass}
          onGenerate={onGenerate}
          onOpenSettings={() => setSettingsOpen(true)}
        />
      </article>

      <article className="app-panel tt-settings">
        <div className="tt-settings-bar">
          <div>
            <h3>Timetable settings</h3>
            <p>{settingsSummary}</p>
          </div>
          <button type="button" className="btn-secondary" onClick={() => setSettingsOpen(true)}>
            Edit settings
          </button>
        </div>
      </article>

      <TimetableEntryDialog
        open={dialogOpen}
        dialog={dialog}
        onClose={() => setDialogOpen(false)}
        onSaved={handleSaved}
        classes={classes}
        subjects={subjects}
        teachers={teachers}
        days={days}
        timeSlots={timeSlots}
        onCreate={onCreate}
        onUpdate={onUpdate}
        onDelete={onDelete}
        confirm={confirm}
      />

      <ClassTimetableDialog
        open={classViewOpen}
        view={classView}
        // while an edit popup is on top of it, Escape / backdrop clicks belong to that popup
        onClose={() => {
          if (!dialogOpen) setClassViewOpen(false);
        }}
        classes={classes}
        entries={entries}
        days={days}
        timeSlots={timeSlots}
        onEditEntry={(entry) => openDialog({ mode: "form", entry })}
        onAddAt={(slot) => openDialog({ mode: "form", prefill: slot })}
      />

      <TimetableSettingsDialog
        open={settingsOpen}
        onClose={() => setSettingsOpen(false)}
        settings={settings}
        onSave={onSaveSettings}
        onSaved={handleSettingsSaved}
      />

      {confirmDialog}
    </section>
  );
}

function AdminClassesScreen({ data, school, loading, error, onRetry, onCreate, onUpdate, onDelete, onBulkPromotion, onCreateSubject, onDeleteSubject }) {
  const classes = data?.classes || [];
  const subjects = data?.subjects || [];
  const terms = data?.terms || [];
  const promotionHistory = data?.promotion_history || [];
  const groupLabels = academicGroupLabels(data?.school, school);
  const [expandedPromotionGroups, setExpandedPromotionGroups] = useState(() => new Set());
  const togglePromotionGroup = (key) => {
    setExpandedPromotionGroups((current) => {
      const next = new Set(current);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  };
  // One bulk-promotion action (a "batch") can span more than one from-class
  // (e.g. promoting a whole academic level at once, across streams) but
  // always moves everyone in it to the same to-class, so from_class_id is
  // the right sub-key within a batch to collapse the table by class.
  const promotionGroups = useMemo(() => {
    const order = [];
    const byKey = new Map();
    promotionHistory.forEach((item) => {
      const key = `${item.batch_reference}::${item.from_class_id ?? "none"}`;
      if (!byKey.has(key)) {
        byKey.set(key, {
          key,
          batch_reference: item.batch_reference,
          from_class_name: item.from_class_name,
          to_class_name: item.to_class_name,
          to_term_name: item.to_term_name,
          to_academic_year_name: item.to_academic_year_name,
          created_at: item.created_at,
          students: [],
        });
        order.push(key);
      }
      byKey.get(key).students.push(item);
    });
    return order.map((key) => byKey.get(key));
  }, [promotionHistory]);
  const [name, setName] = useState("");
  const [section, setSection] = useState("");
  const [selectedSubjectIds, setSelectedSubjectIds] = useState([]);
  const [editingClass, setEditingClass] = useState(null);
  const [busy, setBusy] = useState(false);
  const [formError, setFormError] = useState("");
  const [formSuccess, setFormSuccess] = useState("");
  const [deletingClassId, setDeletingClassId] = useState("");
  const [subjectName, setSubjectName] = useState("");
  const [subjectCode, setSubjectCode] = useState("");
  const [subjectBusy, setSubjectBusy] = useState(false);
  const [subjectStreamBusy, setSubjectStreamBusy] = useState("");
  const [subjectError, setSubjectError] = useState("");
  const [deletingSubjectId, setDeletingSubjectId] = useState("");
  const [subjectSuccess, setSubjectSuccess] = useState("");
  const [promotionForm, setPromotionForm] = useState({
    scope: "class",
    source_class_id: "",
    source_department: "",
    source_level: "",
    source_term_id: "",
    target_class_id: "",
    target_term_id: "",
    note: "",
  });
  const [promotionPreview, setPromotionPreview] = useState(null);
  const [promotionBusy, setPromotionBusy] = useState(false);
  const [promotionError, setPromotionError] = useState("");
  const [promotionSuccess, setPromotionSuccess] = useState("");
  const [promotionConfirmed, setPromotionConfirmed] = useState(false);
  const [confirm, confirmDialog] = useConfirm();

  const departmentOptions = useMemo(
    () => Array.from(new Set(classes.map((item) => item.section).filter(Boolean))).sort(),
    [classes]
  );

  const handleSubmit = async (event) => {
    event.preventDefault();
    setFormError("");
    setFormSuccess("");
    if (!name.trim()) {
      setFormError(`${groupLabels.singular} name is required.`);
      return;
    }
    setBusy(true);
    try {
      const payload = { name: name.trim(), section: section.trim() || null, subject_ids: selectedSubjectIds };
      const result = editingClass ? await onUpdate?.(editingClass.id, payload) : await onCreate?.(payload);
      setFormSuccess(result?.message || "Saved.");
      setName("");
      setSection("");
      setSelectedSubjectIds([]);
      setEditingClass(null);
    } catch (actionError) {
      setFormError(actionError.message || `Could not save ${groupLabels.singular.toLowerCase()}.`);
    } finally {
      setBusy(false);
    }
  };

  const handleEditClass = (item) => {
    setFormError("");
    setFormSuccess("");
    setEditingClass(item);
    setName(item.name || "");
    setSection(item.section || "");
    setSelectedSubjectIds(
      Array.isArray(item.subjects)
        ? item.subjects.map((subject) => String(subject.id))
        : []
    );
  };

  const handleCancelEdit = () => {
    setEditingClass(null);
    setName("");
    setSection("");
    setSelectedSubjectIds([]);
    setFormError("");
    setFormSuccess("");
  };

  const handleDeleteClass = async (item) => {
    const ok = await confirm({
      title: `Delete ${groupLabels.singular}`,
      message: `Delete "${item.label || item.name}"? Students in this ${groupLabels.singular.toLowerCase()} will lose their class assignment. This cannot be undone.`,
      confirmLabel: "Delete",
      danger: true,
    });
    if (!ok) return;
    setFormError("");
    setFormSuccess("");
    setDeletingClassId(item.id);
    try {
      await onDelete?.(item.id);
      setFormSuccess(`${groupLabels.singular} deleted.`);
    } catch (deleteError) {
      setFormError(deleteError.message || `Could not delete ${groupLabels.singular.toLowerCase()}.`);
    } finally {
      setDeletingClassId("");
    }
  };

  const handleSubjectSubmit = async (event) => {
    event.preventDefault();
    setSubjectError("");
    setSubjectSuccess("");
    if (!subjectName.trim()) {
      setSubjectError("Subject name is required.");
      return;
    }
    setSubjectBusy(true);
    try {
      const payload = { name: subjectName.trim(), code: subjectCode.trim() };
      const result = await onCreateSubject?.(payload);
      setSubjectSuccess(result?.message || "Subject saved.");
      setSubjectName("");
      setSubjectCode("");
    } catch (actionError) {
      setSubjectError(actionError.message || "Could not save subject.");
    } finally {
      setSubjectBusy(false);
    }
  };

  const handleSubjectDelete = async (subjectId) => {
    setSubjectError("");
    setSubjectSuccess("");
    setDeletingSubjectId(subjectId);
    try {
      await onDeleteSubject?.(subjectId);
      setSubjectSuccess("Subject removed.");
    } catch (actionError) {
      setSubjectError(actionError.message || "Could not delete subject.");
    } finally {
      setDeletingSubjectId("");
    }
  };

  const handleRecommendedSubject = (nameValue, codeValue) => {
    setSubjectName(nameValue);
    setSubjectCode(codeValue);
    setSubjectError("");
    setSubjectSuccess("");
  };

  const handleSelectAllRecommendedSubjects = async (group) => {
    setSubjectError("");
    setSubjectSuccess("");
    const existingNames = new Set(subjects.map((subject) => String(subject.name || "").trim().toLowerCase()).filter(Boolean));
    const existingCodes = new Set(subjects.map((subject) => String(subject.code || "").trim().toLowerCase()).filter(Boolean));
    const missingSubjects = group.subjects.filter(([subjectLabel, subjectShortCode]) => {
      const normalizedName = String(subjectLabel || "").trim().toLowerCase();
      const normalizedCode = String(subjectShortCode || "").trim().toLowerCase();
      return normalizedName && !existingNames.has(normalizedName) && !existingCodes.has(normalizedCode);
    });

    if (!missingSubjects.length) {
      setSubjectSuccess(`All ${group.stream} subjects are already available.`);
      return;
    }

    setSubjectStreamBusy(group.stream);
    try {
      for (const [subjectLabel, subjectShortCode] of missingSubjects) {
        await onCreateSubject?.({ name: subjectLabel, code: subjectShortCode });
      }
      setSubjectSuccess(`${missingSubjects.length} ${group.stream} subject${missingSubjects.length === 1 ? "" : "s"} added.`);
    } catch (actionError) {
      setSubjectError(actionError.message || `Could not add all ${group.stream} subjects.`);
    } finally {
      setSubjectStreamBusy("");
    }
  };

  const buildPromotionPayload = (action) => ({
    action,
    scope: promotionForm.scope,
    source_class_id: promotionForm.scope === "class" ? promotionForm.source_class_id : "",
    source_department: promotionForm.scope === "department" ? promotionForm.source_department.trim() : "",
    source_level: promotionForm.scope === "level" ? promotionForm.source_level.trim() : "",
    source_term_id: promotionForm.source_term_id,
    target_class_id: promotionForm.target_class_id,
    target_term_id: promotionForm.target_term_id,
    note: promotionForm.note.trim(),
    confirm: action === "apply" ? promotionConfirmed : false,
  });

  const handlePromotionPreview = async (event) => {
    event.preventDefault();
    setPromotionError("");
    setPromotionSuccess("");
    setPromotionPreview(null);
    setPromotionConfirmed(false);
    setPromotionBusy(true);
    try {
      const result = await onBulkPromotion?.(buildPromotionPayload("preview"));
      setPromotionPreview(result?.preview || null);
      setPromotionSuccess(result?.message || "Promotion preview ready.");
    } catch (actionError) {
      setPromotionError(actionError.message || "Could not preview promotion.");
    } finally {
      setPromotionBusy(false);
    }
  };

  const handlePromotionApply = async () => {
    setPromotionError("");
    setPromotionSuccess("");
    if (!promotionPreview?.summary?.eligible_students) {
      setPromotionError("Preview a promotion with eligible students first.");
      return;
    }
    if (!promotionConfirmed) {
      setPromotionError("Confirm the promotion before applying.");
      return;
    }
    const toAlumni = Boolean(promotionPreview?.to_alumni);
    const targetName = promotionPreview?.target_label || promotionPreview?.target_class?.label || "the destination class";
    const count = promotionPreview?.summary?.eligible_students || 0;
    const ok = await confirm({
      title: toAlumni ? "Graduate Students to Alumni" : "Apply Bulk Promotion",
      message: toAlumni
        ? `Graduate ${count} student(s) to Alumni? Their full history is archived permanently and they are removed from the active student list. This cannot be undone.`
        : `Promote ${count} student(s) to ${targetName}? This will update their class assignment.`,
      confirmLabel: toAlumni ? "Graduate" : "Promote",
      danger: toAlumni,
    });
    if (!ok) {
      return;
    }
    setPromotionBusy(true);
    try {
      const result = await onBulkPromotion?.(buildPromotionPayload("apply"));
      setPromotionSuccess(result?.message || "Promotion applied.");
      setPromotionPreview(result?.preview || null);
      setPromotionConfirmed(false);
    } catch (actionError) {
      setPromotionError(actionError.message || "Could not apply promotion.");
    } finally {
      setPromotionBusy(false);
    }
  };

  return (
    <section className="screen-grid">
      <div className="screen-hero">
        <h2>{groupLabels.plural}</h2>
        <p>Create or list academic groups.</p>
      </div>

      <ScreenState loading={loading && !classes.length} error={error} onRetry={onRetry} />

      {editingClass && <div className="modal-overlay-bg" onClick={handleCancelEdit} />}

      <article
        className={`app-panel ${editingClass ? "edit-modal-card" : ""}`}
        role={editingClass ? "dialog" : undefined}
        aria-modal={editingClass ? "true" : undefined}
        aria-labelledby={editingClass ? "edit-class-title" : undefined}
      >
        <div className="edit-modal-head">
          <div>
            <h3 id={editingClass ? "edit-class-title" : undefined}>{editingClass ? `Edit ${groupLabels.singular.toLowerCase()}` : `Create ${groupLabels.singular.toLowerCase()}`}</h3>
            <p>{editingClass ? `Updating ${editingClass.label || editingClass.name}.` : `Name is required; ${groupLabels.singular === "Class" ? "section" : "faculty"} is optional.`}</p>
          </div>
          {editingClass ? <button type="button" className="edit-modal-close" onClick={handleCancelEdit} disabled={busy} aria-label="Close"><X size={16} /></button> : null}
        </div>
        <form className="panel-form" onSubmit={handleSubmit}>
          <div className="panel-form-grid">
            <label className="panel-field">
              {groupLabels.singular === "Class" ? "Name" : "Department"}
              <input value={name} onChange={(e) => setName(e.target.value)} placeholder={groupLabels.singular === "Class" ? "e.g., Grade 10 or Science Dept" : "e.g., Computer Science"} />
            </label>
            <label className="panel-field">
              {groupLabels.singular === "Class" ? "Section / Department" : "Faculty"}
              <input value={section} onChange={(e) => setSection(e.target.value)} placeholder={groupLabels.singular === "Class" ? "e.g., Blue, Science" : "e.g., Faculty of Science"} />
            </label>
            <label className="panel-field full">
              Subjects
              <MultiSelectBox
                options={subjects}
                selected={selectedSubjectIds}
                onChange={setSelectedSubjectIds}
                labelForOption={(subject) => `${subject.name}${subject.code ? ` (${subject.code})` : ""}`}
                emptyText="Add subjects below before assigning them."
              />
              <small className="field-note">
                {subjects.length ? `Tick every subject that belongs to this ${groupLabels.singular.toLowerCase()}.` : "Add subjects below before assigning them."}
              </small>
            </label>
          </div>
          {formError ? <p className="form-feedback error">{formError}</p> : null}
          {formSuccess ? <p className="form-feedback success">{formSuccess}</p> : null}
          <div className="panel-form-actions">
            {editingClass ? (
              <button type="button" className="table-action" onClick={handleCancelEdit} disabled={busy}>
                Cancel
              </button>
            ) : null}
            <button type="submit" disabled={busy}>
              {busy ? <><Spinner /> Saving...</> : editingClass ? "Save changes" : "Create"}
            </button>
          </div>
        </form>
      </article>

      <article className="app-panel">
        <div className="panel-head">
          <h3>Bulk {groupLabels.singular.toLowerCase()} promotion</h3>
          <small>Preview and promote or transfer students in one controlled batch.</small>
        </div>
        <form className="panel-form" onSubmit={handlePromotionPreview}>
          <div className="panel-form-grid">
            <label className="panel-field">
              Promotion Scope
              <select
                value={promotionForm.scope}
                onChange={(event) => {
                  setPromotionForm((prev) => ({ ...prev, scope: event.target.value }));
                  setPromotionPreview(null);
                  setPromotionConfirmed(false);
                }}
              >
                <option value="class">{groupLabels.singular}</option>
                <option value="department">Department</option>
                <option value="level">Academic level</option>
                <option value="session">Academic session</option>
              </select>
            </label>
            {promotionForm.scope === "class" ? (
              <label className="panel-field">
                From {groupLabels.singular}
                <select value={promotionForm.source_class_id} onChange={(event) => setPromotionForm((prev) => ({ ...prev, source_class_id: event.target.value }))}>
                  <option value="">{groupLabels.select}</option>
                  {classes.map((item) => <option key={item.id} value={item.id}>{item.label}</option>)}
                </select>
              </label>
            ) : null}
            {promotionForm.scope === "department" ? (
              <label className="panel-field">
                Department / Section
                <select value={promotionForm.source_department} onChange={(event) => setPromotionForm((prev) => ({ ...prev, source_department: event.target.value }))}>
                  <option value="">Select department</option>
                  {departmentOptions.map((item) => <option key={item} value={item}>{item}</option>)}
                </select>
              </label>
            ) : null}
            {promotionForm.scope === "level" ? (
              <label className="panel-field">
                Academic Level
                <input value={promotionForm.source_level} onChange={(event) => setPromotionForm((prev) => ({ ...prev, source_level: event.target.value }))} placeholder="e.g., Grade 9, JSS2, SSS1" />
              </label>
            ) : null}
            <label className="panel-field">
              Current Session / Term
              <select value={promotionForm.source_term_id} onChange={(event) => setPromotionForm((prev) => ({ ...prev, source_term_id: event.target.value }))}>
                <option value="">Active / any term</option>
                {terms.map((term) => <option key={term.id} value={term.id}>{term.name}</option>)}
              </select>
            </label>
            <label className="panel-field">
              Promote / Transfer To
              <select value={promotionForm.target_class_id} onChange={(event) => setPromotionForm((prev) => ({ ...prev, target_class_id: event.target.value }))}>
                <option value="">Select destination</option>
                {classes.map((item) => <option key={item.id} value={item.id}>{item.label}</option>)}
                <option value="alumni">Alumni (graduate &amp; archive)</option>
              </select>
            </label>
            <label className="panel-field">
              New Session / Term
              <select value={promotionForm.target_term_id} onChange={(event) => setPromotionForm((prev) => ({ ...prev, target_term_id: event.target.value }))}>
                <option value="">Use active term</option>
                {terms.map((term) => <option key={term.id} value={term.id}>{term.name}</option>)}
              </select>
            </label>
            <label className="panel-field full">
              Promotion Note
              <textarea value={promotionForm.note} onChange={(event) => setPromotionForm((prev) => ({ ...prev, note: event.target.value }))} placeholder="Optional batch note" />
            </label>
          </div>
          {promotionError ? <p className="form-feedback error">{promotionError}</p> : null}
          {promotionSuccess ? <p className="form-feedback success">{promotionSuccess}</p> : null}
          <div className="panel-form-actions">
            <button type="submit" disabled={promotionBusy}>{promotionBusy ? <><Spinner /> Checking...</> : "Preview promotion"}</button>
          </div>
        </form>

        {promotionPreview ? (
          <div className="promotion-preview">
            <div className="metric-grid compact">
              <MetricCard label="Matched" value={promotionPreview.summary?.matched_students ?? 0} trend="Students found" />
              <MetricCard label="Eligible" value={promotionPreview.summary?.eligible_students ?? 0} trend="Ready to promote" />
              <MetricCard label="Blocked" value={promotionPreview.summary?.blocked_students ?? 0} trend="Needs review" />
              <MetricCard label="Duplicates" value={promotionPreview.summary?.duplicate_promotions ?? 0} trend="Already promoted" />
            </div>
            <div className="table-scroll">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Student</th>
                    <th>From</th>
                    <th>To</th>
                    <th>Status</th>
                  </tr>
                </thead>
                <tbody>
                  {(promotionPreview.students || []).slice(0, 12).map((student) => (
                    <tr key={student.id}>
                      <td>{student.name}<small>{student.student_id}</small></td>
                      <td>{student.from_class_name}</td>
                      <td>{student.to_class_name}</td>
                      <td><span className="finance-status status-paid">eligible</span></td>
                    </tr>
                  ))}
                  {(promotionPreview.blocked_students || []).slice(0, 8).map((student) => (
                    <tr key={`blocked-${student.id}`}>
                      <td>{student.name}<small>{student.student_id}</small></td>
                      <td>{student.from_class_name}</td>
                      <td>{student.to_class_name}</td>
                      <td><span className="finance-status status-pending">{student.reason}</span></td>
                    </tr>
                  ))}
                  {!(promotionPreview.students || []).length && !(promotionPreview.blocked_students || []).length ? (
                    <tr><td colSpan="4">No students matched this promotion.</td></tr>
                  ) : null}
                </tbody>
              </table>
            </div>
            <label className="panel-field checkbox-field">
              <input type="checkbox" checked={promotionConfirmed} onChange={(event) => setPromotionConfirmed(event.target.checked)} />
              I confirm this bulk promotion is correct.
            </label>
            <div className="panel-form-actions">
              <button type="button" disabled={promotionBusy || !promotionConfirmed || !promotionPreview.summary?.eligible_students} onClick={handlePromotionApply}>
                {promotionBusy ? <><Spinner /> Applying...</> : "Apply promotion"}
              </button>
            </div>
          </div>
        ) : null}
      </article>

      <article className="app-panel">
        <div className="panel-head">
          <h3>Existing {groupLabels.plural.toLowerCase()}</h3>
          <small>Total: {classes.length}</small>
        </div>
        {classes.length ? (
          <table className="data-table">
            <thead>
              <tr>
                <th>Name</th>
                <th>{groupLabels.singular === "Class" ? "Section/Department" : "Faculty"}</th>
                <th>Subjects</th>
                <th>Students</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {classes.map((item) => (
                <tr key={item.id || item.label}>
                  <td>{item.name || item.label}</td>
                  <td>{item.section || "-"}</td>
                  <td>
                    {Array.isArray(item.subjects) && item.subjects.length
                      ? item.subjects.map((subject) => subject.name).join(", ")
                      : "-"}
                  </td>
                  <td>{item.student_count ?? 0}</td>
                  <td>
                    <button className="table-action" type="button" onClick={() => handleEditClass(item)}>
                      Edit
                    </button>
                    <button className="table-action danger" type="button" onClick={() => handleDeleteClass(item)} disabled={deletingClassId === item.id}>
                      {deletingClassId === item.id ? <><Spinner size={12} /> Deleting...</> : "Delete"}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : (
          <p className="panel-empty">No {groupLabels.shortPlural.toLowerCase()} found.</p>
        )}
      </article>

      <article className="app-panel">
        <div className="panel-head">
          <h3>Subjects</h3>
          <small>Add or remove subjects available to this school.</small>
        </div>
        <div className="subject-stream-list">
          {RECOMMENDED_SUBJECT_GROUPS.map((group) => (
            <section key={group.stream} className="subject-stream-card">
              <div className="subject-stream-head">
                <h4>{group.stream}</h4>
                <div>
                  <span>{group.subjects.length} common subjects</span>
                  <button
                    type="button"
                    className="subject-select-all"
                    onClick={() => handleSelectAllRecommendedSubjects(group)}
                    disabled={Boolean(subjectStreamBusy)}
                  >
                    {subjectStreamBusy === group.stream ? <><Spinner size={12} /> Adding...</> : "Select all"}
                  </button>
                </div>
              </div>
              <div className="subject-chip-grid">
                {group.subjects.map(([subjectLabel, subjectShortCode]) => (
                  <button
                    key={`${group.stream}-${subjectLabel}`}
                    type="button"
                    className="subject-suggestion-chip"
                    onClick={() => handleRecommendedSubject(subjectLabel, subjectShortCode)}
                  >
                    <span>{subjectLabel}</span>
                    <small>{subjectShortCode}</small>
                  </button>
                ))}
              </div>
            </section>
          ))}
        </div>
        <form className="panel-form" onSubmit={handleSubjectSubmit}>
          <div className="panel-form-grid">
            <label className="panel-field">
              Name
              <input value={subjectName} onChange={(e) => setSubjectName(e.target.value)} placeholder="e.g., Physics" />
            </label>
            <label className="panel-field">
              Code
              <input value={subjectCode} onChange={(e) => setSubjectCode(e.target.value)} placeholder="e.g., PHY" />
            </label>
          </div>
          {subjectError ? <p className="form-feedback error">{subjectError}</p> : null}
          {subjectSuccess ? <p className="form-feedback success">{subjectSuccess}</p> : null}
          <div className="panel-form-actions">
            <button type="submit" disabled={subjectBusy}>
              {subjectBusy ? <><Spinner /> Saving...</> : "Add subject"}
            </button>
          </div>
        </form>

        {subjects.length ? (
          <table className="data-table">
            <thead>
              <tr>
                <th>Name</th>
                <th>Code</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {subjects.map((subject) => (
                <tr key={subject.id}>
                  <td>{subject.name}</td>
                  <td>{subject.code}</td>
                  <td>
                    <button className="table-action danger" type="button" onClick={() => handleSubjectDelete(subject.id)} disabled={deletingSubjectId === subject.id}>
                      {deletingSubjectId === subject.id ? <><Spinner size={12} /> Removing...</> : "Remove"}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : (
          <p className="panel-empty">No subjects yet.</p>
        )}
      </article>

      <article className="app-panel">
        <div className="panel-head">
          <h3>Promotion history</h3>
          <small>{promotionGroups.length} class movement(s) &bull; {promotionHistory.length} student(s)</small>
        </div>
        {promotionGroups.length ? (
          <div className="table-scroll">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Class</th>
                  <th>From</th>
                  <th>To</th>
                  <th>Session</th>
                  <th>Batch</th>
                </tr>
              </thead>
              <tbody>
                {promotionGroups.map((group) => {
                  const isOpen = expandedPromotionGroups.has(group.key);
                  return (
                    <Fragment key={group.key}>
                      <tr
                        className={`promo-group-row${isOpen ? " is-open" : ""}`}
                        onClick={() => togglePromotionGroup(group.key)}
                      >
                        <td>
                          <ChevronDown size={14} className="promo-group-chevron" aria-hidden="true" />
                          {group.students.length} student{group.students.length === 1 ? "" : "s"}
                        </td>
                        <td>{group.from_class_name}</td>
                        <td>{group.to_class_name}</td>
                        <td>{group.to_term_name || group.to_academic_year_name || "-"}</td>
                        <td>{group.batch_reference}<small>{formatDate(group.created_at)}</small></td>
                      </tr>
                      {isOpen ? group.students.map((item) => (
                        <tr key={item.id} className="promo-student-row">
                          <td colSpan={5}>{item.student_name}<small>{item.student_code}</small></td>
                        </tr>
                      )) : null}
                    </Fragment>
                  );
                })}
              </tbody>
            </table>
          </div>
        ) : (
          <p className="panel-empty">No class promotions recorded yet.</p>
        )}
      </article>
      {confirmDialog}
    </section>
  );
}

function ReadOnlyPersonProfile({ person, title = "Profile", onClose, codeLabel = "ID", codeValue = "" }) {
  if (!person) return null;
  const cvUrl = person.cv_url || person.cv || person.resume || "";
  const fields = [
    [codeLabel, codeValue || person.employee_id || person.staff_code],
    ["Email", person.email],
    ["Phone", person.phone],
    ["Gender", genderDisplay(person.gender)],
    ["Date of birth", person.date_of_birth ? formatDate(person.date_of_birth) : ""],
    ["Role", person.role || person.specialization],
    ["Department", person.department],
    ["Qualification", person.qualification],
    ["Employment type", person.employment_type],
    ["Monthly salary", person.monthly_salary !== undefined ? `${NAIRA_SYMBOL}${Number(person.monthly_salary || 0).toLocaleString()}` : ""],
    ["Hire date", person.hire_date ? formatDate(person.hire_date) : ""],
    ["Address", person.address],
    ["Next of kin", person.emergency_contact_name],
    ["Next of kin phone", person.emergency_contact_phone],
    ["Relationship", person.emergency_contact_relation],
  ].filter(([, value]) => value !== undefined && value !== null && value !== "");

  return (
    <article className="app-panel edit-modal-card record-detail-panel" role="dialog" aria-modal="true" aria-labelledby="readonly-profile-title">
      <div className="edit-modal-head">
        <div><h3 id="readonly-profile-title">{title}</h3><p>Read-only profile view</p></div>
        {onClose ? <button type="button" className="edit-modal-close" onClick={onClose} aria-label="Close"><X size={16} /></button> : null}
      </div>
      <div style={{padding:"0.75rem 1.5rem 1.5rem"}}>
        <dl className="record-detail-grid">
          <div>
            <dt>Name</dt>
            <dd>{person.name || [person.last_name, person.first_name, person.middle_name].filter(Boolean).join(" ") || "-"}</dd>
          </div>
          {fields.map(([label, value]) => (
            <div key={label}>
              <dt>{label}</dt>
              <dd>{value || "-"}</dd>
            </div>
          ))}
          <div>
            <dt>CV</dt>
            <dd>{cvUrl ? <a href={cvUrl} target="_blank" rel="noreferrer">Open CV</a> : "-"}</dd>
          </div>
        </dl>
      </div>
    </article>
  );
}

function AdminHRPayrollScreen({
  data,
  loading,
  error,
  onRetry,
  onMarkAttendance,
  onMarkAttendanceManual,
  onCreateLeave,
  onReviewLeave,
  onCreateAdvance,
  onReviewAdvance,
}) {
  const summary = data?.summary || {};
  const staff = data?.staff || [];
  const payroll = data?.payroll || [];
  const attendance = data?.attendance || [];
  const leaves = data?.leaves || [];
  const advances = data?.advances || [];
  const activity = data?.activity || [];
  const [attendanceForm, setAttendanceForm] = useState({ staff_id: "", qr_token: "", date: "", notes: "" });
  const [manualAttendanceForm, setManualAttendanceForm] = useState({ staff_id: "", date: "", status: "present", notes: "" });
  const [leaveForm, setLeaveForm] = useState({ staff_id: "", leave_type: "Annual", start_date: "", end_date: "", reason: "" });
  const [advanceForm, setAdvanceForm] = useState({ staff_id: "", amount: "", reason: "" });
  const [busy, setBusy] = useState("");
  const [feedback, setFeedback] = useState("");
  const [formError, setFormError] = useState("");
  const [activityExpanded, setActivityExpanded] = useState(false);

  const staffOptions = staff.map((item) => ({ id: item.id, label: `${item.name} (${item.staff_code})` }));
  const formatMoney = (value) => `${NAIRA_SYMBOL}${Number(value || 0).toLocaleString()}`;
  const visibleActivity = activityExpanded ? activity : activity.slice(0, 3);
  useAdminStudioScope(true);

  const runAction = async (key, action, successMessage) => {
    setBusy(key);
    setFeedback("");
    setFormError("");
    try {
      const result = await action();
      setFeedback(result?.message || successMessage);
      return result;
    } catch (actionError) {
      setFormError(actionError.message || "Action failed.");
      return null;
    } finally {
      setBusy("");
    }
  };

  const handleAttendanceSubmit = async (event) => {
    event.preventDefault();
    const result = await runAction("attendance", () => onMarkAttendance(attendanceForm), "Attendance saved.");
    if (result) setAttendanceForm((prev) => ({ ...prev, qr_token: "", notes: "" }));
  };

  const handleManualAttendanceSubmit = async (event) => {
    event.preventDefault();
    const result = await runAction("manual-attendance", () => onMarkAttendanceManual(manualAttendanceForm), "Attendance saved.");
    if (result) setManualAttendanceForm((prev) => ({ ...prev, notes: "" }));
  };

  const handleLeaveSubmit = async (event) => {
    event.preventDefault();
    const result = await runAction("leave", () => onCreateLeave(leaveForm), "Leave request created.");
    if (result) setLeaveForm((prev) => ({ ...prev, start_date: "", end_date: "", reason: "" }));
  };

  const handleAdvanceSubmit = async (event) => {
    event.preventDefault();
    const result = await runAction("advance", () => onCreateAdvance(advanceForm), "Advance request created.");
    if (result) setAdvanceForm((prev) => ({ ...prev, amount: "", reason: "" }));
  };

  return (
    <section className="screen-grid teacher-workspace-shell ts admin-ts-page">
      <PageHeader
        icon={Briefcase}
        eyebrow="Finance & HR"
        title="HR Management"
        subtitle="Staff records, payroll, attendance, leave, and salary advances."
      />

      <ScreenState loading={loading && !staff.length} error={error} onRetry={onRetry} />

      {(feedback || formError) ? (
        <SectionCard>
          {feedback ? <p className="form-feedback success">{feedback}</p> : null}
          {formError ? <p className="form-feedback error">{formError}</p> : null}
        </SectionCard>
      ) : null}

      <div className="hr-metrics">
        <MetricTile label="Staff" value={summary.total_staff ?? staff.length} icon={Users} tone="indigo" note={`${summary.active_staff ?? staff.length} active`} />
        <MetricTile label="Pending leave" value={summary.pending_leaves ?? 0} icon={CalendarClock} tone="amber" note="awaiting review" />
        <MetricTile label="Pending advances" value={summary.pending_advances ?? 0} icon={Wallet} tone="rose" note="awaiting review" />
        <MetricTile label="Present today" value={summary.today_present ?? 0} icon={UserCheck} tone="emerald" note={`${summary.today_absent ?? 0} absent`} />
        <MetricTile label="Payroll this month" value={formatMoney(summary.monthly_payroll ?? 0)} icon={Banknote} tone="sky" note={`${formatMoney(summary.monthly_paid ?? 0)} paid so far`} />
      </div>

      <div className="hr-forms">
        <SectionCard title="QR attendance" subtitle="Use the same shared QR code used by teaching staff." icon={UserCheck} tone="emerald">
          <form className="panel-form" onSubmit={handleAttendanceSubmit}>
            <div className="panel-form-grid">
              <label className="panel-field">Staff<select value={attendanceForm.staff_id} onChange={(e) => setAttendanceForm((p) => ({ ...p, staff_id: e.target.value }))}><option value="">Select staff</option>{staffOptions.map((item) => <option key={item.id} value={item.id}>{item.label}</option>)}</select></label>
              <label className="panel-field full">Shared QR token or URL<input value={attendanceForm.qr_token} onChange={(e) => setAttendanceForm((p) => ({ ...p, qr_token: e.target.value.split("/").filter(Boolean).pop() || e.target.value }))} placeholder="Scan the shared staff QR code here" /></label>
              <label className="panel-field">Date<input type="date" value={attendanceForm.date} onChange={(e) => setAttendanceForm((p) => ({ ...p, date: e.target.value }))} /></label>
              <label className="panel-field">Notes<input value={attendanceForm.notes} onChange={(e) => setAttendanceForm((p) => ({ ...p, notes: e.target.value }))} /></label>
            </div>
            <div className="panel-form-actions"><button type="submit" className="ts-btn ts-btn--primary" disabled={busy === "attendance" || !attendanceForm.qr_token || !attendanceForm.staff_id}>{busy === "attendance" ? <><Spinner /> Marking...</> : "Mark from shared QR"}</button></div>
          </form>
        </SectionCard>

        <SectionCard title="Manual attendance override" subtitle="Record absent, late, half day, or excused - no QR code needed." icon={CalendarClock} tone="sky">
          <form className="panel-form" onSubmit={handleManualAttendanceSubmit}>
            <div className="panel-form-grid">
              <label className="panel-field">Staff<select value={manualAttendanceForm.staff_id} onChange={(e) => setManualAttendanceForm((p) => ({ ...p, staff_id: e.target.value }))}><option value="">Select staff</option>{staffOptions.map((item) => <option key={item.id} value={item.id}>{item.label}</option>)}</select></label>
              <label className="panel-field">Date<input type="date" value={manualAttendanceForm.date} onChange={(e) => setManualAttendanceForm((p) => ({ ...p, date: e.target.value }))} /></label>
              <label className="panel-field">
                Status
                <select value={manualAttendanceForm.status} onChange={(e) => setManualAttendanceForm((p) => ({ ...p, status: e.target.value }))}>
                  <option value="present">Present</option>
                  <option value="absent">Absent</option>
                  <option value="late">Late</option>
                  <option value="half_day">Half day</option>
                  <option value="excused">Excused</option>
                </select>
              </label>
              <label className="panel-field">Notes<input value={manualAttendanceForm.notes} onChange={(e) => setManualAttendanceForm((p) => ({ ...p, notes: e.target.value }))} /></label>
            </div>
            <div className="panel-form-actions"><button type="submit" className="ts-btn ts-btn--primary" disabled={busy === "manual-attendance" || !manualAttendanceForm.staff_id}>{busy === "manual-attendance" ? <><Spinner /> Saving...</> : "Save attendance"}</button></div>
          </form>
        </SectionCard>
      </div>

      <div className="hr-forms">
        <SectionCard title="Leave requests" subtitle={`${summary.pending_leaves ?? 0} pending`} icon={CalendarClock} tone="amber">
          <form className="panel-form" onSubmit={handleLeaveSubmit}>
            <div className="panel-form-grid">
              <label className="panel-field">Staff<select value={leaveForm.staff_id} onChange={(e) => setLeaveForm((p) => ({ ...p, staff_id: e.target.value }))}><option value="">Select staff</option>{staffOptions.map((item) => <option key={item.id} value={item.id}>{item.label}</option>)}</select></label>
              <label className="panel-field">Type<input value={leaveForm.leave_type} onChange={(e) => setLeaveForm((p) => ({ ...p, leave_type: e.target.value }))} /></label>
              <label className="panel-field">Start<input type="date" value={leaveForm.start_date} onChange={(e) => setLeaveForm((p) => ({ ...p, start_date: e.target.value }))} /></label>
              <label className="panel-field">End<input type="date" value={leaveForm.end_date} onChange={(e) => setLeaveForm((p) => ({ ...p, end_date: e.target.value }))} /></label>
              <label className="panel-field full">Reason<input value={leaveForm.reason} onChange={(e) => setLeaveForm((p) => ({ ...p, reason: e.target.value }))} /></label>
            </div>
            <div className="panel-form-actions"><button type="submit" className="ts-btn ts-btn--primary" disabled={busy === "leave" || !leaveForm.staff_id}>{busy === "leave" ? <><Spinner /> Requesting...</> : "Request leave"}</button></div>
          </form>
          {leaves.length ? (
            <div className="hr-rows" style={{ marginTop: "1rem" }}>
              {leaves.slice(0, 8).map((item) => (
                <div key={item.id} className="hr-row">
                  <div className="hr-row__body">
                    <span className="hr-row__name">{item.staff_name}</span>
                    <span className="hr-row__meta">{item.leave_type} - {formatDate(item.start_date)} to {formatDate(item.end_date)}</span>
                  </div>
                  <span className="hr-pill" data-tone={item.status === "pending" ? "warn" : item.status === "approved" ? "ok" : "danger"}>{item.status}</span>
                  {item.status === "pending" ? (
                    <div className="hr-row__actions">
                      <button type="button" className="ts-btn ts-btn--ghost" onClick={() => runAction("leave-review", () => onReviewLeave(item.id, "approved"), "Leave approved.")} disabled={busy === "leave-review"}>
                        {busy === "leave-review" ? <Spinner size={12} /> : <><CheckCircle2 size={14} /> Approve</>}
                      </button>
                      <button type="button" className="ts-btn ts-btn--danger" onClick={() => runAction("leave-review", () => onReviewLeave(item.id, "rejected"), "Leave rejected.")} disabled={busy === "leave-review"}>
                        {busy === "leave-review" ? <Spinner size={12} /> : <><XCircle size={14} /> Reject</>}
                      </button>
                    </div>
                  ) : null}
                </div>
              ))}
            </div>
          ) : (
            <EmptyState compact art="calendar" title="No leave requests yet" message="Requests staff make (or you record for them) will show up here." />
          )}
        </SectionCard>

        <SectionCard title="Salary advance" subtitle={`${summary.pending_advances ?? 0} pending`} icon={Wallet} tone="rose">
          <form className="panel-form" onSubmit={handleAdvanceSubmit}>
            <div className="panel-form-grid">
              <label className="panel-field">Staff<select value={advanceForm.staff_id} onChange={(e) => setAdvanceForm((p) => ({ ...p, staff_id: e.target.value }))}><option value="">Select staff</option>{staffOptions.map((item) => <option key={item.id} value={item.id}>{item.label}</option>)}</select></label>
              <label className="panel-field">Amount<input type="number" value={advanceForm.amount} onChange={(e) => setAdvanceForm((p) => ({ ...p, amount: e.target.value }))} /></label>
              <label className="panel-field full">Reason<input value={advanceForm.reason} onChange={(e) => setAdvanceForm((p) => ({ ...p, reason: e.target.value }))} /></label>
            </div>
            <div className="panel-form-actions"><button type="submit" className="ts-btn ts-btn--primary" disabled={busy === "advance" || !advanceForm.staff_id}>{busy === "advance" ? <><Spinner /> Requesting...</> : "Request advance"}</button></div>
          </form>
          {advances.length ? (
            <div className="hr-rows" style={{ marginTop: "1rem" }}>
              {advances.slice(0, 8).map((item) => (
                <div key={item.id} className="hr-row">
                  <div className="hr-row__body">
                    <span className="hr-row__name">{item.staff_name}</span>
                    <span className="hr-row__meta">{formatMoney(item.amount)}{item.reason ? ` - ${item.reason}` : ""}</span>
                  </div>
                  <span className="hr-pill" data-tone={item.status === "pending" ? "warn" : item.status === "rejected" ? "danger" : "ok"}>{item.status}</span>
                  {item.status === "pending" ? (
                    <div className="hr-row__actions">
                      <button type="button" className="ts-btn ts-btn--ghost" onClick={() => runAction("advance-review", () => onReviewAdvance(item.id, "approved"), "Advance approved.")} disabled={busy === "advance-review"}>
                        {busy === "advance-review" ? <Spinner size={12} /> : <><CheckCircle2 size={14} /> Approve</>}
                      </button>
                      <button type="button" className="ts-btn ts-btn--ghost" onClick={() => runAction("advance-review", () => onReviewAdvance(item.id, "paid"), "Advance paid.")} disabled={busy === "advance-review"}>
                        {busy === "advance-review" ? <Spinner size={12} /> : <><Banknote size={14} /> Pay</>}
                      </button>
                      <button type="button" className="ts-btn ts-btn--danger" onClick={() => runAction("advance-review", () => onReviewAdvance(item.id, "rejected"), "Advance rejected.")} disabled={busy === "advance-review"}>
                        {busy === "advance-review" ? <Spinner size={12} /> : <><XCircle size={14} /> Reject</>}
                      </button>
                    </div>
                  ) : null}
                </div>
              ))}
            </div>
          ) : (
            <EmptyState compact art="calendar" title="No advance requests yet" message="Requests staff make (or you record for them) will show up here." />
          )}
        </SectionCard>
      </div>

      <div className="hr-forms">
        <SectionCard title="Payroll history" subtitle="Most recent runs" icon={Banknote} tone="sky">
          {payroll.length ? (
            <div className="hr-rows">
              {payroll.slice(0, 8).map((item) => (
                <div key={item.id} className="hr-row">
                  <div className="hr-row__body">
                    <span className="hr-row__name">{item.staff_name}</span>
                    <span className="hr-row__meta">{item.period} - {formatMoney(item.net_salary)}</span>
                  </div>
                  <span className="hr-pill" data-tone={item.status === "paid" ? "ok" : item.status === "draft" ? "info" : "warn"}>{item.status}</span>
                </div>
              ))}
            </div>
          ) : (
            <EmptyState compact art="books" title="No payroll runs yet" message="Payroll history will show up here once it's recorded." />
          )}
        </SectionCard>

        <SectionCard title="Attendance history" subtitle="Most recent records" icon={UserCheck} tone="emerald">
          {attendance.length ? (
            <div className="hr-rows">
              {attendance.slice(0, 8).map((item) => (
                <div key={item.id} className="hr-row">
                  <div className="hr-row__body">
                    <span className="hr-row__name">{item.staff_name}</span>
                    <span className="hr-row__meta">{formatDate(item.date)}</span>
                  </div>
                  <span className="hr-pill" data-tone={item.status === "present" ? "ok" : item.status === "absent" ? "danger" : "info"}>{item.status}</span>
                </div>
              ))}
            </div>
          ) : (
            <EmptyState compact art="calendar" title="No attendance recorded yet" message="Attendance marked from the shared QR or manually will show up here." />
          )}
        </SectionCard>
      </div>

      <SectionCard title="Absent records" subtitle="Most recent" icon={XCircle} tone="rose">
        {(data?.absences || []).length ? (
          <div className="hr-rows">
            {(data?.absences || []).slice(0, 8).map((item) => (
              <div key={item.id} className="hr-row">
                <div className="hr-row__body">
                  <span className="hr-row__name">{item.staff_name}</span>
                  <span className="hr-row__meta">{formatDate(item.date)}{item.notes ? ` - ${item.notes}` : ""}</span>
                </div>
              </div>
            ))}
          </div>
        ) : (
          <EmptyState compact art="check" title="Nobody's been marked absent" message="Absence records will show up here." />
        )}
      </SectionCard>

      <SectionCard title="Activity log" subtitle={`${activity.length} latest records`} icon={Activity} tone="violet">
        {activity.length ? (
          <>
            <div className="table-scroll">
              <table className="data-table">
                <thead><tr><th>Date</th><th>Staff</th><th>Action</th><th>Details</th><th>Actor</th></tr></thead>
                <tbody>
                  {visibleActivity.map((item) => (
                    <tr key={item.id}>
                      <td>{formatDate(item.created_at)}</td>
                      <td>{item.staff_name || "-"}</td>
                      <td>{item.action}</td>
                      <td>{item.details || "-"}</td>
                      <td>{item.actor || "-"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {activity.length > 3 ? (
              <div className="finance-table-actions">
                <button type="button" className="ts-btn ts-btn--ghost" onClick={() => setActivityExpanded((current) => !current)}>
                  {activityExpanded ? "Show less" : `More (${activity.length - 3})`}
                </button>
              </div>
            ) : null}
          </>
        ) : (
          <EmptyState compact art="clipboard" title="No activity yet" message="Every HR action taken on this page will be logged here." />
        )}
      </SectionCard>
    </section>
  );
}

const PAYROLL_STATUS_OPTIONS = [
  { value: "draft", label: "Draft" },
  { value: "approved", label: "Approved" },
  { value: "paid", label: "Paid" },
];

const PAYROLL_MONTH_OPTIONS = [
  { value: 1, label: "January" }, { value: 2, label: "February" }, { value: 3, label: "March" },
  { value: 4, label: "April" }, { value: 5, label: "May" }, { value: 6, label: "June" },
  { value: 7, label: "July" }, { value: 8, label: "August" }, { value: 9, label: "September" },
  { value: 10, label: "October" }, { value: 11, label: "November" }, { value: 12, label: "December" },
];

function AdminPayrollScreen({ data, loading, error, onRetry, session }) {
  const [staffId, setStaffId] = useState("");
  const [year, setYear] = useState("");
  const [month, setMonth] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [department, setDepartment] = useState("");
  const [search, setSearch] = useState("");
  const [page, setPage] = useState(1);
  const limit = 25;
  const [result, setResult] = useState(data || null);
  const [fetching, setFetching] = useState(false);
  const [fetchError, setFetchError] = useState("");

  useEffect(() => {
    setResult(data || null);
  }, [data]);

  useEffect(() => {
    setPage(1);
  }, [staffId, year, month, statusFilter, department, search]);

  const buildParams = useCallback(() => {
    const params = new URLSearchParams();
    if (staffId) params.set("staff_id", staffId);
    if (year) params.set("year", year);
    if (month) params.set("month", month);
    if (statusFilter) params.set("status", statusFilter);
    if (department) params.set("department", department);
    if (search) params.set("search", search);
    params.set("page", String(page));
    params.set("limit", String(limit));
    return params;
  }, [staffId, year, month, statusFilter, department, search, page]);

  const hasFilters = Boolean(staffId || year || month || statusFilter || department || search);

  const fetchPayroll = useCallback(async () => {
    if (!session) return;
    setFetching(true);
    setFetchError("");
    try {
      const params = buildParams();
      const res = await requestJson(session, "GET", `/api/hr/payroll/?${params.toString()}`);
      setResult(res);
    } catch (err) {
      setFetchError(err.message || "Could not load payroll records.");
    } finally {
      setFetching(false);
    }
  }, [session, buildParams]);

  // The initial page load already comes from `data` (the generic screen
  // loader) - only re-fetch once a filter or page actually changes, so
  // mounting the screen doesn't fire a redundant duplicate request.
  const didMountRef = useRef(false);
  useEffect(() => {
    if (!didMountRef.current) {
      didMountRef.current = true;
      return undefined;
    }
    const timer = window.setTimeout(fetchPayroll, 300);
    return () => window.clearTimeout(timer);
  }, [fetchPayroll]);

  const rows = result?.results || [];
  const summary = result?.summary || {};
  const staffOptions = result?.staff_options || data?.staff_options || [];
  const departmentOptions = result?.departments || data?.departments || [];
  const yearOptions = result?.years || data?.years || [];
  const totalPages = Math.max(1, Math.ceil((result?.count || 0) / limit));
  const formatMoney = (value) => `${NAIRA_SYMBOL}${Number(value || 0).toLocaleString()}`;

  const handleClearFilters = () => {
    setStaffId("");
    setYear("");
    setMonth("");
    setStatusFilter("");
    setDepartment("");
    setSearch("");
  };

  return (
    <section className="screen-grid">
      <div className="screen-hero">
        <h2>Payroll</h2>
        <p>Every payroll run for this school, filterable by staff, period, status, and department.</p>
      </div>

      <ScreenState loading={loading && !data} error={error} onRetry={onRetry} />

      {data ? (
        <>
          <div className="metric-grid">
            <MetricCard label="Total Net" value={formatMoney(summary.total_net)} helper={hasFilters ? "Matches current filters" : "All payroll records"} />
            <MetricCard label="Total Paid" value={formatMoney(summary.total_paid)} />
            <MetricCard label="Outstanding Balance" value={formatMoney(summary.total_balance)} />
          </div>

          <article className="app-panel">
            <div className="panel-head"><h3>Filters</h3></div>
            <div className="panel-form-grid">
              <label className="panel-field">
                Staff
                <select value={staffId} onChange={(e) => setStaffId(e.target.value)}>
                  <option value="">All staff</option>
                  {staffOptions.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
                </select>
              </label>
              <label className="panel-field">
                Search
                <input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Staff name or code" />
              </label>
              <label className="panel-field">
                Year
                <select value={year} onChange={(e) => setYear(e.target.value)}>
                  <option value="">All years</option>
                  {yearOptions.map((item) => <option key={item} value={item}>{item}</option>)}
                </select>
              </label>
              <label className="panel-field">
                Month
                <select value={month} onChange={(e) => setMonth(e.target.value)}>
                  <option value="">All months</option>
                  {PAYROLL_MONTH_OPTIONS.map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}
                </select>
              </label>
              <label className="panel-field">
                Status
                <select value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)}>
                  <option value="">All statuses</option>
                  {PAYROLL_STATUS_OPTIONS.map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}
                </select>
              </label>
              <label className="panel-field">
                Department
                <select value={department} onChange={(e) => setDepartment(e.target.value)}>
                  <option value="">All departments</option>
                  {departmentOptions.map((dept) => <option key={dept} value={dept}>{dept}</option>)}
                </select>
              </label>
            </div>
            {hasFilters ? (
              <div className="panel-form-actions">
                <button type="button" className="btn-secondary" onClick={handleClearFilters}>Clear filters</button>
              </div>
            ) : null}
          </article>

          <article className="app-panel">
            <div className="panel-head"><h3>Payroll records</h3></div>
            {fetchError ? <p className="form-feedback error">{fetchError}</p> : null}
            {rows.length ? (
              <>
                <div className="table-scroll">
                  <table className="data-table">
                    <thead>
                      <tr>
                        <th>Staff</th>
                        <th>Department</th>
                        <th>Period</th>
                        <th>Base</th>
                        <th>Allowances</th>
                        <th>Deductions</th>
                        <th>Net</th>
                        <th>Paid</th>
                        <th>Balance</th>
                        <th>Status</th>
                      </tr>
                    </thead>
                    <tbody>
                      {rows.map((item) => (
                        <tr key={item.id}>
                          <td>{item.staff_name}</td>
                          <td>{item.department || "-"}</td>
                          <td>{item.period}</td>
                          <td>{formatMoney(item.base_salary)}</td>
                          <td>{formatMoney(item.allowances)}</td>
                          <td>{formatMoney(item.deductions)}</td>
                          <td>{formatMoney(item.net_salary)}</td>
                          <td>{formatMoney(item.amount_paid)}</td>
                          <td>{formatMoney(item.balance_after_payment)}</td>
                          <td style={{ textTransform: "capitalize" }}>{item.status}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                <div className="panel-form-actions" style={{ justifyContent: "space-between", marginTop: "0.75rem" }}>
                  <button type="button" className="btn-secondary" disabled={page <= 1 || fetching} onClick={() => setPage((p) => Math.max(1, p - 1))}>
                    Prev
                  </button>
                  <span>
                    Page {page} of {totalPages} &bull; {result?.count ?? 0} record{(result?.count ?? 0) === 1 ? "" : "s"}
                  </span>
                  <button type="button" className="btn-secondary" disabled={page >= totalPages || fetching} onClick={() => setPage((p) => Math.min(totalPages, p + 1))}>
                    Next
                  </button>
                </div>
              </>
            ) : (
              <p className="panel-empty">{fetching ? "Loading..." : "No payroll records match these filters."}</p>
            )}
          </article>
        </>
      ) : null}
    </section>
  );
}

function AdminNonTeachingStaffScreen({
  data,
  loading,
  error,
  onRetry,
  onCreateStaff,
  onUpdateStaff,
  onDownloadTeachers,
  onDownloadSharedQr,
  countries = [],
  defaultCountryCode = "NG",
}) {
  const summary = data?.summary || {};
  const staff = data?.staff || [];
  const payroll = data?.payroll || [];
  const attendance = data?.attendance || [];
  const leaves = data?.leaves || [];
  const advances = data?.advances || [];
  const absences = data?.absences || [];
  const [staffForm, setStaffForm] = useState({
    first_name: "",
    middle_name: "",
    last_name: "",
    staff_type: "non_teaching",
    role: "",
    department: "",
    base_salary: "",
    bank_code: "",
    bank_name: "",
    bank_account_name: "",
    bank_account_number: "",
    email: "",
    phone: "",
    gender: "",
    employment_type: "full_time",
    hire_date: "",
    staff_password: "",
    confirm_staff_password: "",
  });
  const [editingStaffId, setEditingStaffId] = useState("");
  const [busy, setBusy] = useState("");
  const [feedback, setFeedback] = useState("");
  const [formError, setFormError] = useState("");
  const [selectedRecord, setSelectedRecord] = useState(null);
  const [selectedRecordType, setSelectedRecordType] = useState("");
  const [showStaffPassword, setShowStaffPassword] = useState(false);
  const [customRole, setCustomRole] = useState(false);
  const [showStaffConfirmPassword, setShowStaffConfirmPassword] = useState(false);

  const formatMoney = (value) => `${NAIRA_SYMBOL}${Number(value || 0).toLocaleString()}`;

  const handleSelectRecord = (type, item) => {
    setSelectedRecordType(type);
    setSelectedRecord(item);
  };

  const clearSelectedRecord = () => {
    setSelectedRecordType("");
    setSelectedRecord(null);
  };

  const resetStaffForm = () => {
    setEditingStaffId("");
    setShowStaffPassword(false);
    setShowStaffConfirmPassword(false);
    setCustomRole(false);
    setStaffForm({
      first_name: "",
      middle_name: "",
      last_name: "",
      staff_type: "non_teaching",
      role: "",
      department: "",
      base_salary: "",
      bank_code: "",
      bank_name: "",
      bank_account_name: "",
      bank_account_number: "",
      email: "",
      phone: "",
      gender: "",
      employment_type: "full_time",
      hire_date: "",
      staff_password: "",
      confirm_staff_password: "",
    });
  };

  const handleEditStaff = (item) => {
    setEditingStaffId(item.id);
    setShowStaffPassword(false);
    setShowStaffConfirmPassword(false);
    setStaffForm({
      first_name: item.first_name || "",
      middle_name: item.middle_name || "",
      last_name: item.last_name || "",
      staff_type: item.staff_type || "non_teaching",
      role: item.role || "",
      department: item.department || "",
      base_salary: item.base_salary || "",
      bank_code: item.bank_code || "",
      bank_name: item.bank_name || "",
      bank_account_name: item.bank_account_name || "",
      bank_account_number: item.bank_account_number || "",
      email: item.email || "",
      phone: item.phone || "",
      gender: item.gender || "",
      employment_type: item.employment_type || "full_time",
      hire_date: item.hire_date || "",
      staff_password: "",
      confirm_staff_password: "",
    });
  };

  const runAction = async (key, action, successMessage) => {
    setBusy(key);
    setFeedback("");
    setFormError("");
    try {
      const result = await action();
      setFeedback(result?.message || successMessage);
      return result;
    } catch (actionError) {
      setFormError(actionError.message || "Action failed.");
      return null;
    } finally {
      setBusy("");
    }
  };

  const handleStaffSubmit = async (event) => {
    event.preventDefault();
    if (staffForm.staff_password || staffForm.confirm_staff_password) {
      if (staffForm.staff_password !== staffForm.confirm_staff_password) {
        setFormError("Staff password and confirm password must match.");
        return;
      }
      if (staffForm.staff_password.length < 8) {
        setFormError("Staff password must be at least 8 characters.");
        return;
      }
    }
    const result = await runAction(
      "staff",
      () => editingStaffId ? onUpdateStaff(editingStaffId, staffForm) : onCreateStaff(staffForm),
      "Staff saved."
    );
    if (result) resetStaffForm();
  };

  const nonTeachingStaff = staff.filter(item => item.staff_type === "non_teaching");
  const nonTeachingStaffIds = new Set(nonTeachingStaff.map((item) => item.id));
  const nonTeachingPayroll = payroll.filter((item) => nonTeachingStaffIds.has(item.staff_id));
  const nonTeachingAttendance = attendance.filter((item) => nonTeachingStaffIds.has(item.staff_id));
  const nonTeachingLeaves = leaves.filter((item) => nonTeachingStaffIds.has(item.staff_id));
  const nonTeachingAdvances = advances.filter((item) => nonTeachingStaffIds.has(item.staff_id));
  const nonTeachingAbsences = absences.filter((item) => nonTeachingStaffIds.has(item.staff_id));
  const selectedRecordTitle = selectedRecordType
    ? `${selectedRecordType.charAt(0).toUpperCase()}${selectedRecordType.slice(1)} details`
    : "";

  return (
    <section className="screen-grid">
      <div className="screen-hero">
        <h2>Non-Teaching Staff</h2>
        <p>Manage administrative, support, and non-teaching personnel records.</p>
      </div>

      <ScreenState loading={loading && !nonTeachingStaff.length} error={error} onRetry={onRetry} />

      <section className="metric-grid">
        <MetricCard label="Total Staff" value={summary.total_staff ?? 0} trend={`${summary.teaching_staff ?? 0} teaching`} />
        <MetricCard label="Monthly Salary" value={formatMoney(summary.total_monthly_salary)} trend="Base salary total" />
        <MetricCard label="Today Present" value={summary.today_present ?? 0} trend={`${summary.today_absent ?? 0} absent`} />
        <MetricCard label="Salary Balances" value={formatMoney(summary.salary_balances)} trend={`${summary.pending_advances ?? 0} pending advances`} />
      </section>

      <article className="app-panel">
        <div className="panel-head">
          <h3>Staff data exports</h3>
          <small>Download non-teaching staff data or the shared staff attendance QR code.</small>
        </div>
        <div className="panel-form-actions" style={{ justifyContent: "flex-start" }}>
          <button type="button" onClick={() => window.open("/api/hr/staff/download/?type=non_teaching", "_blank")}>Download non-teaching staff CSV</button>
          <button type="button" onClick={onDownloadSharedQr}>Download shared staff QR</button>
        </div>
      </article>

      {(feedback || formError) ? (
        <article className="app-panel">
          {feedback ? <p className="form-feedback success">{feedback}</p> : null}
          {formError ? <p className="form-feedback error">{formError}</p> : null}
        </article>
      ) : null}

      {editingStaffId && <div className="modal-overlay-bg" onClick={resetStaffForm} />}

      <article
        className={`app-panel ${editingStaffId ? "edit-modal-card" : ""}`}
        role={editingStaffId ? "dialog" : undefined}
        aria-modal={editingStaffId ? "true" : undefined}
        aria-labelledby={editingStaffId ? "edit-non-teaching-staff-title" : undefined}
      >
        <div className="edit-modal-head">
          <div>
            <h3 id={editingStaffId ? "edit-non-teaching-staff-title" : undefined}>{editingStaffId ? "Edit staff profile" : "Add non-teaching staff"}</h3>
            <p>Create or update administrative and support staff records.</p>
          </div>
          {editingStaffId ? <button type="button" className="edit-modal-close" onClick={resetStaffForm} aria-label="Close"><X size={16} /></button> : null}
        </div>
        <form className="panel-form" onSubmit={handleStaffSubmit}>
          <div className="panel-form-grid">
            <label className="panel-field">First name<input value={staffForm.first_name} onChange={(e) => setStaffForm((p) => ({ ...p, first_name: e.target.value }))} /></label>
            <label className="panel-field">Middle name<input value={staffForm.middle_name} onChange={(e) => setStaffForm((p) => ({ ...p, middle_name: e.target.value }))} placeholder="Optional" /></label>
            <label className="panel-field">Last name<input value={staffForm.last_name} onChange={(e) => setStaffForm((p) => ({ ...p, last_name: e.target.value }))} /></label>
            <label className="panel-field">
              Role
              <select
                value={customRole || (staffForm.role && !NON_TEACHING_STAFF_ROLES.includes(staffForm.role)) ? "__custom__" : staffForm.role}
                onChange={(e) => {
                  if (e.target.value === "__custom__") {
                    setCustomRole(true);
                    setStaffForm((p) => ({ ...p, role: "" }));
                  } else {
                    setCustomRole(false);
                    setStaffForm((p) => ({ ...p, role: e.target.value }));
                  }
                }}
              >
                <option value="">Select a role</option>
                {NON_TEACHING_STAFF_ROLES.map((role) => (
                  <option key={role} value={role}>{role}</option>
                ))}
                <option value="__custom__">Other (specify)</option>
              </select>
              {customRole || (staffForm.role && !NON_TEACHING_STAFF_ROLES.includes(staffForm.role)) ? (
                <input
                  value={staffForm.role}
                  onChange={(e) => setStaffForm((p) => ({ ...p, role: e.target.value }))}
                  placeholder="e.g., Administrative Assistant"
                  style={{ marginTop: "0.4rem" }}
                />
              ) : null}
            </label>
            <label className="panel-field">Department<input value={staffForm.department} onChange={(e) => setStaffForm((p) => ({ ...p, department: e.target.value }))} placeholder="e.g., Administration" /></label>
            <label className="panel-field">Monthly salary<input type="number" value={staffForm.base_salary} onChange={(e) => setStaffForm((p) => ({ ...p, base_salary: e.target.value }))} /></label>
            <label className="panel-field">Bank name<input value={staffForm.bank_name} onChange={(e) => setStaffForm((p) => ({ ...p, bank_name: e.target.value }))} /></label>
            <label className="panel-field">Account name<input value={staffForm.bank_account_name} onChange={(e) => setStaffForm((p) => ({ ...p, bank_account_name: e.target.value }))} /></label>
            <label className="panel-field">Account number<input value={staffForm.bank_account_number} onChange={(e) => setStaffForm((p) => ({ ...p, bank_account_number: e.target.value.replace(/\D/g, "") }))} /></label>
            <label className="panel-field">Email<input value={staffForm.email} onChange={(e) => setStaffForm((p) => ({ ...p, email: e.target.value }))} /></label>
            <label className="panel-field">Phone<PhoneCountryInput countries={countries} value={staffForm.phone} onChange={(val) => setStaffForm((p) => ({ ...p, phone: val }))} defaultCountryCode={defaultCountryCode} /></label>
            <label className="panel-field">Gender<select value={staffForm.gender} onChange={(e) => setStaffForm((p) => ({ ...p, gender: e.target.value }))}><option value="">Select gender</option><option value="M">Male</option><option value="F">Female</option><option value="O">Other</option><option value="N">Prefer not to say</option></select></label>
            <label className="panel-field">Hire date<input type="date" value={staffForm.hire_date} onChange={(e) => setStaffForm((p) => ({ ...p, hire_date: e.target.value }))} /></label>
            <label className="panel-field">
              Login password
              <div className="password-toggle-field">
                <input type={showStaffPassword ? "text" : "password"} value={staffForm.staff_password} onChange={(e) => setStaffForm((p) => ({ ...p, staff_password: e.target.value }))} placeholder={editingStaffId ? "Leave blank to keep current" : "Optional staff login"} />
                <button type="button" onClick={() => setShowStaffPassword((current) => !current)}>
                  {showStaffPassword ? "Hide" : "Show"}
                </button>
              </div>
            </label>
            <label className="panel-field">
              Confirm password
              <div className="password-toggle-field">
                <input type={showStaffConfirmPassword ? "text" : "password"} value={staffForm.confirm_staff_password} onChange={(e) => setStaffForm((p) => ({ ...p, confirm_staff_password: e.target.value }))} placeholder={editingStaffId ? "Repeat new password" : "Repeat password"} />
                <button type="button" onClick={() => setShowStaffConfirmPassword((current) => !current)}>
                  {showStaffConfirmPassword ? "Hide" : "Show"}
                </button>
              </div>
            </label>
          </div>
          <div className="panel-form-actions">
            {editingStaffId ? <button type="button" className="table-action" onClick={resetStaffForm}>Cancel</button> : null}
            <button type="submit" disabled={busy === "staff"}>{busy === "staff" ? <><Spinner /> Saving...</> : editingStaffId ? "Save staff" : "Add staff"}</button>
          </div>
        </form>
      </article>

      <article className="app-panel">
        <div className="panel-head">
          <h3>Non-teaching staff register</h3>
          <small>Click a staff name or View to open the profile.</small>
        </div>
        {nonTeachingStaff.length ? (
          <table className="data-table">
            <thead><tr><th>Staff</th><th>Gender</th><th>Role</th><th>Department</th><th>Salary</th><th>Balance</th><th>Attendance</th><th>Actions</th></tr></thead>
            <tbody>
              {nonTeachingStaff.map((item) => (
                <tr key={item.id}>
                  <td>
                    <button type="button" className="record-list-button" onClick={() => handleSelectRecord("profile", item)} title="View staff profile">
                      {item.name}
                    </button>
                    <br /><small>{item.staff_code} - Non-teaching</small>
                  </td>
                  <td>{genderDisplay(item.gender)}</td>
                  <td>{item.role}</td>
                  <td>{item.department || "-"}</td>
                  <td>{formatMoney(item.base_salary)}</td>
                  <td>{formatMoney(item.salary_balance)}</td>
                  <td>{item.attendance_rate}% - {item.absent_count} absent</td>
                  <td>
                    <div className="table-actions-inline">
                      <button type="button" className="table-action" onClick={() => handleSelectRecord("profile", item)}>View</button>
                      <button type="button" className="table-action" onClick={() => handleEditStaff(item)}>Edit</button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : <p className="panel-empty">No non-teaching staff records yet.</p>}
      </article>

      {selectedRecord && selectedRecordType === "profile" ? (
        <div className="modal-overlay" onClick={(e) => { if (e.target === e.currentTarget) clearSelectedRecord(); }}>
          <ReadOnlyPersonProfile
            person={selectedRecord}
            title="Staff profile"
            codeLabel="Staff ID"
            codeValue={selectedRecord.staff_code}
            onClose={clearSelectedRecord}
          />
        </div>
      ) : selectedRecord ? (
        <div className="modal-overlay" onClick={(e) => { if (e.target === e.currentTarget) clearSelectedRecord(); }}>
          <article className="app-panel edit-modal-card">
            <div className="edit-modal-head">
              <div><h3>{selectedRecordTitle}</h3></div>
              <button type="button" className="edit-modal-close" onClick={clearSelectedRecord} aria-label="Close"><X size={16} /></button>
            </div>
            <div style={{padding:"0 1.5rem 1.5rem"}}>
              <dl className="record-detail-grid">
                {Object.entries(selectedRecord)
                  .filter(([key]) => key !== "id" && key !== "staff_id")
                  .map(([key, value]) => (
                    <div key={key}>
                      <dt>{key.replaceAll("_", " ")}</dt>
                      <dd>{value === null || value === undefined || value === "" ? "-" : String(value)}</dd>
                    </div>
                  ))}
              </dl>
            </div>
          </article>
        </div>
      ) : null}
    </section>
  );
}

function AdminHRActivityScreen({ data, loading, error, onRetry, onReviewLeave, onReviewAdvance }) {
  const activity = data?.activity || [];
  const summary = data?.summary || {};
  const leaves = data?.teacher_leaves || [];
  const advances = data?.teacher_advances || [];
  const [busy, setBusy] = useState("");
  const [feedback, setFeedback] = useState("");
  const [formError, setFormError] = useState("");
  const [activeTab, setActiveTab] = useState("approvals");
  const formatMoney = (value) => `${NAIRA_SYMBOL}${Number(value || 0).toLocaleString()}`;

  const runAction = async (key, action, successMessage) => {
    setBusy(key);
    setFeedback("");
    setFormError("");
    try {
      const result = await action();
      setFeedback(result?.message || successMessage);
      return result;
    } catch (actionError) {
      setFormError(actionError.message || "Action failed.");
      return null;
    } finally {
      setBusy("");
    }
  };

  const pendingCount = leaves.length + advances.length;

  return (
    <section className="screen-grid">
      <div className="screen-hero">
        <div>
          <h2>HR Management</h2>
          <p>Approve leave and salary advance requests, and review HR activity.</p>
        </div>
        {data ? (
          <div className="hr-hero-stats">
            <div className="hr-hero-stat">
              <span className="hr-hero-stat-value">{leaves.length}</span>
              <span className="hr-hero-stat-label">Leave{leaves.length !== 1 ? "s" : ""} Pending</span>
            </div>
            <div className="hr-hero-stat">
              <span className="hr-hero-stat-value">{advances.length}</span>
              <span className="hr-hero-stat-label">Advance{advances.length !== 1 ? "s" : ""} Pending</span>
            </div>
            <div className="hr-hero-stat muted">
              <span className="hr-hero-stat-value">{summary.today_activity ?? 0}</span>
              <span className="hr-hero-stat-label">Actions Today</span>
            </div>
          </div>
        ) : null}
      </div>

      <ScreenState loading={loading && !data} error={error} onRetry={onRetry} />

      {data ? (
        <article className="app-panel hr-panel">
          <div className="hr-tab-bar">
            <button
              type="button"
              className={`hr-tab ${activeTab === "approvals" ? "active" : ""}`}
              onClick={() => setActiveTab("approvals")}
            >
              Pending Approvals
              {pendingCount > 0 ? <span className="hr-tab-badge">{pendingCount}</span> : null}
            </button>
            <button
              type="button"
              className={`hr-tab ${activeTab === "activity" ? "active" : ""}`}
              onClick={() => setActiveTab("activity")}
            >
              Activity Log
              <span className="hr-tab-count">{activity.length}</span>
            </button>
          </div>

          {(feedback || formError) ? (
            <div style={{ padding: "0.75rem 1rem 0", borderBottom: "1px solid var(--panel-border, #e2e8f0)" }}>
              {feedback ? <p className="form-feedback success">{feedback}</p> : null}
              {formError ? <p className="form-feedback error">{formError}</p> : null}
            </div>
          ) : null}

          {activeTab === "approvals" && (
            <div className="hr-tab-body">
              <div className="hr-approval-section">
                <div className="hr-approval-header">
                  <h4>Leave Requests</h4>
                  {leaves.length > 0 ? <span className="hr-count-badge">{leaves.length} pending</span> : null}
                </div>
                {leaves.length ? (
                  <div className="table-scroll">
                    <table className="data-table">
                      <thead>
                        <tr><th>Staff</th><th>Type</th><th>Duration</th><th>Reason</th><th></th></tr>
                      </thead>
                      <tbody>
                        {leaves.map((item) => (
                          <tr key={item.id}>
                            <td><strong>{item.staff_name}</strong></td>
                            <td>{item.leave_type}</td>
                            <td>
                              {item.start_date} → {item.end_date}
                              <br /><small className="text-muted">{item.days} day{item.days === 1 ? "" : "s"}</small>
                            </td>
                            <td>{item.reason || "—"}</td>
                            <td>
                              <button
                                type="button"
                                className="table-action"
                                disabled={!!busy}
                                onClick={() => runAction(`leave-${item.id}`, () => onReviewLeave(item.id, "approved"), "Leave approved.")}
                              >
                                {busy === `leave-${item.id}` ? <Spinner size={12} /> : "Approve"}
                              </button>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                ) : (
                  <div className="hr-empty-row">
                    <span className="hr-empty-check">✓</span> No pending leave requests
                  </div>
                )}
              </div>

              <div className="hr-section-divider" />

              <div className="hr-approval-section">
                <div className="hr-approval-header">
                  <h4>Salary Advance Requests</h4>
                  {advances.length > 0 ? <span className="hr-count-badge">{advances.length} pending</span> : null}
                </div>
                {advances.length ? (
                  <div className="table-scroll">
                    <table className="data-table">
                      <thead>
                        <tr><th>Staff</th><th>Amount</th><th>Requested</th><th>Reason</th><th></th></tr>
                      </thead>
                      <tbody>
                        {advances.map((item) => (
                          <tr key={item.id}>
                            <td><strong>{item.staff_name}</strong></td>
                            <td><strong>{formatMoney(item.amount)}</strong></td>
                            <td>{item.request_date}</td>
                            <td>{item.reason || "—"}</td>
                            <td>
                              <button
                                type="button"
                                className="table-action"
                                disabled={!!busy}
                                onClick={() => runAction(`advance-${item.id}`, () => onReviewAdvance(item.id, "approved"), "Salary advance approved.")}
                              >
                                {busy === `advance-${item.id}` ? <Spinner size={12} /> : "Approve"}
                              </button>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                ) : (
                  <div className="hr-empty-row">
                    <span className="hr-empty-check">✓</span> No pending salary advance requests
                  </div>
                )}
              </div>
            </div>
          )}

          {activeTab === "activity" && (
            <div className="hr-tab-body">
              {activity.length ? (
                <div className="table-scroll">
                  <table className="data-table">
                    <thead>
                      <tr><th>Action</th><th>Staff</th><th>Details</th><th>Actor</th><th>Date</th></tr>
                    </thead>
                    <tbody>
                      {activity.map((item) => (
                        <tr key={item.id}>
                          <td><span className="hr-action-tag">{item.action}</span></td>
                          <td>
                            {item.staff_name || "System"}
                            {item.staff_code ? <><br /><small className="text-muted">{item.staff_code}</small></> : null}
                          </td>
                          <td>{item.details || "—"}</td>
                          <td>{item.actor || "—"}</td>
                          <td><small>{item.created_at ? new Date(item.created_at).toLocaleString() : "—"}</small></td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : (
                <p className="panel-empty">No activity records yet.</p>
              )}
            </div>
          )}
        </article>
      ) : null}
    </section>
  );
}

function RecordList({ title, rows = [], render, onSelect }) {
  return (
    <article className="app-panel">
      <div className="panel-head"><h3>{title}</h3><small>{rows.length} shown</small></div>
      {rows.length ? (
        <ul className="panel-list">
          {rows.map((item) => (
            <li key={item.id}>
              {onSelect ? (
                <button type="button" className="record-list-button" onClick={() => onSelect(item)}>
                  {render(item)}
                </button>
              ) : render(item)}
            </li>
          ))}
        </ul>
      ) : <p className="panel-empty">No records yet.</p>}
    </article>
  );
}

function idCardDate(value) {
  if (!value) {
    return "-";
  }
  try {
    return new Date(value).toLocaleDateString([], {
      year: "numeric",
      month: "short",
      day: "numeric",
    });
  } catch {
    return String(value);
  }
}

function genderDisplay(value) {
  const normalized = String(value || "").toUpperCase();
  if (normalized === "M") return "Male";
  if (normalized === "F") return "Female";
  if (normalized === "O") return "Other";
  if (normalized === "N") return "Prefer not to say";
  return value || "-";
}

function blobToDataUrl(blob) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(new Error("Could not read QR image."));
    reader.readAsDataURL(blob);
  });
}

/** The front+back card markup, shared between the single interactive
 * preview (IdCardPreview, below) and the bulk print area (used when
 * exporting many cards into one combined PDF) - so both surfaces stay
 * pixel-identical by construction instead of by copy-paste discipline. */
function IdCardFaces({ person, school, qrDataUrl, theme, flipped }) {
  const brand = resolveSchoolBrand(school);
  const docTheme = theme || resolveDocumentTheme(school);
  return (
    <div className={`id-card-flip-inner ${flipped ? "flipped" : ""}`} style={themeToCssVars(docTheme)}>
        <article className="id-card-preview-card id-card-face id-card-front">
          <div className="id-card-ribbon">{person.display_type}</div>
          <header className="id-card-top">
            <div className="school-brand-logo id-card-school-logo">
              {brand.logo ? <img src={brand.logo} alt={`${brand.name} logo`} /> : <span>{brand.initials}</span>}
            </div>
            <div>
              <strong>{brand.name}</strong>
              {brand.motto ? <small className="id-card-motto">{brand.motto}</small> : null}
              <span>{brand.code || "Official Identity Card"}</span>
            </div>
          </header>

          <section className="id-card-front-body">
            <section className="id-card-person">
              <div className="id-card-photo">
                {person.profile_picture ? <img src={person.profile_picture} alt={`${person.name} profile`} /> : <span>{userInitials({ full_name: person.name })}</span>}
              </div>
              <div>
                <p>{person.name || "Unnamed user"}</p>
                <strong>{person.unique_id || "No ID assigned"}</strong>
                {/* Class dropped from the student card per school policy - staff
                    still show their role/specialization here, which is what
                    primary_label actually means for that person_type. A
                    student with no secondary_label shows nothing rather than
                    a generic "Learner" filler - the Student ribbon above
                    already says what they are. */}
                {person.person_type === "student"
                  ? (person.secondary_label ? <span>{person.secondary_label}</span> : null)
                  : <span>{person.primary_label || "-"}</span>}
              </div>
            </section>

            <dl className="id-card-details">
              <div>
                <dt>{person.person_type === "student" ? "Admission" : "Employment"}</dt>
                <dd>{idCardDate(person.admission_or_employment_date)}</dd>
              </div>
              <div>
                <dt>Date of Birth</dt>
                <dd>{idCardDate(person.date_of_birth)}</dd>
              </div>
              <div>
                <dt>Gender</dt>
                <dd>{genderDisplay(person.gender)}</dd>
              </div>
              {person.person_type === "student" ? (
                <div>
                  <dt>Blood Group</dt>
                  <dd>{person.blood_group || "-"}</dd>
                </div>
              ) : (
                <div>
                  <dt>Role</dt>
                  <dd>{person.primary_label || "-"}</dd>
                </div>
              )}
              <div>
                <dt>{person.person_type === "student" ? "Guardian" : "Department"}</dt>
                <dd>{person.guardian_name || person.department || person.secondary_label || "-"}</dd>
              </div>
              <div>
                <dt>Phone</dt>
                <dd>{person.phone || person.guardian_phone || "-"}</dd>
              </div>
            </dl>
          </section>

          <footer className="id-card-footer id-card-front-footer">
            <strong><span>{brand.email || "SchoolDom profile verification"}</span></strong>
          </footer>
          <p className="id-card-powered-by">Powered by Schooldom</p>
        </article>

        <article className="id-card-preview-card id-card-face id-card-back">
          <header className="id-card-back-head">
            <div className="school-brand-logo id-card-school-logo">
              {brand.logo ? <img src={brand.logo} alt={`${brand.name} logo`} /> : <span>{brand.initials}</span>}
            </div>
            <div>
              <strong>{brand.name}</strong>
              {brand.motto ? <small className="id-card-motto">{brand.motto}</small> : null}
              <span>Official ID verification</span>
            </div>
          </header>
          <section className="id-card-back-body">
            <div className="id-card-back-qr-panel">
              <p>Scan to verify</p>
              <div className="id-card-back-qr">
                {qrDataUrl ? <img src={qrDataUrl} alt={`${person.name} verification QR code`} /> : <span>QR</span>}
              </div>
              <strong>{person.unique_id || "No ID assigned"}</strong>
              <span>{person.name || "Unnamed user"}</span>
            </div>
            <div className="id-card-back-return">
              <p className="id-card-back-return-lead">If found please return to the following address or call the number below:</p>
              {brand.address ? <address className="id-card-back-address">{brand.address}</address> : null}
              {brand.phone ? <p className="id-card-back-phone">Tel: {brand.phone}</p> : null}
              {brand.email ? <p className="id-card-back-email">{brand.email}</p> : null}
              <p className="id-card-back-validity">Valid only when the scan page confirms this profile as verified and active.</p>
            </div>
          </section>
          {brand.signature ? (
            <div className="id-card-signature-block">
              <img src={brand.signature} alt="Authorized signature" className="id-card-signature-img" />
              <span>Authorized Signature</span>
            </div>
          ) : null}
          <p className="id-card-powered-by">Powered by Schooldom</p>
        </article>
    </div>
  );
}

export function IdCardPreview({ person, school, qrDataUrl, theme, showCardAvailability = false }) {
  const [isFlipped, setIsFlipped] = useState(false);
  if (!person) {
    return (
      <article className="app-panel id-card-empty">
        <h3>ID Card Preview</h3>
        <p className="panel-empty">Select a student or staff member to preview an ID card.</p>
      </article>
    );
  }

  const canShowCardAvailability =
    showCardAvailability && person.person_type === "student" && typeof person.physical_card_assigned === "boolean";

  return (
    <div id="schooldom-id-card-document" className="id-card-print-area id-card-flip-stage">
      <IdCardFaces person={person} school={school} qrDataUrl={qrDataUrl} theme={theme} flipped={isFlipped} />
      <div className="id-card-flip-row">
        <button type="button" className="id-card-flip-button" onClick={() => setIsFlipped((value) => !value)}>
          {isFlipped ? "Show Front" : "Show QR Back"}
        </button>
        {canShowCardAvailability ? (
          <span className={`badge-status ${person.physical_card_assigned ? "tone-card-available" : "tone-card-missing"}`}>
            {person.physical_card_assigned ? "Physical card available" : "No physical card assigned"}
          </span>
        ) : null}
      </div>
    </div>
  );
}


export function IdCardVerificationPage() {
  const [state, setState] = useState({ loading: true, error: "", data: null });
  const [form, setForm] = useState({ email: "", unique_id: "" });
  const [submitting, setSubmitting] = useState(false);
  const [verifyError, setVerifyError] = useState("");
  const token = useMemo(() => new URLSearchParams(window.location.search).get("token") || "", []);

  useEffect(() => {
    let active = true;
    if (!token) {
      setState({ loading: false, error: "Verification token is missing.", data: null });
      return () => {
        active = false;
      };
    }

    setState({ loading: true, error: "", data: null });
    fetch(`${API_BASE_URL}/api/app/id-cards/verify/?token=${encodeURIComponent(token)}`)
      .then(async (response) => {
        const payload = await response.json().catch(() => null);
        if (!response.ok) {
          throw new Error(payload?.message || "This ID card could not be verified.");
        }
        return payload;
      })
      .then((payload) => {
        if (active) setState({ loading: false, error: "", data: payload });
      })
      .catch((verifyError) => {
        if (active) setState({ loading: false, error: verifyError.message || "This ID card could not be verified.", data: null });
      });

    return () => {
      active = false;
    };
  }, [token]);

  const payload = state.data;
  const person = payload?.person || {};
  const school = resolveSchoolBrand(payload?.school || {});
  const isValid = Boolean(payload?.verified && payload?.valid);
  const challenge = payload?.challenge || {};
  const statusText = state.loading ? "Checking ID" : isValid ? "Verified ID" : payload?.verified ? "Inactive Profile" : "Verification Required";

  const handleVerifySubmit = async (event) => {
    event.preventDefault();
    setVerifyError("");
    setSubmitting(true);
    try {
      const response = await fetch(`${API_BASE_URL}/api/app/id-cards/verify/`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          token,
          email: form.email.trim(),
          unique_id: form.unique_id.trim(),
        }),
      });
      const verifiedPayload = await response.json().catch(() => null);
      if (!response.ok) {
        throw new Error(verifiedPayload?.message || "This ID card could not be verified.");
      }
      setState({ loading: false, error: "", data: verifiedPayload });
    } catch (submitError) {
      setVerifyError(submitError.message || "This ID card could not be verified.");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <main className="id-verify-page">
      <section className="id-verify-shell">
        <article className={`id-verify-card ${isValid ? "verified" : ""}`}>
          <div className="id-verify-status">
            <span>{statusText}</span>
          </div>

          {state.loading ? (
            <div className="id-verify-message">
              <h1>Verifying ID card</h1>
              <p>Please wait while SchoolDom checks this card.</p>
            </div>
          ) : state.error ? (
            <div className="id-verify-message">
              <h1>ID card not verified</h1>
              <p>{state.error}</p>
            </div>
          ) : payload?.challenge_required ? (
            <>
              <header className="id-verify-school">
                <div className="school-brand-logo id-verify-logo">
                  {school.logo ? <img src={school.logo} alt={`${school.name} logo`} /> : <span>{school.initials}</span>}
                </div>
                <div>
                  <h1>{school.name}</h1>
                  <p>{school.code || "Official identity verification"}</p>
                </div>
              </header>

              <form className="panel-form id-verify-message" onSubmit={handleVerifySubmit}>
                <h1>Verify ID card</h1>
                <p>{payload.message || "Enter the email and ID on the card."}</p>
                <label className="panel-field">
                  Email
                  <input
                    type="email"
                    value={form.email}
                    onChange={(event) => setForm((current) => ({ ...current, email: event.target.value }))}
                    autoComplete="email"
                    required
                  />
                </label>
                <label className="panel-field">
                  {challenge.id_label || "ID"}
                  <input
                    value={form.unique_id}
                    onChange={(event) => setForm((current) => ({ ...current, unique_id: event.target.value }))}
                    autoComplete="off"
                    required
                  />
                </label>
                {verifyError ? <p className="form-feedback error">{verifyError}</p> : null}
                <div className="panel-form-actions">
                  <button type="submit" disabled={submitting}>
                    {submitting ? <><Spinner /> Verifying...</> : "Verify ID"}
                  </button>
                </div>
              </form>
            </>
          ) : (
            <>
              <header className="id-verify-school">
                <div className="school-brand-logo id-verify-logo">
                  {school.logo ? <img src={school.logo} alt={`${school.name} logo`} /> : <span>{school.initials}</span>}
                </div>
                <div>
                  <h1>{school.name}</h1>
                  <p>{school.code || "Official identity verification"}</p>
                </div>
              </header>

              <section className="id-verify-person">
                <div>
                  <p>{person.display_type || "ID Card"}</p>
                  <h2>{person.name || person.unique_id || "No ID assigned"}</h2>
                  <strong>{person.unique_id || "No ID assigned"}</strong>
                  <span>{person.email || "No email on record"}</span>
                </div>
              </section>

              <dl className="id-verify-details">
                <div>
                  <dt>Status</dt>
                  <dd>{payload.message || (isValid ? "ID card verified." : "Profile is inactive.")}</dd>
                </div>
                <div>
                  <dt>Name</dt>
                  <dd>{person.name || "-"}</dd>
                </div>
                <div>
                  <dt>{person.person_type === "student" ? "Student ID" : "Staff ID"}</dt>
                  <dd>{person.unique_id || "No ID assigned"}</dd>
                </div>
                <div>
                  <dt>Email</dt>
                  <dd>{person.email || "-"}</dd>
                </div>
              </dl>
            </>
          )}
        </article>
      </section>
    </main>
  );
}

function AdminIdCardsScreen({ data, loading, error, onRetry, session, school }) {
  const people = data?.people || [];
  const summary = data?.summary || {};
  const [selectedId, setSelectedId] = useState("");
  const [filterType, setFilterType] = useState("all");
  const [classFilter, setClassFilter] = useState("all");
  const [searchTerm, setSearchTerm] = useState("");
  const [qrDataUrl, setQrDataUrl] = useState("");
  const [qrLoading, setQrLoading] = useState(false);
  const [actionError, setActionError] = useState("");
  const [actionSuccess, setActionSuccess] = useState("");
  const [bulkSelected, setBulkSelected] = useState(() => new Set());
  const [bulkExporting, setBulkExporting] = useState(false);

  const cardSchool = data?.school || school;
  const documentTheme = resolveDocumentTheme(cardSchool);
  const classOptions = useMemo(() => {
    const names = new Set();
    people.forEach((person) => {
      if (person.person_type === "student" && person.primary_label) names.add(person.primary_label);
    });
    return Array.from(names).sort((a, b) => a.localeCompare(b));
  }, [people]);
  const filteredPeople = useMemo(() => {
    const query = searchTerm.trim().toLowerCase();
    return people.filter((person) => {
      const typeMatch = filterType === "all" || person.person_type === filterType;
      const classMatch =
        classFilter === "all" || (person.person_type === "student" ? person.primary_label === classFilter : filterType !== "student");
      const haystack = [person.name, person.unique_id, person.primary_label, person.secondary_label, person.email, person.phone]
        .filter(Boolean)
        .join(" ")
        .toLowerCase();
      return typeMatch && classMatch && (!query || haystack.includes(query));
    });
  }, [classFilter, filterType, people, searchTerm]);
  const selectedPerson = people.find((person) => `${person.person_type}:${person.id}` === selectedId) || filteredPeople[0] || null;
  const filteredKeys = useMemo(() => filteredPeople.map((person) => `${person.person_type}:${person.id}`), [filteredPeople]);
  const allFilteredSelected = filteredKeys.length > 0 && filteredKeys.every((key) => bulkSelected.has(key));

  const fetchQrDataUrl = useCallback(
    async (person, isDownload = false) => {
      if (!person) {
        return "";
      }
      const params = new URLSearchParams({ person_type: person.person_type, person_id: person.id });
      if (isDownload) {
        params.set("download", "true");
      }
      const response = await fetch(`${API_BASE_URL}/api/app/id-cards/qr/?${params.toString()}`, {
        headers: session?.access ? { Authorization: `Bearer ${session.access}` } : {},
      });
      if (!response.ok) {
        const payload = await response.json().catch(() => null);
        throw new Error(payload?.message || "Could not generate QR code.");
      }
      return {
        dataUrl: await blobToDataUrl(await response.blob()),
        tokenUsed: false,
        tokenMessage: response.headers.get("X-Token-Message") || "ID card generated.",
      };
    },
    [session]
  );

  useEffect(() => {
    if (!selectedId && filteredPeople[0]) {
      setSelectedId(`${filteredPeople[0].person_type}:${filteredPeople[0].id}`);
    }
  }, [filteredPeople, selectedId]);

  useEffect(() => {
    let active = true;
    setQrDataUrl("");
    setActionError("");
    setActionSuccess("");
    if (!selectedPerson) {
      return () => {
        active = false;
      };
    }
    setQrLoading(true);
    fetchQrDataUrl(selectedPerson)
      .then((result) => {
        if (active) setQrDataUrl(result.dataUrl);
      })
      .catch((qrError) => {
        if (active) setActionError(qrError.message || "Could not load QR code.");
      })
      .finally(() => {
        if (active) setQrLoading(false);
      });
    return () => {
      active = false;
    };
  }, [fetchQrDataUrl, selectedPerson]);

  useEffect(() => {
    if (!actionSuccess) return undefined;
    const timeoutId = window.setTimeout(() => setActionSuccess(""), 4500);
    return () => window.clearTimeout(timeoutId);
  }, [actionSuccess]);

  const handlePrint = async () => {
    if (!selectedPerson) return;
    setActionError("");
    setActionSuccess("");
    try {
      const result = await fetchQrDataUrl(selectedPerson, true);
      setQrDataUrl(result.dataUrl);
      await new Promise((resolve) => window.requestAnimationFrame(() => resolve()));
      setActionSuccess(result.tokenMessage || "ID card generated.");
      let styleTag = document.getElementById("id-card-page-style");
      if (!styleTag) {
        styleTag = document.createElement("style");
        styleTag.id = "id-card-page-style";
        document.head.appendChild(styleTag);
      }
      styleTag.textContent = `@page{size:${documentTheme.page_size} ${documentTheme.id_card_orientation};margin:${documentTheme.margin_mm}mm}`;
      window.print();
    } catch (printError) {
      setActionError(printError.message || "Could not generate ID card for printing.");
    }
  };

  const toggleBulkSelected = (key) => {
    setBulkSelected((previous) => {
      const next = new Set(previous);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  };

  const handleBulkSelectAll = () => {
    setBulkSelected((previous) => {
      if (allFilteredSelected) {
        const next = new Set(previous);
        filteredKeys.forEach((key) => next.delete(key));
        return next;
      }
      return new Set([...previous, ...filteredKeys]);
    });
  };

  const handleBulkExport = async () => {
    const people_ = people.filter((person) => bulkSelected.has(`${person.person_type}:${person.id}`));
    if (!people_.length) return;
    setActionError("");
    setActionSuccess("");
    setBulkExporting(true);
    try {
      // Rendered server-side (headless Chromium printing the exact same
      // card HTML/CSS this screen uses - see users/id_card_pdf.py) rather
      // than screenshotted or hand-redrawn client-side: the only way to get
      // a PDF that's both visually identical to the live design AND made
      // of real, selectable/editable text.
      const response = await fetch(`${API_BASE_URL}/api/app/id-cards/bulk-export-pdf/`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          ...(session?.access ? { Authorization: `Bearer ${session.access}` } : {}),
        },
        body: JSON.stringify({
          people: people_.map((person) => ({ person_type: person.person_type, person_id: person.id })),
        }),
      });
      if (!response.ok) {
        const payload = await response.json().catch(() => null);
        throw new Error(payload?.message || "Could not export the selected cards.");
      }

      const zipBlob = await response.blob();
      const zipUrl = URL.createObjectURL(zipBlob);
      const link = document.createElement("a");
      link.href = zipUrl;
      link.download = `id-cards-${new Date().toISOString().slice(0, 10)}.zip`;
      document.body.appendChild(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(zipUrl);

      setActionSuccess(`Exported ${people_.length} card${people_.length === 1 ? "" : "s"} to a zip file, one PDF per person.`);
    } catch (exportError) {
      setActionError(exportError.message || "Could not export the selected cards.");
    } finally {
      setBulkExporting(false);
    }
  };

  return (
    <section className="screen-grid id-card-workspace">
      <div className="screen-hero id-card-hero">
        <h2>ID Card Generator</h2>
        <p>Generate secure student and staff ID cards with profile details and scannable verification QR codes.</p>
      </div>

      <ScreenState loading={loading && !data} error={error} onRetry={onRetry} />

      {data ? (
        <>
          <section className="metric-grid">
            <MetricCard label="Total Cards" value={summary.total ?? people.length} trend="Ready to generate" />
            <MetricCard label="Students" value={summary.students ?? 0} trend="Learner cards" />
            <MetricCard label="Teaching Staff" value={summary.teaching_staff ?? 0} trend="Teacher cards" />
            <MetricCard label="Other Staff" value={summary.other_staff ?? 0} trend="Support staff cards" />
            <MetricCard label="Administrators" value={summary.admins ?? 0} trend="Admin cards" />
          </section>

          <section className="id-card-layout">
            <article className="app-panel id-card-directory">
              <div className="panel-head">
                <h3>People</h3>
                <small>Select a profile to preview or print.</small>
              </div>
              <div className="id-card-tools">
                <label className="panel-field">
                  Type
                  <select
                    value={filterType}
                    onChange={(event) => {
                      setFilterType(event.target.value);
                      if (event.target.value !== "student") setClassFilter("all");
                    }}
                  >
                    <option value="all">All profiles</option>
                    <option value="student">Students</option>
                    <option value="teacher">Teaching staff</option>
                    <option value="staff">Other staff</option>
                    <option value="admin">Administrators</option>
                  </select>
                </label>
                {filterType === "student" && classOptions.length ? (
                  <label className="panel-field">
                    Class
                    <select value={classFilter} onChange={(event) => setClassFilter(event.target.value)}>
                      <option value="all">All classes</option>
                      {classOptions.map((className) => (
                        <option key={className} value={className}>{className}</option>
                      ))}
                    </select>
                  </label>
                ) : null}
                <label className="panel-field">
                  Search
                  <input value={searchTerm} onChange={(event) => setSearchTerm(event.target.value)} placeholder="Name, ID, class, or role" />
                </label>
              </div>
              {filteredPeople.length ? (
                <>
                  <div className="id-card-bulk-bar">
                    <label className="id-card-bulk-select-all">
                      <input type="checkbox" checked={allFilteredSelected} onChange={handleBulkSelectAll} />
                      Select all ({filteredPeople.length})
                    </label>
                    {bulkSelected.size ? (
                      <div className="id-card-bulk-bar-actions">
                        <span>{bulkSelected.size} selected</span>
                        <button type="button" className="table-action" onClick={() => setBulkSelected(new Set())}>
                          Clear
                        </button>
                      </div>
                    ) : null}
                  </div>
                  <div className="id-card-person-list">
                    {filteredPeople.map((person) => {
                      const key = `${person.person_type}:${person.id}`;
                      return (
                        <div key={key} className="id-card-person-row">
                          <input
                            type="checkbox"
                            checked={bulkSelected.has(key)}
                            onChange={() => toggleBulkSelected(key)}
                            aria-label={`Select ${person.name} for bulk export`}
                          />
                          <button
                            type="button"
                            className={`id-card-person-button ${selectedPerson && key === `${selectedPerson.person_type}:${selectedPerson.id}` ? "active" : ""}`}
                            onClick={() => setSelectedId(key)}
                          >
                            <span>{person.name}</span>
                            <small>{person.unique_id} - {person.primary_label || person.display_type}</small>
                          </button>
                        </div>
                      );
                    })}
                  </div>
                </>
              ) : (
                <p className="panel-empty">No profiles match this filter.</p>
              )}
              {bulkSelected.size ? (
                <div className="panel-form-actions id-card-actions">
                  <button type="button" className="table-action" onClick={handleBulkExport} disabled={bulkExporting}>
                    {bulkExporting ? <><Spinner size={12} /> Exporting...</> : `Export ${bulkSelected.size} Selected as ZIP`}
                  </button>
                </div>
              ) : null}
            </article>

            <article className="app-panel id-card-preview-panel">
              <div className="panel-head">
                <h3>Preview</h3>
                <small>{qrLoading ? "Generating secure QR..." : "CR80 3.375in x 2.125in"}</small>
              </div>
              {actionSuccess ? <div className="token-usage-toast" role="status">{actionSuccess}</div> : null}
              {actionError ? <p className="form-feedback error">{actionError}</p> : null}
              <IdCardPreview person={selectedPerson} school={cardSchool} qrDataUrl={qrDataUrl} theme={documentTheme} showCardAvailability />
              <div className="panel-form-actions id-card-actions">
                <button type="button" className="table-action" onClick={handlePrint} disabled={!selectedPerson || qrLoading}>
                  {qrLoading ? <><Spinner size={12} /> Generating...</> : "Generate / Print Card"}
                </button>
              </div>
            </article>
          </section>
        </>
      ) : null}
    </section>
  );
}

function documentFileName(prefix, student) {
  const base = String(student?.student_id || student?.admission_number || student?.name || "student")
    .replace(/[^a-z0-9_-]+/gi, "-")
    .replace(/^-+|-+$/g, "")
    .toLowerCase();
  return `${prefix}-${base || "student"}.png`;
}

function TranscriptPreview({ transcript, school, theme }) {
  const selectedSchool = transcript?.school || school;
  const brand = resolveSchoolBrand(selectedSchool);
  const docTheme = theme || resolveDocumentTheme(selectedSchool);
  const student = transcript?.student || {};
  const termRecords = transcript?.term_records || [];
  const cumulative = transcript?.cumulative || {};
  // Non K-12 schools can switch grading off: scores only, no Grade/GPA.
  const gradingOn = transcript?.grading_enabled !== false;
  return (
    <article id="schooldom-transcript-document" className="official-document transcript-document" style={themeToCssVars(docTheme)}>
      <OfficialDocHeader school={selectedSchool} title="Official Student Transcript" />
      <section className="doc-info-grid">
        <div className="doc-line"><strong>Student Name</strong><span>{student.name || "-"}</span></div>
        <div className="doc-line"><strong>Student ID</strong><span>{student.student_id || student.admission_number || "-"}</span></div>
        <div className="doc-line"><strong>Current Class</strong><span>{student.class_name || "-"}</span></div>
        <div className="doc-line"><strong>Admission Date</strong><span>{idCardDate(transcript?.admission_date)}</span></div>
        <div className="doc-line"><strong>Gender</strong><span>{genderDisplay(student.gender)}</span></div>
        <div className="doc-line"><strong>Sessions</strong><span>{(transcript?.session_history || []).join(", ") || "-"}</span></div>
      </section>
      <section className="doc-summary-strip">
        <div><strong>Total Score</strong><span>{cumulative.total_score ?? 0}</span></div>
        <div><strong>Max Score</strong><span>{cumulative.total_max ?? 0}</span></div>
        <div><strong>Average</strong><span>{cumulative.average ?? 0}%</span></div>
        {gradingOn ? <div><strong>Grade</strong><span>{cumulative.grade || "-"}</span></div> : null}
        {gradingOn ? <div><strong>GPA</strong><span>{cumulative.gpa ?? 0}</span></div> : null}
      </section>
      {termRecords.length ? (
        termRecords.map((record, index) => (
          <section key={`${record.session}-${record.term}-${index}`} className="term-record">
            <h3>{record.session} - {record.term} - {record.class_name || "Class Record"}{gradingOn ? ` (GPA: ${record.gpa ?? 0})` : ""}</h3>
            <table className="document-table">
              <thead>
                <tr>
                  <th>Subject</th>
                  <th>Score</th>
                  <th>Max</th>
                  <th>%</th>
                  {gradingOn ? <th>Grade</th> : null}
                  <th>Remark</th>
                </tr>
              </thead>
              <tbody>
                {(record.subjects || []).map((subject, subjectIndex) => (
                  <tr key={`${subject.subject}-${subjectIndex}`}>
                    <td>{subject.subject}</td>
                    <td>{subject.score}</td>
                    <td>{subject.max_score}</td>
                    <td>{subject.percentage ?? "-"}</td>
                    {gradingOn ? <td>{subject.grade || "-"}</td> : null}
                    <td>{subject.remark || "-"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </section>
        ))
      ) : (
        <p className="document-note">No academic result records are available for this student yet.</p>
      )}
      <div className="signature-row">
        <div className="signature-line">
          {brand.signature ? <img src={brand.signature} alt="Principal signature" className="doc-signature-img" /> : null}
          Principal / Administrator Signature
        </div>
        <div className="stamp-box">Stamp</div>
        <div className="signature-line">Registrar / Records Officer</div>
      </div>
    </article>
  );
}

function TestimonialPreview({ detail, school, theme }) {
  const selectedSchool = detail?.school || school;
  const brand = resolveSchoolBrand(selectedSchool);
  const docTheme = theme || resolveDocumentTheme(selectedSchool);
  const student = detail?.student || {};
  const testimonial = detail?.testimonial || {};
  const rows = [
    ["Student ID", student.student_id || testimonial.admission_number || student.admission_number],
    ["Student Full Name", testimonial.student_name || student.name],
    ["Date of Birth", idCardDate(testimonial.date_of_birth || student.date_of_birth)],
    ["Gender", genderDisplay(testimonial.gender || student.gender)],
    ["State of Origin", testimonial.state_of_origin || student.state_of_origin],
    ["Local Government Area", testimonial.local_government || student.local_government],
    ["Date of Admission", idCardDate(testimonial.admission_date || student.admission_date)],
    ["Class of Admission", testimonial.class_of_admission],
    ["Date of Leaving", idCardDate(testimonial.date_of_leaving)],
    ["Class of Leaving", testimonial.class_of_leaving],
    ["Reason for Leaving", testimonial.reason_for_leaving],
    ["Educational Attainment", testimonial.educational_attainment],
    ["Subjects Offered", testimonial.subjects_offered],
    ["Co-Curricular Activities", testimonial.co_curricular_activities],
    ["Prizes and Honors Won", testimonial.prizes_and_honors],
    ["Office Held", testimonial.office_held],
    ["Principal / Admin Remarks", testimonial.administrator_remarks],
  ];
  return (
    <article id="schooldom-testimonial-document" className="official-document testimonial-document" style={themeToCssVars(docTheme)}>
      <div className="testimonial-border">
        <OfficialDocHeader school={selectedSchool} title="" />
        <div className="testimonial-title">Testimonial</div>
        <section className="testimonial-list">
          {rows.map(([label, value]) => (
            <div key={label} className="testimonial-row">
              <strong>{label}</strong>
              <span>{value || "-"}</span>
            </div>
          ))}
        </section>
        <div className="signature-row">
          <div className="signature-line">{idCardDate(testimonial.issue_date)}<br />Date</div>
          <div className="stamp-seal" aria-label="Official stamp area" />
          <div className="signature-line">
            {brand.signature ? <img src={brand.signature} alt="Principal signature" className="doc-signature-img" /> : null}
            {testimonial.principal_name || "Principal / Administrator"}<br />Signature and Stamp
          </div>
        </div>
      </div>
    </article>
  );
}

function transcriptRowsFromDetail(transcript) {
  return (transcript?.term_records || []).flatMap((record) =>
    (record.subjects || []).map((subject) => ({
      ...subject,
      context: `${record.session || "Session"} - ${record.term || "Term"} - ${record.class_name || "Class"}`,
    }))
  );
}

function AdminDocumentsScreen({ data, loading, error, onRetry, school, onLoadTranscript, onLoadTestimonial, onSaveTranscript, onSaveTestimonial, onStudentSearch }) {
  const students = data?.students || [];
  const summary = data?.summary || {};
  const creditBalance = data?.credit_balance || 0;
  const [mode, setMode] = useState("transcript");
  const [selectedStudent, setSelectedStudent] = useState(null);
  const [studentQuery, setStudentQuery] = useState("");
  const [studentSearchResults, setStudentSearchResults] = useState([]);
  const [detail, setDetail] = useState(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [actionError, setActionError] = useState("");
  const [actionSuccess, setActionSuccess] = useState("");
  const [tokenNotice, setTokenNotice] = useState("");
  const [transcriptForm, setTranscriptForm] = useState([]);
  const [testimonialForm, setTestimonialForm] = useState({});
  const [isSaving, setIsSaving] = useState(false);
  const [isGenerating, setIsGenerating] = useState(false);
  const documentTheme = resolveDocumentTheme(data?.school, school);

  // Defaults to the first student on load so the screen isn't empty - search
  // (below) is how an admin reaches any OTHER student, replacing the old
  // full-roster dropdown that got unwieldy for schools with many students.
  useEffect(() => {
    if (!selectedStudent && students[0]) {
      setSelectedStudent(students[0]);
    }
  }, [selectedStudent, students]);

  useEffect(() => {
    const query = studentQuery.trim();
    if (query.length < 2 || !onStudentSearch) {
      setStudentSearchResults([]);
      return undefined;
    }
    let cancelled = false;
    const timer = window.setTimeout(async () => {
      try {
        const result = await onStudentSearch(query);
        if (!cancelled) setStudentSearchResults(result?.results || []);
      } catch {
        if (!cancelled) setStudentSearchResults([]);
      }
    }, 300);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [studentQuery, onStudentSearch]);

  const handlePickStudent = (candidate) => {
    setSelectedStudent({
      id: candidate.id,
      name: candidate.name,
      student_id: candidate.student_id,
      class_name: candidate.class_name,
    });
    setStudentQuery("");
    setStudentSearchResults([]);
  };

  useEffect(() => {
    let active = true;
    setDetail(null);
    setActionError("");
    setActionSuccess("");
    setTokenNotice("");
    if (!selectedStudent) {
      return () => {
        active = false;
      };
    }
    setDetailLoading(true);
    const loader = mode === "testimonial" ? onLoadTestimonial : onLoadTranscript;
    loader(selectedStudent.id)
      .then((payload) => {
        if (!active) return;
        const nextDetail = mode === "testimonial" ? payload : payload?.transcript;
        setDetail(nextDetail);
        if (mode === "testimonial") {
          setTestimonialForm(payload?.testimonial || {});
        } else {
          setTranscriptForm(transcriptRowsFromDetail(nextDetail));
        }
        if (payload?.token_used) {
          setTokenNotice(payload.message || `${mode} generated.`);
        }
      })
      .catch((loadError) => {
        if (active) {
          let errorMsg = loadError.message || "Could not load document.";
          setActionError(errorMsg);
        }
      })
      .finally(() => {
        if (active) setDetailLoading(false);
      });
    return () => {
      active = false;
    };
  }, [mode, onLoadTestimonial, onLoadTranscript, selectedStudent]);

  useEffect(() => {
    if (!tokenNotice) return undefined;
    const timeoutId = window.setTimeout(() => setTokenNotice(""), 4500);
    return () => window.clearTimeout(timeoutId);
  }, [tokenNotice]);

  const handleSave = async (event) => {
    event.preventDefault();
    if (!selectedStudent) return;
    setIsSaving(true);
    setActionError("");
    setActionSuccess("");
    try {
      if (mode === "testimonial") {
        const payload = await onSaveTestimonial(selectedStudent.id, testimonialForm);
        setDetail(payload);
        setTestimonialForm(payload?.testimonial || {});
        setActionSuccess("Testimonial details saved.");
      } else {
        const payload = await onSaveTranscript(selectedStudent.id, { scores: transcriptForm });
        const nextTranscript = payload?.transcript || null;
        setDetail(nextTranscript);
        setTranscriptForm(transcriptRowsFromDetail(nextTranscript));
        setActionSuccess("Transcript details saved.");
      }
    } catch (saveError) {
      setActionError(saveError.message || `Could not save ${mode}.`);
    } finally {
      setIsSaving(false);
    }
  };

  const documentId = mode === "testimonial" ? "schooldom-testimonial-document" : "schooldom-transcript-document";
  const documentTitle = mode === "testimonial" ? "Student Testimonial" : "Student Transcript";
  const filePrefix = mode === "testimonial" ? "testimonial" : "transcript";

  const loadGeneratedDocument = async () => {
    if (!selectedStudent) {
      throw new Error("Select a student before generating a document.");
    }
    const loader = mode === "testimonial" ? onLoadTestimonial : onLoadTranscript;
    const payload = await loader(selectedStudent.id, { generate: true });
    const nextDetail = mode === "testimonial" ? payload : payload?.transcript;
    setDetail(nextDetail);
    if (mode === "testimonial") {
      setTestimonialForm(payload?.testimonial || {});
    } else {
      setTranscriptForm(transcriptRowsFromDetail(nextDetail));
    }
    if (payload?.token_used) {
      setTokenNotice(payload.message || `${mode} generated.`);
    }
    await new Promise((resolve) => window.requestAnimationFrame(() => resolve()));
    return nextDetail;
  };

  const handlePrintPdf = async () => {
    setActionError("");
    setActionSuccess("");
    setIsGenerating(true);
    try {
      await loadGeneratedDocument();
      openPrintableDocument(documentId, documentTitle, documentTheme);
    } catch (printError) {
      setActionError(printError.message || `Could not generate ${mode}.`);
    } finally {
      setIsGenerating(false);
    }
  };

  const handleDownloadPng = async () => {
    setActionError("");
    setActionSuccess("");
    setIsGenerating(true);
    try {
      await loadGeneratedDocument();
      await downloadPrintablePng(documentId, documentFileName(filePrefix, selectedStudent), documentTitle, documentTheme);
    } catch (downloadError) {
      setActionError(downloadError.message || `Could not generate ${mode} PNG.`);
    } finally {
      setIsGenerating(false);
    }
  };

  return (
    <section className="screen-grid document-workspace">
      <div className="screen-hero document-hero">
        <h2>Transcripts & Testimonials</h2>
        <p>Generate official student transcripts and testimonials with printable school document styling.</p>
      </div>
      <ScreenState loading={loading && !data} error={error} onRetry={onRetry} />
      {data ? (
        <>
          <section className="metric-grid">
            <MetricCard label="Students" value={summary.total_students ?? students.length} trend="Available records" />
            <MetricCard label="Transcripts" value={summary.transcripts_ready ?? students.length} trend="Live academic history" />
            <MetricCard label="Testimonials" value={summary.testimonial_eligible ?? students.length} trend="Available for every student" />
            <MetricCard 
              label="Available Tokens" 
              value={creditBalance ?? 0} 
              trend="Document generation is free"
            />
          </section>
          <section className="document-layout">
            <article className="app-panel document-controls">
              <div className="document-tabs">
                <button type="button" className={mode === "transcript" ? "active" : ""} onClick={() => setMode("transcript")}>Transcript</button>
                <button type="button" className={mode === "testimonial" ? "active" : ""} onClick={() => setMode("testimonial")}>Testimonial</button>
              </div>
              <label className="panel-field" style={{ position: "relative" }}>
                Student
                <input
                  value={studentQuery}
                  onChange={(event) => setStudentQuery(event.target.value)}
                  placeholder="Search by name or student ID"
                  autoComplete="off"
                />
                {studentSearchResults.length ? (
                  <ul className="search-typeahead">
                    {studentSearchResults.map((candidate) => (
                      <li key={candidate.id}>
                        <button type="button" onClick={() => handlePickStudent(candidate)}>
                          <strong>{candidate.name}</strong>
                          <small>{candidate.student_id} · {candidate.class_name}</small>
                        </button>
                      </li>
                    ))}
                  </ul>
                ) : null}
                {selectedStudent ? (
                  <small className="field-note">
                    Selected: {selectedStudent.name} - {selectedStudent.class_name || "Class not set"} - {selectedStudent.student_id || selectedStudent.admission_number || "No ID"}
                  </small>
                ) : null}
              </label>
              {mode === "testimonial" ? (
                <form className="panel-form testimonial-editor" onSubmit={handleSave}>
                  <div className="panel-form-grid">
                    {[
                      ["class_of_admission", "Class of Admission"],
                      ["date_of_leaving", "Date of Leaving", "date"],
                      ["class_of_leaving", "Class of Leaving"],
                      ["reason_for_leaving", "Reason for Leaving"],
                      ["educational_attainment", "Educational Attainment"],
                      ["subjects_offered", "Subjects Offered", "textarea"],
                      ["co_curricular_activities", "Co-Curricular Activities"],
                      ["prizes_and_honors", "Prizes and Honors Won"],
                      ["office_held", "Office Held"],
                      ["administrator_remarks", "Principal / Administrator Remarks", "textarea"],
                      ["issue_date", "Date", "date"],
                      ["principal_name", "Principal / Administrator Name"],
                    ].map(([field, label, type]) => (
                      <label key={field} className={`panel-field ${type === "textarea" ? "full" : ""}`}>
                        {label}
                        {type === "textarea" ? (
                          <textarea value={testimonialForm[field] || ""} onChange={(event) => setTestimonialForm((prev) => ({ ...prev, [field]: event.target.value }))} rows="3" />
                        ) : (
                          <input type={type || "text"} value={String(testimonialForm[field] || "").slice(0, type === "date" ? 10 : undefined)} onChange={(event) => setTestimonialForm((prev) => ({ ...prev, [field]: event.target.value }))} />
                        )}
                      </label>
                    ))}
                  </div>
                  <div className="panel-form-actions">
                    <button type="submit" disabled={isSaving || detailLoading}>{isSaving ? <><Spinner /> Saving...</> : "Save Testimonial"}</button>
                  </div>
                </form>
              ) : (
                <form className="panel-form transcript-editor" onSubmit={handleSave}>
                  <div className="document-note-box">
                    <strong>Edit transcript scores</strong>
                    <p>Update existing subject rows. Student bio, class history, sessions, and cumulative values refresh from saved records.</p>
                  </div>
                  {transcriptForm.length ? (
                    <div className="transcript-edit-list">
                      {transcriptForm.map((row, index) => (
                        <div key={row.id || `${row.subject}-${index}`} className="transcript-edit-row">
                          <div>
                            <strong>{row.subject || "Subject"}</strong>
                            <small>{row.context}</small>
                          </div>
                          <label>
                            Score
                            <input
                              type="number"
                              min="0"
                              step="0.01"
                              value={row.score ?? ""}
                              onChange={(event) => setTranscriptForm((prev) => prev.map((item, itemIndex) => itemIndex === index ? { ...item, score: event.target.value } : item))}
                            />
                          </label>
                          <label>
                            Max
                            <input
                              type="number"
                              min="1"
                              step="0.01"
                              value={row.max_score ?? ""}
                              onChange={(event) => setTranscriptForm((prev) => prev.map((item, itemIndex) => itemIndex === index ? { ...item, max_score: event.target.value } : item))}
                            />
                          </label>
                          <label>
                            Grade
                            <input
                              value={row.grade || ""}
                              onChange={(event) => setTranscriptForm((prev) => prev.map((item, itemIndex) => itemIndex === index ? { ...item, grade: event.target.value.toUpperCase() } : item))}
                            />
                          </label>
                          <label className="wide">
                            Remark
                            <input
                              value={row.remark || ""}
                              onChange={(event) => setTranscriptForm((prev) => prev.map((item, itemIndex) => itemIndex === index ? { ...item, remark: event.target.value } : item))}
                            />
                          </label>
                        </div>
                      ))}
                    </div>
                  ) : (
                    <p className="panel-empty">No transcript score rows are available to edit yet.</p>
                  )}
                  <div className="panel-form-actions">
                    <button type="submit" disabled={isSaving || detailLoading || transcriptForm.length === 0}>{isSaving ? <><Spinner /> Saving...</> : "Save Transcript"}</button>
                  </div>
                </form>
              )}
            </article>
            <article className="app-panel document-preview-panel">
              <div className="panel-head">
                <h3>Preview</h3>
                <small>{detailLoading ? "Loading document..." : mode === "testimonial" ? "Leaving certificate" : "Academic history"}</small>
              </div>
              {tokenNotice ? <div className="token-usage-toast" role="status">{tokenNotice}</div> : null}
              {actionError ? <p className="form-feedback error">{actionError}</p> : null}
              {actionSuccess ? <p className="form-feedback success">{actionSuccess}</p> : null}
              <div className="document-preview-scroll">
                {detailLoading ? (
                  <p className="panel-empty">Preparing document...</p>
                ) : mode === "testimonial" ? (
                  <TestimonialPreview detail={detail} school={data?.school || school} theme={documentTheme} />
                ) : (
                  <TranscriptPreview transcript={detail} school={data?.school || school} theme={documentTheme} />
                )}
              </div>
              <div className="panel-form-actions document-actions">
                <button type="button" onClick={handlePrintPdf} disabled={!detail || detailLoading || isGenerating}>
                  {isGenerating ? <><Spinner /> Generating...</> : `Generate ${mode === "testimonial" ? "Testimonial" : "Transcript"} PDF / Print`}
                </button>
                <button type="button" className="table-action" onClick={handleDownloadPng} disabled={!detail || detailLoading || isGenerating}>
                  {isGenerating ? <><Spinner size={12} /> Generating...</> : "Generate PNG"}
                </button>
              </div>
            </article>
          </section>
        </>
      ) : null}
    </section>
  );
}

const SUPPORT_TICKET_CATEGORIES = [
  { value: "technical_issue", label: "Technical Issue" },
  { value: "account_issue", label: "Account Issue" },
  { value: "billing_issue", label: "Billing Issue" },
  { value: "feature_request", label: "Feature Request" },
  { value: "general_inquiry", label: "General Inquiry" },
];

export function SupportCenterPanel({ school, tickets = [], canEdit, onSubmit }) {
  const [form, setForm] = useState({
    category: "technical_issue",
    subject: "",
    description: "",
    attachment: null,
  });
  const [submitting, setSubmitting] = useState(false);
  const [feedback, setFeedback] = useState("");
  const [formError, setFormError] = useState("");
  const [localTickets, setLocalTickets] = useState([]);

  useEffect(() => {
    setLocalTickets(Array.isArray(tickets) ? tickets : []);
  }, [tickets]);

  const handleSubmit = async (event) => {
    event.preventDefault();
    if (!canEdit || submitting) return;
    setSubmitting(true);
    setFeedback("");
    setFormError("");
    try {
      const result = await onSubmit?.({
        ...form,
        subject: form.subject.trim(),
        description: form.description.trim(),
      });
      if (result?.ticket) {
        setLocalTickets((current) => [result.ticket, ...current.filter((item) => item.id !== result.ticket.id)].slice(0, 8));
      }
      setForm({ category: "technical_issue", subject: "", description: "", attachment: null });
      setFeedback(result?.message || "Support ticket submitted.");
    } catch (actionError) {
      setFormError(actionError.message || "Could not submit support ticket.");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <article className="app-panel settings-support-center">
      <div className="settings-support-head">
        <div>
          <h3>SchoolDom Support Center</h3>
          <p>Submit a ticket to {SUPPORT_EMAIL}; SchoolDom will track updates here and notify your school by email.</p>
        </div>
        <span className="status-pill published">{localTickets.length} tracked</span>
      </div>

      <div className="support-school-details">
        <div><span>School</span><strong>{school.name || "-"}</strong></div>
        <div><span>Code</span><strong>{school.school_code || "-"}</strong></div>
        <div><span>Email</span><strong>{school.email || "-"}</strong></div>
        <div><span>Phone</span><strong>{school.phone || "-"}</strong></div>
      </div>

      <form className="panel-form support-ticket-form" onSubmit={handleSubmit}>
        <div className="panel-form-grid">
          <label className="panel-field">
            Category
            <select
              value={form.category}
              onChange={(event) => setForm((current) => ({ ...current, category: event.target.value }))}
              disabled={!canEdit || submitting}
            >
              {SUPPORT_TICKET_CATEGORIES.map((item) => (
                <option key={item.value} value={item.value}>{item.label}</option>
              ))}
            </select>
          </label>
          <label className="panel-field">
            Subject
            <input
              value={form.subject}
              onChange={(event) => setForm((current) => ({ ...current, subject: event.target.value }))}
              disabled={!canEdit || submitting}
              placeholder="Brief summary"
            />
          </label>
          <label className="panel-field full">
            Description
            <textarea
              value={form.description}
              onChange={(event) => setForm((current) => ({ ...current, description: event.target.value }))}
              disabled={!canEdit || submitting}
              placeholder="Tell us what happened, who is affected, and any steps you tried."
            />
          </label>
          <label className="panel-field full">
            Attachment
            <input
              type="file"
              onChange={(event) => setForm((current) => ({ ...current, attachment: event.target.files?.[0] || null }))}
              disabled={!canEdit || submitting}
            />
          </label>
        </div>
        {formError ? <p className="form-feedback error">{formError}</p> : null}
        {feedback ? <p className="form-feedback success">{feedback}</p> : null}
        <div className="panel-form-actions">
          <button type="submit" disabled={!canEdit || submitting}>
            {submitting ? <><Spinner /> Submitting...</> : "Submit Ticket"}
          </button>
        </div>
      </form>

      <div className="support-ticket-list">
        <h4>Ticket Status Tracking</h4>
        {localTickets.length ? (
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Subject</th>
                  <th>Category</th>
                  <th>Status</th>
                  <th>Updated</th>
                </tr>
              </thead>
              <tbody>
                {localTickets.map((ticket) => (
                  <tr key={ticket.id}>
                    <td>{ticket.subject}</td>
                    <td>{ticket.category_label || ticket.category}</td>
                    <td><span className={`support-status ${ticket.status || "open"}`}>{ticket.status_label || ticket.status || "Open"}</span></td>
                    <td>{formatDate(ticket.updated_at || ticket.created_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <p className="panel-empty">No support tickets submitted yet.</p>
        )}
      </div>
    </article>
  );
}

function AdminLoanApplicationScreen({ data = {}, loading, error, onRetry, onSubmit }) {
  const [form, setForm] = useState({
    amount_requested: "",
    purpose: "",
    repayment_period_months: "",
    additional_notes: "",
    requester_email: "",
    requester_phone: "",
    supporting_document: null,
  });
  const [submitting, setSubmitting] = useState(false);
  const [feedback, setFeedback] = useState("");
  const [formError, setFormError] = useState("");
  const loans = data?.loans || [];

  const handleSubmit = async (event) => {
    event.preventDefault();
    if (submitting) return;
    setFeedback("");
    setFormError("");
    if (!form.amount_requested || Number(form.amount_requested) <= 0) {
      setFormError("Enter a loan amount greater than zero.");
      return;
    }
    if (form.purpose.trim().length < 3) {
      setFormError("Tell us the purpose of the loan.");
      return;
    }
    if (!form.repayment_period_months || Number(form.repayment_period_months) <= 0) {
      setFormError("Enter a repayment period of at least 1 month.");
      return;
    }
    setSubmitting(true);
    try {
      const result = await onSubmit?.({
        ...form,
        purpose: form.purpose.trim(),
        additional_notes: form.additional_notes.trim(),
      });
      setFeedback(result?.message || "Loan application submitted.");
      setForm({
        amount_requested: "",
        purpose: "",
        repayment_period_months: "",
        additional_notes: "",
        requester_email: "",
        requester_phone: "",
        supporting_document: null,
      });
    } catch (actionError) {
      setFormError(actionError.message || "Could not submit loan application.");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <section className="screen-grid loan-application-screen">
      <div className="screen-hero">
        <h2>Loan Application</h2>
        <p>Apply for financing from SchoolDom. Applications are reviewed manually and you'll be notified by email.</p>
      </div>

      <ScreenState loading={loading && !loans.length} error={error} onRetry={onRetry} />

      <article className="app-panel">
        <div className="panel-head">
          <h3>Apply for a loan</h3>
          <small>Give us the details of the financing your school needs.</small>
        </div>
        <form className="panel-form" onSubmit={handleSubmit}>
          <div className="panel-form-grid">
            <label className="panel-field">
              Amount requested
              <input
                type="number"
                min="1"
                step="0.01"
                value={form.amount_requested}
                onChange={(event) => setForm((current) => ({ ...current, amount_requested: event.target.value }))}
                disabled={submitting}
                placeholder="e.g. 500000"
              />
            </label>
            <label className="panel-field">
              Repayment period (months)
              <input
                type="number"
                min="1"
                step="1"
                value={form.repayment_period_months}
                onChange={(event) => setForm((current) => ({ ...current, repayment_period_months: event.target.value }))}
                disabled={submitting}
                placeholder="e.g. 12"
              />
            </label>
            <label className="panel-field full">
              Purpose
              <input
                value={form.purpose}
                onChange={(event) => setForm((current) => ({ ...current, purpose: event.target.value }))}
                disabled={submitting}
                placeholder="What is the loan for?"
              />
            </label>
            <label className="panel-field">
              Contact email
              <input
                type="email"
                value={form.requester_email}
                onChange={(event) => setForm((current) => ({ ...current, requester_email: event.target.value }))}
                disabled={submitting}
                placeholder="Optional - defaults to your account email"
              />
            </label>
            <label className="panel-field">
              Contact phone
              <input
                value={form.requester_phone}
                onChange={(event) => setForm((current) => ({ ...current, requester_phone: event.target.value }))}
                disabled={submitting}
                placeholder="Optional - defaults to school phone"
              />
            </label>
            <label className="panel-field full">
              Additional notes
              <textarea
                value={form.additional_notes}
                onChange={(event) => setForm((current) => ({ ...current, additional_notes: event.target.value }))}
                disabled={submitting}
                placeholder="Anything else we should know about this request."
              />
            </label>
            <label className="panel-field full">
              Supporting document
              <input
                type="file"
                onChange={(event) => setForm((current) => ({ ...current, supporting_document: event.target.files?.[0] || null }))}
                disabled={submitting}
              />
            </label>
          </div>
          {formError ? <p className="form-feedback error">{formError}</p> : null}
          {feedback ? <p className="form-feedback success">{feedback}</p> : null}
          <div className="panel-form-actions">
            <button type="submit" disabled={submitting}>
              {submitting ? <><Spinner /> Submitting...</> : "Submit Application"}
            </button>
          </div>
        </form>
      </article>

      <article className="app-panel">
        <div className="panel-head">
          <h3>Your loan applications</h3>
          <small>Track the status of loans you've applied for.</small>
        </div>
        {loans.length ? (
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Amount</th>
                  <th>Purpose</th>
                  <th>Repayment</th>
                  <th>Status</th>
                  <th>Submitted</th>
                </tr>
              </thead>
              <tbody>
                {loans.map((loan) => (
                  <tr key={loan.id}>
                    <td>{loan.amount_requested}</td>
                    <td>{loan.purpose}</td>
                    <td>{loan.repayment_period_months} months</td>
                    <td><span className={`support-status ${loan.status || "pending"}`}>{loan.status_label || loan.status || "Pending"}</span></td>
                    <td>{formatDate(loan.created_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <p className="panel-empty">No loan applications submitted yet.</p>
        )}
      </article>
    </section>
  );
}

function AdminComplianceScreen({ data, user, loading, error, onRetry, onSave }) {
  const school = data?.school || {};
  const director = data?.director || {};
  const canEdit = Boolean(data?.can_edit);
  const complianceStatus = school.compliance_status;
  const complianceDaysRemaining = school.compliance_days_remaining;

  const [cacRegisteredName, setCacRegisteredName] = useState("");
  const [ministryApprovalNumber, setMinistryApprovalNumber] = useState("");
  const [cacCertificateFile, setCacCertificateFile] = useState(null);
  const [cacCertificateUrl, setCacCertificateUrl] = useState("");
  const [entrancePhotoFile, setEntrancePhotoFile] = useState(null);
  const [entrancePhotoPreview, setEntrancePhotoPreview] = useState("");
  const [proofOfAddressFile, setProofOfAddressFile] = useState(null);
  const [proofOfAddressUrl, setProofOfAddressUrl] = useState("");
  const [directorAddress, setDirectorAddress] = useState("");
  const [directorIdType, setDirectorIdType] = useState("");
  const [directorProofOfAddressFile, setDirectorProofOfAddressFile] = useState(null);
  const [directorProofOfAddressUrl, setDirectorProofOfAddressUrl] = useState("");
  const [directorIdDocumentFile, setDirectorIdDocumentFile] = useState(null);
  const [directorIdDocumentUrl, setDirectorIdDocumentUrl] = useState("");
  const [directorPassportFile, setDirectorPassportFile] = useState(null);
  const [directorPassportPreview, setDirectorPassportPreview] = useState("");
  const [directorSignatureFile, setDirectorSignatureFile] = useState(null);
  const [directorSignaturePreview, setDirectorSignaturePreview] = useState("");
  const [signatureInputMode, setSignatureInputMode] = useState("upload");
  const [adminFirstName, setAdminFirstName] = useState("");
  const [adminMiddleName, setAdminMiddleName] = useState("");
  const [adminLastName, setAdminLastName] = useState("");
  const [adminGender, setAdminGender] = useState("");
  const [adminDateOfBirth, setAdminDateOfBirth] = useState("");
  const [isSaving, setIsSaving] = useState(false);
  const [feedback, setFeedback] = useState("");
  const [formError, setFormError] = useState("");

  useEffect(() => {
    setCacRegisteredName(school.cac_registered_name || "");
    setMinistryApprovalNumber(school.ministry_approval_number || "");
    setCacCertificateUrl(school.cac_certificate || "");
    setCacCertificateFile(null);
    setEntrancePhotoPreview(school.entrance_photo || "");
    setEntrancePhotoFile(null);
    setProofOfAddressUrl(school.proof_of_address || "");
    setProofOfAddressFile(null);
    setDirectorAddress(director.address || "");
    setDirectorIdType(director.id_type || "");
    setDirectorProofOfAddressUrl(director.proof_of_address || "");
    setDirectorProofOfAddressFile(null);
    setDirectorIdDocumentUrl(director.id_document || "");
    setDirectorIdDocumentFile(null);
    setDirectorPassportPreview(director.passport_photo || "");
    setDirectorPassportFile(null);
    setDirectorSignaturePreview(director.signature || "");
    setDirectorSignatureFile(null);
    setAdminFirstName(director.first_name || user?.first_name || "");
    setAdminMiddleName(director.middle_name || user?.middle_name || "");
    setAdminLastName(director.last_name || user?.last_name || "");
    setAdminGender(director.gender || user?.gender || "");
    setAdminDateOfBirth(String(director.date_of_birth || user?.date_of_birth || "").slice(0, 10));
  }, [
    school.cac_registered_name, school.cac_certificate, school.entrance_photo, school.proof_of_address, school.ministry_approval_number,
    director.address, director.id_type, director.proof_of_address, director.id_document, director.passport_photo, director.signature,
    director.first_name, director.middle_name, director.last_name, user?.first_name, user?.middle_name, user?.last_name,
    director.gender, director.date_of_birth, user?.gender, user?.date_of_birth,
  ]);

  const handleEntrancePhotoChange = (event) => {
    const file = event.target.files?.[0] || null;
    setEntrancePhotoFile(file);
    setEntrancePhotoPreview(file ? URL.createObjectURL(file) : school.entrance_photo || "");
  };

  const handleDirectorPassportChange = (event) => {
    const file = event.target.files?.[0] || null;
    setDirectorPassportFile(file);
    setDirectorPassportPreview(file ? URL.createObjectURL(file) : director.passport_photo || "");
  };

  const handleDirectorSignatureChange = (event) => {
    const file = event.target.files?.[0] || null;
    setDirectorSignatureFile(file);
    setDirectorSignaturePreview(file ? URL.createObjectURL(file) : director.signature || "");
  };

  const buildCompliancePayload = () => ({
    cac_registered_name: cacRegisteredName.trim(),
    ministry_approval_number: ministryApprovalNumber.trim(),
    cac_certificate: cacCertificateFile,
    entrance_photo: entrancePhotoFile,
    proof_of_address: proofOfAddressFile,
    admin_first_name: adminFirstName.trim(),
    admin_middle_name: adminMiddleName.trim(),
    admin_last_name: adminLastName.trim(),
    admin_gender: adminGender,
    admin_date_of_birth: adminDateOfBirth,
    director_address: directorAddress.trim(),
    director_id_type: directorIdType,
    director_proof_of_address: directorProofOfAddressFile,
    director_id_document: directorIdDocumentFile,
    director_signature: directorSignatureFile,
    profile_picture: directorPassportFile,
  });

  const handleSubmit = async (event) => {
    event.preventDefault();
    if (!canEdit) return;
    setFeedback("");
    setFormError("");
    setIsSaving(true);
    try {
      const result = await onSave(buildCompliancePayload());
      setFeedback(result?.message || "Compliance details updated.");
    } catch (actionError) {
      setFormError(actionError.message || "Could not update compliance details.");
    } finally {
      setIsSaving(false);
    }
  };

  const statusLabel = complianceStatus === "approved"
    ? "Verified"
    : complianceStatus === "submitted"
      ? "Pending Review"
      : complianceStatus === "rejected"
        ? "Rejected - please resubmit"
        : "Unverified";

  return (
    <section className="screen-grid">
      <div className="screen-hero">
        <div className="screen-hero-title-row">
          <h2>Director & Admin Compliance</h2>
          {complianceStatus ? (
            <span className={`compliance-badge tone-${complianceStatus === "approved" ? "approved" : complianceStatus === "submitted" ? "pending" : "unverified"}`}>
              {statusLabel}
              {typeof complianceDaysRemaining === "number" ? (
                <span className="compliance-badge-days">
                  &bull; {complianceDaysRemaining} day{complianceDaysRemaining === 1 ? "" : "s"} left
                </span>
              ) : null}
            </span>
          ) : null}
        </div>
        <p>Provide your school's registration documents and the director's KYC details for verification.</p>
      </div>
      <ScreenState loading={loading && !data} error={error} onRetry={onRetry} />
      {data ? (
        <form className="panel-form" onSubmit={handleSubmit}>
          <article className="app-panel">
            <div className="settings-compliance-section">
              <div className="panel-head">
                <h3>School Compliance Details</h3>
                <small>Provide your school's registration documents for verification.</small>
              </div>
              <div className="panel-form-grid">
                <label className="panel-field">
                  School Name (as on CAC)
                  <input
                    value={cacRegisteredName}
                    onChange={(event) => setCacRegisteredName(event.target.value)}
                    placeholder="Exact name on your CAC certificate"
                    disabled={!canEdit || isSaving}
                  />
                </label>
                <label className="panel-field">
                  Ministry of Education Approval Number (if approved)
                  <input
                    value={ministryApprovalNumber}
                    onChange={(event) => setMinistryApprovalNumber(event.target.value)}
                    placeholder="Optional"
                    disabled={!canEdit || isSaving}
                  />
                </label>
                <label className="panel-field">
                  CAC Certificate
                  <input type="file" accept="image/*,.pdf" onChange={(event) => setCacCertificateFile(event.target.files?.[0] || null)} disabled={!canEdit || isSaving} />
                  {cacCertificateFile ? (
                    <span className="field-note">Selected: {cacCertificateFile.name}</span>
                  ) : cacCertificateUrl ? (
                    <a className="field-note" href={cacCertificateUrl} target="_blank" rel="noreferrer">View uploaded certificate</a>
                  ) : null}
                </label>
                <label className="panel-field">
                  Proof of Address (utility bill)
                  <input type="file" accept="image/*,.pdf" onChange={(event) => setProofOfAddressFile(event.target.files?.[0] || null)} disabled={!canEdit || isSaving} />
                  {proofOfAddressFile ? (
                    <span className="field-note">Selected: {proofOfAddressFile.name}</span>
                  ) : proofOfAddressUrl ? (
                    <a className="field-note" href={proofOfAddressUrl} target="_blank" rel="noreferrer">View uploaded document</a>
                  ) : null}
                </label>
                <div className="settings-logo-field full">
                  <div className="settings-logo-preview">
                    {entrancePhotoPreview ? <img src={entrancePhotoPreview} alt="School entrance" /> : <span>No photo</span>}
                  </div>
                  <label className="panel-field">
                    Picture of School Entrance
                    <input type="file" accept="image/*" onChange={handleEntrancePhotoChange} disabled={!canEdit || isSaving} />
                  </label>
                </div>
              </div>
            </div>

            <div className="settings-compliance-section">
              <div className="panel-head">
                <h3>Director's Personal Information</h3>
                <small>KYC details for the school's proprietor/director.</small>
              </div>
              <div className="panel-form-grid">
                <label className="panel-field">
                  First Name
                  <input value={adminFirstName} onChange={(event) => setAdminFirstName(event.target.value)} disabled={!canEdit || isSaving} />
                </label>
                <label className="panel-field">
                  Middle Name
                  <input value={adminMiddleName} onChange={(event) => setAdminMiddleName(event.target.value)} placeholder="Optional" disabled={!canEdit || isSaving} />
                </label>
                <label className="panel-field">
                  Surname
                  <input value={adminLastName} onChange={(event) => setAdminLastName(event.target.value)} disabled={!canEdit || isSaving} />
                </label>
                <label className="panel-field">
                  Gender
                  <select value={adminGender} onChange={(event) => setAdminGender(event.target.value)} disabled={!canEdit || isSaving}>
                    <option value="">Select gender</option>
                    <option value="M">Male</option>
                    <option value="F">Female</option>
                    <option value="O">Other</option>
                    <option value="N">Prefer not to say</option>
                  </select>
                </label>
                <label className="panel-field">
                  Date of Birth
                  <DateOfBirthInput value={adminDateOfBirth} onChange={setAdminDateOfBirth} disabled={!canEdit || isSaving} />
                </label>
                <label className="panel-field">
                  Employment Date
                  <input value={director.employment_date ? formatDate(director.employment_date) : ""} disabled />
                </label>
                <label className="panel-field">
                  Email
                  <input value={director.email || user?.email || ""} disabled />
                </label>
                <label className="panel-field full">
                  Address
                  <textarea value={directorAddress} onChange={(event) => setDirectorAddress(event.target.value)} disabled={!canEdit || isSaving} />
                </label>
                <label className="panel-field">
                  ID Card Type
                  <select value={directorIdType} onChange={(event) => setDirectorIdType(event.target.value)} disabled={!canEdit || isSaving}>
                    <option value="">Select ID type</option>
                    <option value="drivers_license">Driver's License</option>
                    <option value="nin">National ID (NIN)</option>
                    <option value="voters_card">Voter's Card</option>
                    <option value="passport">International Passport</option>
                  </select>
                </label>
                <label className="panel-field">
                  Upload ID Card
                  <input type="file" accept="image/*,.pdf" onChange={(event) => setDirectorIdDocumentFile(event.target.files?.[0] || null)} disabled={!canEdit || isSaving} />
                  {directorIdDocumentFile ? (
                    <span className="field-note">Selected: {directorIdDocumentFile.name}</span>
                  ) : directorIdDocumentUrl ? (
                    <a className="field-note" href={directorIdDocumentUrl} target="_blank" rel="noreferrer">View uploaded ID</a>
                  ) : null}
                </label>
                <label className="panel-field">
                  Proof of Address
                  <input type="file" accept="image/*,.pdf" onChange={(event) => setDirectorProofOfAddressFile(event.target.files?.[0] || null)} disabled={!canEdit || isSaving} />
                  {directorProofOfAddressFile ? (
                    <span className="field-note">Selected: {directorProofOfAddressFile.name}</span>
                  ) : directorProofOfAddressUrl ? (
                    <a className="field-note" href={directorProofOfAddressUrl} target="_blank" rel="noreferrer">View uploaded document</a>
                  ) : null}
                </label>
                <div className="settings-logo-field full">
                  <div className="settings-logo-preview">
                    {directorPassportPreview ? <img src={directorPassportPreview} alt="Director passport" /> : <span>No photo</span>}
                  </div>
                  <label className="panel-field">
                    Upload Passport Photograph
                    <input type="file" accept="image/*" onChange={handleDirectorPassportChange} disabled={!canEdit || isSaving} />
                  </label>
                </div>
                <div className="settings-logo-field full">
                  <div className="settings-logo-preview settings-signature-preview">
                    {directorSignaturePreview ? <img src={directorSignaturePreview} alt="Director signature" /> : <span>No signature</span>}
                  </div>
                  <div className="settings-signature-controls">
                    <span className="panel-field-label">Signature</span>
                    <div className="signature-mode-tabs">
                      <button
                        type="button"
                        className={signatureInputMode === "upload" ? "is-active" : ""}
                        onClick={() => setSignatureInputMode("upload")}
                        disabled={!canEdit || isSaving}
                      >
                        Upload Image
                      </button>
                      <button
                        type="button"
                        className={signatureInputMode === "draw" ? "is-active" : ""}
                        onClick={() => setSignatureInputMode("draw")}
                        disabled={!canEdit || isSaving}
                      >
                        Draw Signature
                      </button>
                    </div>
                    {signatureInputMode === "draw" ? (
                      <SignaturePad
                        onSave={(file) => {
                          setDirectorSignatureFile(file);
                          setDirectorSignaturePreview(URL.createObjectURL(file));
                          setSignatureInputMode("upload");
                        }}
                      />
                    ) : (
                      <label className="panel-field">
                        <input type="file" accept="image/*" onChange={handleDirectorSignatureChange} disabled={!canEdit || isSaving} />
                        {directorSignatureFile ? (
                          <span className="field-note">Selected: {directorSignatureFile.name}</span>
                        ) : null}
                      </label>
                    )}
                    <span className="field-note">Upload an image or draw your signature. It will appear on report cards, transcripts, testimonials, and ID cards for the whole school.</span>
                  </div>
                </div>
              </div>
            </div>

            {formError ? <p className="form-feedback error">{formError}</p> : null}
            {feedback ? <p className="form-feedback success">{feedback}</p> : null}
            <div className="panel-form-actions">
              <button type="submit" disabled={!canEdit || isSaving}>{isSaving ? <><Spinner /> Saving...</> : "Save Compliance Details"}</button>
            </div>
          </article>
        </form>
      ) : null}
    </section>
  );
}

const DOCUMENT_THEME_COLOR_PRESETS = [
  { label: "Teal", value: "#0f766e" },
  { label: "Navy", value: "#1e3a8a" },
  { label: "Emerald", value: "#16a34a" },
  { label: "Purple", value: "#7c3aed" },
  { label: "Crimson", value: "#b91c1c" },
  { label: "Amber", value: "#c2410c" },
];

const DOCUMENT_PREVIEW_TYPES = [
  { key: "report_card", label: "Report Card" },
  { key: "transcript", label: "Transcript" },
  { key: "testimonial", label: "Testimonial" },
  { key: "invoice", label: "Invoice" },
  { key: "id_card", label: "ID Card" },
];

function mockTranscript(brand) {
  return {
    school: brand,
    student: { name: "Sample Student", student_id: "STU-0001", class_name: "JSS 1", gender: "female" },
    admission_date: "2023-09-01",
    session_history: ["2023/2024", "2024/2025"],
    cumulative: { total_score: 452, total_max: 500, average: 90.4, grade: "A", gpa: 4.8 },
    term_records: [
      {
        session: "2024/2025",
        term: "First Term",
        class_name: "JSS 1",
        gpa: 4.8,
        subjects: [
          { subject: "Mathematics", score: 88, max_score: 100, percentage: 88, grade: "A", remark: "Excellent" },
          { subject: "English Language", score: 91, max_score: 100, percentage: 91, grade: "A", remark: "Excellent" },
        ],
      },
    ],
  };
}

function mockTestimonial(brand) {
  return {
    school: brand,
    student: { name: "Sample Student", student_id: "STU-0001" },
    testimonial: {
      student_name: "Sample Student",
      date_of_birth: "2012-05-14",
      gender: "female",
      admission_date: "2023-09-01",
      class_of_admission: "JSS 1",
      principal_name: "Principal / Administrator",
      issue_date: new Date().toISOString().slice(0, 10),
    },
  };
}

const MOCK_INVOICE_BILL = {
  title: "Third Term Tuition",
  due_date: new Date().toISOString().slice(0, 10),
  academic_year_name: "2024/2025",
  term_name: "Third Term",
  discount_amount: "0",
  tax_amount: "0",
  payment_instructions: "Payment is due before resumption.",
  items: [
    { description: "Tuition Fee", amount: "120000" },
    { description: "Development Levy", amount: "15000" },
  ],
};
const MOCK_INVOICE_STUDENT = { name: "Sample Student", student_id: "STU-0001", class_name: "JSS 1" };
const MOCK_INVOICE_PARENT = { name: "Sample Parent", phone: "0800 000 0000", email: "parent@example.com" };
const MOCK_VIRTUAL_ACCOUNT = { number: "0123456789", bank: "Sample Bank", name: "SchoolDom / Sample Parent" };

const MOCK_ID_CARD_PERSON = {
  person_type: "student",
  display_type: "Student",
  name: "Sample Student",
  unique_id: "STU-0001",
  primary_label: "JSS 1",
  secondary_label: "Learner",
  gender: "female",
  admission_or_employment_date: "2023-09-01",
  date_of_birth: "2012-05-14",
  guardian_name: "Sample Parent",
  guardian_phone: "0800 000 0000",
};

function AdminDocumentCustomizationScreen({ data, loading, error, onRetry, school, session, onSave }) {
  const brand = resolveSchoolBrand(session?.school, school);
  const initialTheme = () => resolveDocumentTheme(data?.theme ? { document_theme: data.theme } : null, session?.school, school);
  const [savedTheme, setSavedTheme] = useState(initialTheme);
  const [draft, setDraft] = useState(initialTheme);
  const [previewType, setPreviewType] = useState("invoice");
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState("");
  const [saveSuccess, setSaveSuccess] = useState("");
  const loadedServerThemeRef = useRef(Boolean(data?.theme));

  // Only pull the server's theme into draft/savedTheme once, the first time
  // real data arrives - `school`/`session` are freshly recomputed on every
  // parent render (background polling elsewhere in the app included), so
  // resyncing on every change here would silently overwrite in-progress,
  // unsaved edits (e.g. a color or orientation pick reverting on its own).
  useEffect(() => {
    if (data?.theme && !loadedServerThemeRef.current) {
      const resolved = resolveDocumentTheme({ document_theme: data.theme });
      setSavedTheme(resolved);
      setDraft(resolved);
      loadedServerThemeRef.current = true;
    }
  }, [data?.theme]);

  const update = (field, value) => {
    setSaveSuccess("");
    setDraft((current) => ({ ...current, [field]: value }));
  };

  const handleSave = async (event) => {
    event.preventDefault();
    setSaving(true);
    setSaveError("");
    setSaveSuccess("");
    try {
      const result = await onSave(draft);
      const resolved = resolveDocumentTheme({ document_theme: result?.theme || draft });
      setSavedTheme(resolved);
      setDraft(resolved);
      setSaveSuccess("Document theme saved.");
    } catch (saveErr) {
      setSaveError(saveErr.message || "Could not save the document theme.");
    } finally {
      setSaving(false);
    }
  };

  const handleReset = () => {
    setDraft(savedTheme);
    setSaveError("");
    setSaveSuccess("");
  };

  if (loading && !data) return <ScreenState state="loading" message="Loading document customization..." />;
  if (error && !data) return <ScreenState state="error" message={error} onRetry={onRetry} />;

  const previewSchool = { ...brand, document_theme: draft };

  return (
    <section className="screen-grid document-theme-screen">
      <div className="screen-hero">
        <h2>Document Customization</h2>
        <p>
          Personalize the look of every generated document - report cards, transcripts, testimonials, invoices,
          receipts, bills, payslips, ID cards, broadsheets, and the service agreement - and preview changes live
          before saving or printing.
        </p>
      </div>

      <div className="document-theme-layout">
        <form className="app-panel document-theme-form" onSubmit={handleSave}>
          <h3>Layout</h3>
          <div className="panel-field-row">
            <label>
              Orientation
              <select value={draft.orientation} onChange={(event) => update("orientation", event.target.value)}>
                <option value="portrait">Portrait</option>
                <option value="landscape">Landscape</option>
              </select>
            </label>
            <label>
              Page size
              <select value={draft.page_size} onChange={(event) => update("page_size", event.target.value)}>
                <option value="A4">A4</option>
                <option value="letter">Letter</option>
              </select>
            </label>
          </div>
          <div className="panel-field-row">
            <label>
              ID card orientation
              <select value={draft.id_card_orientation} onChange={(event) => update("id_card_orientation", event.target.value)}>
                <option value="landscape">Landscape</option>
                <option value="portrait">Portrait</option>
              </select>
            </label>
            <label>
              Margin (mm)
              <input type="number" min="0" max="50" value={draft.margin_mm} onChange={(event) => update("margin_mm", Number(event.target.value))} />
            </label>
          </div>

          <h3>Typography</h3>
          <div className="panel-field-row">
            <label>
              Font family
              <select value={draft.font_family} onChange={(event) => update("font_family", event.target.value)}>
                <option value="Segoe UI">Segoe UI</option>
                <option value="Georgia">Georgia</option>
                <option value="Arial">Arial</option>
                <option value="Times New Roman">Times New Roman</option>
                <option value="Manrope">Manrope</option>
              </select>
            </label>
          </div>
          <div className="panel-field-row">
            <label>
              Body size (px)
              <input type="number" min="8" max="30" value={draft.font_size_body} onChange={(event) => update("font_size_body", Number(event.target.value))} />
            </label>
            <label>
              Heading size (px)
              <input type="number" min="10" max="48" value={draft.font_size_heading} onChange={(event) => update("font_size_heading", Number(event.target.value))} />
            </label>
          </div>

          <h3>Colors</h3>
          {[
            ["primary_color", "Primary"],
            ["secondary_color", "Secondary"],
            ["accent_color", "Accent"],
          ].map(([field, label]) => (
            <div key={field} className="document-theme-color-field">
              <span>{label}</span>
              <div className="document-theme-swatches">
                {DOCUMENT_THEME_COLOR_PRESETS.map((preset) => (
                  <button
                    type="button"
                    key={preset.value}
                    className={`document-theme-swatch ${draft[field] === preset.value ? "active" : ""}`}
                    style={{ background: preset.value }}
                    title={preset.label}
                    onClick={() => update(field, preset.value)}
                  />
                ))}
                <input type="color" value={draft[field]} onChange={(event) => update(field, event.target.value)} />
              </div>
            </div>
          ))}

          <h3>Tables &amp; borders</h3>
          <div className="panel-field-row">
            <label>
              Table style
              <select value={draft.table_style} onChange={(event) => update("table_style", event.target.value)}>
                <option value="bordered">Bordered</option>
                <option value="striped">Striped</option>
                <option value="minimal">Minimal</option>
              </select>
            </label>
            <label>
              Border style
              <select value={draft.border_style} onChange={(event) => update("border_style", event.target.value)}>
                <option value="solid">Solid</option>
                <option value="double">Double</option>
                <option value="dashed">Dashed</option>
                <option value="none">None</option>
              </select>
            </label>
            <label>
              Border width (px)
              <input type="number" min="0" max="6" value={draft.border_width} onChange={(event) => update("border_width", Number(event.target.value))} />
            </label>
          </div>

          <h3>Branding</h3>
          <label className="document-theme-toggle">
            <input type="checkbox" checked={draft.show_logo} onChange={(event) => update("show_logo", event.target.checked)} /> Show school logo
          </label>
          <label className="document-theme-toggle">
            <input type="checkbox" checked={draft.show_signature} onChange={(event) => update("show_signature", event.target.checked)} /> Show authorized signature
          </label>
          <label>
            Header note
            <input
              type="text"
              maxLength={255}
              value={draft.header_note}
              onChange={(event) => update("header_note", event.target.value)}
              placeholder="Optional line shown near the header"
            />
          </label>
          <label>
            Footer text
            <textarea
              rows={2}
              maxLength={500}
              value={draft.footer_text}
              onChange={(event) => update("footer_text", event.target.value)}
              placeholder="Optional text shown at the bottom of every document"
            />
          </label>

          <h3>Watermark</h3>
          <label className="document-theme-toggle">
            <input type="checkbox" checked={draft.watermark_enabled} onChange={(event) => update("watermark_enabled", event.target.checked)} /> Enable watermark
          </label>
          {draft.watermark_enabled ? (
            <>
              <div className="panel-field-row">
                <label>
                  Source
                  <select value={draft.watermark_source} onChange={(event) => update("watermark_source", event.target.value)}>
                    <option value="text">Text</option>
                    <option value="logo">School logo</option>
                  </select>
                </label>
                <label>
                  Opacity (%)
                  <input type="number" min="1" max="40" value={draft.watermark_opacity} onChange={(event) => update("watermark_opacity", Number(event.target.value))} />
                </label>
              </div>
              {draft.watermark_source === "text" ? (
                <label>
                  Watermark text
                  <input
                    type="text"
                    maxLength={60}
                    value={draft.watermark_text}
                    onChange={(event) => update("watermark_text", event.target.value)}
                    placeholder={brand.name}
                  />
                </label>
              ) : null}
            </>
          ) : null}

          {saveError ? <p className="form-feedback error">{saveError}</p> : null}
          {saveSuccess ? <p className="form-feedback success">{saveSuccess}</p> : null}
          <div className="panel-form-actions">
            <button type="button" className="btn-secondary" onClick={handleReset} disabled={saving}>Reset</button>
            <button type="submit" disabled={saving}>{saving ? <><Spinner /> Saving...</> : "Save Theme"}</button>
          </div>
        </form>

        <div className="app-panel document-theme-preview">
          <div className="document-theme-preview-tabs">
            {DOCUMENT_PREVIEW_TYPES.map((type) => (
              <button
                type="button"
                key={type.key}
                className={previewType === type.key ? "active" : ""}
                onClick={() => setPreviewType(type.key)}
              >
                {type.label}
              </button>
            ))}
          </div>
          <div className="document-theme-preview-scroll">
            {previewType === "report_card" ? (
              <div className="report-sheet-inner" style={themeToCssVars(draft)}>
                <div className="report-letterhead">
                  <div className="report-letterhead-logo">
                    {brand.logo ? <img src={brand.logo} alt="" /> : <span>{brand.initials}</span>}
                  </div>
                  <div className="report-letterhead-text">
                    <h1>{brand.name}</h1>
                    <p className="report-letterhead-line">{brand.address || "School address"}</p>
                    {(brand.phone || brand.email) ? (
                      <p className="report-letterhead-line">{[brand.phone, brand.email].filter(Boolean).join("  ·  ")}</p>
                    ) : null}
                    {brand.motto ? <p className="report-letterhead-motto">{brand.motto}</p> : null}
                  </div>
                </div>
                <p>Sample Student &bull; JSS 1 &bull; First Term Report</p>
              </div>
            ) : previewType === "transcript" ? (
              <TranscriptPreview transcript={mockTranscript(brand)} school={previewSchool} theme={draft} />
            ) : previewType === "testimonial" ? (
              <TestimonialPreview detail={mockTestimonial(brand)} school={previewSchool} theme={draft} />
            ) : previewType === "invoice" ? (
              <InvoiceDocument
                id="document-theme-invoice-preview"
                school={previewSchool}
                bill={MOCK_INVOICE_BILL}
                student={MOCK_INVOICE_STUDENT}
                parent={MOCK_INVOICE_PARENT}
                virtualAccount={MOCK_VIRTUAL_ACCOUNT}
                invoiceNumber="INV-PREVIEW"
                theme={draft}
              />
            ) : (
              <IdCardPreview person={MOCK_ID_CARD_PERSON} school={previewSchool} theme={draft} />
            )}
          </div>
          <p className="document-theme-preview-note">
            Receipts, fee statements, payslips, and broadsheets are generated by the server and automatically pick
            up this same theme - preview them from their own screens after saving. The Service Agreement is
            SchoolDom's own legal document and is not affected by this theme.
          </p>
        </div>
      </div>
    </section>
  );
}

function AgreementField({ mode, value, onChange, type = "text", width = 160, placeholder = "" }) {
  if (mode === "print") {
    return <span className="sa-fill">{value || "—"}</span>;
  }
  if (type === "textarea") {
    return (
      <textarea
        className="sa-input"
        style={{ minWidth: width }}
        value={value || ""}
        onChange={(event) => onChange(event.target.value)}
        placeholder={placeholder}
        rows={2}
      />
    );
  }
  return (
    <input
      className="sa-input"
      style={{ width }}
      type={type}
      value={value || ""}
      onChange={(event) => onChange(event.target.value)}
      placeholder={placeholder}
    />
  );
}

function ServiceAgreementDocument({ mode, form, onFieldChange, signatureUrl }) {
  const values = form || {};
  const field = (key, opts) => (
    <AgreementField mode={mode} value={values[key]} onChange={(value) => onFieldChange?.(key, value)} {...opts} />
  );

  return (
    <div className={`service-agreement-document mode-${mode}`}>
      <h1>SCHOOLDOM SCHOOL SERVICES AGREEMENT</h1>
      <p className="sa-subtitle">This Agreement is made on {field("agreement_date", { type: "date", width: 150 })} between:</p>

      <div className="sa-parties">
        <p>
          (1) Xcel Technologies Ltd., a company registered in Nigeria with RC number 9605197, with registered
          address at 256, Ijegun Ikotun Road, Lagos (&ldquo;Schooldom&rdquo;); and
        </p>
        <p>
          (2) {field("school_legal_name", { width: 220, placeholder: "School legal/registered name" })}, located
          at {field("school_registered_address", { type: "textarea", width: 260, placeholder: "School address" })},
          represented by {field("representative_name", { width: 170, placeholder: "Name of signatory" })},{" "}
          {field("representative_title", { width: 210, placeholder: "e.g. Proprietor/Head Administrator" })}{" "}
          (&ldquo;the School&rdquo;).
        </p>
        <p><em>Schooldom and the School are each a &ldquo;Party&rdquo; and together the &ldquo;Parties.&rdquo;</em></p>
      </div>

      <h2>1. Services</h2>
      <p>Schooldom grants the School access to and usage of the Schooldom OS for the Term(s) covered by this Agreement, covering school administration, staff/student record management, and the Modules described in Clause 4, as made available on the Schooldom OS from time to time.</p>

      <h2>2. Fees and Payment</h2>
      <p>2.1 The subscription fee for the Schooldom OS is &#8358;20,000 per term (&ldquo;Subscription Fee&rdquo;), payable in full and in advance of onboarding. No per-student charges apply.</p>
      <p>2.2 Schooldom may increase or decrease the Subscription Fee at its sole discretion. Any change to the Subscription Fee will take effect from the start of the School's next Term and will be communicated to the School in advance of that Term.</p>
      <p>2.3 Onboarding, including account activation and access to the Schooldom OS, commences only upon Schooldom's confirmed receipt of the applicable fee.</p>
      <p>2.4 Unless otherwise agreed in writing, the Subscription Fee is non-refundable once access has been activated. This clause should be reviewed against Schooldom's intended consumer-facing refund policy before use.</p>

      <h2>3. Term and Renewal</h2>
      <p>3.1 This Agreement covers one academic Term, as defined by the School's published academic calendar communicated to Schooldom at onboarding.</p>
      <p>3.2 This Agreement renews automatically for each subsequent Term at the then-current Subscription Fee, unless either Party gives written notice of non-renewal at least {field("notice_days", { type: "number", width: 56 })} days before the start of the following Term.</p>

      <h2>4. Optional Modules</h2>
      <p>4.1 The following modules are optional. The School decides which, if any, to activate at onboarding or during any subsequent Term:</p>
      <p>(a) Payment Solutions &mdash; enables the School to collect school fees through the Schooldom OS. Schooldom applies a markup of 0.5% on fees transacted through this module. Separate terms governing payment processing, settlement timing, and applicable regulatory disclosures apply and will be provided at activation.</p>
      <p>(b) Child Monitor &mdash; a feature offered to parents/guardians of enrolled students on a separate fee basis set by Schooldom. The School's role is limited to permitting Schooldom to introduce this feature to the School's parent community; the School is not a party to the end-user agreement between Schooldom and parents.</p>
      <p>(c) SMS Bundles &mdash; the School may purchase SMS credit bundles through the Schooldom OS for parent/staff communication, billed separately at rates published on the platform.</p>
      <p>4.2 Once a module is activated for a Term, it remains active for the remainder of that Term and cannot be deactivated at will. A module may only be turned off effective from the start of the following Term, by written notice to the School's assigned Growth Manager before that Term begins.</p>

      <h2>5. School Obligations</h2>
      <p>5.1 The School shall provide accurate and current information about the school, its students, and its staff as reasonably required for onboarding.</p>
      <p>5.2 The School shall designate at least one staff member to complete onboarding training and act as the primary point of contact with Schooldom's assigned Growth Manager.</p>
      <p>5.3 Where the School submits personal data relating to students, parents/guardians, or staff, the School confirms it has the lawful basis and, where required, the consent of the relevant data subjects (or their parents/guardians, for minors) to share that data with Schooldom for the purposes of this Agreement.</p>

      <h2>6. Schooldom Obligations</h2>
      <p>6.1 Schooldom shall provide the School with access to the Schooldom OS, onboarding support, and a designated Growth Manager for ongoing support during the Term.</p>
      <p>6.2 Schooldom shall use reasonable efforts to maintain the availability of the Schooldom OS, excluding scheduled maintenance and events outside Schooldom's reasonable control.</p>

      <h2>7. Data Protection</h2>
      <p>7.1 Each Party shall comply with applicable data protection law in Nigeria, including the Nigeria Data Protection Act 2023 and any subsidiary regulation, in respect of personal data processed under this Agreement.</p>
      <p>7.2 Schooldom shall process student, staff, and parent/guardian data solely for the purposes of providing the Services and Optional Modules described in this Agreement, and shall implement reasonable technical and organisational measures to protect that data.</p>
      <p>7.3 This clause is a starting point only. The precise allocation of data controller/processor responsibilities should be confirmed with a data protection professional before this Agreement is used, particularly given the involvement of minors' data.</p>

      <h2>8. Confidentiality</h2>
      <p>Each Party shall keep confidential any non-public information disclosed by the other Party in connection with this Agreement, and shall not disclose it to third parties except as required to perform this Agreement or by law.</p>

      <h2>9. Limitation of Liability</h2>
      <p>To the maximum extent permitted by law, Schooldom's total liability arising out of or in connection with this Agreement shall not exceed the total Subscription Fees paid by the School in the Term in which the claim arose. Neither Party shall be liable for indirect or consequential losses.</p>

      <h2>10. Termination</h2>
      <p>10.1 Either Party may terminate this Agreement immediately on written notice if the other Party commits a material breach that is not remedied within {field("cure_period_days", { type: "number", width: 56 })} days of being notified.</p>
      <p>10.2 On termination, Schooldom shall provide the School a reasonable opportunity to export its data from the Schooldom OS, and the School's access shall be suspended at the end of the Term in which termination occurs, unless termination is for cause.</p>

      <h2>11. Force Majeure</h2>
      <p>Neither Party shall be liable for any failure or delay in performance caused by circumstances beyond its reasonable control, including power or internet infrastructure failures, provided the affected Party notifies the other and uses reasonable efforts to resume performance.</p>

      <h2>12. Governing Law and Dispute Resolution</h2>
      <p>This Agreement is governed by the laws of the Federal Republic of Nigeria. The Parties shall first attempt to resolve any dispute through good-faith negotiation; any dispute not resolved within {field("negotiation_days", { type: "number", width: 56 })} days shall be subject to the exclusive jurisdiction of the courts of Lagos State, Nigeria.</p>

      <h2>13. Entire Agreement</h2>
      <p>This Agreement, together with any module-specific terms referenced herein, constitutes the entire agreement between the Parties regarding its subject matter and supersedes all prior discussions. Amendments must be in writing and signed by both Parties.</p>

      <div className="sa-signature-block">
        <h2>SIGNED by the School:</h2>
        <p><em>By signing below, the School confirms it has read, understood, and agrees to be bound by this Agreement.</em></p>
        <p className="sa-for-school"><strong>For the School</strong></p>

        <div className="sa-sig-row">
          <span className="sa-sig-label">Name / Title</span>
          <span className="sa-sig-value">{values.representative_name || "—"} / {values.representative_title || "—"}</span>
        </div>

        <div className="sa-sig-row">
          <span className="sa-sig-label">Signature</span>
          <span className="sa-sig-value">
            {signatureUrl ? <img src={signatureUrl} alt="Signature" className="sa-signature-img" /> : <span className="sa-fill">(not yet signed)</span>}
          </span>
        </div>

        <div className="sa-sig-row">
          <span className="sa-sig-label">Date / School Stamp</span>
          <span className="sa-sig-value">{values.agreement_date || "—"}</span>
        </div>
      </div>
    </div>
  );
}

function AdminServiceAgreementScreen({ data, loading, error, onRetry, onSave }) {
  const agreements = data?.agreements || [];
  const prefill = data?.school_prefill || {};
  const todayIso = useMemo(() => new Date().toISOString().slice(0, 10), []);

  const [form, setForm] = useState({
    agreement_date: todayIso,
    school_legal_name: "",
    school_registered_address: "",
    representative_name: "",
    representative_title: "",
    notice_days: "14",
    cure_period_days: "14",
    negotiation_days: "30",
  });
  const [signatureFile, setSignatureFile] = useState(null);
  const [signaturePreview, setSignaturePreview] = useState("");
  const [signatureMode, setSignatureMode] = useState("draw");
  const [isSaving, setIsSaving] = useState(false);
  const [formError, setFormError] = useState("");
  const [showConfirm, setShowConfirm] = useState(false);
  const [historyPreview, setHistoryPreview] = useState(null);

  useEffect(() => {
    setForm((current) => ({
      ...current,
      school_legal_name: current.school_legal_name || prefill.name || "",
      school_registered_address: current.school_registered_address || prefill.address || "",
    }));
  }, [prefill.name, prefill.address]);

  const updateField = (key, value) => setForm((current) => ({ ...current, [key]: value }));

  const handleSubmit = async (event) => {
    event.preventDefault();
    setFormError("");
    if (!form.school_legal_name.trim() || !form.school_registered_address.trim() || !form.representative_name.trim() || !form.representative_title.trim()) {
      setFormError("Fill in the school's legal name, address, and the representative's name and title.");
      return;
    }
    if (!signatureFile) {
      setFormError("Add a signature (draw or upload) before saving the agreement.");
      return;
    }
    setIsSaving(true);
    try {
      const result = await onSave({ ...form, signature: signatureFile });
      setShowConfirm(true);
      return result;
    } catch (actionError) {
      setFormError(actionError.message || "Could not save the service agreement.");
    } finally {
      setIsSaving(false);
    }
  };

  const printNode = (elementId) => openPrintableDocument(elementId, "Service Agreement");

  return (
    <section className="screen-grid service-agreement-screen">
      <div className="screen-hero">
        <h2>Service Agreement</h2>
        <p>Complete, sign, and save SchoolDom's School Services Agreement for your school's records.</p>
      </div>
      <ScreenState loading={loading && !data} error={error} onRetry={onRetry} />
      {data ? (
        <>
          <section className="document-layout">
            <article className="app-panel document-controls">
              <div className="panel-head">
                <h3>Fill in the agreement</h3>
                <small>Every bracketed field is editable. The preview on the right is exactly what will print.</small>
              </div>
              <form className="panel-form" onSubmit={handleSubmit}>
                <ServiceAgreementDocument mode="edit" form={form} onFieldChange={updateField} signatureUrl={signaturePreview} />

                <div className="sa-signature-capture">
                  <span className="panel-field-label">Signature</span>
                  {signatureFile ? (
                    <div className="sa-signature-current">
                      <div className="settings-logo-preview settings-signature-preview">
                        <img src={signaturePreview} alt="Captured signature" />
                      </div>
                      <button
                        type="button"
                        className="btn-secondary"
                        onClick={() => {
                          setSignatureFile(null);
                          setSignaturePreview("");
                          setSignatureMode("draw");
                        }}
                      >
                        Remove Signature
                      </button>
                    </div>
                  ) : (
                    <>
                      <div className="signature-mode-tabs">
                        <button type="button" className={signatureMode === "draw" ? "is-active" : ""} onClick={() => setSignatureMode("draw")}>Draw Signature</button>
                        <button type="button" className={signatureMode === "upload" ? "is-active" : ""} onClick={() => setSignatureMode("upload")}>Upload Image</button>
                      </div>
                      {signatureMode === "draw" ? (
                        <SignaturePad
                          onSave={(file) => {
                            setSignatureFile(file);
                            setSignaturePreview(URL.createObjectURL(file));
                            setSignatureMode("upload");
                          }}
                        />
                      ) : (
                        <label className="panel-field">
                          <input
                            type="file"
                            accept="image/*"
                            onChange={(event) => {
                              const file = event.target.files?.[0] || null;
                              setSignatureFile(file);
                              setSignaturePreview(file ? URL.createObjectURL(file) : "");
                            }}
                          />
                        </label>
                      )}
                    </>
                  )}
                </div>

                {formError ? <p className="form-feedback error">{formError}</p> : null}
                <div className="panel-form-actions">
                  <button type="submit" disabled={isSaving}>{isSaving ? <><Spinner /> Saving...</> : "Save Agreement"}</button>
                </div>
              </form>
            </article>

            <article className="app-panel document-preview-panel">
              <div className="panel-head">
                <h3>Preview</h3>
                <small>What you'll get when you print or download</small>
              </div>
              <div className="document-preview-scroll">
                <div id="service-agreement-print-node">
                  <ServiceAgreementDocument mode="print" form={form} signatureUrl={signaturePreview} />
                </div>
              </div>
            </article>
          </section>

          <article className="app-panel service-agreement-history">
            <div className="panel-head">
              <h3>Saved agreements</h3>
              <small>Previously completed and signed copies for this school.</small>
            </div>
            {agreements.length ? (
              <div className="table-wrap">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>Date</th>
                      <th>Representative</th>
                      <th>Submitted By</th>
                      <th>Saved</th>
                      <th></th>
                    </tr>
                  </thead>
                  <tbody>
                    {agreements.map((item) => (
                      <tr key={item.id}>
                        <td>{item.agreement_date}</td>
                        <td>{item.representative_name} ({item.representative_title})</td>
                        <td>{item.submitted_by || "-"}</td>
                        <td>{formatDate(item.created_at)}</td>
                        <td>
                          <button type="button" className="table-action" onClick={() => setHistoryPreview(item)}>
                            View / Print
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <p className="panel-empty">No saved agreements yet.</p>
            )}
          </article>

          {historyPreview ? (
            <>
              <div className="modal-overlay-bg" onClick={() => setHistoryPreview(null)} />
              <article className="edit-modal-card service-agreement-modal">
                <div className="edit-modal-head">
                  <div>
                    <h3>Service Agreement - {historyPreview.agreement_date}</h3>
                  </div>
                  <button type="button" className="edit-modal-close" onClick={() => setHistoryPreview(null)} aria-label="Close">
                    <X size={18} />
                  </button>
                </div>
                <div className="document-preview-scroll" style={{ padding: "1rem 1.5rem" }}>
                  <div id="service-agreement-history-node">
                    <ServiceAgreementDocument mode="print" form={historyPreview} signatureUrl={historyPreview.signature_url} />
                  </div>
                </div>
                <div className="panel-form-actions" style={{ padding: "0 1.5rem 1.5rem" }}>
                  <button type="button" className="btn-secondary" onClick={() => setHistoryPreview(null)}>Close</button>
                  <button type="button" onClick={() => printNode("service-agreement-history-node")}>Print</button>
                  <button type="button" onClick={() => printNode("service-agreement-history-node")}>Download as PDF</button>
                </div>
              </article>
            </>
          ) : null}

          {showConfirm ? (
            <>
              <div className="modal-overlay-bg" onClick={() => setShowConfirm(false)} />
              <article className="edit-modal-card service-agreement-modal">
                <div className="edit-modal-head">
                  <div>
                    <h3>Agreement saved</h3>
                  </div>
                  <button type="button" className="edit-modal-close" onClick={() => setShowConfirm(false)} aria-label="Close">
                    <X size={18} />
                  </button>
                </div>
                <div style={{ padding: "1rem 1.5rem" }}>
                  <p>The signed Service Agreement has been saved to your school's Legal &amp; Compliance records and emailed to the SchoolDom team.</p>
                  <p className="field-note">"Download as PDF" uses your browser's print dialog - choose "Save as PDF" as the destination.</p>
                </div>
                <div className="panel-form-actions" style={{ padding: "0 1.5rem 1.5rem" }}>
                  <button type="button" className="btn-secondary" onClick={() => setShowConfirm(false)}>Close</button>
                  <button type="button" onClick={() => printNode("service-agreement-print-node")}>Print</button>
                  <button type="button" onClick={() => printNode("service-agreement-print-node")}>Download as PDF</button>
                </div>
              </article>
            </>
          ) : null}
        </>
      ) : null}
    </section>
  );
}

// Calendar-correct "add N months and M days" (not a flat day count, so a
// start date near a long month doesn't get a shorter allowance than one
// near a short month) - mirrors _add_months_and_days in users/app_views.py.
function addMonthsAndDays(dateStr, months, days) {
  if (!dateStr) return "";
  const [year, month, day] = dateStr.split("-").map(Number);
  const totalMonths = month - 1 + months;
  const targetYear = year + Math.floor(totalMonths / 12);
  const targetMonth = (totalMonths % 12) + 1;
  const daysInTargetMonth = new Date(targetYear, targetMonth, 0).getDate();
  const result = new Date(targetYear, targetMonth - 1, Math.min(day, daysInTargetMonth));
  result.setDate(result.getDate() + days);
  return result.toISOString().slice(0, 10);
}

/** Lets a school_admin/principal turn their single school into named
 * branches (e.g. "Primary"/"Secondary") that share this name but keep
 * fully separate students, classes, fees and every other record - see
 * users.branch_views. Invisible to every other role, and shows nothing
 * extra once there are no branches, so a school that never uses this
 * never sees it. */
function BranchesSettingsPanel({ session, role, schoolName }) {
  const eligible = role === "school_admin" || role === "principal";
  const [branches, setBranches] = useState(null);
  const [label, setLabel] = useState("");
  const [name, setName] = useState(schoolName || "");
  const [nameTouched, setNameTouched] = useState(false);
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState("");
  const [error, setError] = useState("");

  // Delete flow: request-OTP, then password+code to confirm. pendingDelete
  // holds which branch is being deleted and the challenge from the first
  // step; null means no delete dialog is open.
  const [pendingDelete, setPendingDelete] = useState(null);
  const [deletePassword, setDeletePassword] = useState("");
  const [deleteOtpCode, setDeleteOtpCode] = useState("");
  const [deleteBusy, setDeleteBusy] = useState(false);
  const [deleteError, setDeleteError] = useState("");

  // Scanner terminals this school already owns (device_fleet) - lets a
  // branch be added to/removed from one without the superadmin Control
  // Panel. terminalChoice remembers which terminal is picked per branch
  // when more than one has an open slot.
  const [terminals, setTerminals] = useState([]);
  const [terminalBusyId, setTerminalBusyId] = useState("");
  const [terminalChoice, setTerminalChoice] = useState({});

  const load = useCallback(() => {
    if (!session || !eligible) return;
    requestJson(session, "GET", "/api/app/branches/")
      .then((result) => setBranches(result?.branches || []))
      .catch(() => {});
    requestJson(session, "GET", "/api/app/branches/terminals/")
      .then((result) => setTerminals(result?.terminals || []))
      .catch(() => {});
  }, [session, eligible]);

  useEffect(() => {
    load();
  }, [load]);

  // Suggest the current school's name for the new branch until the admin
  // edits it themselves - a branch defaults to the same name but doesn't
  // have to stay that way (e.g. a franchised campus trading as something
  // else).
  useEffect(() => {
    if (!nameTouched && schoolName) setName(schoolName);
  }, [schoolName, nameTouched]);

  if (!eligible) return null;

  const handleCreate = async (event) => {
    event.preventDefault();
    const trimmed = label.trim();
    const trimmedName = name.trim();
    if (!trimmed || busy) return;
    setBusy(true);
    setError("");
    setFeedback("");
    try {
      const result = await requestJson(session, "POST", "/api/app/branches/create/", {
        branch_label: trimmed,
        name: trimmedName,
      });
      setFeedback(result?.message || "Branch created.");
      setLabel("");
      setNameTouched(false);
      load();
    } catch (err) {
      setError(err.message || "Could not create branch.");
    } finally {
      setBusy(false);
    }
  };

  const handleAddToTerminal = async (branch, deviceId) => {
    if (!deviceId || terminalBusyId) return;
    setTerminalBusyId(branch.id);
    setError("");
    setFeedback("");
    try {
      const result = await requestJson(session, "POST", `/api/app/branches/${branch.id}/pair-terminal/`, { device_id: deviceId });
      setFeedback(result?.message || "Added to terminal.");
      load();
    } catch (err) {
      setError(err.message || "Could not add this branch to that terminal.");
    } finally {
      setTerminalBusyId("");
    }
  };

  const handleRemoveFromTerminal = async (branch, deviceId) => {
    if (terminalBusyId) return;
    setTerminalBusyId(branch.id);
    setError("");
    setFeedback("");
    try {
      const result = await requestJson(session, "POST", `/api/app/branches/${branch.id}/unpair-terminal/`, { device_id: deviceId });
      setFeedback(result?.message || "Removed from terminal.");
      load();
    } catch (err) {
      setError(err.message || "Could not remove this branch from that terminal.");
    } finally {
      setTerminalBusyId("");
    }
  };

  const startDelete = async (branch) => {
    setDeleteError("");
    setDeletePassword("");
    setDeleteOtpCode("");
    setDeleteBusy(true);
    try {
      const result = await requestJson(session, "POST", `/api/app/branches/${branch.id}/request-delete-otp/`);
      setPendingDelete({ branch, otpChallenge: result?.otp_challenge || "" });
    } catch (err) {
      setError(err.message || "Could not send a verification code.");
    } finally {
      setDeleteBusy(false);
    }
  };

  const confirmDelete = async (event) => {
    event.preventDefault();
    if (!pendingDelete || deleteBusy) return;
    setDeleteBusy(true);
    setDeleteError("");
    try {
      const result = await requestJson(session, "POST", `/api/app/branches/${pendingDelete.branch.id}/delete/`, {
        current_password: deletePassword,
        otp_code: deleteOtpCode,
        otp_challenge: pendingDelete.otpChallenge,
      });
      setPendingDelete(null);
      setFeedback(result?.message || "Branch deleted.");
      load();
    } catch (err) {
      setDeleteError(err.message || "Could not delete branch.");
    } finally {
      setDeleteBusy(false);
    }
  };

  return (
    <article className="app-panel">
      <div className="panel-head">
        <h3>School Branches</h3>
        <small>
          Run this school as named branches (e.g. "Primary"/"Secondary") that keep fully separate students,
          classes, and records - switch between them from the top bar, with this same login. Each branch can keep
          the same school name or use its own.
        </small>
      </div>
      {branches && branches.length > 0 ? (
        <ul className="branches-settings-list">
          {branches.map((branch) => {
            const pairedDevice = terminals.find((terminal) => terminal.paired_branch_id === branch.id);
            const homeDevice = terminals.find((terminal) => terminal.active_branch_id === branch.id);
            const openSlotDevices = terminals.filter(
              (terminal) => terminal.has_open_slot && terminal.active_branch_id !== branch.id,
            );
            const chosenDeviceId = terminalChoice[branch.id] || (openSlotDevices[0] && openSlotDevices[0].id) || "";
            const terminalBusy = terminalBusyId === branch.id;

            return (
              <li key={branch.id}>
                <span>{branch.branch_label || branch.name}</span>
                <span className="branches-settings-list-actions">
                  {pairedDevice ? (
                    <>
                      <span className="pill">On {pairedDevice.device_id}</span>
                      <button
                        type="button"
                        className="table-action"
                        onClick={() => handleRemoveFromTerminal(branch, pairedDevice.id)}
                        disabled={terminalBusy}
                      >
                        {terminalBusy ? <Spinner size={12} /> : "Remove from terminal"}
                      </button>
                    </>
                  ) : homeDevice ? (
                    <span className="field-note">Active on {homeDevice.device_id}</span>
                  ) : openSlotDevices.length > 1 ? (
                    <>
                      <select
                        value={chosenDeviceId}
                        onChange={(event) => setTerminalChoice((prev) => ({ ...prev, [branch.id]: event.target.value }))}
                        disabled={terminalBusy}
                      >
                        {openSlotDevices.map((terminal) => (
                          <option key={terminal.id} value={terminal.id}>
                            {terminal.device_id}
                          </option>
                        ))}
                      </select>
                      <button
                        type="button"
                        className="table-action"
                        onClick={() => handleAddToTerminal(branch, chosenDeviceId)}
                        disabled={terminalBusy || !chosenDeviceId}
                      >
                        {terminalBusy ? <Spinner size={12} /> : "Add to terminal"}
                      </button>
                    </>
                  ) : (
                    <button
                      type="button"
                      className="table-action"
                      onClick={() => handleAddToTerminal(branch, chosenDeviceId)}
                      disabled={terminalBusy || !chosenDeviceId}
                      title={terminals.length === 0 ? "No scanner terminal is registered to your school yet." : "All your terminals already have a paired branch."}
                    >
                      {terminalBusy ? <Spinner size={12} /> : "Add to terminal"}
                    </button>
                  )}
                  {branch.is_active ? (
                    <span className="pill">Current</span>
                  ) : (
                    <button type="button" className="table-action danger" onClick={() => startDelete(branch)} disabled={deleteBusy}>
                      Delete
                    </button>
                  )}
                </span>
              </li>
            );
          })}
        </ul>
      ) : null}
      <form className="panel-form-grid" onSubmit={handleCreate}>
        <label className="panel-field">
          {branches && branches.length > 0 ? "Add another branch" : "Add a branch"}
          <input
            value={label}
            onChange={(event) => setLabel(event.target.value)}
            placeholder={branches && branches.length > 0 ? "e.g. Boarding" : "e.g. Secondary"}
            disabled={busy}
          />
        </label>
        <label className="panel-field">
          School name for this branch
          <input
            value={name}
            onChange={(event) => {
              setName(event.target.value);
              setNameTouched(true);
            }}
            placeholder={schoolName || "School name"}
            disabled={busy}
          />
          <small className="field-note">Suggested from your current school name - change it if this branch trades under its own name.</small>
        </label>
        <div className="panel-form-actions">
          <button type="submit" disabled={busy || !label.trim()}>
            {busy ? <><Spinner size={12} /> Creating...</> : "Add branch"}
          </button>
        </div>
      </form>
      {feedback ? <p className="form-feedback success">{feedback}</p> : null}
      {error ? <p className="form-feedback error">{error}</p> : null}

      {pendingDelete ? (
        <div className="student-delete-dialog" role="dialog" aria-modal="true" aria-labelledby="branch-delete-title">
          <article className="student-delete-card">
            <div className="student-delete-icon" aria-hidden="true">!</div>
            <p className="student-delete-kicker">Delete branch</p>
            <h3 id="branch-delete-title">
              Permanently delete {pendingDelete.branch.branch_label || pendingDelete.branch.name}?
            </h3>
            <p>
              This cannot be undone. A verification code was sent to your email - enter your password and the code
              to confirm.
            </p>
            <form className="panel-form-grid" onSubmit={confirmDelete}>
              <label className="panel-field full">
                Your password
                <input type="password" value={deletePassword} onChange={(event) => setDeletePassword(event.target.value)} disabled={deleteBusy} />
              </label>
              <label className="panel-field full">
                Verification code
                <input
                  value={deleteOtpCode}
                  onChange={(event) => setDeleteOtpCode(event.target.value.replace(/\D/g, "").slice(0, 6))}
                  placeholder="000000"
                  inputMode="numeric"
                  maxLength={6}
                  disabled={deleteBusy}
                />
              </label>
              {deleteError ? <p className="form-feedback error">{deleteError}</p> : null}
              <div className="student-delete-actions">
                <button type="button" className="table-action" onClick={() => setPendingDelete(null)} disabled={deleteBusy}>
                  Cancel
                </button>
                <button
                  type="submit"
                  className="table-action danger student-delete-confirm"
                  disabled={deleteBusy || !deletePassword || deleteOtpCode.length !== 6}
                >
                  {deleteBusy ? <><Spinner size={12} /> Deleting...</> : "Delete branch"}
                </button>
              </div>
            </form>
          </article>
        </div>
      ) : null}
    </article>
  );
}

function AdminSettingsScreen({
  data,
  user,
  session,
  loading,
  error,
  onRetry,
  onSave,
  onRequestAccountDeletion,
  onCancelAccountDeletion,
  themePreference,
  onThemeChange,
  countries = [],
  highlightField = "",
  onHighlightConsumed,
}) {
  const school = data?.school || {};
  const canEdit = Boolean(data?.can_edit);
  const [name, setName] = useState("");
  const [motto, setMotto] = useState("");
  const [country, setCountry] = useState("NG");
  const [schoolState, setSchoolState] = useState("");
  const [email, setEmail] = useState("");
  const [phone, setPhone] = useState("");
  const [address, setAddress] = useState("");
  const [studentRules, setStudentRules] = useState("");
  const [staffRules, setStaffRules] = useState("");
  const [parentFaq, setParentFaq] = useState("");
  // Letter grades on/off - only Non K-12 schools can turn them off (the
  // backend enforces this too); K-12 schools never see the switch.
  const [gradingEnabled, setGradingEnabled] = useState(true);
  const [logoFile, setLogoFile] = useState(null);
  const [logoPreview, setLogoPreview] = useState("");
  const [academicYearName, setAcademicYearName] = useState("");
  const [academicYearStart, setAcademicYearStart] = useState("");
  const [academicYearEnd, setAcademicYearEnd] = useState("");
  const [termName, setTermName] = useState("");
  const [termStart, setTermStart] = useState("");
  const [termEnd, setTermEnd] = useState("");
  const [pastTerms, setPastTerms] = useState([]);
  const [selectedPastTermId, setSelectedPastTermId] = useState("");
  const [pastTermSummary, setPastTermSummary] = useState(null);
  const [pastTermLoading, setPastTermLoading] = useState(false);
  // Director's own phone + its OTP confirmation - separate from `phone`
  // above, which is the SCHOOL's contact phone saved through the normal
  // settings PATCH. Changing a verified phone always has to go through
  // OTP, so this has its own send/verify flow instead of the form-wide save.
  const [directorPhoneInput, setDirectorPhoneInput] = useState("");
  const [phoneOtpStage, setPhoneOtpStage] = useState("idle"); // idle | code-sent
  const [phoneOtpCode, setPhoneOtpCode] = useState("");
  const [phoneOtpChallenge, setPhoneOtpChallenge] = useState("");
  const [phoneOtpExpiresIn, setPhoneOtpExpiresIn] = useState(0);
  const [phoneOtpDebugCode, setPhoneOtpDebugCode] = useState("");
  const [phoneOtpBusy, setPhoneOtpBusy] = useState(false);
  const [phoneOtpError, setPhoneOtpError] = useState("");
  const [phoneOtpMessage, setPhoneOtpMessage] = useState("");
  // Overrides the server's director.phone_verified_at the instant
  // verification succeeds, since nothing re-fetches /school/settings/ right
  // after - null until a successful verify sets it for this session.
  const [phoneJustVerifiedAt, setPhoneJustVerifiedAt] = useState(null);
  const phoneHighlightRef = useRef(null);
  const [isPhoneFieldPulsing, setIsPhoneFieldPulsing] = useState(false);
  const [pastTermError, setPastTermError] = useState("");
  const [activityCalendar, setActivityCalendar] = useState([]);
  const today = useMemo(() => new Date(), []);
  const todayDateValue = useMemo(() => today.toISOString().slice(0, 10), [today]);
  // K-12 schools run short, fixed-length terms - mirrors the backend cap in
  // school_settings (users/app_views.py) so the date picker itself won't
  // offer an out-of-range end date, not just reject it after the fact.
  const nonK12 = (school?.school_type || school?.schoolType || data?.school?.school_type || data?.school?.schoolType || "k12") === "non_k12";
  const termMaxEndDate = useMemo(() => addMonthsAndDays(termStart || todayDateValue, 3, 15), [termStart, todayDateValue]);
  const [calendarMonth, setCalendarMonth] = useState(String(today.getMonth() + 1));
  const [calendarYear, setCalendarYear] = useState(String(today.getFullYear()));
  const [activityDraft, setActivityDraft] = useState({
    title: "",
    activity_date: todayDateValue,
    end_date: "",
    description: "",
    color: "#2563EB",
    is_non_school_day: false,
  });
  const [activityToast, setActivityToast] = useState(null);
  const [pendingActivityRemoval, setPendingActivityRemoval] = useState(null);
  const [deleteAccountPromptOpen, setDeleteAccountPromptOpen] = useState(false);
  const [deleteAccountBusy, setDeleteAccountBusy] = useState(false);
  const [deleteAccountFeedback, setDeleteAccountFeedback] = useState("");
  // Login email change: password + emailed-OTP step-up, same shape as the
  // Finance settlement-account flow - the code is sent to the CURRENT
  // address so this can't be used to hijack the account via a new inbox.
  const [newLoginEmail, setNewLoginEmail] = useState("");
  const [loginEmailPassword, setLoginEmailPassword] = useState("");
  const [loginEmailOtpCode, setLoginEmailOtpCode] = useState("");
  const [loginEmailOtpChallenge, setLoginEmailOtpChallenge] = useState("");
  const [loginEmailOtpSending, setLoginEmailOtpSending] = useState(false);
  const [loginEmailOtpMessage, setLoginEmailOtpMessage] = useState("");
  const [loginEmailSaving, setLoginEmailSaving] = useState(false);
  const [loginEmailMessage, setLoginEmailMessage] = useState("");
  const [loginEmailError, setLoginEmailError] = useState("");
  const [isSaving, setIsSaving] = useState(false);
  const [feedback, setFeedback] = useState("");
  const [formError, setFormError] = useState("");

  useEffect(() => {
    setName(school.name || "");
    setMotto((current) => school.motto || school.tagline || current || "");
    setCountry(school.country || "NG");
    setSchoolState(school.state || "");
    setEmail(school.email || "");
    setPhone(school.phone || "");
    setAddress(school.address || "");
    setStudentRules((current) => school.student_rules || school.studentRules || current || "");
    setStaffRules((current) => school.staff_rules || school.staffRules || current || "");
    setParentFaq((current) => school.parent_faq || school.parentFaq || current || "");
    setGradingEnabled(school.grading_enabled !== false);
    setLogoPreview(school.logo || "");
    setLogoFile(null);
    setAcademicYearName(data?.academic_year?.name || "");
    setAcademicYearStart((data?.academic_year?.start_date || "").slice(0, 10));
    setAcademicYearEnd((data?.academic_year?.end_date || "").slice(0, 10));
    setTermName(data?.term?.name || "");
    setTermStart((data?.term?.start_date || "").slice(0, 10));
    setTermEnd((data?.term?.end_date || "").slice(0, 10));
  }, [
    data?.academic_year?.id, data?.academic_year?.name, data?.academic_year?.start_date, data?.academic_year?.end_date,
    data?.term?.id, data?.term?.name, data?.term?.start_date, data?.term?.end_date,
    school.address, school.email, school.grading_enabled, school.logo, school.motto, school.name, school.phone,
    school.staffRules, school.staff_rules, school.studentRules, school.student_rules, school.tagline,
    school.parent_faq, school.parentFaq,
  ]);

  useEffect(() => {
    setActivityCalendar(
      (data?.activity_calendar || []).map((item) => ({
        id: item.id || `activity-${Date.now()}-${Math.random()}`,
        month: String(item.month || new Date().getMonth() + 1),
        year: item.year ? String(item.year) : "",
        title: item.title || "",
        activity_date: (item.activity_date || "").slice(0, 10),
        end_date: (item.end_date || "").slice(0, 10),
        description: item.description || "",
        color: item.color || "#2563EB",
        is_non_school_day: Boolean(item.is_non_school_day),
      }))
    );
  }, [data?.activity_calendar]);

  useEffect(() => {
    if (!activityToast) {
      return undefined;
    }
    const timer = window.setTimeout(() => setActivityToast(null), 2800);
    return () => window.clearTimeout(timer);
  }, [activityToast]);

  const loadPastTermSummary = useCallback((termId) => {
    setPastTermLoading(true);
    setPastTermError("");
    const params = new URLSearchParams();
    if (termId) params.set("term_id", termId);
    requestJson(session, "GET", `/api/app/terms/past-summary/?${params.toString()}`)
      .then((result) => {
        setPastTerms(result?.past_terms || []);
        setPastTermSummary(result?.term ? result : null);
        setSelectedPastTermId(result?.term ? String(result.term.id) : "");
      })
      .catch((err) => setPastTermError(err.message || "Could not load past term overview."))
      .finally(() => setPastTermLoading(false));
  }, [session]);

  useEffect(() => {
    loadPastTermSummary();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [session]);

  const buildSettingsPayload = useCallback(
    (calendarItems = activityCalendar) => ({
      name: name.trim(),
      motto: motto.trim(),
      tagline: motto.trim(),
      country,
      state: schoolState.trim(),
      email: email.trim(),
      phone: phone.trim(),
      address: address.trim(),
      student_rules: studentRules.trim(),
      staff_rules: staffRules.trim(),
      parent_faq: parentFaq.trim(),
      ...(nonK12 ? { grading_enabled: gradingEnabled } : {}),
      logo: logoFile,
      academic_year_name: academicYearName.trim(),
      academic_year_start_date: academicYearStart,
      academic_year_end_date: academicYearEnd,
      term_name: termName.trim(),
      term_start_date: termStart,
      term_end_date: termEnd,
      activity_calendar: JSON.stringify(
        calendarItems
          .filter((item) => item.title.trim())
          .map((item) => ({
            month: Number(item.month || 0),
            year: item.year ? Number(item.year) : null,
            title: item.title.trim(),
            activity_date: item.activity_date || null,
            end_date: item.end_date || null,
            description: item.description.trim(),
            color: item.color || "#2563EB",
            is_non_school_day: Boolean(item.is_non_school_day),
          }))
      ),
    }),
    [
      academicYearEnd, academicYearName, academicYearStart, activityCalendar, address, country, email, gradingEnabled, logoFile, motto, name, nonK12, parentFaq, phone, schoolState, staffRules, studentRules, termEnd, termName, termStart,
    ]
  );

  const selectCalendarDate = (dateValue) => {
    if (!dateValue) {
      setActivityDraft((current) => ({ ...current, activity_date: "" }));
      return;
    }
    const nextDate = new Date(`${dateValue}T00:00:00`);
    setCalendarMonth(String(nextDate.getMonth() + 1));
    setCalendarYear(String(nextDate.getFullYear()));
    setActivityDraft((current) => ({ ...current, activity_date: dateValue }));
  };

  const addActivity = async () => {
    const title = activityDraft.title.trim();
    if (!title) {
      setFormError("Add the activity title before adding it to the calendar.");
      return;
    }
    if (activityDraft.activity_date && activityDraft.end_date && activityDraft.end_date < activityDraft.activity_date) {
      setFormError("Activity end date cannot be before the start date.");
      return;
    }
    const selectedDate = activityDraft.activity_date ? new Date(`${activityDraft.activity_date}T00:00:00`) : null;
    const month = selectedDate ? selectedDate.getMonth() + 1 : Number(calendarMonth || today.getMonth() + 1);
    const year = selectedDate ? selectedDate.getFullYear() : Number(calendarYear || today.getFullYear());
    const nextActivity = {
      id: `new-${Date.now()}`,
      month: String(month),
      year: String(year),
      title,
      activity_date: activityDraft.activity_date,
      end_date: activityDraft.end_date,
      description: activityDraft.description,
      color: activityDraft.color || "#2563EB",
      is_non_school_day: Boolean(activityDraft.is_non_school_day) && Boolean(activityDraft.activity_date),
    };
    const nextCalendar = [...activityCalendar, nextActivity];
    setIsSaving(true);
    setFeedback("");
    setFormError("");
    setActivityCalendar(nextCalendar);
    try {
      const result = await onSave(buildSettingsPayload(nextCalendar));
      setFeedback(result?.message || "School settings updated.");
      setActivityToast({ title, date: activityDraft.activity_date });
      setActivityDraft((current) => ({
        ...current,
        title: "",
        description: "",
        end_date: "",
      }));
    } catch (actionError) {
      setActivityCalendar(activityCalendar);
      setFormError(actionError.message || "Could not save activity.");
    } finally {
      setIsSaving(false);
    }
  };

  const displayActivityDate = (value) => {
    if (!value) {
      return "-";
    }
    try {
      return new Date(`${value}T00:00:00`).toLocaleDateString([], {
        day: "2-digit",
        month: "short",
        year: "numeric",
      });
    } catch {
      return String(value);
    }
  };

  const confirmRemoveActivity = async () => {
    if (!pendingActivityRemoval) {
      return;
    }
    const nextCalendar = activityCalendar.filter((item) => item.id !== pendingActivityRemoval.id);
    setIsSaving(true);
    setFeedback("");
    setFormError("");
    setActivityCalendar(nextCalendar);
    try {
      const result = await onSave(buildSettingsPayload(nextCalendar));
      setFeedback(result?.message || "Activity removed.");
      setPendingActivityRemoval(null);
    } catch (actionError) {
      setActivityCalendar(activityCalendar);
      setFormError(actionError.message || "Could not remove activity.");
    } finally {
      setIsSaving(false);
    }
  };

  const calendarDays = useMemo(() => {
    const month = Number(calendarMonth || today.getMonth() + 1);
    const year = Number(calendarYear || today.getFullYear());
    const firstDate = new Date(year, month - 1, 1);
    const daysInMonth = new Date(year, month, 0).getDate();
    const leadingDays = firstDate.getDay();
    const cells = [];
    for (let index = 0; index < leadingDays; index += 1) {
      cells.push(null);
    }
    for (let day = 1; day <= daysInMonth; day += 1) {
      const dateValue = `${year}-${String(month).padStart(2, "0")}-${String(day).padStart(2, "0")}`;
      cells.push({
        day,
        dateValue,
        activities: activityCalendar.filter((item) => {
          const itemMonth = Number(item.month || 0);
          const itemYear = Number(item.year || year);
          if (item.activity_date) {
            return item.activity_date === dateValue;
          }
          return day === 1 && itemMonth === month && itemYear === year;
        }),
      });
    }
    return cells;
  }, [activityCalendar, calendarMonth, calendarYear, today]);

  const handleSubmit = async (event) => {
    event.preventDefault();
    if (!canEdit) {
      return;
    }
    setFeedback("");
    setFormError("");
    const yearTouched = academicYearName.trim() || academicYearStart || academicYearEnd;
    if (yearTouched && !(academicYearName.trim() && academicYearStart && academicYearEnd)) {
      setFormError("Provide the academic year name, start date, and end date together to save it.");
      return;
    }
    const termTouched = termName.trim() || termStart || termEnd;
    if (termTouched && !(termName.trim() && termStart && termEnd)) {
      setFormError("Provide the term name, start date, and end date together to save it.");
      return;
    }
    if (termTouched && !nonK12 && termEnd > addMonthsAndDays(termStart, 3, 15)) {
      setFormError(`A term cannot be longer than 3 months and 15 days. For this start date, the latest allowed end date is ${addMonthsAndDays(termStart, 3, 15)}.`);
      return;
    }
    setIsSaving(true);
    try {
      const result = await onSave(buildSettingsPayload());
      setFeedback(result?.message || "School settings updated.");
    } catch (actionError) {
      setFormError(actionError.message || "Could not update settings.");
    } finally {
      setIsSaving(false);
    }
  };

  const handleLogoChange = (event) => {
    const file = event.target.files?.[0] || null;
    setLogoFile(file);
    setLogoPreview(file ? URL.createObjectURL(file) : school.logo || "");
  };

  const handleThemeSelect = (nextTheme) => {
    if (nextTheme !== "light" && nextTheme !== "dark") {
      return;
    }
    onThemeChange?.(nextTheme);
  };

  const accountDeletion = data?.account_deletion || {};
  const accountDeletionDate = accountDeletion.scheduled_for ? formatDate(accountDeletion.scheduled_for) : "";

  const requestAccountDeletion = async () => {
    setDeleteAccountBusy(true);
    setDeleteAccountFeedback("");
    setFormError("");
    try {
      const result = await onRequestAccountDeletion?.();
      setDeleteAccountFeedback(result?.message || "Account deletion requested.");
      setDeleteAccountPromptOpen(false);
    } catch (actionError) {
      setFormError(actionError.message || "Could not request account deletion.");
    } finally {
      setDeleteAccountBusy(false);
    }
  };

  const cancelAccountDeletion = async () => {
    setDeleteAccountBusy(true);
    setDeleteAccountFeedback("");
    setFormError("");
    try {
      const result = await onCancelAccountDeletion?.();
      setDeleteAccountFeedback(result?.message || "Account deletion request cancelled.");
    } catch (actionError) {
      setFormError(actionError.message || "Could not cancel account deletion request.");
    } finally {
      setDeleteAccountBusy(false);
    }
  };

  const handleRequestLoginEmailOtp = async () => {
    setLoginEmailOtpMessage("");
    setLoginEmailError("");
    setLoginEmailOtpSending(true);
    try {
      const result = await requestJson(session, "POST", "/api/auth/account/email/request-otp/");
      setLoginEmailOtpChallenge(result?.otp_challenge || "");
      setLoginEmailOtpMessage(result?.message || "Verification code sent to your current email.");
    } catch (actionError) {
      setLoginEmailError(actionError.message || "Could not send verification code.");
    } finally {
      setLoginEmailOtpSending(false);
    }
  };

  const handleChangeLoginEmailSubmit = async (event) => {
    event.preventDefault();
    setLoginEmailMessage("");
    setLoginEmailError("");
    setLoginEmailSaving(true);
    try {
      const result = await requestJson(session, "POST", "/api/auth/account/email/", {
        new_email: newLoginEmail.trim(),
        current_password: loginEmailPassword,
        otp_code: loginEmailOtpCode,
        otp_challenge: loginEmailOtpChallenge,
      });
      setLoginEmailMessage(result?.message || "Your login email has been updated.");
      setNewLoginEmail("");
      setLoginEmailPassword("");
      setLoginEmailOtpCode("");
      setLoginEmailOtpChallenge("");
      setLoginEmailOtpMessage("");
    } catch (actionError) {
      setLoginEmailError(actionError.message || "Could not update your login email.");
    } finally {
      setLoginEmailSaving(false);
    }
  };

  return (
    <section className="screen-grid">
      <div className="screen-hero">
        <h2>Settings</h2>
        <p>Update school profile and contact details.</p>
        <span className="role-chip">{userRoleLabel(user)}</span>
      </div>

      <ScreenState loading={loading && !data} error={error} onRetry={onRetry} />

      {data ? (
        <>
        <BranchesSettingsPanel session={session} role={user?.role} schoolName={school?.name} />
        <article className="app-panel">
          <div className="theme-switcher">
            <p className="field-note">Interface Theme</p>
            <div className="segmented-control">
              <button
                type="button"
className={themePreference === "light" ? "active" : ""}
onClick={() => handleThemeSelect("light")}
              >
                Light
              </button>
                                    <button
                        type="button"
                        className={themePreference === "dark" ? "active" : ""}
                onClick={() => handleThemeSelect("dark")}
              >
                Dark
                      </button>
                    </div>
                    </div>

          <form className="panel-form" onSubmit={handleSubmit}>
            <div className="panel-form-grid">
              <div className="settings-logo-field full">
                <div className="settings-logo-preview">
                  {logoPreview ? <img src={logoPreview} alt={`${name || "School"} logo`} /> : <span>{resolveSchoolBrand({ name }).initials}</span>}
                </div>
                <label className="panel-field">
                  School Logo
                  <input type="file" accept="image/*" onChange={handleLogoChange} disabled={!canEdit || isSaving} />
                </label>
              </div>
              <label className="panel-field">
                School Name
                <input value={name} onChange={(event) => setName(event.target.value)} disabled={!canEdit || isSaving} />
              </label>
              <label className="panel-field">
                School Code
                <input value={school.school_code || ""} disabled />
              </label>
              <label className="panel-field full">
                School Motto / Tagline
                <input value={motto} onChange={(event) => setMotto(event.target.value)} placeholder="e.g., Knowledge and Character" disabled={!canEdit || isSaving} />
              </label>
              <label className="panel-field">
                Country
                <select value={country} onChange={(event) => setCountry(event.target.value)} disabled={!canEdit || isSaving || countries.length === 0}>
                  {countries.length === 0 ? (
                    <option value={country}>{country || "Loading..."}</option>
                  ) : (
                    countries.map((c) => (
                      <option key={c.code} value={c.code}>
                        {c.flag} {c.name}
                      </option>
                    ))
                  )}
                </select>
              </label>
              <label className="panel-field">
                State / Province
                <input value={schoolState} onChange={(event) => setSchoolState(event.target.value)} placeholder="e.g., Lagos State" disabled={!canEdit || isSaving} />
              </label>
              <label className="panel-field">
                School Email
                <input
                  type="email"
                  value={email}
                  onChange={(event) => setEmail(event.target.value)}
                  placeholder="info@yourschool.edu"
                  disabled={!canEdit || isSaving}
                />
              </label>
              <label className="panel-field">
                Phone
                <PhoneCountryInput
                  countries={countries}
                  value={phone}
                  onChange={setPhone}
                  defaultCountryCode={country || "NG"}
                  disabled={!canEdit || isSaving}
                  placeholder="School phone number"
                />
              </label>
              <p className="field-note panel-form-note">
                The school email and phone are printed on report cards, transcripts, testimonials, invoices, payslips, receipts and ID cards. Leave the email empty to hide it.
              </p>
                        <label className="panel-field full">
                          Address
                          <textarea value={address} onChange={(event) => setAddress(event.target.value)} disabled={!canEdit || isSaving} />
                        </label>
                        <label className="panel-field full">
                          Student Rules & Regulations
                          <textarea
                            value={studentRules}
                            onChange={(event) => setStudentRules(event.target.value)}
                            placeholder="Write the rules and regulations students must follow."
                            rows="6"
                            disabled={!canEdit || isSaving}
                          />
                        </label>
                        <label className="panel-field full">
                          Staff Rules & Regulations
                          <textarea
                            value={staffRules}
                            onChange={(event) => setStaffRules(event.target.value)}
                            placeholder="Write the rules and regulations staff must follow."
                            rows="6"
                            disabled={!canEdit || isSaving}
                          />
                        </label>
                        <label className="panel-field full">
                          Parent WhatsApp Assistant: school information
                          <textarea
                            value={parentFaq}
                            onChange={(event) => setParentFaq(event.target.value)}
                            placeholder="Facts the assistant may use to answer parents, for example: School closes at 2pm on Fridays and 3pm on other days. Resumption date. Uniform and school bus details. Anything it should tell parents."
                            rows="6"
                            maxLength={3000}
                            disabled={!canEdit || isSaving}
                          />
                          <small className="field-note">
                            When a parent messages the school's WhatsApp number with a question, the assistant answers only from this text, your school's contacts and address. It never sees a child's fees, attendance or results.
                          </small>
                        </label>
                        {nonK12 ? (
                          <label className="panel-field full checkbox-field">
                            <input
                              type="checkbox"
                              checked={gradingEnabled}
                              onChange={(event) => setGradingEnabled(event.target.checked)}
                              disabled={!canEdit || isSaving}
                            />
                            <span>
                              Use the grading system (letter grades, remarks and GPA)
                              <small className="field-note">
                                Turn this off if your school only records scores. Results then show scores only, and the Grading System tab is hidden. Save settings to apply.
                              </small>
                            </span>
                          </label>
                        ) : null}
                        <label className="panel-field">
                          Academic Year
                          <input value={academicYearName} onChange={(event) => setAcademicYearName(event.target.value)} placeholder="2026/2027" disabled={!canEdit || isSaving} />
                        </label>
                        <label className="panel-field">
                          Academic Year Start
                          <input type="date" value={academicYearStart} onChange={(event) => setAcademicYearStart(event.target.value)} disabled={!canEdit || isSaving} />
                        </label>
                        <label className="panel-field">
                          Academic Year End
                          <input type="date" value={academicYearEnd} onChange={(event) => setAcademicYearEnd(event.target.value)} disabled={!canEdit || isSaving} />
                        </label>
                        <label className="panel-field">
                          Active Term
                          <input value={termName} onChange={(event) => setTermName(event.target.value)} placeholder="First Term" disabled={!canEdit || isSaving} />
                        </label>
                        <label className="panel-field">
                          Term Start
                          <input type="date" value={termStart} onChange={(event) => setTermStart(event.target.value)} disabled={!canEdit || isSaving} />
                        </label>
                        <label className="panel-field">
                          Term End
                          <input
                            type="date"
                            value={termEnd}
                            max={nonK12 ? undefined : termMaxEndDate}
                            onChange={(event) => setTermEnd(event.target.value)}
                            disabled={!canEdit || isSaving}
                          />
                          {!nonK12 ? (
                            <small className="field-note">
                              K-12 terms run at most 3 months and 15 days - latest end date for this start is {termMaxEndDate}.
                            </small>
                          ) : null}
                        </label>
                      </div>

                      <div className="app-panel settings-last-term-overview">
                        <div className="panel-head">
                          <div>
                            <h3>Last Term Overview</h3>
                            <small>Check a previous term's numbers any time, not just right when it ends.</small>
                          </div>
                          {pastTerms.length ? (
                            <select
                              value={selectedPastTermId}
                              onChange={(event) => { setSelectedPastTermId(event.target.value); loadPastTermSummary(event.target.value); }}
                            >
                              {pastTerms.map((item) => (
                                <option key={item.id} value={item.id}>{item.name}</option>
                              ))}
                            </select>
                          ) : null}
                        </div>
                        {pastTermLoading ? (
                          <p className="panel-empty">Loading...</p>
                        ) : pastTermError ? (
                          <p className="form-feedback error">{pastTermError}</p>
                        ) : pastTermSummary?.summary ? (
                          <div className="metric-grid">
                            <MetricCard label="Students" value={pastTermSummary.summary.student_count} />
                            <MetricCard label="Results Published" value={pastTermSummary.summary.results_published} />
                            <MetricCard
                              label="Attendance"
                              value={pastTermSummary.summary.attendance_percentage != null ? `${pastTermSummary.summary.attendance_percentage}%` : "—"}
                            />
                            <MetricCard label="Fees Collected" value={`${NAIRA_SYMBOL}${Number(pastTermSummary.summary.fees_collected || 0).toLocaleString()}`} />
                          </div>
                        ) : (
                          <p className="panel-empty">No past terms yet - once a term ends, its overview appears here.</p>
                        )}
                      </div>

                      <div className="settings-activity-calendar">
                        <div className="panel-head">
                          <div>
                            <h3>Activities Calendar</h3>
                            <small>Select a date or month, add the title, then save settings when the calendar looks right.</small>
                          </div>
                        </div>
                        <div className="activity-calendar-workspace">
                          <section className="activity-calendar-board">
                            <div className="activity-calendar-toolbar">
                              <label className="panel-field">
                                Month
                                <select value={calendarMonth} onChange={(event) => setCalendarMonth(event.target.value)} disabled={!canEdit || isSaving}>
                                  {ACTIVITY_MONTHS.map((month, index) => (
                                    <option key={month} value={index + 1}>{month}</option>
                                  ))}
                                </select>
                              </label>
                              <label className="panel-field">
                                Year
                                <input type="number" min="1900" max="2200" value={calendarYear} onChange={(event) => setCalendarYear(event.target.value)} disabled={!canEdit || isSaving} />
                              </label>
                            </div>
                            <div className="activity-calendar-weekdays" aria-hidden="true">
                              {["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"].map((day) => <span key={day}>{day}</span>)}
                            </div>
                            <div className="activity-calendar-grid">
                              {calendarDays.map((day, index) => (
                                day ? (
                                  <button
                                    key={day.dateValue}
                                    type="button"
                                    className={`activity-calendar-day ${activityDraft.activity_date === day.dateValue ? "selected" : ""} ${day.activities.length ? "has-events" : ""}`}
                                    onClick={() => selectCalendarDate(day.dateValue)}
                                    disabled={!canEdit || isSaving}
                                  >
                                    <span>{day.day}</span>
                                    {day.activities.slice(0, 2).map((item) => (
                                      <small key={item.id} style={{ borderLeftColor: item.color || "#2563EB" }}>{item.title}</small>
                                    ))}
                                    {day.activities.length > 2 ? <em>+{day.activities.length - 2} more</em> : null}
                                  </button>
                                ) : (
                                  <span key={`blank-${index}`} className="activity-calendar-day blank" />
                                )
                              ))}
                            </div>
                          </section>
                          <section className="activity-calendar-composer">
                            <h4>Create activity</h4>
                            <label className="panel-field">
                              Activity Date
                              <input type="date" value={activityDraft.activity_date} onChange={(event) => selectCalendarDate(event.target.value)} disabled={!canEdit || isSaving} />
                            </label>
                            <label className="panel-field">
                              End Date
                              <input type="date" value={activityDraft.end_date} onChange={(event) => setActivityDraft((current) => ({ ...current, end_date: event.target.value }))} disabled={!canEdit || isSaving} />
                            </label>
                            <label className="panel-field">
                              Activity Title
                              <input value={activityDraft.title} onChange={(event) => setActivityDraft((current) => ({ ...current, title: event.target.value }))} placeholder="Inter-house sports, matriculation, excursion..." disabled={!canEdit || isSaving} />
                            </label>
                            <label className="panel-field">
                              Details
                              <textarea value={activityDraft.description} onChange={(event) => setActivityDraft((current) => ({ ...current, description: event.target.value }))} rows="3" disabled={!canEdit || isSaving} />
                            </label>
                            <label className="panel-field">
                              Color
                              <input type="color" value={activityDraft.color} onChange={(event) => setActivityDraft((current) => ({ ...current, color: event.target.value }))} disabled={!canEdit || isSaving} />
                            </label>
                            <label className="panel-field" style={{ flexDirection: "row", alignItems: "center", gap: 8 }}>
                              <input
                                type="checkbox"
                                checked={Boolean(activityDraft.is_non_school_day)}
                                onChange={(event) => setActivityDraft((current) => ({ ...current, is_non_school_day: event.target.checked }))}
                                disabled={!canEdit || isSaving || !activityDraft.activity_date}
                                style={{ width: "auto" }}
                              />
                              Exclude from attendance % (school closed this day)
                            </label>
                            <button type="button" className="table-action activity-calendar-add" onClick={addActivity} disabled={!canEdit || isSaving}>
                              {isSaving ? <><Spinner size={12} /> Adding...</> : "Add Activity"}
                            </button>
                          </section>
                        </div>
                        {activityCalendar.length ? (
                          <div className="activity-calendar-list">
                            {activityCalendar.map((activity) => (
                              <div key={activity.id} className="activity-calendar-row">
                                <div className="activity-row-accent" style={{ background: activity.color || "#2563EB" }} aria-hidden="true" />
                                <div className="activity-row-main">
                                  <h4>{activity.title}</h4>
                                  <p>{activity.description || "No details added."}</p>
                                  <div className="activity-row-dates">
                                    <span>Start: {displayActivityDate(activity.activity_date)}</span>
                                    <span>End: {displayActivityDate(activity.end_date)}</span>
                                  </div>
                                </div>
                                <div className="activity-row-actions">
                                  <button type="button" className="table-action danger" onClick={() => setPendingActivityRemoval(activity)} disabled={!canEdit || isSaving}>
                                    Remove
                                  </button>
                                </div>
                              </div>
                            ))}
                          </div>
                        ) : (
                          <p className="panel-empty">No monthly activities have been added yet.</p>
                        )}
                      </div>
                      {activityToast ? (
                        <div className="activity-add-toast" role="status" aria-live="polite">
                          <div className="activity-add-mark" aria-hidden="true"></div>
                          <div>
                            <strong>Activity added</strong>
                            <span>{activityToast.title}{activityToast.date ? ` - ${activityToast.date}` : ""}</span>
                          </div>
                        </div>
                      ) : null}
                      {pendingActivityRemoval ? (
                        <div className="activity-remove-dialog" role="dialog" aria-modal="true" aria-labelledby="activity-remove-title">
                          <article className="activity-remove-card">
                            <p className="activity-remove-kicker">Remove activity</p>
                            <h3 id="activity-remove-title">Remove {pendingActivityRemoval.title}?</h3>
                            <p>This will remove it from the school activities calendar and save the change immediately.</p>
                            <div className="activity-remove-summary">
                              <strong>{pendingActivityRemoval.title}</strong>
                              <span>
                                {displayActivityDate(pendingActivityRemoval.activity_date)} - {displayActivityDate(pendingActivityRemoval.end_date)}
                              </span>
                            </div>
                            <div className="activity-remove-actions">
                              <button type="button" className="table-action" onClick={() => setPendingActivityRemoval(null)} disabled={isSaving}>
                                Cancel
                              </button>
                              <button type="button" className="table-action danger" onClick={confirmRemoveActivity} disabled={isSaving}>
                                {isSaving ? <><Spinner size={12} /> Removing...</> : "Remove activity"}
                              </button>
                            </div>
                          </article>
                        </div>
                      ) : null}
                    {formError ? <p className="form-feedback error">{formError}</p> : null}
            {feedback ? <p className="form-feedback success">{feedback}</p> : null}
            <div className="panel-form-actions">
              <button type="submit" disabled={!canEdit || isSaving}>
                {isSaving ? <><Spinner /> Saving...</> : "Save Settings"}
              </button>
                  </div>
                </form>
          </article>
          <article className="app-panel">
            <div className="panel-head">
              <h3>Login Email</h3>
              <small>The email you sign in with - separate from the School Email above, which is just contact info.</small>
            </div>
            <p className="field-note">Currently signed in as {user?.email}.</p>
            {loginEmailMessage ? <p className="form-feedback success">{loginEmailMessage}</p> : null}
            {loginEmailError ? <p className="form-feedback error">{loginEmailError}</p> : null}
            <form className="panel-form" onSubmit={handleChangeLoginEmailSubmit}>
              <div className="panel-form-grid">
                <label className="panel-field full">
                  New login email
                  <input
                    type="email"
                    value={newLoginEmail}
                    onChange={(event) => setNewLoginEmail(event.target.value)}
                    placeholder="you@yourschool.edu"
                    autoComplete="off"
                    required
                  />
                </label>
              </div>
              {newLoginEmail.trim() ? (
                <div className="panel-form-grid subaccount-step-up">
                  <p className="panel-form-note">
                    Changing your login email needs your password and a one-time code sent to your current email.
                  </p>
                  <label className="panel-field">
                    Your password
                    <input
                      type="password"
                      value={loginEmailPassword}
                      onChange={(event) => setLoginEmailPassword(event.target.value)}
                      placeholder="Current password"
                      autoComplete="current-password"
                      required
                    />
                  </label>
                  <label className="panel-field">
                    Verification code
                    <div className="panel-field-inline">
                      <input
                        value={loginEmailOtpCode}
                        onChange={(event) => setLoginEmailOtpCode(event.target.value.replace(/\D/g, "").slice(0, 6))}
                        placeholder="6-digit code"
                        inputMode="numeric"
                        maxLength={6}
                        required
                      />
                      <button
                        type="button"
                        className="btn-secondary"
                        onClick={handleRequestLoginEmailOtp}
                        disabled={loginEmailOtpSending || isSaving}
                      >
                        {loginEmailOtpSending ? <Spinner size={12} /> : loginEmailOtpChallenge ? "Resend code" : "Send code"}
                      </button>
                    </div>
                    {loginEmailOtpMessage ? <small className="field-note">{loginEmailOtpMessage}</small> : null}
                  </label>
                </div>
              ) : null}
              <div className="panel-form-actions">
                <button type="submit" disabled={!newLoginEmail.trim() || !loginEmailOtpChallenge || loginEmailSaving}>
                  {loginEmailSaving ? <><Spinner size={12} /> Updating...</> : "Update login email"}
                </button>
              </div>
            </form>
          </article>
          <article className="app-panel danger-zone-panel">
            <div className="panel-head">
              <h3>Delete Account</h3>
              <small>
                {accountDeletion.requested
                  ? `Deletion is scheduled for ${accountDeletionDate || "within 30 days"}.`
                  : "Request permanent account deletion with a 30-day cancellation window."}
              </small>
            </div>
            <p className="field-note">
              Your account will be permanently deleted within 30 days after the request. You can cancel the request before then.
            </p>
            {deleteAccountFeedback ? <p className="form-feedback success">{deleteAccountFeedback}</p> : null}
            <div className="panel-form-actions">
              {accountDeletion.requested ? (
                <button type="button" className="table-action" onClick={cancelAccountDeletion} disabled={deleteAccountBusy || !onCancelAccountDeletion}>
                  {deleteAccountBusy ? <><Spinner size={12} /> Cancelling...</> : "Cancel delete request"}
                </button>
              ) : (
                <button type="button" className="table-action danger" onClick={() => setDeleteAccountPromptOpen(true)} disabled={deleteAccountBusy || !onRequestAccountDeletion}>
                  Request account deletion
                </button>
              )}
            </div>
          </article>
          {deleteAccountPromptOpen ? (
            <div className="student-delete-dialog" role="dialog" aria-modal="true" aria-labelledby="delete-account-title">
              <article className="student-delete-card">
                <div className="student-delete-icon" aria-hidden="true">!</div>
                <p className="student-delete-kicker">Delete account</p>
                <h3 id="delete-account-title">Request account deletion?</h3>
                <p>
                  This account will be permanently deleted within 30 days. You can still cancel this request before the deletion is completed.
                </p>
                <div className="student-delete-actions">
                  <button type="button" className="table-action" onClick={() => setDeleteAccountPromptOpen(false)} disabled={deleteAccountBusy}>
                    Keep account
                  </button>
                  <button type="button" className="table-action danger student-delete-confirm" onClick={requestAccountDeletion} disabled={deleteAccountBusy}>
                    {deleteAccountBusy ? <><Spinner size={12} /> Requesting...</> : "Request deletion"}
                  </button>
                </div>
              </article>
            </div>
          ) : null}
          </>
              ) : null}
    </section>
  );
}

function AdminParentsScreen({ data, school, loading, error, onRetry, onUpdate, onDelete, session, countries = [], defaultCountryCode = "NG" }) {
  const parents = data?.parents || [];
  const groupLabels = academicGroupLabels(data?.school, school);
  const [searchTerm, setSearchTerm] = useState("");
  const [selectedParentId, setSelectedParentId] = useState("");
  const [selectedParentUserId, setSelectedParentUserId] = useState("");
  const [editForm, setEditForm] = useState({
    first_name: "",
    middle_name: "",
    last_name: "",
    email: "",
    phone: "",
    occupation: "",
    company: "",
    preferred_contact: "email",
    is_active: true,
  });
  const [isUpdating, setIsUpdating] = useState(false);
  const [editError, setEditError] = useState("");
  const [editSuccess, setEditSuccess] = useState("");
  const [pendingDeleteParent, setPendingDeleteParent] = useState(null);
  const [deletingParentId, setDeletingParentId] = useState("");
  const [deleteSuccess, setDeleteSuccess] = useState("");

  // Virtual account assignment state
  const [vaTab, setVaTab] = useState("profile");
  const [vaForm, setVaForm] = useState({ account_number: "", bank_name: "", account_name: "", provider: "paystack", paystack_reference: "", is_active: true, notes: "" });
  const [vaLoading, setVaLoading] = useState(false);
  const [vaSaving, setVaSaving] = useState(false);
  const [vaError, setVaError] = useState("");
  const [vaSuccess, setVaSuccess] = useState("");
  const [vaExisting, setVaExisting] = useState(null);
  const [vaProvisioning, setVaProvisioning] = useState(false);

  // Fee reminder state
  const [sendingReminder, setSendingReminder] = useState("");
  const [reminderFeedback, setReminderFeedback] = useState("");

  const buildEditForm = (parent) => ({
    first_name: parent?.first_name || "",
    middle_name: parent?.middle_name || "",
    last_name: parent?.last_name || "",
    email: parent?.email || "",
    phone: parent?.phone || "",
    occupation: parent?.occupation || "",
    company: parent?.company || "",
    preferred_contact: parent?.preferred_contact || "email",
    is_active: Boolean(parent?.is_active),
  });

  const filteredParents = useMemo(() => {
    const query = searchTerm.trim().toLowerCase();
    if (!query) {
      return parents;
    }
    return parents.filter((item) => {
      const childrenText = (item.children || []).map((child) => `${child.name} ${child.student_id}`).join(" ");
      const haystack = [item.name, item.email, item.phone, childrenText].filter(Boolean).join(" ").toLowerCase();
      return haystack.includes(query);
    });
  }, [parents, searchTerm]);

  const loadVirtualAccount = async (parentId) => {
    setVaLoading(true);
    setVaError("");
    setVaExisting(null);
    try {
      const result = await requestJson(session, "GET", `/api/finance/admin/virtual-accounts/${parentId}/`);
      if (result?.virtual_account) {
        setVaExisting(result.virtual_account);
        setVaForm({
          account_number: result.virtual_account.account_number || "",
          bank_name: result.virtual_account.bank_name || "",
          account_name: result.virtual_account.account_name || "",
          provider: result.virtual_account.provider || "paystack",
          paystack_reference: result.virtual_account.paystack_reference || "",
          is_active: result.virtual_account.is_active !== false,
          notes: result.virtual_account.notes || "",
        });
      } else {
        setVaForm({ account_number: "", bank_name: "", account_name: "", provider: "paystack", paystack_reference: "", is_active: true, notes: "" });
      }
    } catch (err) {
      setVaError(err.message || "Could not load virtual account.");
    } finally {
      setVaLoading(false);
    }
  };

  const handleSaveVirtualAccount = async (event) => {
    event.preventDefault();
    if (!selectedParentUserId) return;
    setVaSaving(true);
    setVaError("");
    setVaSuccess("");
    try {
      const result = await requestJson(session, "POST", `/api/finance/admin/virtual-accounts/${selectedParentUserId}/`, {
        account_number: vaForm.account_number.trim(),
        bank_name: vaForm.bank_name.trim(),
        account_name: vaForm.account_name.trim(),
        provider: vaForm.provider,
        paystack_reference: vaForm.paystack_reference.trim(),
        is_active: vaForm.is_active,
        notes: vaForm.notes.trim(),
      });
      if (result?.virtual_account) {
        setVaExisting(result.virtual_account);
      }
      setVaSuccess(result?.message || "Virtual account saved.");
    } catch (err) {
      setVaError(err.message || "Could not save virtual account.");
    } finally {
      setVaSaving(false);
    }
  };

  const handleProvisionPaystackAccount = async () => {
    if (!selectedParentUserId) return;
    setVaProvisioning(true);
    setVaError("");
    setVaSuccess("");
    try {
      const result = await requestJson(session, "POST", `/api/finance/admin/virtual-accounts/${selectedParentUserId}/provision/`);
      if (result?.virtual_account) {
        setVaExisting(result.virtual_account);
        setVaForm({
          account_number: result.virtual_account.account_number || "",
          bank_name: result.virtual_account.bank_name || "",
          account_name: result.virtual_account.account_name || "",
          provider: result.virtual_account.provider || "paystack",
          paystack_reference: result.virtual_account.paystack_reference || "",
          is_active: result.virtual_account.is_active !== false,
          notes: result.virtual_account.notes || "",
        });
      }
      setVaSuccess(result?.message || "Virtual account provisioned.");
    } catch (err) {
      setVaError(err.message || "Could not provision virtual account.");
    } finally {
      setVaProvisioning(false);
    }
  };

  const handleSendReminder = async (parentUserId) => {
    setSendingReminder(parentUserId);
    setReminderFeedback("");
    try {
      const result = await requestJson(session, "POST", `/api/finance/admin/virtual-accounts/${parentUserId}/remind/`);
      setReminderFeedback(result?.success ? `Reminder sent.` : result?.message || "Could not send.");
    } catch (err) {
      setReminderFeedback(err.message || "Could not send reminder.");
    } finally {
      setSendingReminder("");
      setTimeout(() => setReminderFeedback(""), 4000);
    }
  };

  const handleStartEdit = (parent) => {
    setSelectedParentId(parent.id);
    setSelectedParentUserId(parent.user_id);
    setEditForm(buildEditForm(parent));
    setEditError("");
    setEditSuccess("");
    setVaTab("profile");
    setVaError("");
    setVaSuccess("");
    loadVirtualAccount(parent.user_id);
  };

  const handleUpdateSubmit = async (event) => {
    event.preventDefault();
    if (!selectedParentId || !onUpdate) {
      return;
    }
    setEditError("");
    setEditSuccess("");
    setIsUpdating(true);
    try {
      const result = await onUpdate(selectedParentId, {
        first_name: editForm.first_name.trim(),
        middle_name: editForm.middle_name.trim(),
        last_name: editForm.last_name.trim(),
        email: editForm.email.trim(),
        phone: editForm.phone.trim(),
        occupation: editForm.occupation.trim(),
        company: editForm.company.trim(),
        preferred_contact: editForm.preferred_contact,
        is_active: editForm.is_active,
      });
      if (result?.parent) {
        setEditForm(buildEditForm(result.parent));
      }
      setEditSuccess(result?.message || "Parent updated.");
    } catch (actionError) {
      setEditError(actionError.message || "Could not update parent.");
    } finally {
      setIsUpdating(false);
    }
  };

  const confirmDeleteParent = async () => {
    const parent = pendingDeleteParent;
    if (!parent?.id || !onDelete) {
      return;
    }
    setDeletingParentId(parent.id);
    setEditError("");
    try {
      const result = await onDelete(parent.id);
      if (selectedParentId === parent.id) {
        setSelectedParentId("");
      }
      setPendingDeleteParent(null);
      setDeleteSuccess(result?.message || `${parent.name || "Parent"} deleted.`);
    } catch (deleteError) {
      setEditError(deleteError.message || "Could not delete parent.");
    } finally {
      setDeletingParentId("");
    }
  };

  useEffect(() => {
    if (!deleteSuccess) {
      return undefined;
    }
    const timer = window.setTimeout(() => setDeleteSuccess(""), 2600);
    return () => window.clearTimeout(timer);
  }, [deleteSuccess]);

  useEffect(() => {
    if (!selectedParentId) {
      return;
    }
    if (!parents.find((item) => item.id === selectedParentId)) {
      setSelectedParentId("");
      setSelectedParentUserId("");
    }
  }, [parents, selectedParentId]);

  return (
    <section className="screen-grid">
      <div className="screen-hero">
        <h2>Parent Directory</h2>
        <p>Review, edit, and remove guardian records linked from student profiles.</p>
      </div>
      <ScreenState loading={loading && !data} error={error} onRetry={onRetry} />

      {data ? (
        <>
          <div className="metric-grid">
            <MetricCard label="Total Parents" value={data.summary?.total_parents || 0} helper="Parent profiles in this school" />
            <MetricCard label="Linked Parents" value={data.summary?.linked_parents || 0} helper="Attached to student records" />
            <MetricCard label="Without Children" value={data.summary?.without_children || 0} helper="No linked student yet" />
          </div>

          <ParentDirectoryTable
            parents={filteredParents}
            groupLabels={groupLabels}
            searchTerm={searchTerm}
            onSearchChange={setSearchTerm}
            emptyMessage={searchTerm ? "No parents match your filter." : "No parents found yet. Creating a student with a guardian phone will add one here."}
            actionsColumn={(parent) => (
              <div className="table-actions-inline">
                <button type="button" className="table-action" onClick={() => handleStartEdit(parent)}>Edit</button>
                <button
                  type="button"
                  className="table-action"
                  title="Send WhatsApp/SMS fee reminder"
                  onClick={() => handleSendReminder(parent.user_id)}
                  disabled={sendingReminder === parent.user_id || !parent.phone}
                >
                  {sendingReminder === parent.user_id ? <><Spinner size={12} /> Sending...</> : "Remind"}
                </button>
                <button type="button" className="table-action danger" onClick={() => setPendingDeleteParent(parent)} disabled={deletingParentId === parent.id}>
                  {deletingParentId === parent.id ? <><Spinner size={12} /> Deleting...</> : "Delete"}
                </button>
              </div>
            )}
          />

          {reminderFeedback ? (
            <div className="student-delete-success" role="status" aria-live="polite">
              <div className="student-delete-success-mark" aria-hidden="true"></div>
              <div>
                <strong>Fee Reminder</strong>
                <span>{reminderFeedback}</span>
              </div>
            </div>
          ) : null}

          {deleteSuccess ? (
            <div className="student-delete-success" role="status" aria-live="polite">
              <div className="student-delete-success-mark" aria-hidden="true"></div>
              <div>
                <strong>Parent deleted</strong>
                <span>{deleteSuccess}</span>
              </div>
            </div>
          ) : null}

          {pendingDeleteParent ? (
            <div className="student-delete-dialog" role="dialog" aria-modal="true" aria-labelledby="parent-delete-title">
              <article className="student-delete-card">
                <div className="student-delete-icon" aria-hidden="true">!</div>
                <p className="student-delete-kicker">Delete parent</p>
                <h3 id="parent-delete-title">Delete {pendingDeleteParent.name || "this parent"}?</h3>
                <p>This removes the parent login/profile from the directory. Student records will remain in place.</p>
                <div className="student-delete-summary">
                  <strong>{pendingDeleteParent.name || "Parent record"}</strong>
                  <span>{pendingDeleteParent.phone || pendingDeleteParent.email || "Contact profile"}</span>
                </div>
                <div className="student-delete-actions">
                  <button type="button" className="table-action" onClick={() => setPendingDeleteParent(null)} disabled={deletingParentId === pendingDeleteParent.id}>Cancel</button>
                  <button type="button" className="table-action danger student-delete-confirm" onClick={confirmDeleteParent} disabled={deletingParentId === pendingDeleteParent.id}>
                    {deletingParentId === pendingDeleteParent.id ? <><Spinner size={12} /> Deleting...</> : "Delete parent"}
                  </button>
                </div>
              </article>
            </div>
          ) : null}

          {selectedParentId ? (
            <div className="modal-overlay" role="dialog" aria-modal="true" aria-labelledby="edit-parent-title" onClick={(e) => { if (e.target === e.currentTarget && !isUpdating && !vaSaving) setSelectedParentId(""); }}>
            <article className="app-panel edit-modal-card">
              <div className="edit-modal-head">
                <div>
                  <h3 id="edit-parent-title">Edit Parent</h3>
                  <p>Update contact, profile and virtual account</p>
                </div>
                <button type="button" className="edit-modal-close" onClick={() => setSelectedParentId("")} disabled={isUpdating || vaSaving} aria-label="Close"><X size={16} /></button>
              </div>

              {/* Tab switcher */}
              <div className="pill-stack" style={{ marginBottom: "1rem" }}>
                <button
                  type="button"
                  className={`pill${vaTab === "profile" ? " active" : ""}`}
                  style={{ cursor: "pointer", fontWeight: vaTab === "profile" ? "700" : "400" }}
                  onClick={() => setVaTab("profile")}
                >
                  Profile
                </button>
                <button
                  type="button"
                  className={`pill${vaTab === "virtual-account" ? " active" : ""}`}
                  style={{ cursor: "pointer", fontWeight: vaTab === "virtual-account" ? "700" : "400" }}
                  onClick={() => setVaTab("virtual-account")}
                >
                  Virtual Account {vaExisting ? "✓" : ""}
                </button>
              </div>

              {/* Profile tab */}
              {vaTab === "profile" ? (
                <form className="panel-form" onSubmit={handleUpdateSubmit}>
                  <div className="panel-form-grid">
                    <label className="panel-field">First Name<input value={editForm.first_name} onChange={(event) => setEditForm((prev) => ({ ...prev, first_name: event.target.value }))} required /></label>
                    <label className="panel-field">Middle Name<input value={editForm.middle_name} onChange={(event) => setEditForm((prev) => ({ ...prev, middle_name: event.target.value }))} placeholder="Optional" /></label>
                    <label className="panel-field">Surname<input value={editForm.last_name} onChange={(event) => setEditForm((prev) => ({ ...prev, last_name: event.target.value }))} /></label>
                    <label className="panel-field">Email<input type="email" value={editForm.email} onChange={(event) => setEditForm((prev) => ({ ...prev, email: event.target.value }))} required /></label>
                    <label className="panel-field">Phone<PhoneCountryInput countries={countries} value={editForm.phone} onChange={(val) => setEditForm((prev) => ({ ...prev, phone: val }))} defaultCountryCode={defaultCountryCode} /></label>
                    <label className="panel-field">Occupation<input value={editForm.occupation} onChange={(event) => setEditForm((prev) => ({ ...prev, occupation: event.target.value }))} /></label>
                    <label className="panel-field">Company<input value={editForm.company} onChange={(event) => setEditForm((prev) => ({ ...prev, company: event.target.value }))} /></label>
                    <label className="panel-field">
                      Preferred Contact
                      <select value={editForm.preferred_contact} onChange={(event) => setEditForm((prev) => ({ ...prev, preferred_contact: event.target.value }))}>
                        <option value="email">Email</option>
                        <option value="sms">SMS</option>
                        <option value="push">Push Notification</option>
                        <option value="whatsapp">WhatsApp</option>
                      </select>
                    </label>
                    <label className="panel-field checkbox-field">
                      <input type="checkbox" checked={editForm.is_active} onChange={(event) => setEditForm((prev) => ({ ...prev, is_active: event.target.checked }))} />
                      Active account
                    </label>
                  </div>
                  {editError ? <p className="form-feedback error">{editError}</p> : null}
                  {editSuccess ? <p className="form-feedback success">{editSuccess}</p> : null}
                  <div className="panel-form-actions">
                    <button type="submit" disabled={isUpdating}>{isUpdating ? <><Spinner /> Saving...</> : "Update Parent"}</button>
                    <button type="button" className="table-action" onClick={() => setSelectedParentId("")} disabled={isUpdating}>Cancel</button>
                  </div>
                </form>
              ) : null}

              {/* Virtual Account tab */}
              {vaTab === "virtual-account" ? (
                vaLoading ? (
                  <p className="panel-empty">Loading virtual account...</p>
                ) : (
                  <form className="panel-form" onSubmit={handleSaveVirtualAccount}>
                    <p className="field-note" style={{ marginBottom: "0.75rem" }}>
                      Auto-generate a dedicated account number for this parent, or assign one manually below.
                      The parent transfers school fees to this account and the system automatically matches and credits their children's fees.
                    </p>
                    <div className="panel-form-actions" style={{ marginBottom: "1rem" }}>
                      <button
                        type="button"
                        onClick={handleProvisionPaystackAccount}
                        disabled={vaProvisioning || vaSaving}
                      >
                        {vaProvisioning ? <><Spinner /> Provisioning...</> : "Provision Account"}
                      </button>
                    </div>
                    {vaExisting ? (
                      <div style={{ padding: "0.75rem", background: "#f0fdf4", borderRadius: "6px", marginBottom: "1rem", border: "1px solid #bbf7d0" }}>
                        <strong style={{ color: "#166534" }}>Active virtual account assigned</strong>
                        <p style={{ margin: "0.25rem 0 0", fontSize: "0.85rem", color: "#15803d" }}>
                          {vaExisting.account_number} — {vaExisting.bank_name}
                        </p>
                      </div>
                    ) : (
                      <div style={{ padding: "0.75rem", background: "#fffbeb", borderRadius: "6px", marginBottom: "1rem", border: "1px solid #fde68a" }}>
                        <strong style={{ color: "#92400e" }}>No virtual account assigned yet</strong>
                      </div>
                    )}
                    <div className="panel-form-grid">
                      <label className="panel-field">
                        Account Number <span style={{ color: "#ef4444" }}>*</span>
                        <input
                          value={vaForm.account_number}
                          onChange={(e) => setVaForm((p) => ({ ...p, account_number: e.target.value }))}
                          placeholder="e.g. 0123456789"
                          required
                        />
                      </label>
                      <label className="panel-field">
                        Bank Name <span style={{ color: "#ef4444" }}>*</span>
                        <input
                          value={vaForm.bank_name}
                          onChange={(e) => setVaForm((p) => ({ ...p, bank_name: e.target.value }))}
                          placeholder="e.g. Wema Bank"
                          required
                        />
                      </label>
                      <label className="panel-field">
                        Account Name <span style={{ color: "#ef4444" }}>*</span>
                        <input
                          value={vaForm.account_name}
                          onChange={(e) => setVaForm((p) => ({ ...p, account_name: e.target.value }))}
                          placeholder="e.g. John Doe / SchoolDom"
                          required
                        />
                      </label>
                      <label className="panel-field">
                        Provider
                        <select value={vaForm.provider} onChange={(e) => setVaForm((p) => ({ ...p, provider: e.target.value }))}>
                          <option value="paystack">Automated</option>
                          <option value="kuda">Kuda</option>
                          <option value="flutterwave">Flutterwave</option>
                          <option value="other">Other</option>
                        </select>
                      </label>
                      <label className="panel-field">
                        Payment Reference (optional)
                        <input
                          value={vaForm.paystack_reference}
                          onChange={(e) => setVaForm((p) => ({ ...p, paystack_reference: e.target.value }))}
                          placeholder="DVA customer code from provider"
                        />
                      </label>
                      <label className="panel-field checkbox-field">
                        <input
                          type="checkbox"
                          checked={vaForm.is_active}
                          onChange={(e) => setVaForm((p) => ({ ...p, is_active: e.target.checked }))}
                        />
                        Active (parent can see and use this account)
                      </label>
                      <label className="panel-field full">
                        Notes (optional)
                        <input
                          value={vaForm.notes}
                          onChange={(e) => setVaForm((p) => ({ ...p, notes: e.target.value }))}
                          placeholder="Internal notes about this virtual account"
                        />
                      </label>
                    </div>
                    {vaError ? <p className="form-feedback error">{vaError}</p> : null}
                    {vaSuccess ? <p className="form-feedback success">{vaSuccess}</p> : null}
                    <div className="panel-form-actions">
                      <button type="submit" disabled={vaSaving}>{vaSaving ? <><Spinner /> Saving...</> : vaExisting ? "Update Virtual Account" : "Assign Virtual Account"}</button>
                      <button type="button" className="table-action" onClick={() => setVaTab("profile")} disabled={vaSaving}>Back to Profile</button>
                    </div>
                  </form>
                )
              ) : null}
            </article>
            </div>
          ) : null}
        </>
      ) : null}
    </section>
  );
}

function ParentDirectoryTable({
  parents,
  groupLabels,
  searchTerm,
  onSearchChange,
  selection,
  actionsColumn,
  renderChildMonitorCell,
  title = "Directory",
  searchLabel = "Search by parent, phone, email, or student",
  searchPlaceholder = "Example: 0803 or Amina",
  emptyMessage,
  extraFilters,
}) {
  const allSelected = Boolean(selection) && parents.length > 0 && selection.selectedIds.size === parents.length;
  const [collapsed, setCollapsed] = useState(false);
  return (
    <article className="app-panel">
      <div className="directory-table-head">
        <h3>{title}</h3>
        <button
          type="button"
          className="table-action directory-collapse-btn"
          onClick={() => setCollapsed((prev) => !prev)}
          aria-expanded={!collapsed}
        >
          <ChevronDown size={14} className={`directory-collapse-chevron${collapsed ? " is-collapsed" : ""}`} aria-hidden="true" />
          {collapsed ? `Show (${parents.length})` : "Collapse"}
        </button>
      </div>
      <div className="directory-tools">
        <label className="panel-field full search-field">
          {searchLabel}
          <input value={searchTerm} onChange={(event) => onSearchChange(event.target.value)} placeholder={searchPlaceholder} />
        </label>
        {extraFilters}
      </div>
      {collapsed ? null : parents.length > 0 ? (
        <table className="data-table">
          <thead>
            <tr>
              {selection ? (
                <th style={{ width: "2.5rem", textAlign: "center" }}>
                  <input type="checkbox" title="Select all visible" checked={allSelected} onChange={selection.onSelectAll} />
                </th>
              ) : null}
              <th>Parent</th>
              <th>Phone</th>
              <th>Email</th>
              <th>Ward(s)</th>
              <th>Virtual Account</th>
              <th>Child Monitor</th>
              <th>Contact</th>
              {actionsColumn ? <th>Actions</th> : null}
            </tr>
          </thead>
          <tbody>
            {parents.map((parent) => (
              <tr key={parent.id} className={selection?.selectedIds.has(parent.user_id) ? "bulk-row-selected" : undefined}>
                {selection ? (
                  <td style={{ textAlign: "center" }}>
                    <input
                      type="checkbox"
                      checked={selection.selectedIds.has(parent.user_id)}
                      onChange={() => selection.onToggle(parent.user_id)}
                    />
                  </td>
                ) : null}
                <td>{parent.name || "Parent"}<br /><small>{parent.is_active ? "Active" : "Inactive"}</small></td>
                <td>{parent.phone || "-"}</td>
                <td>{parent.email || "-"}</td>
                <td>
                  {(parent.children || []).length ? (
                    (parent.children || []).map((child) => (
                      <small key={child.id} style={{ display: "block" }}>{child.name} — {child.student_id} — {child.class_name || groupLabels.unassigned}</small>
                    ))
                  ) : (
                    <small>No ward linked</small>
                  )}
                </td>
                <td>
                  {parent.virtual_account ? (
                    <>
                      <strong style={{ fontSize: "0.85rem", letterSpacing: "0.05em" }}>{parent.virtual_account.account_number}</strong>
                      <br />
                      <small style={{ color: "#64748b" }}>{parent.virtual_account.bank_name}</small>
                    </>
                  ) : (
                    <small style={{ color: "#94a3b8" }}>Not assigned</small>
                  )}
                </td>
                <td>
                  {renderChildMonitorCell ? renderChildMonitorCell(parent) : (
                    <div className="km-toggle-cell">
                      {parent.child_monitor_active ? (
                        <span className="km-badge km-badge--active">Active</span>
                      ) : (
                        <small style={{ color: "#94a3b8" }}>Not enabled</small>
                      )}
                    </div>
                  )}
                </td>
                <td>{parent.preferred_contact || "email"}</td>
                {actionsColumn ? <td>{actionsColumn(parent)}</td> : null}
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        <p className="panel-empty">{emptyMessage || (searchTerm ? "No parents match your filter." : "No parents found yet.")}</p>
      )}
    </article>
  );
}

function BulkMessagingPanel({ session, school, schoolData, parents }) {
  const groupLabels = academicGroupLabels(schoolData?.school, school);
  const [searchTerm, setSearchTerm] = useState("");
  const [bulkChannel, setBulkChannel] = useState("sms");
  const [bulkMessage, setBulkMessage] = useState("");
  const [bulkTemplate, setBulkTemplate] = useState(null);
  const [bulkSelectedIds, setBulkSelectedIds] = useState(new Set());
  const [bulkSending, setBulkSending] = useState(false);
  const [bulkResult, setBulkResult] = useState(null);
  const [classFilter, setClassFilter] = useState("");
  const [defaultersOnly, setDefaultersOnly] = useState(false);

  // "those too" (fee reminders, bills) reuse this same filtered list rather
  // than each building their own - one class/defaulter filter, applied
  // uniformly no matter which template or channel is selected.
  const availableClasses = useMemo(() => {
    const set = new Set();
    parents.forEach((parent) => (parent.children || []).forEach((child) => {
      if (child.class_name) set.add(child.class_name);
    }));
    return Array.from(set).sort();
  }, [parents]);

  const filteredParents = useMemo(() => {
    const query = searchTerm.trim().toLowerCase();
    return parents.filter((item) => {
      if (query) {
        const childrenText = (item.children || []).map((child) => `${child.name} ${child.student_id}`).join(" ");
        const haystack = [item.name, item.email, item.phone, childrenText].filter(Boolean).join(" ").toLowerCase();
        if (!haystack.includes(query)) return false;
      }
      if (classFilter && !(item.children || []).some((child) => child.class_name === classFilter)) return false;
      if (defaultersOnly && !item.has_outstanding_balance) return false;
      return true;
    });
  }, [parents, searchTerm, classFilter, defaultersOnly]);

  const buildTemplate = (tpl) => {
    const schoolName = schoolData?.school?.name || school?.name || "School";
    const now = new Date();

    // SMS has a 160-char budget, so it gets its own compact, single-line copy
    // instead of the longer email/WhatsApp wording sliced mid-sentence.
    if (bulkChannel === "sms") {
      const shortDate = now.toLocaleDateString("en-NG", { day: "numeric", month: "short" });
      const shortTime = now.toLocaleTimeString("en-NG", { hour: "numeric", minute: "2-digit", hour12: true });
      const smsTpls = {
        fee_reminder: `${schoolName}: School fees for your ward are outstanding. Please pay via the school portal or contact the office. Thank you.`,
        bill: `${schoolName}: Your ward's itemized fee bill is ready. A link to view the full breakdown will be included.`,
        meeting: `${schoolName}: You're invited to a parent-teacher meeting on ${shortDate} at ${shortTime}. Please endeavour to attend.`,
        general: `${schoolName}: Important notice - please check the school portal or contact the office for details.`,
        resumption: `${schoolName}: Reminder - school resumes on ${shortDate}. Kindly ensure your ward is present. Thank you.`,
      };
      return (smsTpls[tpl] || smsTpls.general).slice(0, 160);
    }

    const date = now.toLocaleDateString("en-NG", { weekday: "long", year: "numeric", month: "long", day: "numeric" });
    const time = now.toLocaleTimeString("en-NG", { hour: "2-digit", minute: "2-digit", hour12: true });
    const tpls = {
      fee_reminder: `Dear Parent,\n\n${schoolName} reminds you that your ward's school fees are currently outstanding. Kindly ensure payment is made promptly.\n\nFor payment details, please log in to the school portal or contact the school office.\n\nDate: ${date}  Time: ${time}\n\n— ${schoolName} Administration`,
      bill: `Dear Parent,\n\nPlease find your ward's itemized fee bill below, including any outstanding balance and payment details.\n\nDate: ${date}  Time: ${time}\n\n— ${schoolName} Administration`,
      meeting: `Dear Parent,\n\n${schoolName} invites you to an important parent-teacher meeting.\n\nDate: ${date}\nTime: ${time}\n\nPlease endeavour to attend.\n\n— ${schoolName} Administration`,
      general: `Dear Parent,\n\n${schoolName} has an important announcement for you. Please visit the school office or check the school portal for further details.\n\nDate: ${date}  Time: ${time}\n\n— ${schoolName}`,
      resumption: `Dear Parent,\n\n${schoolName} wishes to remind you that resumption for the new term is scheduled. Kindly ensure your ward is in school on the appropriate date.\n\nDate: ${date}\n\n— ${schoolName} Administration`,
    };
    return tpls[tpl] || tpls.general;
  };

  const handleBulkSelectToggle = (parentUserId) => {
    setBulkSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(parentUserId)) { next.delete(parentUserId); } else { next.add(parentUserId); }
      return next;
    });
  };

  const handleBulkSelectAll = () => {
    setBulkSelectedIds((prev) =>
      prev.size === filteredParents.length
        ? new Set()
        : new Set(filteredParents.map((p) => p.user_id))
    );
  };

  const handleBulkSend = async () => {
    if (bulkSelectedIds.size === 0 || !bulkMessage.trim()) return;
    setBulkSending(true);
    setBulkResult(null);
    try {
      const result = await requestJson(session, "POST", "/api/finance/admin/parents/bulk-message/", {
        parent_ids: Array.from(bulkSelectedIds),
        channel: bulkChannel,
        message: bulkMessage,
        personalize: bulkTemplate === "fee_reminder" || bulkTemplate === "bill",
        personalize_mode: bulkTemplate === "bill" ? "bill" : "fee_reminder",
      });
      setBulkResult(result);
    } catch (err) {
      setBulkResult({ success: false, message: err.message || "Could not send." });
    } finally {
      setBulkSending(false);
    }
  };

  return (
    <>
    <article className="app-panel">
      <div className="bulk-panel-header">
        <h3>Bulk Message</h3>
      </div>
      <div className="bulk-panel-body">
        {/* Channel picker */}
        <div className="bulk-channel-row">
          {[["sms", "SMS"], ["whatsapp", "WhatsApp"], ["email", "Email"]].map(([val, label]) => (
            <button
              key={val}
              type="button"
              className={`bulk-channel-btn${bulkChannel === val ? " active" : ""}`}
              onClick={() => {
                setBulkChannel(val);
                if (val === "sms") setBulkMessage((prev) => prev.slice(0, 160));
              }}
            >
              {label}
            </button>
          ))}
        </div>

        {/* Template picker */}
        <div className="bulk-template-row">
          <span className="bulk-template-label">Templates:</span>
          {[["fee_reminder", "Fee Reminder"], ["bill", "Send Bill"], ["meeting", "Meeting Notice"], ["general", "General Notice"], ["resumption", "Resumption Reminder"]].map(([tpl, lbl]) => (
            <button
              key={tpl}
              type="button"
              className="bulk-template-btn"
              onClick={() => {
                const text = buildTemplate(tpl);
                setBulkMessage(bulkChannel === "sms" ? text.slice(0, 160) : text);
                setBulkTemplate(tpl);
              }}
            >
              {lbl}
            </button>
          ))}
        </div>

        {/* Message textarea */}
        <label className="bulk-message-label">
          Message<span className="bulk-message-hint">(school name, date &amp; time are pre-filled in templates)</span>
          <textarea
            className="bulk-message-field"
            rows={6}
            value={bulkMessage}
            onChange={(e) => {
              setBulkMessage(bulkChannel === "sms" ? e.target.value.slice(0, 160) : e.target.value);
              setBulkTemplate(null);
            }}
            maxLength={bulkChannel === "sms" ? 160 : undefined}
            placeholder="Type your message or pick a template above…"
          />
          {bulkChannel === "sms" && (
            <span className={`bulk-sms-counter${bulkMessage.length >= 160 ? " bulk-sms-counter--limit" : ""}`}>
              {bulkMessage.length}/160 characters (SMS limit)
            </span>
          )}
          {bulkTemplate === "fee_reminder" && (
            <span className="bulk-message-hint">
              Each parent will get their own children's names, outstanding balance, and payment account instead of this preview text.
            </span>
          )}
          {bulkTemplate === "bill" && (
            <span className="bulk-message-hint">
              Each parent will get a link to their own itemized bill (per child, per fee) instead of this preview text.
            </span>
          )}
        </label>

        {/* Select controls + send */}
        <div className="bulk-controls-row">
          <label className="bulk-select-label">
            <input
              type="checkbox"
              checked={filteredParents.length > 0 && bulkSelectedIds.size === filteredParents.length}
              onChange={handleBulkSelectAll}
            />
            Select all ({filteredParents.length})
          </label>
          <span className="bulk-selected-count">{bulkSelectedIds.size} selected</span>
          <button
            type="button"
            className="table-action"
            style={{ background: "#6366f1", color: "#fff", borderColor: "#6366f1", opacity: bulkSending || bulkSelectedIds.size === 0 || !bulkMessage.trim() ? 0.45 : 1 }}
            disabled={bulkSending || bulkSelectedIds.size === 0 || !bulkMessage.trim()}
            onClick={handleBulkSend}
          >
            {bulkSending ? <><Spinner size={12} /> Sending...</> : `Send ${bulkChannel.toUpperCase()} to ${bulkSelectedIds.size}`}
          </button>
          {bulkSelectedIds.size > 0 && (
            <button type="button" className="table-action" onClick={() => setBulkSelectedIds(new Set())}>
              Clear selection
            </button>
          )}
        </div>

        {/* Result feedback */}
        {bulkResult && (
          <div className={`bulk-result ${bulkResult.success ? "success" : "error"}`}>
            {bulkResult.success
              ? `Sent to ${bulkResult.sent} parent${bulkResult.sent !== 1 ? "s" : ""}${bulkResult.failed > 0 ? `, ${bulkResult.failed} failed` : ""}${bulkResult.skipped > 0 ? `, ${bulkResult.skipped} skipped (no outstanding balance)` : ""}.`
              : bulkResult.message || "Send failed."}
            {bulkResult.errors?.length > 0 && (
              <ul>{bulkResult.errors.map((e, i) => <li key={i}>{e}</li>)}</ul>
            )}
          </div>
        )}
      </div>
    </article>

      <ParentDirectoryTable
        parents={filteredParents}
        groupLabels={groupLabels}
        searchTerm={searchTerm}
        onSearchChange={setSearchTerm}
        title="Recipients"
        searchLabel="Search recipients by parent, phone, email, or student"
        selection={{ selectedIds: bulkSelectedIds, onToggle: handleBulkSelectToggle, onSelectAll: handleBulkSelectAll }}
        extraFilters={
          <div style={{ display: "flex", alignItems: "flex-end", gap: "1rem", flexWrap: "wrap" }}>
            <label className="panel-field">
              Class
              <select value={classFilter} onChange={(event) => setClassFilter(event.target.value)}>
                <option value="">All classes</option>
                {availableClasses.map((cls) => <option key={cls} value={cls}>{cls}</option>)}
              </select>
            </label>
            <label className="bulk-select-label" style={{ marginBottom: "0.6rem" }}>
              <input type="checkbox" checked={defaultersOnly} onChange={(event) => setDefaultersOnly(event.target.checked)} />
              Fee defaulters only
            </label>
          </div>
        }
      />
    </>
  );
}

const REPORT_CARD_SMS_STATE_LABELS = {
  ready: "Ready to send",
  no_phone: "No guardian phone number",
  no_results: "No published results",
};

/** SMS Wallet -> send report cards to a whole class in one go. Ready students
 * (published results + a guardian phone) are pre-selected; the page sends them
 * in small chunks (the server caps each request) and shows progress. */
function ClassReportCardSmsPanel({ onLoadRecipients, onSendBatch, onFinished }) {
  const [options, setOptions] = useState({ classes: [], terms: [] });
  const [balance, setBalance] = useState(null);
  const [maxBatch, setMaxBatch] = useState(10);
  const [classId, setClassId] = useState("");
  const [termId, setTermId] = useState("");
  const [students, setStudents] = useState([]);
  const [selected, setSelected] = useState(() => new Set());
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState("");
  const [progress, setProgress] = useState(null);
  const [summary, setSummary] = useState(null);
  const sending = progress !== null;

  useEffect(() => {
    if (!onLoadRecipients) return undefined;
    let cancelled = false;
    onLoadRecipients()
      .then((result) => {
        if (cancelled || !result) return;
        setOptions(result.options || { classes: [], terms: [] });
        setBalance(result.wallet?.balance ?? null);
        setMaxBatch(result.max_batch || 10);
      })
      .catch((err) => {
        if (!cancelled) setLoadError(err.message || "Could not load classes.");
      });
    return () => {
      cancelled = true;
    };
  }, [onLoadRecipients]);

  useEffect(() => {
    if (!onLoadRecipients || !classId || !termId) {
      setStudents([]);
      setSelected(new Set());
      return undefined;
    }
    let cancelled = false;
    setLoading(true);
    setLoadError("");
    setSummary(null);
    onLoadRecipients(classId, termId)
      .then((result) => {
        if (cancelled) return;
        const list = result?.students || [];
        setStudents(list);
        setBalance(result?.wallet?.balance ?? null);
        setSelected(new Set(list.filter((student) => student.state === "ready").map((student) => student.id)));
      })
      .catch((err) => {
        if (!cancelled) setLoadError(err.message || "Could not load students.");
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [classId, termId, onLoadRecipients]);

  const readyStudents = students.filter((student) => student.state === "ready");
  const selectedIds = readyStudents.filter((student) => selected.has(student.id)).map((student) => student.id);
  const allReadySelected = readyStudents.length > 0 && selectedIds.length === readyStudents.length;
  const notEnoughCredits = balance !== null && selectedIds.length > balance;

  const toggleStudent = (id) => {
    setSelected((current) => {
      const next = new Set(current);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const toggleAllReady = () => {
    setSelected(allReadySelected ? new Set() : new Set(readyStudents.map((student) => student.id)));
  };

  const handleSend = async () => {
    if (!selectedIds.length || sending) return;
    const question = `Send ${selectedIds.length} report card SMS to guardians? This uses ${selectedIds.length} SMS credit${selectedIds.length === 1 ? "" : "s"}.`;
    if (!window.confirm(question)) return;

    setSummary(null);
    setLoadError("");
    const totals = { sent: 0, failed: 0, skipped: 0, not_sent: 0, problems: [], error: "" };
    try {
      for (let start = 0; start < selectedIds.length; start += maxBatch) {
        setProgress({ done: start, total: selectedIds.length });
        const chunk = selectedIds.slice(start, start + maxBatch);
        const result = await onSendBatch({ classId, termId, studentIds: chunk });
        totals.sent += result?.sent || 0;
        totals.failed += result?.failed || 0;
        totals.skipped += result?.skipped || 0;
        totals.not_sent += result?.not_sent || 0;
        totals.problems.push(...(result?.problems || []));
        if (typeof result?.balance === "number") setBalance(result.balance);
        if (result?.out_of_credits) {
          // The wallet is empty - the chunks after this one are never attempted.
          totals.not_sent += selectedIds.length - (start + chunk.length);
          break;
        }
      }
    } catch (err) {
      totals.error = err.message || "Sending stopped unexpectedly.";
    } finally {
      setProgress(null);
      setSummary(totals);
      await onFinished?.(totals);
    }
  };

  return (
    <article className="app-panel">
      <div className="bulk-panel-header">
        <h3>Send Report Cards to a Whole Class</h3>
      </div>
      <div className="bulk-panel-body">
        <div className="panel-form-grid">
          <label className="panel-field">
            Class
            <select value={classId} onChange={(event) => setClassId(event.target.value)} disabled={sending}>
              <option value="">Select a class</option>
              {options.classes.map((item) => (
                <option key={item.id} value={item.id}>{item.label}</option>
              ))}
            </select>
          </label>
          <label className="panel-field">
            Term
            <select value={termId} onChange={(event) => setTermId(event.target.value)} disabled={sending}>
              <option value="">Select a term</option>
              {options.terms.map((item) => (
                <option key={item.id} value={item.id}>{item.name}</option>
              ))}
            </select>
          </label>
        </div>
        <small className="field-note">
          Each guardian gets an SMS with a link to the report card. Only published results are sent, one SMS credit each.
        </small>

        {loadError ? <p className="form-feedback error">{loadError}</p> : null}
        {loading ? <p className="panel-empty compact"><Spinner size={12} /> Loading students...</p> : null}

        {classId && termId && !loading && !students.length && !loadError ? (
          <p className="panel-empty compact">No students found in this class.</p>
        ) : null}

        {students.length ? (
          <>
            <div className="table-scroll" style={{ marginTop: "0.75rem" }}>
              <table className="data-table">
                <thead>
                  <tr>
                    <th>
                      <input
                        type="checkbox"
                        checked={allReadySelected}
                        onChange={toggleAllReady}
                        disabled={!readyStudents.length || sending}
                        aria-label="Select all students who are ready"
                      />
                    </th>
                    <th>Student</th>
                    <th>Guardian phone</th>
                    <th>Status</th>
                  </tr>
                </thead>
                <tbody>
                  {students.map((student) => (
                    <tr key={student.id}>
                      <td>
                        <input
                          type="checkbox"
                          checked={student.state === "ready" && selected.has(student.id)}
                          onChange={() => toggleStudent(student.id)}
                          disabled={student.state !== "ready" || sending}
                          aria-label={`Select ${student.name}`}
                        />
                      </td>
                      <td>{student.name}<br /><small>{student.student_id}</small></td>
                      <td>{student.phone || "-"}</td>
                      <td>{REPORT_CARD_SMS_STATE_LABELS[student.state] || student.state}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            <p className="field-note" style={{ marginTop: "0.6rem" }}>
              {selectedIds.length} of {readyStudents.length} ready student{readyStudents.length === 1 ? "" : "s"} selected
              {" "}· uses {selectedIds.length} SMS credit{selectedIds.length === 1 ? "" : "s"}
              {balance !== null ? ` · balance ${balance}` : ""}
            </p>
            {notEnoughCredits ? (
              <p className="form-feedback error">
                You have {balance} credit{balance === 1 ? "" : "s"} but selected {selectedIds.length}. Buy more credits above, or select fewer students - the rest would not be sent.
              </p>
            ) : null}
            <div className="panel-form-actions">
              <button type="button" onClick={handleSend} disabled={!selectedIds.length || sending}>
                {sending
                  ? <><Spinner size={12} /> Sending {progress.done} of {progress.total}...</>
                  : `Send ${selectedIds.length} report card${selectedIds.length === 1 ? "" : "s"}`}
              </button>
            </div>
          </>
        ) : null}

        {summary ? (
          <div className={`bulk-result ${summary.failed || summary.not_sent || summary.error ? "error" : "success"}`} role="status" style={{ marginTop: "0.75rem" }}>
            <strong>{summary.sent} report card{summary.sent === 1 ? "" : "s"} sent.</strong>
            {summary.skipped ? ` ${summary.skipped} skipped.` : ""}
            {summary.failed ? ` ${summary.failed} failed.` : ""}
            {summary.not_sent ? ` ${summary.not_sent} not sent - the SMS wallet ran out of credits.` : ""}
            {summary.error ? ` ${summary.error}` : ""}
            {summary.problems.length ? (
              <ul style={{ margin: "0.4rem 0 0", paddingLeft: "1.1rem" }}>
                {summary.problems.slice(0, 10).map((item, index) => (
                  <li key={`${item.student_id}-${index}`}>{item.name}: {item.reason}</li>
                ))}
              </ul>
            ) : null}
          </div>
        ) : null}
      </div>
    </article>
  );
}

function ReportCardSmsPanel({ session, onSearchReport, onSendReportSms }) {
  const [classId, setClassId] = useState("");
  const [classOptions, setClassOptions] = useState([]);
  const [studentId, setStudentId] = useState("");
  const [classStudentOptions, setClassStudentOptions] = useState([]);
  const [classStudentsLoading, setClassStudentsLoading] = useState(false);
  const [report, setReport] = useState(null);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState("");
  const [phone, setPhone] = useState("");
  const [sending, setSending] = useState(false);
  const [sendError, setSendError] = useState("");
  const [sendFeedback, setSendFeedback] = useState("");

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const result = await requestJson(session, "GET", "/api/app/attendance/class-students/?context=results");
        if (!cancelled) setClassOptions(result?.classes || []);
      } catch {
        if (!cancelled) setClassOptions([]);
      }
    })();
    return () => { cancelled = true; };
  }, [session]);

  useEffect(() => {
    if (!classId) {
      setClassStudentOptions([]);
      setStudentId("");
      return undefined;
    }
    let cancelled = false;
    setClassStudentsLoading(true);
    (async () => {
      try {
        const result = await requestJson(
          session, "GET",
          `/api/app/attendance/class-students/?context=results&class_id=${encodeURIComponent(classId)}`
        );
        if (!cancelled) setClassStudentOptions(result?.students || []);
      } catch {
        if (!cancelled) setClassStudentOptions([]);
      } finally {
        if (!cancelled) setClassStudentsLoading(false);
      }
    })();
    return () => { cancelled = true; };
  }, [session, classId]);

  const loadReport = async (idOverride) => {
    const trimmed = (idOverride ?? studentId).trim();
    if (!trimmed || !onSearchReport) return;
    setLoading(true);
    setLoadError("");
    setSendError("");
    setSendFeedback("");
    setReport(null);
    try {
      const result = await onSearchReport(trimmed);
      const card = result?.report_card || result?.report || null;
      if (!card) {
        setLoadError("No published results found for this student.");
        return;
      }
      setReport(card);
      setPhone(card.student?.guardian_phone || "");
    } catch (err) {
      setLoadError(err.message || "Could not fetch report card.");
    } finally {
      setLoading(false);
    }
  };

  const handleSelectStudent = (event) => {
    const value = event.target.value;
    setStudentId(value);
    setReport(null);
    if (value) loadReport(value);
  };

  const handleSend = async (event) => {
    event.preventDefault();
    const phones = phone.split(/[,;]+/).map((p) => p.replace(/\s+/g, "").trim()).filter(Boolean);
    if (!phones.length) {
      setSendError("Enter at least one phone number.");
      return;
    }
    setSending(true);
    setSendError("");
    setSendFeedback("");
    try {
      const result = await onSendReportSms?.({ phones, report });
      setSendFeedback(result?.message || "Report card SMS sent.");
    } catch (err) {
      setSendError(err.message || "Could not send report card SMS.");
    } finally {
      setSending(false);
    }
  };

  return (
    <article className="app-panel">
      <div className="bulk-panel-header">
        <h3>Send a Report Card</h3>
      </div>
      <div className="bulk-panel-body">
        <div className="panel-form">
          <div className="panel-form-grid">
            <label className="panel-field">
              Class
              <select value={classId} onChange={(event) => setClassId(event.target.value)}>
                <option value="">Select a class</option>
                {classOptions.map((item) => (
                  <option key={item.id} value={item.id}>{item.label || item.name}</option>
                ))}
              </select>
            </label>
            <label className="panel-field">
              Student
              <select value={studentId} onChange={handleSelectStudent} disabled={!classId || classStudentsLoading}>
                <option value="">
                  {!classId ? "Select a class first" : classStudentsLoading ? "Loading students..." : "Select a student"}
                </option>
                {classStudentOptions.map((student) => (
                  <option key={student.id} value={student.student_id}>{student.name} ({student.student_id})</option>
                ))}
              </select>
            </label>
          </div>
          {loading ? <p className="panel-empty">Looking up this student's report card...</p> : null}
          {loadError ? <p className="form-feedback error">{loadError}</p> : null}
        </div>

        {report ? (
          <form onSubmit={handleSend} style={{ marginTop: "1rem" }}>
            <div style={{ background: "var(--surface-2, #f8fafc)", color: "#1e293b", borderRadius: "10px", padding: "0.75rem 1rem", marginBottom: "0.9rem", fontSize: "0.85rem" }}>
              <strong>{report.student?.name}</strong> · {report.student?.class_name || "—"}
              <br />
              Average: {report.average_score ?? 0}
              {report.class_position ? ` · Position: ${report.class_position}/${report.class_size}` : ""}
            </div>
            <div className="panel-form-grid">
              <label className="panel-field full">
                Parent / Guardian phone number
                <input
                  value={phone}
                  onChange={(e) => setPhone(e.target.value)}
                  placeholder="e.g. 08012345678"
                />
                <small className="field-note">Pre-filled from student record. A link to the full report card is included.</small>
              </label>
            </div>
            {sendError ? <p className="form-feedback error">{sendError}</p> : null}
            {sendFeedback ? <p className="form-feedback success">{sendFeedback}</p> : null}
            <div className="panel-form-actions">
              <button type="submit" disabled={sending}>
                {sending ? <><Spinner size={12} /> Sending...</> : "Send report card SMS"}
              </button>
            </div>
          </form>
        ) : null}
      </div>
    </article>
  );
}

function AdminSmsWalletScreen({ data, loading, error, onRetry, onPurchase, onVerifyPurchase, onCancelPurchase, session, school, parentsData, onSearchReport, onSendReportSms, onLoadReportCardRecipients, onSendReportCardBatch, onReportCardsSent }) {
  const pricing = data?.unit_pricing || { block_size: 100, block_price: "1000.00", minimum_units: 100, currency: "NGN" };
  const blockSize = pricing.block_size || 100;
  const blockPrice = Number(pricing.block_price || 1000);
  const [units, setUnits] = useState(blockSize);
  const [paying, setPaying] = useState(false);
  const [historyOpen, setHistoryOpen] = useState(false);
  const paidRef = useRef(false);
  const { printReceipt, receiptNode, receiptError } = useSmsWalletReceipt(school);

  useEffect(() => {
    if (window.PaystackPop || !data?.paystack_public_key) return;
    const existing = document.querySelector('script[src*="paystack.co"]');
    if (existing) return;
    const s = document.createElement("script");
    s.src = "https://js.paystack.co/v1/inline.js";
    document.head.appendChild(s);
  }, [data?.paystack_public_key]);

  const adjustUnits = (delta) => {
    setUnits((prev) => Math.max(blockSize, prev + delta));
  };

  const handleUnitsInput = (value) => {
    const parsed = Math.max(blockSize, Math.round((Number(value) || blockSize) / blockSize) * blockSize);
    setUnits(parsed);
  };

  const priceForUnits = (units / blockSize) * blockPrice;

  const handleBuyCredits = async () => {
    if (!window.PaystackPop) {
      await new Promise((resolve, reject) => {
        const existing = document.querySelector('script[src*="paystack.co"]');
        if (existing) { existing.addEventListener("load", resolve, { once: true }); return; }
        const s = document.createElement("script");
        s.src = "https://js.paystack.co/v1/inline.js";
        s.onload = resolve;
        s.onerror = () => reject(new Error("Could not load payment system. Check your internet connection."));
        document.head.appendChild(s);
      }).catch((err) => { alert(err.message); });
    }
    if (!window.PaystackPop) { alert("Payment system unavailable. Try again."); return; }
    setPaying(true);
    paidRef.current = false;
    try {
      const result = await onPurchase(units);
      if (!result?.success) { alert(result?.message || "Failed to initiate purchase."); return; }
      const verifyPayment = (tx) => {
        paidRef.current = true;
        const ref = tx?.reference || result.reference;
        onVerifyPurchase(ref).then((verifyResult) => {
          if (!verifyResult?.success) alert(verifyResult?.message || "Payment verification failed. Contact support.");
        });
      };
      const handler = window.PaystackPop.setup({
        key: data.paystack_public_key,
        email: "billing@schooldom.academy",
        amount: Math.round(Number(result.amount) * 100),
        ref: result.reference,
        // Paystack inline v1 fires `callback`; keep onSuccess for v2 compatibility.
        callback: verifyPayment,
        onSuccess: verifyPayment,
        onClose: () => {
          // Some Paystack SDK versions call onClose even after a successful
          // charge - only treat this as a cancellation if onSuccess never fired.
          if (paidRef.current) return;
          onCancelPurchase?.(result.reference).catch(() => {});
        },
        onCancel: () => {},
      });
      handler.openIframe();
    } catch {
      alert("An error occurred. Please try again.");
    } finally {
      setPaying(false);
    }
  };

  const wallet = data?.wallet || {};
  const transactions = data?.recent_transactions || [];
  const lowBalance = wallet.balance < (wallet.low_balance_threshold || 50);

  return (
    <section className="screen-grid">
      <div className="screen-hero">
        <h2>SMS Wallet</h2>
        <p>Buy SMS credits to cover attendance alerts, fee reminders, and bulk messages sent to guardians.</p>
      </div>

      <ScreenState loading={loading && !data} error={error} onRetry={onRetry} />

      {data ? (
        <>
          <div className="metric-grid">
            <MetricCard label="SMS Credits" value={wallet.balance ?? 0} helper={wallet.is_locked ? "Wallet locked" : "Available to send"} />
            <MetricCard label="Recent Purchases" value={transactions.filter((t) => t.tx_type === "purchase").length} helper="Recent activity" />
          </div>

          {lowBalance ? (
            <div className="bulk-result error" role="alert">
              SMS credits are running low. Buy more below to avoid interrupted alerts.
            </div>
          ) : null}

          <article className="app-panel cm-pricing-card">
            <h3>Buy SMS Credits</h3>
            {data.paystack_public_key ? (
              <>
                <p className="cm-pricing-desc">
                  {blockSize.toLocaleString()} credits = ₦{blockPrice.toLocaleString()}. Sold in blocks of {blockSize} - minimum {pricing.minimum_units.toLocaleString()} credits.
                </p>
                <div className="cm-pricing-body" style={{ alignItems: "center" }}>
                  <button type="button" className="table-action sms-wallet-btn" onClick={() => adjustUnits(-blockSize)} disabled={units <= blockSize}>
                    − {blockSize}
                  </button>
                  <input
                    type="number"
                    step={blockSize}
                    min={blockSize}
                    value={units}
                    onChange={(e) => handleUnitsInput(e.target.value)}
                    className="sms-wallet-units-input"
                    aria-label="SMS credits to buy"
                  />
                  <button type="button" className="table-action sms-wallet-btn" onClick={() => adjustUnits(blockSize)}>
                    + {blockSize}
                  </button>
                  <div className="cm-pricing-tag">
                    ₦{priceForUnits.toLocaleString()}
                  </div>
                </div>
                <div className="cm-pricing-meta">
                  <button type="button" className="table-action sms-wallet-btn sms-wallet-btn--primary" disabled={paying} onClick={handleBuyCredits}>
                    {paying ? <><Spinner size={12} /> Processing...</> : `Buy ${units.toLocaleString()} credits`}
                  </button>
                </div>
              </>
            ) : (
              <p className="panel-empty compact">Payments are not configured for this school yet.</p>
            )}
          </article>

          <BulkMessagingPanel session={session} school={school} schoolData={data} parents={parentsData?.parents || []} />

          <ClassReportCardSmsPanel
            onLoadRecipients={onLoadReportCardRecipients}
            onSendBatch={onSendReportCardBatch}
            onFinished={onReportCardsSent}
          />

          <ReportCardSmsPanel session={session} onSearchReport={onSearchReport} onSendReportSms={onSendReportSms} />

          <article className="app-panel">
            <h3>Recent Transactions</h3>
            {receiptError ? <p className="form-feedback error">{receiptError}</p> : null}
            {transactions.length > 0 ? (
              <>
                <div className="table-scroll">
                  <table className="data-table">
                    <thead>
                      <tr>
                        <th>Type</th>
                        <th>Narration</th>
                        <th>Status</th>
                        <th>Credits</th>
                        <th>Balance After</th>
                        <th>Date</th>
                        <th></th>
                      </tr>
                    </thead>
                    <tbody>
                      {transactions.map((tx) => (
                        <tr key={tx.id}>
                          <td style={{ textTransform: "capitalize" }}>{tx.tx_type}</td>
                          <td>{tx.narration || "-"}</td>
                          <td><SmsWalletStatusPill status={tx.status} /></td>
                          <td>{tx.credits > 0 ? `+${tx.credits}` : tx.credits}</td>
                          <td>{tx.balance_after ?? "—"}</td>
                          <td>{tx.created_at ? new Date(tx.created_at).toLocaleString() : ""}</td>
                          <td>
                            <button type="button" className="table-action sms-receipt-btn" onClick={() => printReceipt(tx)}>
                              {tx.tx_type === "purchase" && tx.status === "successful" ? "Receipt" : "Record"}
                            </button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                <div className="panel-form-actions" style={{ marginTop: "0.75rem" }}>
                  <button type="button" className="btn-secondary" onClick={() => setHistoryOpen(true)}>
                    View More
                  </button>
                </div>
              </>
            ) : (
              <p className="panel-empty compact">No SMS wallet activity yet.</p>
            )}
          </article>
        </>
      ) : null}

      {receiptNode}
      {historyOpen ? <SmsTransactionHistoryModal session={session} school={school} onClose={() => setHistoryOpen(false)} /> : null}
    </section>
  );
}

function AdminStudentsScreen({ data, school, loading, error, onRetry, onCreate, onUpdate, onDelete, initialClassFilter = "", onClassFilterChange, initialSearchTerm = "", onSearchChange, onLoadMoreStudents, onActivityTitleSave, onActivityTitleDeactivate, countries = [], defaultCountryCode = "NG", session }) {
  const [showImport, setShowImport] = useState(false);
  const students = data?.students || [];
  const classes = data?.options?.classes || [];
  const subjectOptions = data?.options?.subjects || [];
  const groupLabels = academicGroupLabels(data?.school, school);
  // Student activity titles (leadership/extracurricular roles) are a K-12-only feature.
  const nonK12 = (school?.school_type || school?.schoolType || data?.school?.school_type || data?.school?.schoolType || "k12") === "non_k12";
  const activityTitles = data?.options?.student_activity_titles || [];
  const activeActivityTitles = activityTitles.filter((item) => item.is_active);
  const [form, setForm] = useState({
    student_email: "",
    first_name: "",
    middle_name: "",
    last_name: "",
    gender: "",
    state_of_origin: "",
    local_government: "",
    guardian_name: "",
    guardian_phone: "",
    guardian_email: "",
    guardian_relation: "Guardian",
    second_guardian_name: "",
    second_guardian_phone: "",
    second_guardian_email: "",
    second_guardian_relation: "",
    class_id: "",
    admission_date: "",
    student_password: "",
    confirm_student_password: "",
    profile_picture: null,
    date_of_birth: "",
    disability: "no",
    medical_records: "",
    blood_group: "",
    student_type: "",
    extra_curricular_activity_title_id: "",
    home_address: "",
  });
  const [isSaving, setIsSaving] = useState(false);
  const [formError, setFormError] = useState("");
  const [formSuccess, setFormSuccess] = useState("");
  const [tokenWarning, setTokenWarning] = useState(false);
  // The loaded list belongs to the class filter (and search) that fetched it,
  // so a screen that is re-opened (its state resets, the data does not)
  // starts from those.
  const [showFilters, setShowFilters] = useState(Boolean(initialClassFilter || initialSearchTerm));
  const [searchTerm, setSearchTerm] = useState(initialSearchTerm);
  const [classFilter, setClassFilter] = useState(initialClassFilter);

  // The search box queries the whole school (students_snapshot's ?q=), not
  // just the ~15 rows already loaded - a student further down the list, or
  // in another class while the filter is "All", used to be invisible to it
  // even though they existed (findable elsewhere, e.g. Finance's own
  // search). Debounced so every keystroke doesn't fire a request, and the
  // first run is skipped so mounting with an already-active search (e.g.
  // re-opening this screen) doesn't force a redundant reload of data it was
  // just handed.
  //
  // onSearchChange is read through a ref rather than listed as a dependency:
  // it's a fresh function identity on every unrelated screenData update
  // (handleStudentSearchChange depends on loadScreen, which depends on
  // screenData), so depending on it directly re-armed this timer - and
  // therefore re-ran the search submit with the current searchTerm - on
  // every unrelated change anywhere in the app, including the "View more"
  // append's own screenData update. That resubmit calls buildStudentsQuery,
  // which always sends an explicit (non-empty) query to force a fresh first
  // page - exactly the reset a real search change should cause, but firing
  // it here silently collapsed a "View more" expansion ~350ms after it
  // rendered.
  const onSearchChangeRef = useRef(onSearchChange);
  useEffect(() => {
    onSearchChangeRef.current = onSearchChange;
  }, [onSearchChange]);
  const searchEffectSkippedFirstRun = useRef(false);
  useEffect(() => {
    if (!onSearchChangeRef.current) return;
    if (!searchEffectSkippedFirstRun.current) {
      searchEffectSkippedFirstRun.current = true;
      return;
    }
    const handle = window.setTimeout(() => onSearchChangeRef.current?.(searchTerm), 350);
    return () => window.clearTimeout(handle);
  }, [searchTerm]);
  const [loadingMore, setLoadingMore] = useState(false);
  const [selectedStudentId, setSelectedStudentId] = useState("");
  const [editForm, setEditForm] = useState({
    first_name: "",
    middle_name: "",
    last_name: "",
    email: "",
    phone: "",
    gender: "",
    state_of_origin: "",
    local_government: "",
    guardian_name: "",
    guardian_phone: "",
    guardian_email: "",
    guardian_relation: "Guardian",
    second_guardian_name: "",
    second_guardian_phone: "",
    second_guardian_email: "",
    second_guardian_relation: "",
    class_id: "",
    admission_date: "",
    date_of_birth: "",
    disability: "no",
    medical_records: "",
    blood_group: "",
    student_type: "",
    extra_curricular_activity_title_id: "",
    home_address: "",
    elective_subject_ids: [],
    excluded_subject_ids: [],
    is_active: true,
    student_password: "",
    confirm_student_password: "",
    profile_picture: null,
  });
  const [isUpdating, setIsUpdating] = useState(false);
  const [editError, setEditError] = useState("");
    const [editSuccess, setEditSuccess] = useState("");
  const [showCreatePassword, setShowCreatePassword] = useState(false);
  const [showCreateConfirmPassword, setShowCreateConfirmPassword] = useState(false);
  const [showEditPassword, setShowEditPassword] = useState(false);
  const [showEditConfirmPassword, setShowEditConfirmPassword] = useState(false);
  const [deletingStudentId, setDeletingStudentId] = useState("");
  const [pendingDeleteStudent, setPendingDeleteStudent] = useState(null);
  const [deleteSuccess, setDeleteSuccess] = useState(null);
  // Branches this school has (see users.branch_views) - only fetched for
  // school_admin/principal, and the "Transfer" action only ever shows once
  // there's actually somewhere else to transfer a student to.
  const [branches, setBranches] = useState([]);
  const [pendingTransferStudent, setPendingTransferStudent] = useState(null);
  const [transferTargetId, setTransferTargetId] = useState("");
  const [transferMode, setTransferMode] = useState("move");
  const [transferNewEmail, setTransferNewEmail] = useState("");
  const [transferNewPassword, setTransferNewPassword] = useState("");
  const [transferConfirmNewPassword, setTransferConfirmNewPassword] = useState("");
  const [transferBusy, setTransferBusy] = useState(false);
  const [transferError, setTransferError] = useState("");
  const [transferWarning, setTransferWarning] = useState("");
  useEffect(() => {
    if (!session) return;
    requestJson(session, "GET", "/api/app/branches/")
      .then((result) => setBranches(result?.branches || []))
      .catch(() => {});
  }, [session]);
  const openTransferDialog = (student) => {
    setPendingTransferStudent(student);
    setTransferTargetId("");
    setTransferMode("move");
    setTransferNewEmail("");
    setTransferNewPassword("");
    setTransferConfirmNewPassword("");
    setTransferError("");
    setTransferWarning("");
  };
  const handleConfirmTransfer = async () => {
    if (!pendingTransferStudent || !transferTargetId || transferBusy) return;
    setTransferBusy(true);
    setTransferError("");
    try {
      const payload = {
        student_id: pendingTransferStudent.id,
        target_tenant_id: transferTargetId,
        mode: transferMode,
      };
      if (transferMode === "fresh") {
        payload.new_email = transferNewEmail.trim();
        payload.new_student_password = transferNewPassword;
        payload.confirm_new_student_password = transferConfirmNewPassword;
      }
      const result = await requestJson(session, "POST", "/api/app/branches/transfer-student/", payload);
      setPendingTransferStudent(null);
      setTransferTargetId("");
      if (result?.warnings?.length) {
        setTransferWarning(result.warnings.join(" "));
      }
      onRetry?.();
    } catch (err) {
      setTransferError(err.message || "Could not transfer student.");
    } finally {
      setTransferBusy(false);
    }
  };
  const [activityTitleForm, setActivityTitleForm] = useState({ name: "", star_rating: "1" });
  const [editingActivityTitleId, setEditingActivityTitleId] = useState("");
  const [activityTitleBusyId, setActivityTitleBusyId] = useState("");
  const [activityTitleError, setActivityTitleError] = useState("");
  const [activityTitleSuccess, setActivityTitleSuccess] = useState("");
  const createProfilePictureRef = useRef(null);
  const editProfilePictureRef = useRef(null);

  const toDateInputValue = (value) => {
    const raw = String(value || "");
    if (!raw) {
      return "";
    }
    return raw.slice(0, 10);
  };

  const buildEditForm = (student) => ({
    first_name: student?.first_name || "",
    middle_name: student?.middle_name || "",
    last_name: student?.last_name || "",
    email: student?.email || "",
    phone: student?.phone || "",
    gender: student?.gender || "",
    state_of_origin: student?.state_of_origin || "",
    local_government: student?.local_government || "",
    guardian_name: student?.guardian_name || "",
    guardian_phone: student?.guardian_phone || "",
    guardian_email: student?.guardian_email || "",
    guardian_relation: student?.guardian_relation || "Guardian",
    second_guardian_name: student?.second_guardian_name || "",
    second_guardian_phone: student?.second_guardian_phone || "",
    second_guardian_email: student?.second_guardian_email || "",
    second_guardian_relation: student?.second_guardian_relation || "",
    class_id: student?.class_id ? String(student.class_id) : "",
    admission_date: toDateInputValue(student?.admission_date),
    date_of_birth: toDateInputValue(student?.date_of_birth),
    disability: student?.disability || "no",
    medical_records: student?.medical_records || "",
    blood_group: student?.blood_group || "",
    student_type: student?.student_type || "",
    extra_curricular_activity_title_id: student?.extra_curricular_activity_title_id || "",
    home_address: student?.home_address || "",
    elective_subject_ids: (student?.elective_subject_ids || []).map(String),
    excluded_subject_ids: (student?.excluded_subject_ids || []).map(String),
    is_active: Boolean(student?.is_active),
    student_password: "",
    confirm_student_password: "",
    profile_picture: null,
  });

  const handleLoadMore = async () => {
    if (!onLoadMoreStudents || loadingMore || !data?.has_more) return;
    setLoadingMore(true);
    try {
      await onLoadMoreStudents(classFilter, students.length);
    } finally {
      setLoadingMore(false);
    }
  };

  const handleSubmit = async (event) => {
    event.preventDefault();
    setFormError("");
    setFormSuccess("");
    setTokenWarning(false);
    setIsSaving(true);
    try {
      const payload = { ...form };
      if (!payload.class_id) {
        delete payload.class_id;
      }
      if (!payload.admission_date) {
        delete payload.admission_date;
      }
      if (!payload.profile_picture) {
        delete payload.profile_picture;
      }
      const result = await onCreate(payload);
      const baseMessage = result?.message || "Student saved.";
      setTokenWarning(Boolean(result?.token_message));
      setFormSuccess(
        result?.token_message
          ? `${baseMessage} No activation token available - ${result.token_message} Assign one from Finance before this student can log in.`
          : result?.token_assigned
            ? `${baseMessage} Their first activation token was assigned automatically.`
            : baseMessage
      );
      setForm({
        student_email: "",
        first_name: "",
        middle_name: "",
        last_name: "",
        gender: "",
        state_of_origin: "",
        local_government: "",
        guardian_name: "",
        guardian_phone: "",
        guardian_email: "",
        guardian_relation: "Guardian",
        second_guardian_name: "",
        second_guardian_phone: "",
        second_guardian_email: "",
        second_guardian_relation: "",
        class_id: "",
        admission_date: "",
        student_password: "",
        confirm_student_password: "",
        profile_picture: null,
        date_of_birth: "",
        disability: "no",
        medical_records: "",
        blood_group: "",
        student_type: "",
        extra_curricular_activity_title_id: "",
        home_address: "",
      });
      setShowCreatePassword(false);
      setShowCreateConfirmPassword(false);
      if (createProfilePictureRef.current) {
        createProfilePictureRef.current.value = "";
      }
    } catch (actionError) {
      setFormError(actionError.message || "Could not save student.");
    } finally {
      setIsSaving(false);
    }
  };

  const handleStartEdit = (student) => {
    setSelectedStudentId(student.id);
    setEditForm(buildEditForm(student));
    setShowEditPassword(false);
    setShowEditConfirmPassword(false);
    setEditError("");
    setEditSuccess("");
    if (editProfilePictureRef.current) {
      editProfilePictureRef.current.value = "";
    }
  };

  const handleUpdateSubmit = async (event) => {
    event.preventDefault();
    if (!selectedStudentId) {
      return;
    }
    setEditError("");
    setEditSuccess("");
    if (editForm.student_password || editForm.confirm_student_password) {
      if (editForm.student_password !== editForm.confirm_student_password) {
        setEditError("Password and confirm password must match.");
        return;
      }
    }
    setIsUpdating(true);
    try {
      const payload = {
        first_name: editForm.first_name.trim(),
        middle_name: editForm.middle_name.trim(),
        last_name: editForm.last_name.trim(),
        email: editForm.email.trim(),
        phone: editForm.phone.trim(),
        gender: editForm.gender,
        state_of_origin: editForm.state_of_origin.trim(),
        local_government: editForm.local_government.trim(),
        guardian_name: editForm.guardian_name.trim(),
        guardian_phone: editForm.guardian_phone.trim(),
        guardian_email: editForm.guardian_email.trim(),
        guardian_relation: editForm.guardian_relation.trim(),
        second_guardian_name: editForm.second_guardian_name.trim(),
        second_guardian_phone: editForm.second_guardian_phone.trim(),
        second_guardian_email: editForm.second_guardian_email.trim(),
        second_guardian_relation: editForm.second_guardian_relation.trim(),
        class_id: editForm.class_id || "",
        date_of_birth: editForm.date_of_birth,
        disability: editForm.disability,
        medical_records: editForm.medical_records.trim(),
        blood_group: editForm.blood_group,
        student_type: editForm.student_type.trim(),
        extra_curricular_activity_title_id: editForm.extra_curricular_activity_title_id,
        home_address: editForm.home_address.trim(),
        elective_subject_ids: editForm.elective_subject_ids,
        excluded_subject_ids: editForm.excluded_subject_ids,
        is_active: editForm.is_active,
      };
      if (editForm.admission_date) {
        payload.admission_date = editForm.admission_date;
      }
      if (editForm.student_password || editForm.confirm_student_password) {
        payload.student_password = editForm.student_password;
        payload.confirm_student_password = editForm.confirm_student_password;
      }
      if (editForm.profile_picture) {
        payload.profile_picture = editForm.profile_picture;
      }
      const result = await onUpdate(selectedStudentId, payload);
      if (result?.student) {
        setEditForm(buildEditForm(result.student));
      }
      if (editProfilePictureRef.current) {
        editProfilePictureRef.current.value = "";
      }
      setEditSuccess(result?.message || "Student updated.");
    } catch (actionError) {
      setEditError(actionError.message || "Could not update student.");
    } finally {
      setIsUpdating(false);
    }
  };

  const requestDeleteStudent = (student) => {
    if (!student?.id || !onDelete) {
      return;
    }
    setFormError("");
    setEditError("");
    setPendingDeleteStudent(student);
  };

  const handleActivityTitleSubmit = async (event) => {
    event.preventDefault();
    const name = activityTitleForm.name.trim();
    if (!name || !onActivityTitleSave) {
      setActivityTitleError("Enter a title name.");
      return;
    }
    setActivityTitleError("");
    setActivityTitleSuccess("");
    setActivityTitleBusyId(editingActivityTitleId || "new");
    try {
      const payload = {
        name,
        star_rating: activityTitleForm.star_rating,
        is_active: true,
      };
      const result = await onActivityTitleSave(editingActivityTitleId, payload);
      setActivityTitleSuccess(result?.message || "Title saved.");
      setActivityTitleForm({ name: "", star_rating: "1" });
      setEditingActivityTitleId("");
    } catch (actionError) {
      setActivityTitleError(actionError.message || "Could not save title.");
    } finally {
      setActivityTitleBusyId("");
    }
  };

  const handleEditActivityTitle = (title) => {
    setEditingActivityTitleId(title.id);
    setActivityTitleForm({ name: title.name || "", star_rating: String(title.star_rating ?? "1") });
    setActivityTitleError("");
    setActivityTitleSuccess("");
  };

  const handleToggleActivityTitle = async (title) => {
    if (!title?.id || !onActivityTitleSave) {
      return;
    }
    setActivityTitleBusyId(title.id);
    setActivityTitleError("");
    setActivityTitleSuccess("");
    try {
      const result = await onActivityTitleSave(title.id, { is_active: !title.is_active });
      setActivityTitleSuccess(result?.message || "Title updated.");
    } catch (actionError) {
      setActivityTitleError(actionError.message || "Could not update title.");
    } finally {
      setActivityTitleBusyId("");
    }
  };

  const handleDeactivateActivityTitle = async (title) => {
    if (!title?.id || !onActivityTitleDeactivate) {
      return;
    }
    setActivityTitleBusyId(title.id);
    setActivityTitleError("");
    setActivityTitleSuccess("");
    try {
      const result = await onActivityTitleDeactivate(title.id);
      setActivityTitleSuccess(result?.message || "Title deactivated.");
    } catch (actionError) {
      setActivityTitleError(actionError.message || "Could not deactivate title.");
    } finally {
      setActivityTitleBusyId("");
    }
  };

  const confirmDeleteStudent = async () => {
    const student = pendingDeleteStudent;
    if (!student?.id || !onDelete) {
      return;
    }
    const label = student.name || student.email || "this student";
    setDeletingStudentId(student.id);
    setEditError("");
    setFormError("");
    try {
      const result = await onDelete(student.id);
      if (selectedStudentId === student.id) {
        setSelectedStudentId("");
      }
      setPendingDeleteStudent(null);
      setDeleteSuccess({
        name: label,
        message: result?.message || `${label} has been deleted.`,
      });
    } catch (deleteError) {
      setFormError(deleteError.message || "Could not delete student.");
    } finally {
      setDeletingStudentId("");
    }
  };

  useEffect(() => {
    if (!deleteSuccess) {
      return undefined;
    }
    const timer = window.setTimeout(() => setDeleteSuccess(null), 2600);
    return () => window.clearTimeout(timer);
  }, [deleteSuccess]);

  useEffect(() => {
    if (!selectedStudentId) {
      return;
    }
    const current = students.find((item) => item.id === selectedStudentId);
    if (!current) {
      setSelectedStudentId("");
      setEditError("");
      setEditSuccess("");
    }
  }, [selectedStudentId, students]);

  return (
    <section className="screen-grid">
      <div className="screen-hero">
        <h2>Students</h2>
        <p>Create and review student records.</p>
      </div>
      <ScreenState loading={loading && !data} error={error} onRetry={onRetry} />

      {data ? (
        <>
      {session ? (
        <article className="app-panel student-import-callout">
          <div>
            <h3>Adding a whole class?</h3>
            <p>Import students from a spreadsheet instead of typing them one at a time.</p>
          </div>
          <button type="button" className="table-action" onClick={() => setShowImport(true)}>Import from spreadsheet</button>
        </article>
      ) : null}
      {showImport ? (
        <StudentImportModal session={session} onClose={() => setShowImport(false)} onImported={onRetry} />
      ) : null}
      <article className="app-panel">
        <h3>Admissions</h3>
        <form className="panel-form" onSubmit={handleSubmit}>
          <div className="panel-form-grid">
            <label className="panel-field">
              Email
              <input value={form.student_email} onChange={(event) => setForm((prev) => ({ ...prev, student_email: event.target.value }))} required />
            </label>
            <label className="panel-field">
              First Name
              <input value={form.first_name} onChange={(event) => setForm((prev) => ({ ...prev, first_name: event.target.value }))} required />
            </label>
            <label className="panel-field">
              Middle Name
              <input value={form.middle_name} onChange={(event) => setForm((prev) => ({ ...prev, middle_name: event.target.value }))} placeholder="Optional" />
            </label>
            <label className="panel-field">
              Surname
                  <input value={form.last_name} onChange={(event) => setForm((prev) => ({ ...prev, last_name: event.target.value }))} required />
                </label>
                <label className="panel-field">
                  Gender
                  <select value={form.gender} onChange={(event) => setForm((prev) => ({ ...prev, gender: event.target.value }))}>
                    <option value="">Select gender</option>
                    <option value="M">Male</option>
                    <option value="F">Female</option>
                    <option value="O">Other</option>
                    <option value="N">Prefer not to say</option>
                  </select>
                </label>
                <label className="panel-field">
                  State of Origin
                  <textarea className="compact-textarea" value={form.state_of_origin} onChange={(event) => setForm((prev) => ({ ...prev, state_of_origin: event.target.value }))} rows="1" />
                </label>
                <label className="panel-field">
                  Local Government
                  <textarea className="compact-textarea" value={form.local_government} onChange={(event) => setForm((prev) => ({ ...prev, local_government: event.target.value }))} rows="1" />
                </label>
                <label className="panel-field">
                  Guardian Name
                  <input value={form.guardian_name} onChange={(event) => setForm((prev) => ({ ...prev, guardian_name: event.target.value }))} required />
                </label>
                <label className="panel-field">
                  Guardian Phone
                  <PhoneCountryInput
                    countries={countries}
                    value={form.guardian_phone}
                    onChange={(val) => setForm((prev) => ({ ...prev, guardian_phone: val }))}
                    defaultCountryCode={defaultCountryCode}
                  />
                </label>
                <label className="panel-field">
                  Guardian Email
                  <input type="email" value={form.guardian_email} onChange={(event) => setForm((prev) => ({ ...prev, guardian_email: event.target.value }))} />
                </label>
                <label className="panel-field">
                  Guardian Relationship
                  <input value={form.guardian_relation} onChange={(event) => setForm((prev) => ({ ...prev, guardian_relation: event.target.value }))} placeholder="Father, Mother, Uncle" />
                </label>
                <label className="panel-field">
                  Second Guardian Name
                  <input value={form.second_guardian_name} onChange={(event) => setForm((prev) => ({ ...prev, second_guardian_name: event.target.value }))} />
                </label>
                <label className="panel-field">
                  Second Guardian Phone
                  <PhoneCountryInput
                    countries={countries}
                    value={form.second_guardian_phone}
                    onChange={(val) => setForm((prev) => ({ ...prev, second_guardian_phone: val }))}
                    defaultCountryCode={defaultCountryCode}
                  />
                </label>
                <label className="panel-field">
                  Second Guardian Email
                  <input type="email" value={form.second_guardian_email} onChange={(event) => setForm((prev) => ({ ...prev, second_guardian_email: event.target.value }))} />
                </label>
                <label className="panel-field">
                  Second Guardian Relationship
                  <input value={form.second_guardian_relation} onChange={(event) => setForm((prev) => ({ ...prev, second_guardian_relation: event.target.value }))} />
                </label>
                <label className="panel-field">
                  Profile Picture
                  <input
                    ref={createProfilePictureRef}
                    type="file"
                    accept="image/*"
                    onChange={(event) =>
                      setForm((prev) => ({ ...prev, profile_picture: event.target.files?.[0] || null }))
                    }
                  />
            </label>
            <label className="panel-field">
              {groupLabels.singular}
              <select value={form.class_id} onChange={(event) => setForm((prev) => ({ ...prev, class_id: event.target.value }))}>
                    <option value="">{groupLabels.unassigned}</option>
                    {classes.map((item) => (
                      <option key={item.id} value={item.id}>
                        {item.label}
                      </option>
                    ))}
                  </select>
            </label>
            <label className="panel-field">
              Admission Date
                  <input type="date" value={form.admission_date} onChange={(event) => setForm((prev) => ({ ...prev, admission_date: event.target.value }))} />
                </label>
                <label className="panel-field">
                  Date of Birth
                  <DateOfBirthInput value={form.date_of_birth} onChange={(value) => setForm((prev) => ({ ...prev, date_of_birth: value }))} />
                </label>
                <label className="panel-field">
                  Disability
                  <select value={form.disability} onChange={(event) => setForm((prev) => ({ ...prev, disability: event.target.value }))}>
                    <option value="no">No</option>
                    <option value="yes">Yes</option>
                  </select>
                </label>
                <label className="panel-field">
                  Blood Group
                  <select value={form.blood_group} onChange={(event) => setForm((prev) => ({ ...prev, blood_group: event.target.value }))}>
                    <option value="">Select Blood Group</option>
                    <option value="O+">O+</option>
                    <option value="O-">O-</option>
                    <option value="A+">A+</option>
                    <option value="A-">A-</option>
                    <option value="B+">B+</option>
                    <option value="B-">B-</option>
                    <option value="AB+">AB+</option>
                    <option value="AB-">AB-</option>
                  </select>
                </label>
                <label className="panel-field">
                  Student Type
                  <input value={form.student_type} onChange={(event) => setForm((prev) => ({ ...prev, student_type: event.target.value }))} placeholder="e.g., Regular, Scholarship, Transfer" />
                </label>
                {nonK12 ? null : (
                  <label className="panel-field">
                    Activity Title
                    <select value={form.extra_curricular_activity_title_id} onChange={(event) => setForm((prev) => ({ ...prev, extra_curricular_activity_title_id: event.target.value }))}>
                      <option value="">No title</option>
                      {activeActivityTitles.map((item) => (
                        <option key={item.id} value={item.id}>
                          {item.name} - {item.star_label || `${item.star_rating || 0} stars`}
                        </option>
                      ))}
                    </select>
                  </label>
                )}
                <label className="panel-field full">
                  Medical Records
                  <textarea value={form.medical_records} onChange={(event) => setForm((prev) => ({ ...prev, medical_records: event.target.value }))} placeholder="Any medical conditions, allergies, or special medical needs" rows="3" />
                </label>
                <label className="panel-field full">
                  Home Address
                  <textarea value={form.home_address} onChange={(event) => setForm((prev) => ({ ...prev, home_address: event.target.value }))} placeholder="Street address, city, state, postal code" rows="3" />
                </label>
                <label className="panel-field">
              Password
                  <div className="password-toggle-field">
                    <input type={showCreatePassword ? "text" : "password"} value={form.student_password} onChange={(event) => setForm((prev) => ({ ...prev, student_password: event.target.value }))} required />
                    <button type="button" onClick={() => setShowCreatePassword((current) => !current)}>
                      {showCreatePassword ? "Hide" : "Show"}
                    </button>
                  </div>
                </label>
                <label className="panel-field">
                  Confirm Password
                  <div className="password-toggle-field">
                    <input type={showCreateConfirmPassword ? "text" : "password"} value={form.confirm_student_password} onChange={(event) => setForm((prev) => ({ ...prev, confirm_student_password: event.target.value }))} required />
                    <button type="button" onClick={() => setShowCreateConfirmPassword((current) => !current)}>
                      {showCreateConfirmPassword ? "Hide" : "Show"}
                    </button>
                  </div>
            </label>
          </div>
{formError ? <p className="form-feedback error">{formError}</p> : null}
              {formSuccess ? <p className={`form-feedback ${tokenWarning ? "warning" : "success"}`}>{formSuccess}</p> : null}
          <div className="panel-form-actions">
                        <button type="submit" disabled={isSaving}>
                  {isSaving ? <><Spinner /> Saving...</> : "Create Student"}
</button>
          </div>
        </form>
      </article>

      {nonK12 ? null : (
      <article className="app-panel">
        <h3>Student Activity Titles</h3>
        <form className="panel-form" onSubmit={handleActivityTitleSubmit}>
          <div className="panel-form-grid">
            <label className="panel-field">
              Title Name
              <input
                value={activityTitleForm.name}
                onChange={(event) => setActivityTitleForm((prev) => ({ ...prev, name: event.target.value }))}
                placeholder="Prefect, Class Monitor"
              />
            </label>
            <label className="panel-field">
              Stars
              <input
                type="number"
                min="0.5"
                max="5"
                step="0.5"
                value={activityTitleForm.star_rating}
                onChange={(event) => setActivityTitleForm((prev) => ({ ...prev, star_rating: event.target.value }))}
                placeholder="1"
              />
            </label>
          </div>
          {activityTitleError ? <p className="form-feedback error">{activityTitleError}</p> : null}
          {activityTitleSuccess ? <p className="form-feedback success">{activityTitleSuccess}</p> : null}
          <div className="panel-form-actions">
            <button type="submit" disabled={Boolean(activityTitleBusyId)}>
              {activityTitleBusyId === (editingActivityTitleId || "new") ? <><Spinner /> Saving...</> : editingActivityTitleId ? "Rename Title" : "Add Title"}
            </button>
            {editingActivityTitleId ? (
              <button type="button" className="table-action" onClick={() => {
                setEditingActivityTitleId("");
                setActivityTitleForm({ name: "", star_rating: "1" });
              }}>
                Cancel
              </button>
            ) : null}
          </div>
        </form>
        {activityTitles.length > 0 ? (
          <div className="teacher-class-chip-list">
            {activityTitles.map((title) => (
              <button
                key={title.id}
                type="button"
                className={title.is_active ? "" : "muted"}
                onClick={() => handleEditActivityTitle(title)}
                title={`${title.is_active ? "Active" : "Inactive"} - ${title.student_count || 0} student(s)`}
              >
                {title.name} - {title.star_label || `${title.star_rating || 0} stars`}
              </button>
            ))}
          </div>
        ) : null}
        {editingActivityTitleId ? (
          <div className="panel-form-actions">
            {activityTitles.find((item) => item.id === editingActivityTitleId)?.is_active ? (
              <button type="button" className="table-action" onClick={() => handleDeactivateActivityTitle(activityTitles.find((item) => item.id === editingActivityTitleId))} disabled={activityTitleBusyId === editingActivityTitleId}>
                {activityTitleBusyId === editingActivityTitleId ? <><Spinner size={12} /> Deactivating...</> : "Deactivate"}
              </button>
            ) : (
              <button type="button" className="table-action" onClick={() => handleToggleActivityTitle(activityTitles.find((item) => item.id === editingActivityTitleId))} disabled={activityTitleBusyId === editingActivityTitleId}>
                {activityTitleBusyId === editingActivityTitleId ? <><Spinner size={12} /> Activating...</> : "Activate"}
              </button>
            )}
          </div>
        ) : null}
      </article>
      )}

      <article className="app-panel">
        <h3>Student Directory</h3>
        {transferWarning ? <p className="form-feedback error">{transferWarning}</p> : null}
        <div className="directory-tools">
                <button
                  type="button"
                className={`table-action filter-toggle ${showFilters ? "active" : ""}`}
                onClick={() => setShowFilters((previous) => !previous)}
              >
                <FilterIcon className="inline-icon" />
                Filter
              </button>
              {showFilters ? (
                <div className="directory-filter-fields">
                  <label className="panel-field">
                    {groupLabels.singular}
                    <select
                      value={classFilter}
                      onChange={(event) => {
                        const value = event.target.value;
                        setClassFilter(value);
                        onClassFilterChange?.(value);
                      }}
                    >
                      <option value="">All {groupLabels.plural.toLowerCase()}</option>
                      {classes.map((item) => (
                        <option key={item.id} value={item.id}>{item.label}</option>
                      ))}
                    </select>
                  </label>
                  <label className="panel-field search-field">
                    Search by student ID, name, or email - searches every {groupLabels.singular.toLowerCase()}, not just this page
                    <input
                      value={searchTerm}
                      onChange={(event) => setSearchTerm(event.target.value)}
                      placeholder="Example: STU1029"
                    />
                  </label>
                </div>
              ) : null}
            </div>

            {students.length > 0 ? (
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Name</th>
                    <th>Email</th>
                    <th>Student ID</th>
                <th>{groupLabels.singular}</th>
                    {nonK12 ? null : <th>Activity Title</th>}
                    <th>Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {students.map((item) => (
                    <tr key={item.id}>
                      <td>
                        <div className="table-row-person">
                          <span className="table-row-avatar">
                            {item.profile_picture ? (
                              <img src={item.profile_picture} alt="" />
                            ) : (
                              <span>{userInitials({ full_name: item.name })}</span>
                            )}
                          </span>
                          <span>{item.name}</span>
                        </div>
                      </td>
                      <td>{item.email}</td>
                      <td>{item.student_id}</td>
                      <td>{item.class_name}</td>
                      {nonK12 ? null : (
                        <td>
                          {item.extra_curricular_activity_title
                            ? `${item.extra_curricular_activity_title} - ${item.extra_curricular_activity_star_label || `${item.extra_curricular_activity_stars || 0} stars`}`
                            : "None"}
                        </td>
                      )}
                      <td>
                        <div className="table-actions-inline">
                          <button type="button" className="table-action" onClick={() => handleStartEdit(item)}>
                            Edit
                          </button>
                          {branches.length > 1 ? (
                            <button type="button" className="table-action" onClick={() => openTransferDialog(item)}>
                              Transfer
                            </button>
                          ) : null}
                          <button
                            type="button"
                            className="table-action danger"
                            onClick={() => requestDeleteStudent(item)}
                            disabled={deletingStudentId === item.id}
                          >
                            {deletingStudentId === item.id ? <><Spinner size={12} /> Deleting...</> : "Delete"}
                          </button>
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            ) : (
              <p className="panel-empty">{searchTerm ? "No students match your filter." : "No students found."}</p>
            )}
            {data?.has_more ? (
              <div className="panel-form-actions" style={{ marginTop: "0.75rem" }}>
                <button type="button" className="btn-secondary" onClick={handleLoadMore} disabled={loadingMore}>
                  {loadingMore ? <><Spinner size={12} /> Loading...</> : "View more students"}
                </button>
              </div>
            ) : null}
          </article>

          {pendingDeleteStudent ? (
            <div className="student-delete-dialog" role="dialog" aria-modal="true" aria-labelledby="student-delete-title">
              <article className="student-delete-card">
                <div className="student-delete-icon" aria-hidden="true">!</div>
                <p className="student-delete-kicker">Delete student</p>
                <h3 id="student-delete-title">
                  Delete {pendingDeleteStudent.name || pendingDeleteStudent.email || "this student"}?
                </h3>
                <p>
                  This will remove the student's account and profile. They will no longer be able to sign in or appear in
                  your student directory.
                </p>
                <div className="student-delete-summary">
                  <strong>{pendingDeleteStudent.name || "Student record"}</strong>
                  <span>{pendingDeleteStudent.student_id || pendingDeleteStudent.email || "Account and profile"}</span>
                </div>
                <div className="student-delete-actions">
                  <button
                    type="button"
                    className="table-action"
                    onClick={() => setPendingDeleteStudent(null)}
                    disabled={deletingStudentId === pendingDeleteStudent.id}
                  >
                    Cancel
                  </button>
                  <button
                    type="button"
                    className="table-action danger student-delete-confirm"
                    onClick={confirmDeleteStudent}
                    disabled={deletingStudentId === pendingDeleteStudent.id}
                  >
                    {deletingStudentId === pendingDeleteStudent.id ? <><Spinner size={12} /> Deleting...</> : "Delete student"}
                  </button>
                </div>
              </article>
            </div>
          ) : null}

          {pendingTransferStudent ? (
            <div className="student-delete-dialog" role="dialog" aria-modal="true" aria-labelledby="student-transfer-title">
              <article className="student-delete-card">
                <p className="student-delete-kicker">Transfer student</p>
                <h3 id="student-transfer-title">
                  Move {pendingTransferStudent.name || pendingTransferStudent.email || "this student"} to another branch?
                </h3>
                <label className="panel-field full">
                  Move to
                  <select value={transferTargetId} onChange={(event) => setTransferTargetId(event.target.value)} disabled={transferBusy}>
                    <option value="">Select a branch</option>
                    {branches
                      .filter((branch) => !branch.is_active)
                      .map((branch) => (
                        <option key={branch.id} value={branch.id}>
                          {branch.branch_label || branch.name}
                        </option>
                      ))}
                  </select>
                </label>
                <div className="segmented-control transfer-mode-control">
                  <button type="button" className={transferMode === "move" ? "active" : ""} onClick={() => setTransferMode("move")} disabled={transferBusy}>
                    Move with history
                  </button>
                  <button type="button" className={transferMode === "fresh" ? "active" : ""} onClick={() => setTransferMode("fresh")} disabled={transferBusy}>
                    Fresh start
                  </button>
                </div>
                {transferMode === "move" ? (
                  <p>
                    Their account, class record, payment reference, attendance and exam history move with them. Their
                    current class and term are cleared - assign those again on the new branch.
                  </p>
                ) : (
                  <>
                    <p>
                      A brand new, independent student record is created on the new branch with its own login. Their
                      current record stays exactly as it is on this branch - deactivated, history untouched.
                    </p>
                    <label className="panel-field full">
                      New login email
                      <input
                        type="email"
                        value={transferNewEmail}
                        onChange={(event) => setTransferNewEmail(event.target.value)}
                        placeholder="e.g. jane.new@school.edu"
                        disabled={transferBusy}
                      />
                    </label>
                    <label className="panel-field full">
                      New password
                      <input
                        type="password"
                        value={transferNewPassword}
                        onChange={(event) => setTransferNewPassword(event.target.value)}
                        disabled={transferBusy}
                      />
                    </label>
                    <label className="panel-field full">
                      Confirm new password
                      <input
                        type="password"
                        value={transferConfirmNewPassword}
                        onChange={(event) => setTransferConfirmNewPassword(event.target.value)}
                        disabled={transferBusy}
                      />
                    </label>
                  </>
                )}
                {transferError ? <p className="form-feedback error">{transferError}</p> : null}
                <div className="student-delete-actions">
                  <button type="button" className="table-action" onClick={() => setPendingTransferStudent(null)} disabled={transferBusy}>
                    Cancel
                  </button>
                  <button
                    type="button"
                    className="table-action student-delete-confirm"
                    onClick={handleConfirmTransfer}
                    disabled={
                      transferBusy ||
                      !transferTargetId ||
                      (transferMode === "fresh" && (!transferNewEmail.trim() || !transferNewPassword || !transferConfirmNewPassword))
                    }
                  >
                    {transferBusy ? <><Spinner size={12} /> Moving...</> : "Transfer student"}
                  </button>
                </div>
              </article>
            </div>
          ) : null}

          {deleteSuccess ? (
            <div className="student-delete-success" role="status" aria-live="polite">
              <div className="student-delete-success-mark" aria-hidden="true"></div>
              <div>
                <strong>Student deleted</strong>
                <span>{deleteSuccess.message}</span>
              </div>
            </div>
          ) : null}

          {selectedStudentId ? (
            <div className="modal-overlay" role="dialog" aria-modal="true" aria-labelledby="edit-student-title" onClick={(e) => { if (e.target === e.currentTarget && !isUpdating) setSelectedStudentId(""); }}>
              <article className="app-panel edit-modal-card">
                <div className="edit-modal-head">
                  <div>
                    <h3 id="edit-student-title">Edit Student</h3>
                    <p>Update profile, contact and academic information</p>
                  </div>
                  <button type="button" className="edit-modal-close" onClick={() => setSelectedStudentId("")} disabled={isUpdating} aria-label="Close">
                    <X size={16} />
                  </button>
                </div>

                <form className="modal-form-wrap" onSubmit={handleUpdateSubmit}>
                  {/* Personal Information */}
                  <div className="form-section">
                    <p className="form-section-label"><User size={13} /> Personal Information</p>
                    <div className="panel-form-grid">
                      <label className="panel-field">
                        First Name
                        <input value={editForm.first_name} onChange={(e) => setEditForm((p) => ({ ...p, first_name: e.target.value }))} required />
                      </label>
                      <label className="panel-field">
                        Middle Name
                        <input value={editForm.middle_name} onChange={(e) => setEditForm((p) => ({ ...p, middle_name: e.target.value }))} placeholder="Optional" />
                      </label>
                      <label className="panel-field">
                        Surname
                        <input value={editForm.last_name} onChange={(e) => setEditForm((p) => ({ ...p, last_name: e.target.value }))} required />
                      </label>
                      <label className="panel-field">
                        Email
                        <input type="email" value={editForm.email} onChange={(e) => setEditForm((p) => ({ ...p, email: e.target.value }))} required />
                      </label>
                      <label className="panel-field">
                        Phone
                        <input value={editForm.phone} onChange={(e) => setEditForm((p) => ({ ...p, phone: e.target.value }))} />
                      </label>
                      <label className="panel-field">
                        Gender
                        <select value={editForm.gender} onChange={(e) => setEditForm((p) => ({ ...p, gender: e.target.value }))}>
                          <option value="">Select gender</option>
                          <option value="M">Male</option>
                          <option value="F">Female</option>
                          <option value="O">Other</option>
                          <option value="N">Prefer not to say</option>
                        </select>
                      </label>
                      <label className="panel-field">
                        Date of Birth
                        <DateOfBirthInput value={editForm.date_of_birth} onChange={(value) => setEditForm((p) => ({ ...p, date_of_birth: value }))} />
                      </label>
                      <label className="panel-field">
                        Profile Picture
                        <input
                          ref={editProfilePictureRef}
                          type="file"
                          accept="image/*"
                          onChange={(e) =>
                            setEditForm((p) => ({ ...p, profile_picture: e.target.files?.[0] || null }))
                          }
                        />
                      </label>
                    </div>
                  </div>

                  {/* Location */}
                  <div className="form-section">
                    <p className="form-section-label"><MapPin size={13} /> Location &amp; Background</p>
                    <div className="panel-form-grid">
                      <label className="panel-field">
                        State of Origin
                        <input value={editForm.state_of_origin} onChange={(e) => setEditForm((p) => ({ ...p, state_of_origin: e.target.value }))} />
                      </label>
                      <label className="panel-field">
                        Local Government
                        <input value={editForm.local_government} onChange={(e) => setEditForm((p) => ({ ...p, local_government: e.target.value }))} />
                      </label>
                      <label className="panel-field full">
                        Home Address
                        <textarea value={editForm.home_address} onChange={(e) => setEditForm((p) => ({ ...p, home_address: e.target.value }))} placeholder="Street address, city, state, postal code" rows="2" />
                      </label>
                    </div>
                  </div>

                  {/* Guardian 1 */}
                  <div className="form-section">
                    <p className="form-section-label"><Users size={13} /> Primary Guardian</p>
                    <div className="panel-form-grid">
                      <label className="panel-field">
                        Guardian Name
                        <input value={editForm.guardian_name} onChange={(e) => setEditForm((p) => ({ ...p, guardian_name: e.target.value }))} required />
                      </label>
                      <label className="panel-field">
                        Relationship
                        <input value={editForm.guardian_relation} onChange={(e) => setEditForm((p) => ({ ...p, guardian_relation: e.target.value }))} placeholder="e.g., Father, Mother" />
                      </label>
                      <label className="panel-field">
                        Guardian Phone
                        <PhoneCountryInput
                          countries={countries}
                          value={editForm.guardian_phone}
                          onChange={(val) => setEditForm((p) => ({ ...p, guardian_phone: val }))}
                          defaultCountryCode={defaultCountryCode}
                        />
                      </label>
                      <label className="panel-field">
                        Guardian Email
                        <input type="email" value={editForm.guardian_email} onChange={(e) => setEditForm((p) => ({ ...p, guardian_email: e.target.value }))} />
                      </label>
                    </div>
                  </div>

                  {/* Guardian 2 */}
                  <div className="form-section">
                    <p className="form-section-label"><Users size={13} /> Secondary Guardian</p>
                    <div className="panel-form-grid">
                      <label className="panel-field">
                        Name
                        <input value={editForm.second_guardian_name} onChange={(e) => setEditForm((p) => ({ ...p, second_guardian_name: e.target.value }))} />
                      </label>
                      <label className="panel-field">
                        Relationship
                        <input value={editForm.second_guardian_relation} onChange={(e) => setEditForm((p) => ({ ...p, second_guardian_relation: e.target.value }))} placeholder="e.g., Uncle, Aunt" />
                      </label>
                      <label className="panel-field">
                        Phone
                        <PhoneCountryInput
                          countries={countries}
                          value={editForm.second_guardian_phone}
                          onChange={(val) => setEditForm((p) => ({ ...p, second_guardian_phone: val }))}
                          defaultCountryCode={defaultCountryCode}
                        />
                      </label>
                      <label className="panel-field">
                        Email
                        <input type="email" value={editForm.second_guardian_email} onChange={(e) => setEditForm((p) => ({ ...p, second_guardian_email: e.target.value }))} />
                      </label>
                    </div>
                  </div>

                  {/* Academic */}
                  <div className="form-section">
                    <p className="form-section-label"><GraduationCap size={13} /> Academic &amp; Activity</p>
                    <div className="panel-form-grid">
                      <label className="panel-field">
                        {groupLabels.singular}
                        <select value={editForm.class_id} onChange={(e) => setEditForm((p) => ({ ...p, class_id: e.target.value }))}>
                          <option value="">{groupLabels.unassigned}</option>
                          {classes.map((item) => (
                            <option key={item.id} value={item.id}>{item.label}</option>
                          ))}
                        </select>
                      </label>
                      <label className="panel-field full">
                        Elective Subjects (optional)
                        <MultiSelectBox
                          options={subjectOptions}
                          selected={editForm.elective_subject_ids}
                          onChange={(values) => setEditForm((p) => ({ ...p, elective_subject_ids: values }))}
                          labelForOption={(subject) => `${subject.name} (${subject.code})`}
                          groupBy={(subject) => subject.group_label}
                          emptyText="No subjects available yet."
                        />
                        <small className="field-note">
                          Subjects this student takes in addition to {groupLabels.singular.toLowerCase()}-wide subjects.
                        </small>
                      </label>
                      <label className="panel-field full">
                        Excluded Subjects (optional)
                        <MultiSelectBox
                          options={subjectOptions}
                          selected={editForm.excluded_subject_ids}
                          onChange={(values) => setEditForm((p) => ({ ...p, excluded_subject_ids: values }))}
                          labelForOption={(subject) => `${subject.name} (${subject.code})`}
                          groupBy={(subject) => subject.group_label}
                          emptyText="No subjects available yet."
                        />
                        <small className="field-note">
                          {groupLabels.singular}-wide subjects this student does NOT take - they won't see or be able to start exams for these, even though the rest of their {groupLabels.singular.toLowerCase()} does.
                        </small>
                      </label>
                      <label className="panel-field">
                        Admission Date
                        <input type="date" value={editForm.admission_date} onChange={(e) => setEditForm((p) => ({ ...p, admission_date: e.target.value }))} />
                      </label>
                      <label className="panel-field">
                        Student Type
                        <input value={editForm.student_type} onChange={(e) => setEditForm((p) => ({ ...p, student_type: e.target.value }))} placeholder="e.g., Regular, Scholarship, Transfer" />
                      </label>
                      {nonK12 ? null : (
                        <label className="panel-field">
                          Activity Title
                          <select value={editForm.extra_curricular_activity_title_id} onChange={(e) => setEditForm((p) => ({ ...p, extra_curricular_activity_title_id: e.target.value }))}>
                            <option value="">No title</option>
                            {activeActivityTitles.map((item) => (
                              <option key={item.id} value={item.id}>{item.name} — {item.star_label || `${item.star_rating || 0} stars`}</option>
                            ))}
                            {editForm.extra_curricular_activity_title_id && !activeActivityTitles.some((item) => item.id === editForm.extra_curricular_activity_title_id) ? (
                              <option value={editForm.extra_curricular_activity_title_id}>Inactive title</option>
                            ) : null}
                          </select>
                        </label>
                      )}
                    </div>
                  </div>

                  {/* Health */}
                  <div className="form-section">
                    <p className="form-section-label"><Heart size={13} /> Health Information</p>
                    <div className="panel-form-grid">
                      <label className="panel-field">
                        Blood Group
                        <select value={editForm.blood_group} onChange={(e) => setEditForm((p) => ({ ...p, blood_group: e.target.value }))}>
                          <option value="">Select Blood Group</option>
                          <option value="O+">O+</option>
                          <option value="O-">O-</option>
                          <option value="A+">A+</option>
                          <option value="A-">A-</option>
                          <option value="B+">B+</option>
                          <option value="B-">B-</option>
                          <option value="AB+">AB+</option>
                          <option value="AB-">AB-</option>
                        </select>
                      </label>
                      <label className="panel-field">
                        Disability
                        <select value={editForm.disability} onChange={(e) => setEditForm((p) => ({ ...p, disability: e.target.value }))}>
                          <option value="no">No</option>
                          <option value="yes">Yes</option>
                        </select>
                      </label>
                      <label className="panel-field full">
                        Medical Records
                        <textarea value={editForm.medical_records} onChange={(e) => setEditForm((p) => ({ ...p, medical_records: e.target.value }))} placeholder="Any medical conditions, allergies, or special medical needs" rows="2" />
                      </label>
                    </div>
                  </div>

                  {/* Security */}
                  <div className="form-section">
                    <p className="form-section-label"><Lock size={13} /> Account &amp; Security</p>
                    <div className="panel-form-grid">
                      <label className="panel-field">
                        New Password <span style={{color:"#94a3b8",fontWeight:400}}>(optional)</span>
                        <div className="password-toggle-field">
                          <input
                            type={showEditPassword ? "text" : "password"}
                            placeholder="Leave blank to keep current"
                            value={editForm.student_password}
                            onChange={(e) => setEditForm((p) => ({ ...p, student_password: e.target.value }))}
                          />
                          <button type="button" onClick={() => setShowEditPassword((c) => !c)}>
                            {showEditPassword ? "Hide" : "Show"}
                          </button>
                        </div>
                      </label>
                      <label className="panel-field">
                        Confirm New Password
                        <div className="password-toggle-field">
                          <input
                            type={showEditConfirmPassword ? "text" : "password"}
                            placeholder="Repeat new password"
                            value={editForm.confirm_student_password}
                            onChange={(e) => setEditForm((p) => ({ ...p, confirm_student_password: e.target.value }))}
                          />
                          <button type="button" onClick={() => setShowEditConfirmPassword((c) => !c)}>
                            {showEditConfirmPassword ? "Hide" : "Show"}
                          </button>
                        </div>
                      </label>
                      <label className="panel-field checkbox-field">
                        <input
                          type="checkbox"
                          checked={editForm.is_active}
                          onChange={(e) => setEditForm((p) => ({ ...p, is_active: e.target.checked }))}
                        />
                        Active account
                      </label>
                    </div>
                  </div>

                  {editError ? <p className="form-feedback error" style={{margin:"0.5rem 1.5rem 0"}}>{editError}</p> : null}
                  {editSuccess ? <p className="form-feedback success" style={{margin:"0.5rem 1.5rem 0"}}>{editSuccess}</p> : null}

                  <div className="panel-form-actions" style={{margin:"0.75rem 1.5rem 0",paddingTop:"1rem",borderTop:"1px solid #f1f5f9"}}>
                    <button type="submit" disabled={isUpdating}>
                      {isUpdating ? <><Spinner /> Saving...</> : "Update Student"}
                    </button>
                    <button type="button" className="btn-secondary" onClick={() => setSelectedStudentId("")} disabled={isUpdating}>
                      Cancel
                    </button>
                  </div>
                </form>
              </article>
            </div>
          ) : null}
        </>
      ) : null}

    </section>
  );
}

function AdminTeachersScreen({ data, school, loading, error, onRetry, onCreate, onUpdate, onDelete, countries = [], defaultCountryCode = "NG" }) {
  const teachers = data?.teachers || [];
  const employmentTypes = data?.options?.employment_types || [];
  const subjectOptions = data?.options?.subjects || [];
  const classOptions = data?.options?.classes || [];
  const groupLabels = academicGroupLabels(data?.school, school);
  const [form, setForm] = useState({
    teacher_email: "",
    first_name: "",
    middle_name: "",
    last_name: "",
    gender: "",
    phone: "",
    teacher_password: "",
    confirm_teacher_password: "",
    specialization: "",
    qualification: "",
    years_of_experience: "0",
    monthly_salary: "",
    hire_date: "",
    employment_type: "full_time",
    subjects_text: "",
    subjects: [],
    classes: [],
    profile_picture: null,
  });
  const [isSaving, setIsSaving] = useState(false);
  const [formError, setFormError] = useState("");
  const [formSuccess, setFormSuccess] = useState("");
  const [showFilters, setShowFilters] = useState(false);
  const [searchTerm, setSearchTerm] = useState("");
  const [profileTeacher, setProfileTeacher] = useState(null);
  const [selectedTeacherId, setSelectedTeacherId] = useState("");
  const [editForm, setEditForm] = useState({
    first_name: "",
    middle_name: "",
    last_name: "",
    email: "",
    phone: "",
    gender: "",
    employee_id: "",
    specialization: "",
    qualification: "",
    years_of_experience: "0",
    monthly_salary: "",
    hire_date: "",
    employment_type: "full_time",
    is_active: true,
    subjects_text: "",
    subjects: [],
    classes: [],
    teacher_password: "",
    confirm_teacher_password: "",
    profile_picture: null,
  });
  const [isUpdating, setIsUpdating] = useState(false);
  const [editError, setEditError] = useState("");
  const [editSuccess, setEditSuccess] = useState("");
  const [isDeleting, setIsDeleting] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [showConfirmPassword, setShowConfirmPassword] = useState(false);
  const [showEditPassword, setShowEditPassword] = useState(false);
  const [showEditConfirmPassword, setShowEditConfirmPassword] = useState(false);
  const [confirm, confirmDialog] = useConfirm();
  const createTeacherPhotoRef = useRef(null);
  const editTeacherPhotoRef = useRef(null);

  const toDateInputValue = (value) => {
    const raw = String(value || "");
    if (!raw) {
      return "";
    }
    return raw.slice(0, 10);
  };
  const formatTeacherMoney = (value) => `${NAIRA_SYMBOL}${Number(value || 0).toLocaleString()}`;

  const buildEditForm = (teacher) => ({
    first_name: teacher?.first_name || "",
    middle_name: teacher?.middle_name || "",
    last_name: teacher?.last_name || "",
    email: teacher?.email || "",
    phone: teacher?.phone || "",
    gender: teacher?.gender || "",
    employee_id: teacher?.employee_id || "",
    specialization: teacher?.specialization || "",
    qualification: teacher?.qualification || "",
    years_of_experience: String(teacher?.years_of_experience ?? 0),
    monthly_salary: teacher?.monthly_salary ?? "",
    hire_date: toDateInputValue(teacher?.hire_date),
    employment_type: teacher?.employment_type || "full_time",
    is_active: Boolean(teacher?.is_active),
    subjects_text: teacher?.subjects_text || "",
    subjects: (teacher?.subjects || []).map((item) => String(item.id)),
    classes: (teacher?.assigned_classes || []).map((item) => String(item.id)),
    teacher_password: "",
    confirm_teacher_password: "",
    profile_picture: null,
  });

  const filteredTeachers = useMemo(() => {
    const query = searchTerm.trim().toLowerCase();
    if (!query) {
      return teachers;
    }
    return teachers.filter((item) => {
      const subjectNames = (item.subjects || []).map((subject) => subject.name);
      const haystack = [item.name, item.email, item.employee_id, item.specialization, item.subjects_text, ...subjectNames]
        .filter(Boolean)
        .join(" ")
        .toLowerCase();
      return haystack.includes(query);
    });
  }, [searchTerm, teachers]);

  const handleDelete = async (teacherId) => {
    if (!onDelete) {
      return;
    }
    const ok = await confirm({ title: "Delete Teacher", message: "Are you sure you want to delete this teacher? This action cannot be undone.", confirmLabel: "Delete", danger: true });
    if (!ok) {
      return;
    }
    setIsDeleting(teacherId);
    try {
      await onDelete(teacherId);
      setProfileTeacher((current) => (current?.id === teacherId ? null : current));
      if (selectedTeacherId === teacherId) {
        setSelectedTeacherId("");
      }
    } catch (deleteError) {
      setFormError(deleteError.message || "Could not delete teacher.");
    } finally {
      setIsDeleting("");
    }
  };

  const handleSubmit = async (event) => {
    event.preventDefault();
    event.stopPropagation();
    setFormError("");
    setFormSuccess("");
    
    // Validate required fields
    if (!form.teacher_email?.trim()) {
      setFormError("Email is required.");
      return;
    }
    const emailVal = form.teacher_email.trim().toLowerCase();
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/.test(emailVal)) {
      setFormError("Enter a valid email address (e.g. teacher@gmail.com).");
      return;
    }
    if (/\.local$|@schooldom\.|@example\.|@test\.|@fake\./i.test(emailVal)) {
      setFormError("Use a real email address. Placeholder or internal domains are not allowed.");
      return;
    }
    if (!form.first_name?.trim()) {
      setFormError("First name is required.");
      return;
    }
    if (!form.last_name?.trim()) {
      setFormError("Last name is required.");
      return;
    }
    
    const password = (form.teacher_password || "").trim();
    const confirm = (form.confirm_teacher_password || "").trim();
    if (!password) {
      setFormError("Password is required for teacher accounts.");
      return;
    }
    if (!confirm) {
      setFormError("Confirm the teacher password.");
      return;
    }
    if (password !== confirm) {
      setFormError("Passwords do not match.");
      return;
    }
    if (
      password.length < 8 ||
      !/[A-Z]/.test(password) ||
      !/[a-z]/.test(password) ||
      !/[0-9]/.test(password)
    ) {
      setFormError("Password must be at least 8 characters and include uppercase, lowercase, and a number.");
      return;
    }
    setIsSaving(true);
    try {
      const payload = {
        ...form,
        teacher_email: form.teacher_email.trim().toLowerCase(),
        first_name: form.first_name.trim(),
        middle_name: (form.middle_name || "").trim(),
        last_name: form.last_name.trim(),
        phone: form.phone.trim(),
        gender: form.gender,
        teacher_password: password,
        confirm_teacher_password: confirm,
        years_of_experience: Number(form.years_of_experience || 0),
        monthly_salary: Number(form.monthly_salary || 0),
        subjects_text: form.subjects_text,
        subject_ids: form.subjects,
        class_ids: form.classes,
      };
      if (!payload.employee_id) {
        delete payload.employee_id;
      }
      if (!payload.specialization) {
        delete payload.specialization;
      }
      if (!payload.qualification) {
        delete payload.qualification;
      }
      if (!payload.phone) {
        delete payload.phone;
      }
      if (!payload.hire_date) {
        delete payload.hire_date;
      }
      if (!payload.profile_picture) {
        delete payload.profile_picture;
      }
      const result = await onCreate(payload);
      setFormSuccess(result?.message || "Teacher created successfully.");
      setForm({
        teacher_email: "",
        first_name: "",
        middle_name: "",
        last_name: "",
        gender: "",
        phone: "",
        teacher_password: "",
        confirm_teacher_password: "",
        employee_id: "",
        specialization: "",
        qualification: "",
        years_of_experience: "0",
        monthly_salary: "",
        hire_date: "",
        employment_type: "full_time",
        subjects_text: "",
        subjects: [],
        classes: [],
        profile_picture: null,
      });
      if (createTeacherPhotoRef.current) {
        createTeacherPhotoRef.current.value = "";
      }
      setShowPassword(false);
      setShowConfirmPassword(false);
    } catch (actionError) {
      setFormError(actionError.message || "Could not create teacher.");
    } finally {
      setIsSaving(false);
    }
  };

  const handleStartEdit = (teacher) => {
    setSelectedTeacherId(teacher.id);
    setEditForm(buildEditForm(teacher));
    setEditError("");
    setEditSuccess("");
    if (editTeacherPhotoRef.current) {
      editTeacherPhotoRef.current.value = "";
    }
  };

  const handleUpdateSubmit = async (event) => {
    event.preventDefault();
    if (!selectedTeacherId) {
      return;
    }
    setIsUpdating(true);
    setEditError("");
    setEditSuccess("");
    const password = (editForm.teacher_password || "").trim();
    const confirm = (editForm.confirm_teacher_password || "").trim();
    if (password || confirm) {
      if (!password || !confirm) {
        setEditError("Enter and confirm the new password.");
        setIsUpdating(false);
        return;
      }
      if (password !== confirm) {
        setEditError("Passwords do not match.");
        setIsUpdating(false);
        return;
      }
      if (
        password.length < 8 ||
        !/[A-Z]/.test(password) ||
        !/[a-z]/.test(password) ||
        !/[0-9]/.test(password)
      ) {
        setEditError("Password must be at least 8 characters and include uppercase, lowercase, and a number.");
        setIsUpdating(false);
        return;
      }
    }
    try {
      const payload = {
        first_name: editForm.first_name.trim(),
        middle_name: editForm.middle_name.trim(),
        last_name: editForm.last_name.trim(),
        email: editForm.email.trim(),
        phone: editForm.phone.trim(),
        gender: editForm.gender,
        employee_id: editForm.employee_id.trim(),
        specialization: editForm.specialization.trim(),
        qualification: editForm.qualification.trim(),
        years_of_experience: Number(editForm.years_of_experience || 0),
        monthly_salary: Number(editForm.monthly_salary || 0),
        employment_type: editForm.employment_type,
        is_active: editForm.is_active,
        subjects_text: editForm.subjects_text,
        subject_ids: editForm.subjects,
        class_ids: editForm.classes,
      };
      if (password) {
        payload.teacher_password = password;
        payload.confirm_teacher_password = confirm;
      }
      if (editForm.hire_date) {
        payload.hire_date = editForm.hire_date;
      }
      if (editForm.profile_picture) {
        payload.profile_picture = editForm.profile_picture;
      }
      const result = await onUpdate(selectedTeacherId, payload);
      if (result?.teacher) {
        setEditForm(buildEditForm(result.teacher));
      }
      if (editTeacherPhotoRef.current) {
        editTeacherPhotoRef.current.value = "";
      }
      setShowEditPassword(false);
      setShowEditConfirmPassword(false);
      setEditSuccess(result?.message || "Teacher updated.");
    } catch (actionError) {
      setEditError(actionError.message || "Could not update teacher.");
    } finally {
      setIsUpdating(false);
    }
  };

  const teachersRef = useRef(teachers);
  useEffect(() => {
    teachersRef.current = teachers;
  }, [teachers]);

  useEffect(() => {
    if (!selectedTeacherId) {
      return;
    }
    const current = teachersRef.current.find((item) => item.id === selectedTeacherId);
    if (!current) {
      setSelectedTeacherId("");
      setEditError("");
      setEditSuccess("");
      return;
    }
    setEditForm(buildEditForm(current));
    // Only reset the edit form when the admin switches to a different teacher
    // - not on every background refresh of the teachers list, which would
    // otherwise wipe an in-progress password (or any other field) being typed.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedTeacherId]);

  return (
    <section className="screen-grid">
      <div className="screen-hero">
        <h2>Teachers</h2>
        <p>Create and review teacher profiles.</p>
      </div>
      <ScreenState loading={loading && !data} error={error} onRetry={onRetry} />

      {data ? (
        <>
      <article className="app-panel">
        <h3>Create Teacher</h3>
        <form className="panel-form" onSubmit={handleSubmit} noValidate>
          <div className="panel-form-grid">
            <label className="panel-field">
              Email <span style={{ color: "#ef4444", fontSize: "0.78rem", fontWeight: 600 }}>— must be a real email</span>
              <input
                type="email"
                value={form.teacher_email}
                onChange={(event) => setForm((prev) => ({ ...prev, teacher_email: event.target.value }))}
                placeholder="e.g. teacher@gmail.com"
                autoComplete="off"
              />
            </label>
            <label className="panel-field">
              First Name
              <input value={form.first_name} onChange={(event) => setForm((prev) => ({ ...prev, first_name: event.target.value }))} required />
            </label>
            <label className="panel-field">
              Middle Name
              <input value={form.middle_name} onChange={(event) => setForm((prev) => ({ ...prev, middle_name: event.target.value }))} placeholder="Optional" />
            </label>
            <label className="panel-field">
              Surname
              <input value={form.last_name} onChange={(event) => setForm((prev) => ({ ...prev, last_name: event.target.value }))} />
            </label>
            <label className="panel-field">
              Gender
              <select value={form.gender} onChange={(event) => setForm((prev) => ({ ...prev, gender: event.target.value }))}>
                <option value="">Select gender</option>
                <option value="M">Male</option>
                <option value="F">Female</option>
                <option value="O">Other</option>
                <option value="N">Prefer not to say</option>
              </select>
            </label>
            <label className="panel-field">
              Phone
              <PhoneCountryInput
                countries={countries}
                value={form.phone}
                onChange={(val) => setForm((prev) => ({ ...prev, phone: val }))}
                defaultCountryCode={defaultCountryCode}
              />
            </label>
            <label className="panel-field">
              Profile Picture
              <input
                ref={createTeacherPhotoRef}
                type="file"
                accept="image/*"
                onChange={(event) =>
                  setForm((prev) => ({ ...prev, profile_picture: event.target.files?.[0] || null }))
                }
              />
            </label>
            <label className="panel-field">
              Password
              <div className="password-wrap">
                <input
                  type={showPassword ? "text" : "password"}
                  value={form.teacher_password}
                  onChange={(event) => setForm((prev) => ({ ...prev, teacher_password: event.target.value }))}
                  placeholder="Set login password"
                  autoComplete="new-password"
                />
                <button
                  type="button"
                  className="password-toggle"
                  onClick={() => setShowPassword((prev) => !prev)}
                  aria-label={showPassword ? "Hide password" : "Show password"}
                >
                  {showPassword ? "Hide" : "Show"}
                </button>
              </div>
            </label>
            <label className="panel-field">
              Confirm password
              <div className="password-wrap">
                <input
                  type={showConfirmPassword ? "text" : "password"}
                  value={form.confirm_teacher_password}
                  onChange={(event) => setForm((prev) => ({ ...prev, confirm_teacher_password: event.target.value }))}
                  placeholder="Repeat password"
                  autoComplete="new-password"
                />
                <button
                  type="button"
                  className="password-toggle"
                  onClick={() => setShowConfirmPassword((prev) => !prev)}
                  aria-label={showConfirmPassword ? "Hide confirmation" : "Show confirmation"}
                >
                  {showConfirmPassword ? "Hide" : "Show"}
                </button>
              </div>
            </label>
            <label className="panel-field">
              Employment
              <select value={form.employment_type} onChange={(event) => setForm((prev) => ({ ...prev, employment_type: event.target.value }))}>
                {employmentTypes.map((item) => (
                  <option key={item.value} value={item.value}>
                    {item.label}
                  </option>
                ))}
              </select>
            </label>
            <div className="panel-field full">
              <p className="field-note">
                Password must be at least 8 characters and include uppercase, lowercase, and a number.
              </p>
            </div>
                <label className="panel-field full">
                  Subjects (assign)
                  <MultiSelectBox
                    options={subjectOptions}
                    selected={form.subjects}
                    onChange={(values) => setForm((prev) => ({ ...prev, subjects: values }))}
                    labelForOption={(subject) => `${subject.name} (${subject.code})`}
                    emptyText="Go to classes to add a new subject."
                  />
                  <small className="field-note">Tick all subjects this teacher handles.</small>
                </label>
                <label className="panel-field full">
                  {groupLabels.plural} (optional)
                  <MultiSelectBox
                    options={classOptions}
                    selected={form.classes}
                    onChange={(values) => setForm((prev) => ({ ...prev, classes: values }))}
                    labelForOption={(item) => item.label || `${item.name}${item.section ? ` - ${item.section}` : ""}`}
                    emptyText={`No ${groupLabels.shortPlural.toLowerCase()} available.`}
                  />
                  <small className="field-note">Optional. Tick every {groupLabels.singular.toLowerCase()} assigned to this teacher.</small>
                </label>
                <label className="panel-field">
                  Experience (years)
                  <input type="number" min="0" value={form.years_of_experience} onChange={(event) => setForm((prev) => ({ ...prev, years_of_experience: event.target.value }))} />
                </label>
                <label className="panel-field">
                  Monthly salary
                  <input type="number" min="0" step="0.01" value={form.monthly_salary} onChange={(event) => setForm((prev) => ({ ...prev, monthly_salary: event.target.value }))} />
                </label>
                <label className="panel-field">
                  Hire Date
                  <input type="date" value={form.hire_date} onChange={(event) => setForm((prev) => ({ ...prev, hire_date: event.target.value }))} />
                </label>
                <label className="panel-field full">
                  Specialization (optional)
                  <textarea
                    rows={3}
                    value={form.specialization}
                    onChange={(event) => setForm((prev) => ({ ...prev, specialization: event.target.value }))}
                    placeholder="e.g. Mathematics and Further Mathematics"
                  />
                </label>
          </div>
{formError ? <p className="form-feedback error">{formError}</p> : null}
              {formSuccess ? <p className="form-feedback success">{formSuccess}</p> : null}
          <div className="panel-form-actions">
            <button type="submit" disabled={isSaving}>
                  {isSaving ? <><Spinner /> Saving...</> : "Create Teacher"}
</button>
          </div>
        </form>
      </article>

      <article className="app-panel">
        <h3>Teacher Directory</h3>
        <div className="directory-tools">
              <button
                type="button"
                className={`table-action filter-toggle ${showFilters ? "active" : ""}`}
                onClick={() => setShowFilters((previous) => !previous)}
              >
                <FilterIcon className="inline-icon" />
                Filter
              </button>
              {showFilters ? (
                <label className="panel-field full search-field">
                  Search by teacher ID, name, specialization, or email
                  <input
                    value={searchTerm}
                    onChange={(event) => setSearchTerm(event.target.value)}
                    placeholder="Example: TCH0021"
                  />
                </label>
              ) : null}
            </div>

            {filteredTeachers.length > 0 ? (
              <table className="data-table">
                <thead>
              <tr>
                <th>Name</th>
                <th>Email</th>
                <th>Gender</th>
                <th>Employee ID</th>
                <th>Specialization</th>
                <th>Monthly Salary</th>
                <th>Subjects</th>
                <th>{groupLabels.plural}</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {filteredTeachers.map((item) => (
                <tr key={item.id}>
                  <td>
                    <button type="button" className="record-list-button" onClick={() => setProfileTeacher(item)}>
                      {item.name}
                    </button>
                  </td>
                  <td>{item.email}</td>
                  <td>{genderDisplay(item.gender)}</td>
                  <td>{item.employee_id}</td>
                  <td>{item.specialization}</td>
                  <td>{formatTeacherMoney(item.monthly_salary)}</td>
                  <td>
                    {(item.subjects || []).map((s) => s.name).join(", ") ||
                      item.subjects_text ||
                      "-"}
                  </td>
                  <td>
                    {(item.assigned_classes || []).map((classItem) => classItem.label || classItem.name).join(", ") || "-"}
                  </td>
                  <td>
                    <button type="button" className="table-action" onClick={() => handleStartEdit(item)}>
                      Edit
                    </button>
                    <button
                      type="button"
                      className="table-action danger"
                      onClick={() => handleDelete(item.id)}
                      disabled={isDeleting === item.id}
                    >
                      {isDeleting === item.id ? <><Spinner size={12} /> Deleting...</> : "Delete"}
                    </button>
                  </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            ) : (
              <p className="panel-empty">{searchTerm ? "No teachers match your filter." : "No teachers found."}</p>
            )}
      </article>

          {profileTeacher ? (
            <div className="modal-overlay" onClick={(e) => { if (e.target === e.currentTarget) setProfileTeacher(null); }}>
              <ReadOnlyPersonProfile
                person={profileTeacher}
                title="Teacher profile"
                codeLabel="Employee ID"
                codeValue={profileTeacher.employee_id}
                onClose={() => setProfileTeacher(null)}
              />
            </div>
          ) : null}

          {selectedTeacherId ? (
            <div className="modal-overlay" role="dialog" aria-modal="true" aria-labelledby="edit-teacher-title" onClick={(e) => { if (e.target === e.currentTarget && !isUpdating) setSelectedTeacherId(""); }}>
            <article className="app-panel edit-modal-card">
              <div className="edit-modal-head">
                <div>
                  <h3 id="edit-teacher-title">Edit Teacher</h3>
                  <p>Update profile, subjects, classes and account settings</p>
                </div>
                <button type="button" className="edit-modal-close" onClick={() => setSelectedTeacherId("")} disabled={isUpdating} aria-label="Close"><X size={16} /></button>
              </div>
              <form className="panel-form" onSubmit={handleUpdateSubmit}>
                <div className="panel-form-grid">
                  <label className="panel-field">
                    First Name
                    <input value={editForm.first_name} onChange={(event) => setEditForm((prev) => ({ ...prev, first_name: event.target.value }))} required />
                  </label>
                  <label className="panel-field">
                    Middle Name
                    <input value={editForm.middle_name} onChange={(event) => setEditForm((prev) => ({ ...prev, middle_name: event.target.value }))} placeholder="Optional" />
                  </label>
                  <label className="panel-field">
                    Surname
                    <input value={editForm.last_name} onChange={(event) => setEditForm((prev) => ({ ...prev, last_name: event.target.value }))} required />
                  </label>
                  <label className="panel-field">
                    Email
                    <input value={editForm.email} onChange={(event) => setEditForm((prev) => ({ ...prev, email: event.target.value }))} required />
                  </label>
                  <label className="panel-field">
                    Phone
                    <PhoneCountryInput
                      countries={countries}
                      value={editForm.phone}
                      onChange={(val) => setEditForm((prev) => ({ ...prev, phone: val }))}
                      defaultCountryCode={defaultCountryCode}
                    />
                  </label>
                  <label className="panel-field">
                    Gender
                    <select value={editForm.gender} onChange={(event) => setEditForm((prev) => ({ ...prev, gender: event.target.value }))}>
                      <option value="">Select gender</option>
                      <option value="M">Male</option>
                      <option value="F">Female</option>
                      <option value="O">Other</option>
                      <option value="N">Prefer not to say</option>
                    </select>
                  </label>
                  <label className="panel-field">
                    Employee ID
                    <input value={editForm.employee_id} onChange={(event) => setEditForm((prev) => ({ ...prev, employee_id: event.target.value }))} required />
                  </label>
                  <label className="panel-field">
                    Profile Picture
                    <input
                      ref={editTeacherPhotoRef}
                      type="file"
                      accept="image/*"
                      onChange={(event) =>
                        setEditForm((prev) => ({ ...prev, profile_picture: event.target.files?.[0] || null }))
                      }
                    />
                  </label>
                  <label className="panel-field">
                    New password
                    <div className="password-wrap">
                      <input
                        type={showEditPassword ? "text" : "password"}
                        value={editForm.teacher_password}
                        onChange={(event) => setEditForm((prev) => ({ ...prev, teacher_password: event.target.value }))}
                        placeholder="Leave blank to keep current"
                        autoComplete="new-password"
                      />
                      <button
                        type="button"
                        className="password-toggle"
                        onClick={() => setShowEditPassword((prev) => !prev)}
                        aria-label={showEditPassword ? "Hide password" : "Show password"}
                      >
                        {showEditPassword ? "Hide" : "Show"}
                      </button>
                    </div>
                  </label>
                  <label className="panel-field">
                    Confirm new password
                    <div className="password-wrap">
                      <input
                        type={showEditConfirmPassword ? "text" : "password"}
                        value={editForm.confirm_teacher_password}
                        onChange={(event) => setEditForm((prev) => ({ ...prev, confirm_teacher_password: event.target.value }))}
                        placeholder="Repeat new password"
                        autoComplete="new-password"
                      />
                      <button
                        type="button"
                        className="password-toggle"
                        onClick={() => setShowEditConfirmPassword((prev) => !prev)}
                        aria-label={showEditConfirmPassword ? "Hide confirmation" : "Show confirmation"}
                      >
                        {showEditConfirmPassword ? "Hide" : "Show"}
                      </button>
                    </div>
                  </label>
                  <div className="panel-field full">
                    <p className="field-note">
                      Leave password fields blank unless you want to reset this teacher's login password.
                    </p>
                  </div>
                  <label className="panel-field">
                    Employment
                    <select value={editForm.employment_type} onChange={(event) => setEditForm((prev) => ({ ...prev, employment_type: event.target.value }))}>
                      {employmentTypes.map((item) => (
                        <option key={item.value} value={item.value}>
                          {item.label}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label className="panel-field full">
                    Subjects (assign)
                    <MultiSelectBox
                      options={subjectOptions}
                      selected={editForm.subjects}
                      onChange={(values) => setEditForm((prev) => ({ ...prev, subjects: values }))}
                      labelForOption={(subject) => `${subject.name} (${subject.code})`}
                      emptyText="Go to classes to add a new subject."
                    />
                    <small className="field-note">Tick all subjects this teacher handles.</small>
                  </label>
                  <label className="panel-field full">
                    Subjects (free text)
                    <textarea
                      value={editForm.subjects_text}
                      onChange={(event) => setEditForm((prev) => ({ ...prev, subjects_text: event.target.value }))}
                      placeholder="Enter subjects e.g. English, Mathematics, Physics"
                    />
                    <small className="field-note">Comma or line separated; shown on teacher profile.</small>
                  </label>
                  <label className="panel-field full">
                    {groupLabels.plural} (optional)
                    <MultiSelectBox
                      options={classOptions}
                      selected={editForm.classes}
                      onChange={(values) => setEditForm((prev) => ({ ...prev, classes: values }))}
                      labelForOption={(item) => item.label || `${item.name}${item.section ? ` - ${item.section}` : ""}`}
                      emptyText={`No ${groupLabels.shortPlural.toLowerCase()} available.`}
                    />
                    <small className="field-note">Optional. Leave empty if the teacher is not tied to a {groupLabels.singular.toLowerCase()}.</small>
                  </label>
                  <label className="panel-field">
                    Experience (years)
                    <input type="number" min="0" value={editForm.years_of_experience} onChange={(event) => setEditForm((prev) => ({ ...prev, years_of_experience: event.target.value }))} />
                  </label>
                  <label className="panel-field">
                    Monthly salary
                    <input type="number" min="0" step="0.01" value={editForm.monthly_salary} onChange={(event) => setEditForm((prev) => ({ ...prev, monthly_salary: event.target.value }))} />
                  </label>
                  <label className="panel-field">
                    Hire Date
                    <input type="date" value={editForm.hire_date} onChange={(event) => setEditForm((prev) => ({ ...prev, hire_date: event.target.value }))} />
                  </label>
                  <label className="panel-field full">
                    Specialization
                    <textarea
                      rows={3}
                      value={editForm.specialization}
                      onChange={(event) => setEditForm((prev) => ({ ...prev, specialization: event.target.value }))}
                      placeholder="e.g. Mathematics and Further Mathematics"
                    />
                  </label>
                  <label className="panel-field full">
                    Qualification
                    <input value={editForm.qualification} onChange={(event) => setEditForm((prev) => ({ ...prev, qualification: event.target.value }))} />
                  </label>
                  <label className="panel-field checkbox-field">
                    <input
                      type="checkbox"
                      checked={editForm.is_active}
                      onChange={(event) => setEditForm((prev) => ({ ...prev, is_active: event.target.checked }))}
                    />
                    Active account
                  </label>
                </div>
                {editError ? <p className="form-feedback error">{editError}</p> : null}
                {editSuccess ? <p className="form-feedback success">{editSuccess}</p> : null}
                <div className="panel-form-actions">
                  <button type="submit" disabled={isUpdating}>
                    {isUpdating ? <><Spinner /> Saving...</> : "Update Teacher"}
                  </button>
                  <button type="button" className="btn-secondary" onClick={() => setSelectedTeacherId("")} disabled={isUpdating}>
                    Cancel
                  </button>
                </div>
              </form>
            </article>
            </div>
          ) : null}
        </>
      ) : null}
      {confirmDialog}
    </section>
  );
}

function AdminEnrollmentsScreen({ data, loading, error, onRetry, onCreate }) {
  const enrollments = data?.enrollments || [];
  const students = data?.options?.students || [];
  const classes = data?.options?.classes || [];
  const exams = data?.options?.exams || [];
  const [form, setForm] = useState({
    student_id: "",
    class_id: "",
    exam_ids: [],
    welcome_subject: "Enrollment update",
    welcome_message: "",
  });
  const [isSaving, setIsSaving] = useState(false);
  const [formError, setFormError] = useState("");
  const [formSuccess, setFormSuccess] = useState("");

  const toggleExam = (examId) => {
    setForm((prev) => {
      const exists = prev.exam_ids.includes(examId);
      return {
        ...prev,
        exam_ids: exists ? prev.exam_ids.filter((id) => id !== examId) : [...prev.exam_ids, examId],
      };
    });
  };

  const handleSubmit = async (event) => {
    event.preventDefault();
    setFormError("");
    setFormSuccess("");
    if (!form.student_id) {
      setFormError("Select a student.");
      return;
    }
    setIsSaving(true);
    try {
      const payload = { ...form };
      if (!payload.class_id) {
        delete payload.class_id;
      }
      const result = await onCreate(payload);
      setFormSuccess(result?.message || "Enrollment created.");
      setForm((prev) => ({
        ...prev,
        class_id: "",
        exam_ids: [],
        welcome_message: "",
      }));
    } catch (actionError) {
      setFormError(actionError.message || "Could not create enrollment.");
    } finally {
      setIsSaving(false);
    }
  };

  return (
    <section className="screen-grid">
      <div className="screen-hero">
        <h2>Enrollments</h2>
        <p>Assign students to classes and exams.</p>
      </div>
      <ScreenState loading={loading && !data} error={error} onRetry={onRetry} />

      {data ? (
        <>
      <article className="app-panel">
        <h3>Create Enrollment</h3>
        <form className="panel-form" onSubmit={handleSubmit}>
          <div className="panel-form-grid">
            <label className="panel-field">
              Student
              <select value={form.student_id} onChange={(event) => setForm((prev) => ({ ...prev, student_id: event.target.value }))} required>
                <option value="">Select student</option>
                {students.map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.name} ({item.email})
                  </option>
                ))}
              </select>
            </label>
            <label className="panel-field">
              Class
              <select value={form.class_id} onChange={(event) => setForm((prev) => ({ ...prev, class_id: event.target.value }))}>
                <option value="">Unassigned</option>
                {classes.map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.label}
                  </option>
                ))}
              </select>
            </label>
<label className="panel-field full">
                  Welcome Subject
                  <input value={form.welcome_subject} onChange={(event) => setForm((prev) => ({ ...prev, welcome_subject: event.target.value }))} />
                </label>
                <label className="panel-field full">
                  Welcome Message
                  <textarea value={form.welcome_message} onChange={(event) => setForm((prev) => ({ ...prev, welcome_message: event.target.value }))} />
                </label>
          </div>
<div>
          <p className="field-note">Link Exams</p>
          <div className="segmented-control" style={{ flexWrap: "wrap" }}>
            {exams.map((exam) => (
              <button
                key={exam.id}
                type="button"
                className={form.exam_ids.includes(exam.id) ? "active" : ""}
                onClick={() => toggleExam(exam.id)}
              >
                {exam.title}
              </button>
            ))}
          </div>
</div>
              {formError ? <p className="form-feedback error">{formError}</p> : null}
              {formSuccess ? <p className="form-feedback success">{formSuccess}</p> : null}
          <div className="panel-form-actions">
            <button type="submit" disabled={isSaving}>
                  {isSaving ? <><Spinner /> Saving...</> : "Create Enrollment"}
</button>
          </div>
        </form>
      </article>

      <article className="app-panel">
        <h3>Enrollment Records</h3>
            {enrollments.length > 0 ? (
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Student</th>
                    <th>Class</th>
                    <th>Exam Count</th>
                    <th>Created</th>
                  </tr>
                </thead>
                <tbody>
                  {enrollments.map((item) => (
                    <tr key={item.id}>
                      <td>{item.student_name}</td>
                      <td>{item.class_name}</td>
                      <td>{item.exam_count}</td>
                      <td>{formatDate(item.created_at)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            ) : (
              <p className="panel-empty">No enrollment records found.</p>
            )}
      </article>
</>
      ) : null}
    </section>
  );
}

function AdminMessagesScreen({
  user, data, loading, error, onRetry, onSendMessage, onMarkRead, onDelete,
  onLoadGroupDetail, onSendGroupMessage, onMarkGroupRead,
  onCreateGroup, onUpdateGroup, onDeleteGroup, onAddGroupMembers, onRemoveGroupMember, onAddGroupClass, onSearchStaffOptions,
  onLoadDepartments,
}) {
  const { t } = useTranslation();
  const summary = data?.summary || {};
  const announcements = data?.announcements || [];
  const recipients = data?.recipients || [];
  const canManageGroups = Boolean(data?.can_manage_groups);
  const classOptions = (data?.class_options || []).map((item) => ({ id: item.id, label: item.label }));
  const [departmentOptions, setDepartmentOptions] = useState([]);

  useEffect(() => {
    if (!canManageGroups || !onLoadDepartments) return;
    onLoadDepartments().then(setDepartmentOptions).catch(() => {});
  }, [canManageGroups, onLoadDepartments]);

  const recipientOptions = recipients
    .filter((item) => item?.email)
    .map((item) => ({
      value: item.email,
      label: `${item.name || item.email} - ${roleLabel(item.role)}`,
      name: item.name || item.email,
      role: roleLabel(item.role),
    }));

  const handleChatSend = async (recipientValue, subject, messageBody, _selectedRecipient, attachments = [], meetLink = "") => {
    return onSendMessage?.({
      recipient_email: String(recipientValue || "").trim().toLowerCase(),
      subject: subject || "",
      body: messageBody,
      attachments,
      meet_link: meetLink || undefined,
    }, { refresh: true });
  };

  return (
    <section className="screen-grid">
      <div className="screen-hero">
        <h2>Messages</h2>
        <p>Chat with students, teachers, and staff from one shared inbox.</p>
      </div>

      <ScreenState loading={loading && !data} error={error} onRetry={onRetry} />

      {data ? (
        <>
          <div className="metric-grid">
            <MetricCard label="Unread Inbox" value={summary.unread_inbox ?? 0} trend="Direct messages" />
            <MetricCard label="Active Announcements" value={summary.active_announcements ?? announcements.length} trend="Published now" />
          </div>

          {canManageGroups ? (
            <ClassMessageComposer
              classOptions={classOptions}
              departmentOptions={departmentOptions}
              canBroadcastEveryone
              onSend={(payload) => onSendMessage?.(payload, { refresh: true })}
            />
          ) : null}

          <MessageInboxPanel
            title={t("Admin Chat")}
            messages={data?.inbox || data?.messages || []}
            recipientOptions={recipientOptions}
            onComposeSubmit={handleChatSend}
            onMarkRead={onMarkRead}
            onDelete={onDelete}
            onRefresh={onRetry}
            groups={data?.groups || []}
            onLoadGroupDetail={onLoadGroupDetail}
            onSendGroupMessage={onSendGroupMessage}
            onMarkGroupRead={onMarkGroupRead}
            canManageGroups={canManageGroups}
            classOptions={classOptions}
            onCreateGroup={onCreateGroup}
            onUpdateGroup={onUpdateGroup}
            onDeleteGroup={onDeleteGroup}
            onAddGroupMembers={onAddGroupMembers}
            onRemoveGroupMember={onRemoveGroupMember}
            onAddGroupClass={onAddGroupClass}
            onSearchStaffOptions={onSearchStaffOptions}
            canStartMeetings
          />
        </>
      ) : null}
    </section>
  );

}

function AdminDatabaseImportScreen({ data = {}, loading, error, onRetry, onUpload, onClear }) {
  const summary = data?.summary || {};
  const history = data?.history || [];
  const importTypes = data?.options?.import_types || [
    { value: "full_school", label: "Full school database" },
    { value: "students", label: "Student records" },
    { value: "teachers", label: "Teacher profiles" },
    { value: "classes_subjects", label: "Classes and subjects" },
    { value: "cbt_results", label: "CBT results" },
    { value: "attendance", label: "Attendance records" },
    { value: "payments", label: "Payment history" },
    { value: "documents", label: "Uploaded documents" },
    { value: "academic_records", label: "Academic records" },
  ];
  const linkKeys = data?.options?.link_keys || [
    { value: "admission_number", label: "Admission number" },
    { value: "student_id", label: "Student ID" },
    { value: "employee_id", label: "Employee ID" },
    { value: "email", label: "Email address" },
    { value: "filename", label: "Filename convention" },
  ];
  const [form, setForm] = useState({ import_type: "full_school", link_key: "admission_number", notes: "" });
  const [files, setFiles] = useState([]);
  const [dragging, setDragging] = useState(false);
  const [busy, setBusy] = useState(false);
  const [clearing, setClearing] = useState(false);
  const [feedback, setFeedback] = useState("");
  const [uploadError, setUploadError] = useState("");
  const [confirm, confirmDialog] = useConfirm();

  const submitImport = async (event) => {
    event.preventDefault();
    if (!files.length) {
      setUploadError("Choose database export files, images, documents, or a folder.");
      return;
    }
    setBusy(true);
    setFeedback("");
    setUploadError("");
    try {
      const result = await onUpload?.({ ...form, file: files });
      setFeedback(result?.message || "Import uploaded for validation.");
      setFiles([]);
      setForm((current) => ({ ...current, notes: "" }));
    } catch (actionError) {
      setUploadError(actionError.message || "Could not upload import.");
    } finally {
      setBusy(false);
    }
  };

  const clearHistory = async () => {
    if (!onClear) return;
    const ok = await confirm({ title: "Clear Import History", message: "Clear all import history? This cannot be undone.", confirmLabel: "Clear all", danger: true });
    if (!ok) return;
    setClearing(true);
    setFeedback("");
    setUploadError("");
    try {
      const result = await onClear();
      setFeedback(result?.message || "Import history cleared.");
    } catch (err) {
      setUploadError(err.message || "Could not clear history.");
    } finally {
      setClearing(false);
    }
  };

  const acceptDrop = (event) => {
    event.preventDefault();
    setDragging(false);
    const dropped = Array.from(event.dataTransfer.files || []);
    if (dropped.length) {
      setFiles(dropped);
      setUploadError("");
    }
  };
  const selectedFileSize = files.reduce((total, item) => total + Number(item.size || 0), 0);

  return (
    <section className="screen-grid database-import-screen">
      <div className="screen-hero database-import-hero">
        <h2>School Database Import System</h2>
        <p>Securely migrate school data, academic records, media, and historical activity into SchoolDom.</p>
      </div>

      <ScreenState loading={loading && !history.length} error={error} onRetry={onRetry} />

      <div className="metric-grid">
        <MetricCard label="Imports" value={summary.total_imports ?? history.length} trend="Migration jobs" />
        <MetricCard label="Validated" value={summary.validated ?? 0} trend="Ready for review" />
        <MetricCard label="Needs Review" value={summary.needs_review ?? 0} trend="Mapping or format checks" />
        <MetricCard label="Latest" value={summary.latest_import_at ? formatDate(summary.latest_import_at) : "-"} trend="Most recent upload" />
      </div>

      <div className="database-import-layout">
        <article className="app-panel database-import-uploader">
          <div className="panel-head">
            <h3>Upload migration file</h3>
            <small>CSV, Excel, JSON, SQL backup, ZIP, images, and documents are accepted for admin review.</small>
          </div>
          <form className="panel-form" onSubmit={submitImport}>
            <div
              className={`migration-dropzone ${dragging ? "dragging" : ""}`}
              onDragOver={(event) => {
                event.preventDefault();
                setDragging(true);
              }}
              onDragLeave={() => setDragging(false)}
              onDrop={acceptDrop}
            >
              <div className="database-import-file-actions">
                <label className="table-action file-action">
                  Choose files
                  <input type="file" multiple onChange={(event) => setFiles(Array.from(event.target.files || []))} />
                </label>
                <label className="table-action file-action">
                  Choose folder
                  <input
                    type="file"
                    multiple
                    webkitdirectory=""
                    directory=""
                    onChange={(event) => setFiles(Array.from(event.target.files || []))}
                  />
                </label>
                {files.length > 0 && (
                  <button type="button" className="table-action" onClick={() => { setFiles([]); setUploadError(""); setFeedback(""); }}>
                    Clear
                  </button>
                )}
              </div>
              <strong>{files.length ? `${files.length} file${files.length === 1 ? "" : "s"} selected` : "Drop files or a folder here"}</strong>
              <span>
                {files.length
                  ? `${Math.ceil(selectedFileSize / 1024).toLocaleString()} KB selected`
                  : "or click to browse files/folders from your device"}
              </span>
              {files.length ? <small>{files.slice(0, 4).map((item) => item.webkitRelativePath || item.name).join(", ")}{files.length > 4 ? `, +${files.length - 4} more` : ""}</small> : null}
            </div>

            <div className="panel-form-grid">
              <label className="panel-field">
                Import category
                <select value={form.import_type} onChange={(event) => setForm((current) => ({ ...current, import_type: event.target.value }))}>
                  {importTypes.map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}
                </select>
              </label>
              <label className="panel-field">
                Link images/documents by
                <select value={form.link_key} onChange={(event) => setForm((current) => ({ ...current, link_key: event.target.value }))}>
                  {linkKeys.map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}
                </select>
              </label>
              <label className="panel-field full">
                Migration notes
                <textarea value={form.notes} onChange={(event) => setForm((current) => ({ ...current, notes: event.target.value }))} placeholder="Mention column names, image naming patterns, or special mapping instructions." />
              </label>
            </div>
            {uploadError ? <p className="form-feedback error">{uploadError}</p> : null}
            {feedback ? <p className="form-feedback success">{feedback}</p> : null}
            <div className="panel-form-actions">
              <button type="submit" disabled={busy}>{busy ? <><Spinner /> Validating...</> : "Upload and validate"}</button>
            </div>
          </form>
        </article>

        <article className="app-panel migration-safety-panel">
          <h3>Secure migration workflow</h3>
          <div className="migration-status-list">
            <div><strong>Admin only</strong><span>Teacher, student, staff, and parent accounts are blocked.</span></div>
            <div><strong>Safe SQL handling</strong><span>SQL backups are inspected and stored, never executed from upload.</span></div>
            <div><strong>Media linking</strong><span>Passports, logos, certificates, and documents can be matched by ID, email, or filename.</span></div>
            <div><strong>Review before apply</strong><span>Every import has validation status, summary, and errors.</span></div>
          </div>
        </article>
      </div>

      <article className="app-panel">
        <div className="panel-head">
          <h3>Recent import history</h3>
          <small>Validation summaries from recent migration uploads.</small>
          {history.length > 0 && (
            <button type="button" className="table-action" onClick={clearHistory} disabled={clearing} style={{ marginLeft: "auto" }}>
              {clearing ? <><Spinner size={12} /> Clearing...</> : "Clear history"}
            </button>
          )}
        </div>
        {history.length ? (
          <div className="table-scroll">
            <table className="data-table">
              <thead>
                <tr>
                  <th>File</th>
                  <th>Category</th>
                  <th>Status</th>
                  <th>Detected</th>
                  <th>Uploaded</th>
                </tr>
              </thead>
              <tbody>
                {history.map((job) => (
                  <tr key={job.id}>
                    <td>{job.original_filename}<br /><small>{Number(job.file_size || 0).toLocaleString()} bytes</small></td>
                    <td>{job.import_type_label || job.import_type}</td>
                    <td><span className={`student-status-pill status-${job.status === "validated" ? "present" : "unmarked"}`}>{job.status}</span></td>
                    <td>
                      {(job.summary?.format || "file").toUpperCase()}
                      {job.summary?.file_count ? <small>{job.summary.file_count} files in ZIP</small> : null}
                      {job.summary?.student_image_import ? <small>{job.summary.student_image_import.created_or_updated || 0} student records created/updated</small> : null}
                      {job.errors?.length ? <small>{job.errors[0]}</small> : null}
                    </td>
                    <td>{formatDate(job.created_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <p className="panel-empty">No database imports have been uploaded yet.</p>
        )}
      </article>
      {confirmDialog}
    </section>
  );
}

// ─── CBT Licensing ────────────────────────────────────────────────────────

function formatLicenseCountdown(expiresAt) {
  if (!expiresAt) return null;
  const expiry = new Date(expiresAt);
  if (Number.isNaN(expiry.getTime())) return null;
  const now = new Date();
  const diffMs = expiry.getTime() - now.getTime();
  if (diffMs <= 0) return "Expired";

  let months = (expiry.getFullYear() - now.getFullYear()) * 12 + (expiry.getMonth() - now.getMonth());
  let days = expiry.getDate() - now.getDate();
  if (days < 0) {
    months -= 1;
    const daysInPrevMonth = new Date(expiry.getFullYear(), expiry.getMonth(), 0).getDate();
    days += daysInPrevMonth;
  }
  if (months < 0) months = 0;

  const parts = [];
  if (months > 0) parts.push(`${months} month${months === 1 ? "" : "s"}`);
  parts.push(`${days} day${days === 1 ? "" : "s"}`);
  return `${parts.join(", ")} remaining`;
}

function licenseStatusLabel(license) {
  if (!license) return "Not Activated";
  if (license.is_active) return "Active";
  if (license.status === "expired") return "Expired";
  if (license.status === "revoked") return "Revoked";
  if (license.status === "active") return "Expired";
  return "Not Activated";
}

function licenseStatusTone(license) {
  if (!license) return "none";
  if (license.is_active) return "active";
  if (license.status === "revoked") return "revoked";
  if (license.status === "pending") return "pending";
  return "expired";
}

function LicenseActivationForm({ onActivate, onPurchase, onVerifyPurchase, compact = false }) {
  const [keyInput, setKeyInput] = useState("");
  const [activating, setActivating] = useState(false);
  const [purchasing, setPurchasing] = useState(false);
  const [reference, setReference] = useState("");
  const [feedback, setFeedback] = useState("");
  const [formError, setFormError] = useState("");

  const handleActivateSubmit = async (event) => {
    event.preventDefault();
    const key = keyInput.trim();
    if (!key) return;
    setFeedback("");
    setFormError("");
    setActivating(true);
    try {
      const result = await onActivate({ key });
      setFeedback(result?.message || "License activated. CBT is now unlocked.");
      setKeyInput("");
    } catch (err) {
      setFormError(err.message || "Unable to activate this license key.");
    } finally {
      setActivating(false);
    }
  };

  const handlePurchaseClick = async () => {
    setFeedback("");
    setFormError("");
    setPurchasing(true);
    try {
      const result = await onPurchase();
      const url = result?.authorization_url || result?.link || "";
      setReference(result?.reference || "");
      setFeedback(
        url
          ? "Checkout opened in a new tab. Complete payment there to activate your license."
          : "Payment initialized. Complete payment to activate your license."
      );
      if (url) window.open(url, "_blank", "noopener");
    } catch (err) {
      setFormError(err.message || "Unable to start license payment.");
    } finally {
      setPurchasing(false);
    }
  };

  useEffect(() => {
    if (!reference) return undefined;
    let cancelled = false;
    const confirmPurchase = async () => {
      try {
        await onVerifyPurchase(reference);
        if (cancelled) return;
        setFeedback("Payment confirmed. Your CBT license is now active.");
        setFormError("");
        setReference("");
      } catch {
        if (!cancelled) setFormError("");
      }
    };
    const intervalId = window.setInterval(confirmPurchase, 5000);
    confirmPurchase();
    return () => {
      cancelled = true;
      window.clearInterval(intervalId);
    };
  }, [reference, onVerifyPurchase]);

  return (
    <div className={`license-activation${compact ? " compact" : ""}`}>
      <form className="license-key-form" onSubmit={handleActivateSubmit}>
        <label className="panel-field">
          Enter License Key
          <input
            value={keyInput}
            onChange={(event) => setKeyInput(event.target.value.toUpperCase())}
            placeholder="SCHOOLDOM-XXXX-XXXX-XXXX"
            disabled={activating}
            autoComplete="off"
          />
        </label>
        <button type="submit" className="btn-primary" disabled={activating || !keyInput.trim()}>
          {activating ? <><Spinner size={12} /> Activating…</> : "Activate Key"}
        </button>
      </form>
      <p className="license-activation-hint">
        Some schools receive keys through special deals, promotions, or manual activation from the Super Admin — enter yours above.
        No key yet? Pay to purchase one instead.
      </p>
      <button
        type="button"
        className="btn-secondary"
        onClick={handlePurchaseClick}
        disabled={purchasing || Boolean(reference)}
      >
        {purchasing ? <><Spinner size={12} /> Starting payment…</> : reference ? "Waiting for payment confirmation…" : `Pay ${NAIRA_SYMBOL}20,000`}
      </button>
      {feedback ? <p className="field-note license-feedback-success">{feedback}</p> : null}
      {formError ? <p className="field-note license-feedback-error">{formError}</p> : null}
    </div>
  );
}

function CbtLicenseLockScreen({ license, onActivate, onPurchase, onVerifyPurchase }) {
  const [modalOpen, setModalOpen] = useState(false);
  const statusLabel = licenseStatusLabel(license);
  const message =
    license?.status === "expired" || (license?.status === "active" && !license?.is_active)
      ? "Your school's CBT license has expired. Activate a new key or pay to renew and continue using the CBT/Exam system."
      : license?.status === "revoked"
        ? "Your school's CBT license was revoked. Enter a new license key or pay to unlock CBT/Exam access."
        : "Your school does not have an active CBT license yet. Enter a license key or pay to unlock CBT/Exam access.";

  return (
    <section className="screen-grid">
      <div className="panel license-lock-panel">
        <div className="license-lock-icon"><Lock size={32} /></div>
        <h2>CBT Access Locked</h2>
        <p>{message}</p>
        <span className={`license-status-badge tone-${licenseStatusTone(license)}`}>{statusLabel}</span>
        <button type="button" className="btn-primary" onClick={() => setModalOpen(true)}>
          Activate CBT License
        </button>
      </div>
      <Popup open={modalOpen} onClose={() => setModalOpen(false)} labelledBy="license-activate-title">
        <div className="edit-modal-head">
          <div>
            <h3 id="license-activate-title">Activate CBT License</h3>
            <p className="panel-sub">Enter a license key you already have, or pay to purchase one.</p>
          </div>
          <button type="button" className="edit-modal-close" onClick={() => setModalOpen(false)} aria-label="Close"><X size={16} /></button>
        </div>
        <LicenseActivationForm onActivate={onActivate} onPurchase={onPurchase} onVerifyPurchase={onVerifyPurchase} />
      </Popup>
    </section>
  );
}

function AdminLicenseScreen({ data, loading, error, onRetry, onActivate, onPurchase, onVerifyPurchase }) {
  const license = data?.license || null;
  const [copied, setCopied] = useState(false);
  const [countdown, setCountdown] = useState(() => formatLicenseCountdown(license?.expires_at));

  useEffect(() => {
    setCountdown(formatLicenseCountdown(license?.expires_at));
    if (!license?.is_active || !license?.expires_at) return undefined;
    const intervalId = window.setInterval(() => {
      setCountdown(formatLicenseCountdown(license.expires_at));
    }, 60000);
    return () => window.clearInterval(intervalId);
  }, [license?.expires_at, license?.is_active]);

  const handleCopy = async () => {
    if (!license?.key) return;
    try {
      await navigator.clipboard.writeText(license.key);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 2000);
    } catch {
      // Clipboard API may be unavailable (insecure context, old browser) - nothing further to do.
    }
  };

  const isActive = Boolean(license?.is_active);

  return (
    <section className="screen-grid">
      <div className="screen-hero">
        <div className="screen-hero-title-row">
          <h2>CBT License</h2>
          <span className={`license-status-badge tone-${licenseStatusTone(license)}`}>{licenseStatusLabel(license)}</span>
        </div>
        <p>Your school's CBT/Exam access is controlled by this license. Renew before it expires to avoid CBT downtime.</p>
      </div>
      <ScreenState loading={loading && !data} error={error} onRetry={onRetry} />
      {data ? (
        <article className="app-panel license-detail-panel">
          {license ? (
            <div className="license-detail-grid">
              <div className="license-key-display">
                <span className="license-meta-label">License Key</span>
                <div className="license-key-value-row">
                  <code className="license-key-value">{license.key}</code>
                  <button type="button" className="license-copy-btn" onClick={handleCopy}>
                    <Copy size={13} /> {copied ? "Copied!" : "Copy"}
                  </button>
                </div>
              </div>
              <div className="license-meta-row">
                <div className="license-meta-item">
                  <span className="license-meta-label">Activated</span>
                  <span>{license.activated_at ? formatDate(license.activated_at) : "—"}</span>
                </div>
                <div className="license-meta-item">
                  <span className="license-meta-label">Expires</span>
                  <span>{license.expires_at ? formatDate(license.expires_at) : "—"}</span>
                </div>
                <div className="license-meta-item">
                  <span className="license-meta-label">Source</span>
                  <span>{license.source ? license.source.charAt(0).toUpperCase() + license.source.slice(1) : "—"}</span>
                </div>
              </div>
              {isActive && countdown ? (
                <div className="license-countdown-badge">
                  <Clock size={14} /> {countdown}
                </div>
              ) : null}
            </div>
          ) : (
            <p className="panel-empty">No CBT license on file for your school yet.</p>
          )}
          {isActive ? null : (
            <div className="license-activation-section">
              <h3>Activate Your CBT License</h3>
              <LicenseActivationForm onActivate={onActivate} onPurchase={onPurchase} onVerifyPurchase={onVerifyPurchase} compact />
            </div>
          )}
        </article>
      ) : null}
    </section>
  );
}

// ---------------------------------------------------------------------------
// Attendance Analytics (Phase 1) - overview dashboard, daily analytics, and
// individual staff/student profiles. No charting library exists in this
// project yet, so DonutChart is a from-scratch SVG stroke-dasharray ring -
// the one visual primitive every screen below reuses.
// ---------------------------------------------------------------------------

function DonutChart({ segments, total, size = 160, strokeWidth = 18, centerLabel, centerSubLabel, showLegend = true, onSegmentClick }) {
  const radius = (size - strokeWidth) / 2;
  const circumference = 2 * Math.PI * radius;
  const sumValues = segments.reduce((acc, seg) => acc + (seg.value || 0), 0);
  const effectiveTotal = total != null ? Math.max(total, sumValues) : sumValues;
  const remainder = Math.max(0, effectiveTotal - sumValues);
  const allSegments = remainder > 0
    ? [...segments, { key: "__remainder", value: remainder, color: "#e2e8f0", label: "" }]
    : segments;

  let cumulativeFraction = 0;
  const arcs = allSegments.map((seg) => {
    const fraction = effectiveTotal > 0 ? seg.value / effectiveTotal : 0;
    const dash = fraction * circumference;
    const arc = { ...seg, dash, gap: circumference - dash, offset: -cumulativeFraction * circumference };
    cumulativeFraction += fraction;
    return arc;
  });

  return (
    <div className="donut-chart-wrap">
      <svg width={size} height={size} viewBox={`0 0 ${size} ${size}`} role="img" aria-label={centerLabel ? `${centerLabel} ${centerSubLabel || ""}` : "Attendance chart"}>
        <g transform={`rotate(-90 ${size / 2} ${size / 2})`}>
          {arcs.map((arc) => (
            <circle
              key={arc.key}
              cx={size / 2}
              cy={size / 2}
              r={radius}
              fill="none"
              stroke={arc.color}
              strokeWidth={strokeWidth}
              strokeDasharray={`${arc.dash} ${arc.gap}`}
              strokeDashoffset={arc.offset}
              style={arc.key !== "__remainder" && onSegmentClick ? { cursor: "pointer" } : undefined}
              onClick={arc.key !== "__remainder" && onSegmentClick ? () => onSegmentClick(arc.key) : undefined}
            />
          ))}
        </g>
        {centerLabel ? (
          <text x="50%" y={centerSubLabel ? "46%" : "52%"} textAnchor="middle" dominantBaseline="middle" style={{ fontSize: size * 0.16, fontWeight: 700, fill: "#0f172a" }}>
            {centerLabel}
          </text>
        ) : null}
        {centerSubLabel ? (
          <text x="50%" y="62%" textAnchor="middle" dominantBaseline="middle" style={{ fontSize: size * 0.08, fill: "#64748b" }}>
            {centerSubLabel}
          </text>
        ) : null}
      </svg>
      {showLegend ? (
        <ul className="donut-chart-legend">
          {segments.map((seg) => (
            <li key={seg.key}>
              <span className="donut-chart-legend-swatch" style={{ background: seg.color }} />
              {seg.label}: {seg.value}
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}

async function downloadAttendanceReport(session, endpoint, filename) {
  // Same small fetch+blob+anchor-click pattern AttendanceLogs.jsx's own
  // (unexported, file-local) downloadAuthedFile already uses - duplicated
  // here rather than importing across unrelated files for one helper.
  const response = await fetch(`${API_BASE_URL}${endpoint}`, {
    headers: session?.access ? { Authorization: `Bearer ${session.access}` } : {},
  });
  if (!response.ok) {
    const data = await response.json().catch(() => null);
    throw new Error(data?.message || "Download failed.");
  }
  const blob = await response.blob();
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

function AttendanceReportExportButtons({ session, pdfEndpoint, csvEndpoint, filenameBase }) {
  const [error, setError] = useState("");
  const [busy, setBusy] = useState("");

  const handleDownload = async (kind, endpoint, extension) => {
    setBusy(kind);
    setError("");
    try {
      await downloadAttendanceReport(session, endpoint, `${filenameBase}.${extension}`);
    } catch (err) {
      setError(err.message || "Could not download the report.");
    } finally {
      setBusy("");
    }
  };

  return (
    <div className="attendance-analytics-export-row">
      {pdfEndpoint ? (
        <button type="button" className="table-action" disabled={busy === "pdf"} onClick={() => handleDownload("pdf", pdfEndpoint, "pdf")}>
          {busy === "pdf" ? "Preparing PDF..." : "Export PDF"}
        </button>
      ) : null}
      {csvEndpoint ? (
        <button type="button" className="table-action" disabled={busy === "csv"} onClick={() => handleDownload("csv", csvEndpoint, "csv")}>
          {busy === "csv" ? "Preparing CSV..." : "Export CSV"}
        </button>
      ) : null}
      {error ? <span className="form-error">{error}</span> : null}
    </div>
  );
}

function TrendChart({ points, width = 480, height = 160, color = "#4ADE80", area = false }) {
  if (!points || points.length < 2) {
    return <p className="panel-empty">Not enough data yet for a trend line.</p>;
  }
  const padding = 24;
  const innerWidth = width - padding * 2;
  const innerHeight = height - padding * 2;
  const stepX = points.length > 1 ? innerWidth / (points.length - 1) : 0;
  const coords = points.map((p, i) => {
    const x = padding + i * stepX;
    const y = padding + innerHeight * (1 - Math.min(100, Math.max(0, p.value)) / 100);
    return [x, y];
  });
  const everyNth = Math.max(1, Math.ceil(points.length / 8));
  const areaPoints = area
    ? `${padding},${padding + innerHeight} ${coords.map(([x, y]) => `${x},${y}`).join(" ")} ${padding + innerWidth},${padding + innerHeight}`
    : null;
  return (
    <div className="trend-chart-wrap">
      <svg viewBox={`0 0 ${width} ${height}`} style={{ width: "100%", height: "auto", display: "block" }} role="img" aria-label="Attendance performance over time">
        {area ? <polygon points={areaPoints} fill={color} fillOpacity={0.18} stroke="none" /> : null}
        <polyline points={coords.map(([x, y]) => `${x},${y}`).join(" ")} fill="none" stroke={color} strokeWidth={2.5} />
        {coords.map(([x, y], i) => <circle key={i} cx={x} cy={y} r={2.5} fill={color} />)}
      </svg>
      <div className="trend-chart-labels">
        {points.map((p, i) => (i % everyNth === 0 ? <span key={i}>{p.label}</span> : null))}
      </div>
    </div>
  );
}

// Two-way present/total comparison (e.g. Teaching vs Non-teaching, Male vs
// Female) - the closest real equivalent this school data has to a generic
// HR dashboard's "Working Location" WFO/WFH split.
function CompositionBarChart({ bars, color = "#2563eb" }) {
  if (!bars || bars.every((bar) => !bar.total)) {
    return <p className="panel-empty">No one registered in this group yet.</p>;
  }
  const max = Math.max(1, ...bars.map((bar) => bar.total));
  return (
    <div className="attendance-analytics-hbar-chart">
      {bars.map((bar) => {
        const pct = bar.total ? Math.round((bar.present / bar.total) * 100) : 0;
        const widthPct = (bar.total / max) * 100;
        return (
          <div className="attendance-analytics-hbar-row" key={bar.label}>
            <span className="attendance-analytics-hbar-label">{bar.label}</span>
            <div className="attendance-analytics-hbar-track">
              <div className="attendance-analytics-hbar-fill" style={{ width: `${widthPct}%`, background: color }}>
                <span className="attendance-analytics-hbar-value">{bar.total}</span>
              </div>
            </div>
            <span className="attendance-analytics-hbar-pct">{pct}% present</span>
          </div>
        );
      })}
    </div>
  );
}

// Monthly stacked bar: the "Attendance Statistics" chart. Each bucket comes
// straight from services.attendance_trends (plus a merged-in leave_count for
// staff) - every category here is a real, already-tracked figure, nothing
// invented for the sake of matching the reference dashboard's shape.
function StackedBarChart({ buckets, series, width = 480, height = 240 }) {
  if (!buckets || buckets.length === 0) {
    return <p className="panel-empty">Not enough data yet for this chart.</p>;
  }
  const padding = { top: 10, right: 10, bottom: 28, left: 10 };
  const innerWidth = width - padding.left - padding.right;
  const innerHeight = height - padding.top - padding.bottom;
  const maxTotal = Math.max(1, ...buckets.map((bucket) => series.reduce((sum, s) => sum + (bucket[s.key] || 0), 0)));
  const slot = innerWidth / buckets.length;
  const barWidth = Math.min(40, slot * 0.55);
  return (
    <div className="stacked-bar-chart-wrap">
      <svg viewBox={`0 0 ${width} ${height}`} style={{ width: "100%", height: "auto", display: "block" }} role="img" aria-label="Attendance statistics by month">
        {buckets.map((bucket, i) => {
          const x = padding.left + i * slot + (slot - barWidth) / 2;
          let yCursor = padding.top + innerHeight;
          return (
            <g key={bucket.period_label}>
              {series.map((s) => {
                const value = bucket[s.key] || 0;
                const barHeight = (value / maxTotal) * innerHeight;
                yCursor -= barHeight;
                return <rect key={s.key} x={x} y={yCursor} width={barWidth} height={barHeight} fill={s.color} />;
              })}
              <text x={x + barWidth / 2} y={height - 8} textAnchor="middle" style={{ fontSize: 10, fill: "#64748b" }}>
                {bucket.period_label.split(" ")[0]}
              </text>
            </g>
          );
        })}
      </svg>
      <ul className="donut-chart-legend stacked-bar-chart-legend">
        {series.map((s) => (
          <li key={s.key}><span className="donut-chart-legend-swatch" style={{ background: s.color }} />{s.label}</li>
        ))}
      </ul>
    </div>
  );
}

function cumulativeAttendanceTrend(historyResults) {
  // historyResults is newest-first (student_history/staff_history both
  // reverse their own rows) - walk oldest-to-newest to build a running
  // attendance percentage, the clearest "performance over time" reading.
  // Only present/absent days move the line - an in-progress or excused day
  // isn't resolved yet, same as attendance_percent() itself only ever
  // divides by resolved days.
  const chronological = [...historyResults].reverse();
  let present = 0;
  let resolved = 0;
  const points = [];
  chronological.forEach((row) => {
    if (row.status !== "present" && row.status !== "absent") return;
    resolved += 1;
    if (row.status === "present") present += 1;
    points.push({ label: (row.date || "").slice(5), value: Math.round((present / resolved) * 1000) / 10 });
  });
  return points;
}

const ATTENDANCE_DONUT_COLORS = { onTime: "#4ADE80", late: "#FBBF24", absent: "#F87171", unresolved: "#CBD5E1" };

function attendanceDonutSegments(stats) {
  return [
    { key: "present_on_time", value: stats.present_on_time || 0, color: ATTENDANCE_DONUT_COLORS.onTime, label: "On time" },
    { key: "present_late", value: stats.present_late || 0, color: ATTENDANCE_DONUT_COLORS.late, label: "Late" },
    { key: "total_absent", value: stats.total_absent || 0, color: ATTENDANCE_DONUT_COLORS.absent, label: "Absent" },
    { key: "unresolved", value: stats.unresolved || 0, color: ATTENDANCE_DONUT_COLORS.unresolved, label: "Pending" },
  ];
}

// A single "Login" KPI card showing two numbers side by side (late vs
// on-time/early arrivals) rather than one value - the HR-dashboard-style
// combo card the redesigned Overview screen's reference image uses.
function LoginTimingCard({ lateCount, earlyCount, onClick }) {
  const interactiveProps = onClick
    ? {
        role: "button",
        tabIndex: 0,
        onClick,
        onKeyDown: (event) => {
          if (event.key === "Enter" || event.key === " ") {
            event.preventDefault();
            onClick(event);
          }
        },
      }
    : {};
  return (
    <article className={`metric-card tone-blue attendance-analytics-combo-card${onClick ? " metric-card-clickable" : ""}`} {...interactiveProps}>
      <div className="metric-card-head">
        <span className="metric-icon metric-icon-blue"><DashboardIcon name="clock" className="inline-icon" /></span>
        <p className="metric-label">Login</p>
      </div>
      <div className="attendance-analytics-combo-values">
        <div className="attendance-analytics-combo-item">
          <span className="attendance-analytics-combo-value">{lateCount ?? 0}</span>
          <span className="attendance-analytics-combo-sublabel">Late</span>
        </div>
        <div className="attendance-analytics-combo-item">
          <span className="attendance-analytics-combo-value">{earlyCount ?? 0}</span>
          <span className="attendance-analytics-combo-sublabel">Early</span>
        </div>
      </div>
    </article>
  );
}

const STAFF_STACKED_SERIES = [
  { key: "on_time_count", label: "On time", color: ATTENDANCE_DONUT_COLORS.onTime },
  { key: "late_count", label: "Late", color: ATTENDANCE_DONUT_COLORS.late },
  { key: "leave_count", label: "Leave", color: "#7C3AED" },
  { key: "early_departure_count", label: "Early departure", color: "#38BDF8" },
  { key: "absent_count", label: "Absent", color: ATTENDANCE_DONUT_COLORS.absent },
];
const STUDENT_STACKED_SERIES = STAFF_STACKED_SERIES.filter((series) => series.key !== "leave_count");

function trendToAttendancePoints(trend) {
  return (trend || []).map((bucket) => ({ label: bucket.period_label.split(" ")[0], value: bucket.attendance_percent }));
}

function trendToAbsenteeismPoints(trend) {
  // Exact, not approximated: _bucket_daily_stats's attendance_percent is
  // present/resolved and total_absent is the only other share of resolved,
  // so 100 - attendance_percent IS the absenteeism rate, never a separate
  // parallel calculation that could quietly disagree with it.
  return (trend || []).map((bucket) => ({
    label: bucket.period_label.split(" ")[0],
    value: Math.max(0, Math.round((100 - bucket.attendance_percent) * 10) / 10),
  }));
}

function PopulationDashboardSection({ title, stats, composition, compositionColor, trend, stackedSeries, kpis, onViewRegister }) {
  if (!stats) return null;
  const months = trend?.length || 0;
  return (
    <section className="app-panel attendance-analytics-dashboard-section">
      <div className="panel-head">
        <h3>{title}</h3>
        {stats.day_in_progress ? <span className="badge-pending">Day in progress</span> : null}
      </div>

      <div className="metric-grid attendance-analytics-kpi-grid">{kpis}</div>
      {onViewRegister ? (
        <button type="button" className="table-action attendance-analytics-register-link" onClick={onViewRegister}>
          View today's full register
        </button>
      ) : null}
      {stats.hours_and_lateness_cover_teachers_only ? (
        <p className="panel-empty">Hours/lateness/overtime figures reflect teaching staff only - non-teaching staff attendance is manually marked with no clock data to derive them from.</p>
      ) : null}

      <div className="attendance-analytics-chart-grid">
        <article className="app-panel attendance-analytics-chart-card">
          <div className="panel-head"><h4>Attendance by group</h4></div>
          <CompositionBarChart bars={composition} color={compositionColor} />
        </article>
        <article className="app-panel attendance-analytics-chart-card">
          <div className="panel-head"><h4>Overall attendance</h4><span className="panel-head-hint">Last {months} months</span></div>
          <TrendChart points={trendToAttendancePoints(trend)} color="#2563eb" />
        </article>
        <article className="app-panel attendance-analytics-chart-card">
          <div className="panel-head"><h4>Attendance statistics</h4><span className="panel-head-hint">Last {months} months</span></div>
          <StackedBarChart buckets={trend} series={stackedSeries} />
        </article>
        <article className="app-panel attendance-analytics-chart-card">
          <div className="panel-head"><h4>Absenteeism rate</h4><span className="panel-head-hint">Last {months} months</span></div>
          <TrendChart points={trendToAbsenteeismPoints(trend)} color="#F87171" area />
        </article>
      </div>
    </section>
  );
}

function AttendanceAnalyticsOverviewScreen({ session }) {
  const [date, setDate] = useState(() => new Date().toISOString().slice(0, 10));
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [drilldown, setDrilldown] = useState(null); // {population, status} | null
  const [refreshedAt, setRefreshedAt] = useState(null);
  const [refreshTick, setRefreshTick] = useState(0);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError("");
    (async () => {
      try {
        const result = await requestJson(session, "GET", `/api/attendance-analytics/dashboard/?date=${date}`);
        if (!cancelled) {
          setData(result);
          setRefreshedAt(new Date());
        }
      } catch (err) {
        if (!cancelled) setError(err.message || "Could not load attendance overview.");
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => { cancelled = true; };
  }, [session, date, refreshTick]);

  return (
    <section className="screen-grid">
      <div className="screen-hero">
        <div className="screen-hero-title-row">
          <h2>Attendance Analytics</h2>
          <div className="attendance-analytics-hero-controls">
            <input type="date" value={date} onChange={(event) => setDate(event.target.value)} className="attendance-analytics-date-input" />
            <button type="button" className="table-action" onClick={() => setRefreshTick((n) => n + 1)}>
              Refresh
            </button>
          </div>
        </div>
        <p>
          How many people reported to school today, and how attendance is performing.
          {refreshedAt ? ` Data refreshed at ${refreshedAt.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}.` : ""}
        </p>
      </div>

      <ScreenState loading={loading && !data} error={error} onRetry={() => setRefreshTick((n) => n + 1)} />

      {data?.staff ? (
        <PopulationDashboardSection
          title="Staff Attendance"
          stats={data.staff}
          composition={data.staff_composition}
          compositionColor="#2563eb"
          trend={data.staff_trend}
          stackedSeries={STAFF_STACKED_SERIES}
          onViewRegister={() => setDrilldown({ population: "staff", status: null })}
          kpis={[
            <LoginTimingCard
              key="login"
              lateCount={data.staff.present_late}
              earlyCount={data.staff.present_on_time}
              onClick={() => setDrilldown({ population: "staff", status: "login" })}
            />,
            <MetricCard key="overtime" label="Overtime hours" value={data.staff.overtime_hours ?? 0} icon="clock" tone="violet" />,
            <MetricCard key="leave" label="Unapproved leave" value={data.staff.pending_leave_count ?? 0} icon="requests" tone="amber" />,
            <MetricCard
              key="attendance"
              label="Attendance %"
              value={`${data.staff.attendance_percent}%`}
              icon="attendance"
              tone="green"
              onClick={() => setDrilldown({ population: "staff", status: "absent" })}
            />,
            <MetricCard key="hours" label="Total worked hours" value={data.staff.total_hours ?? "—"} icon="clock" tone="teal" />,
          ]}
        />
      ) : null}

      {data?.students ? (
        <PopulationDashboardSection
          title="Student Attendance"
          stats={data.students}
          composition={data.student_composition}
          compositionColor="#7c3aed"
          trend={data.student_trend}
          stackedSeries={STUDENT_STACKED_SERIES}
          onViewRegister={() => setDrilldown({ population: "student", status: null })}
          kpis={[
            <LoginTimingCard
              key="login"
              lateCount={data.students.present_late}
              earlyCount={data.students.present_on_time}
              onClick={() => setDrilldown({ population: "student", status: "login" })}
            />,
            <MetricCard
              key="attendance"
              label="Attendance %"
              value={`${data.students.attendance_percent}%`}
              icon="attendance"
              tone="green"
              onClick={() => setDrilldown({ population: "student", status: "absent" })}
            />,
            <MetricCard key="hours" label="Total hours present" value={data.students.total_hours ?? "—"} icon="clock" tone="teal" />,
            <MetricCard
              key="notout"
              label="Not yet clocked out"
              value={data.students.not_yet_clocked_out ?? 0}
              icon="clock"
              tone="indigo"
              onClick={() => setDrilldown({ population: "student", status: "not_yet_clocked_out" })}
            />,
            <MetricCard key="pending" label="Excused / pending" value={data.students.unresolved ?? 0} icon="requests" tone="amber" />,
          ]}
        />
      ) : null}

      {drilldown ? (
        <AttendanceAnalyticsDrilldownPanel
          session={session}
          population={drilldown.population}
          status={drilldown.status}
          date={date}
          onClose={() => setDrilldown(null)}
          onViewProfile={(id) => setDrilldown(null)}
        />
      ) : null}
    </section>
  );
}

const DRILLDOWN_TITLES = {
  late: "Late records",
  early: "Early / on-time records",
  absent: "Absent records",
  excused: "Excused records",
  not_yet_clocked_out: "Not yet clocked out",
  login: "Login timing",
};

function AttendanceAnalyticsDrilldownPanel({ session, population, status, date, onClose, onViewProfile }) {
  const isLoginView = status === "login";
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [profileTarget, setProfileTarget] = useState(null);
  const [correctionTarget, setCorrectionTarget] = useState(null);
  const [refreshKey, setRefreshKey] = useState(0);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError("");
    // Clicking a different KPI card while this panel is already open (it's
    // an inline panel, not a blocking modal, so the cards above stay
    // clickable) swaps `status`/`isLoginView` without unmounting this
    // component - reset `data` immediately so a render can never read the
    // previous fetch's shape (e.g. {results} vs {late, early}) against the
    // new one while the new request is in flight.
    setData(null);
    const fetchRegister = (statusValue) => {
      const params = new URLSearchParams({ population, date });
      if (statusValue) params.set("status", statusValue);
      return requestJson(session, "GET", `/api/attendance-analytics/daily/register/?${params.toString()}`);
    };
    (async () => {
      try {
        if (isLoginView) {
          const [late, early] = await Promise.all([fetchRegister("late"), fetchRegister("early")]);
          if (!cancelled) setData({ late: late?.results || [], early: early?.results || [] });
        } else {
          const result = await fetchRegister(status);
          if (!cancelled) setData(result);
        }
      } catch (err) {
        if (!cancelled) setError(err.message || "Could not load attendance records.");
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => { cancelled = true; };
  }, [session, population, status, date, refreshKey, isLoginView]);

  if (profileTarget) {
    return population === "student"
      ? <StudentAttendanceProfile session={session} studentId={profileTarget.split(":")[1]} onBack={() => setProfileTarget(null)} />
      : <StaffAttendanceProfile session={session} personId={profileTarget} onBack={() => setProfileTarget(null)} />;
  }

  const handleCorrect = (row) => {
    const [kind, personId] = row.id.split(":");
    setCorrectionTarget({ kind, personId, date });
  };
  const title = status ? (DRILLDOWN_TITLES[status] || `${status[0].toUpperCase()}${status.slice(1)} records`) : "All records";

  return (
    <article className="app-panel">
      <div className="panel-head">
        <h3>{title} - {date}</h3>
        <button type="button" className="table-action" onClick={onClose}>Close</button>
      </div>
      <ScreenState loading={loading} error={error} />
      {data && isLoginView ? (
        <>
          <section className="attendance-analytics-drilldown-group">
            <div className="panel-head">
              <h4>Late arrivals</h4>
              <span className="panel-head-hint">{(data.late || []).length}</span>
            </div>
            <AttendanceRegisterTable
              rows={data.late || []} onViewProfile={setProfileTarget} onCorrect={handleCorrect}
              emptyMessage="No one arrived late for this selection."
            />
          </section>
          <section className="attendance-analytics-drilldown-group">
            <div className="panel-head">
              <h4>Early / on-time arrivals</h4>
              <span className="panel-head-hint">{(data.early || []).length}</span>
            </div>
            <AttendanceRegisterTable
              rows={data.early || []} onViewProfile={setProfileTarget} onCorrect={handleCorrect}
              emptyMessage="No one arrived early or on time for this selection."
            />
          </section>
        </>
      ) : data ? (
        <AttendanceRegisterTable
          rows={data.results || []} onViewProfile={setProfileTarget} onCorrect={handleCorrect}
          emptyMessage={status === "not_yet_clocked_out" ? "Everyone present has already clocked out." : undefined}
        />
      ) : null}
      {correctionTarget ? (
        <AttendanceCorrectionModal
          session={session} {...correctionTarget}
          onClose={() => setCorrectionTarget(null)}
          onSaved={() => { setCorrectionTarget(null); setRefreshKey((k) => k + 1); }}
        />
      ) : null}
    </article>
  );
}

function AttendanceRegisterTable({ rows, onViewProfile, onCorrect, emptyMessage = "No records for this selection." }) {
  if (!rows || !rows.length) {
    return <p className="panel-empty">{emptyMessage}</p>;
  }
  return (
    <div className="table-scroll">
      <table className="data-table">
        <thead>
          <tr>
            <th>Name</th><th>ID</th><th>Class / Dept</th><th>First arrival</th><th>Last departure</th><th>Hours</th><th>Status</th><th />
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.id}>
              <td>{row.name}</td>
              <td>{row.identifier}</td>
              <td>{row.group_label}</td>
              <td>{row.first_arrival || "-"}</td>
              <td>{row.last_departure || "-"}</td>
              <td>{row.total_hours != null ? row.total_hours : "-"}</td>
              <td>
                <span className={`badge-status tone-${row.status}`}>{row.status}</span>
                {row.corrected ? (
                  <span className="badge-pending" title={`${row.corrected.reason} - ${row.corrected.actor}`}>corrected</span>
                ) : null}
              </td>
              <td>
                {onViewProfile ? <button type="button" className="table-action" onClick={() => onViewProfile(row.id)}>View Profile</button> : null}
                {onCorrect ? <button type="button" className="table-action" onClick={() => onCorrect(row)}>Correct</button> : null}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function AttendanceCorrectionModal({ session, kind, personId, date, onClose, onSaved }) {
  const [status, setStatus] = useState("present");
  const [clockIn, setClockIn] = useState("");
  const [clockOut, setClockOut] = useState("");
  const [reason, setReason] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  const statusOptions = kind === "staff"
    ? [["present", "Present"], ["absent", "Absent"], ["late", "Late"], ["half_day", "Half day"], ["excused", "Excused"]]
    : [["present", "Present"], ["absent", "Absent"]];

  const handleSave = async () => {
    if (!reason.trim()) {
      setError("A reason is required.");
      return;
    }
    setSaving(true);
    setError("");
    try {
      const payload = { kind, person_id: personId, date, reason: reason.trim(), status };
      if (kind !== "staff" && status !== "absent" && clockIn) payload.clock_in_at = new Date(clockIn).toISOString();
      if (kind !== "staff" && status !== "absent" && clockOut) payload.clock_out_at = new Date(clockOut).toISOString();
      await requestJson(session, "POST", "/api/attendance-analytics/correct/", payload);
      onSaved();
    } catch (err) {
      setError(err.message || "Could not save the correction.");
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="modal-overlay">
      <article className="app-panel edit-modal-card" role="dialog" aria-modal="true">
        <div className="panel-head">
          <h3>Correct attendance - {date}</h3>
          <button type="button" className="table-action" onClick={onClose}>Close</button>
        </div>
        <label className="panel-field">
          Status
          <select value={status} onChange={(event) => setStatus(event.target.value)}>
            {statusOptions.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select>
        </label>
        {kind !== "staff" && status !== "absent" ? (
          <>
            <label className="panel-field">
              Clock in
              <input type="datetime-local" value={clockIn} onChange={(event) => setClockIn(event.target.value)} />
            </label>
            <label className="panel-field">
              Clock out
              <input type="datetime-local" value={clockOut} onChange={(event) => setClockOut(event.target.value)} />
            </label>
          </>
        ) : null}
        <label className="panel-field">
          Reason (required)
          <textarea value={reason} onChange={(event) => setReason(event.target.value)} rows={3} />
        </label>
        {error ? <p className="form-error">{error}</p> : null}
        <button type="button" className="table-action" disabled={saving} onClick={handleSave}>
          {saving ? "Saving..." : "Save correction"}
        </button>
      </article>
    </div>
  );
}

function AttendanceAnalyticsDailyScreen({ session }) {
  const [population, setPopulation] = useState(session?.school?.attendance_analytics_scope === "staff_only" ? "staff" : "student");
  const [date, setDate] = useState(() => new Date().toISOString().slice(0, 10));
  const [statusFilter, setStatusFilter] = useState("");
  const [page, setPage] = useState(1);
  const [summary, setSummary] = useState(null);
  const [register, setRegister] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [profileTarget, setProfileTarget] = useState(null);
  const [correctionTarget, setCorrectionTarget] = useState(null);
  const [refreshKey, setRefreshKey] = useState(0);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError("");
    (async () => {
      try {
        const [summaryResult, registerResult] = await Promise.all([
          requestJson(session, "GET", `/api/attendance-analytics/daily/?population=${population}&date=${date}`),
          requestJson(session, "GET", `/api/attendance-analytics/daily/register/?${new URLSearchParams({ population, date, status: statusFilter, page }).toString()}`),
        ]);
        if (cancelled) return;
        setSummary(summaryResult);
        setRegister(registerResult);
      } catch (err) {
        if (!cancelled) setError(err.message || "Could not load daily analytics.");
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => { cancelled = true; };
  }, [session, population, date, statusFilter, page, refreshKey]);

  if (profileTarget) {
    return population === "student"
      ? <StudentAttendanceProfile session={session} studentId={profileTarget.split(":")[1]} onBack={() => setProfileTarget(null)} />
      : <StaffAttendanceProfile session={session} personId={profileTarget} onBack={() => setProfileTarget(null)} />;
  }

  const scope = session?.school?.attendance_analytics_scope || "both";

  return (
    <section className="screen-grid">
      <div className="screen-hero">
        <h2>Daily Attendance Analytics</h2>
        <p>Who was present, late, or absent on a given day.</p>
      </div>

      <div className="attendance-analytics-filter-row">
        {scope === "both" ? (
          <div className="segmented-toggle">
            <button type="button" className={population === "student" ? "active" : ""} onClick={() => { setPopulation("student"); setPage(1); }}>Students</button>
            <button type="button" className={population === "staff" ? "active" : ""} onClick={() => { setPopulation("staff"); setPage(1); }}>Staff</button>
          </div>
        ) : null}
        <input type="date" value={date} onChange={(event) => { setDate(event.target.value); setPage(1); }} />
        <select value={statusFilter} onChange={(event) => { setStatusFilter(event.target.value); setPage(1); }}>
          <option value="">All statuses</option>
          <option value="present">Present</option>
          <option value="absent">Absent</option>
          <option value="in_progress">In progress</option>
        </select>
      </div>

      <AttendanceReportExportButtons
        session={session}
        pdfEndpoint={`/api/attendance-analytics/reports/daily.pdf?population=${population}&date=${date}`}
        csvEndpoint={`/api/attendance-analytics/reports/daily.csv?population=${population}&date=${date}`}
        filenameBase={`attendance-daily-${population}-${date}`}
      />

      <ScreenState loading={loading && !summary} error={error} />

      {summary ? (
        <>
          <div className="metric-grid">
            <MetricCard label="Registered" value={summary.summary.total_registered} />
            <MetricCard label="Present" value={summary.summary.total_present} />
            <MetricCard label="Absent" value={summary.summary.total_absent} />
            <MetricCard label="Attendance %" value={`${summary.summary.attendance_percent}%`} />
          </div>
          <article className="app-panel">
            <DonutChart segments={attendanceDonutSegments(summary.donut)} total={summary.summary.total_registered} centerLabel={`${summary.summary.attendance_percent}%`} />
          </article>
          {summary.histogram && summary.histogram.length ? (
            <article className="app-panel">
              <h3>Arrival times</h3>
              <div className="attendance-analytics-histogram">
                {summary.histogram.map((bucket) => (
                  <div key={bucket.bucket_start} className="attendance-analytics-histogram-bar">
                    <div className="attendance-analytics-histogram-bar-fill" style={{ height: `${Math.min(100, bucket.count * 12)}px` }} />
                    <small>{bucket.bucket_start}</small>
                    <b>{bucket.count}</b>
                  </div>
                ))}
              </div>
            </article>
          ) : null}
        </>
      ) : null}

      {register ? (
        <article className="app-panel">
          <AttendanceRegisterTable
            rows={register.results} onViewProfile={setProfileTarget}
            onCorrect={(row) => {
              const [kind, personId] = row.id.split(":");
              setCorrectionTarget({ kind, personId, date });
            }}
          />
          <div className="table-pagination">
            <button type="button" className="table-action" disabled={page <= 1} onClick={() => setPage((p) => p - 1)}>Previous</button>
            <span>Page {register.page}</span>
            <button type="button" className="table-action" disabled={register.results.length < register.page_size} onClick={() => setPage((p) => p + 1)}>Next</button>
          </div>
        </article>
      ) : null}
      {correctionTarget ? (
        <AttendanceCorrectionModal
          session={session} {...correctionTarget}
          onClose={() => setCorrectionTarget(null)}
          onSaved={() => { setCorrectionTarget(null); setRefreshKey((k) => k + 1); }}
        />
      ) : null}
    </section>
  );
}

function AttendancePeriodStatsGrid({ stats }) {
  return (
    <div className="metric-grid">
      <MetricCard label="Days present" value={stats.days_present} />
      <MetricCard label="Days absent" value={stats.days_absent} />
      <MetricCard label="Expected days" value={stats.expected_working_days} />
      {stats.late_arrivals != null ? <MetricCard label="Late arrivals" value={stats.late_arrivals} /> : null}
      {stats.early_departures != null ? <MetricCard label="Early departures" value={stats.early_departures} /> : null}
      {stats.total_hours != null ? <MetricCard label="Total hours" value={stats.total_hours} /> : null}
      {stats.average_hours_per_day != null ? <MetricCard label="Avg hours/day" value={stats.average_hours_per_day} /> : null}
      {stats.average_arrival_time ? <MetricCard label="Avg arrival" value={stats.average_arrival_time} /> : null}
      {stats.average_departure_time ? <MetricCard label="Avg departure" value={stats.average_departure_time} /> : null}
    </div>
  );
}

const ATTENDANCE_PERIOD_OPTIONS = [["daily", "Today"], ["weekly", "This week"], ["monthly", "This month"], ["termly", "This term"]];

function StaffAttendanceProfile({ session, personId, onBack }) {
  const [period, setPeriod] = useState("termly");
  const [profile, setProfile] = useState(null);
  const [history, setHistory] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [correctionDate, setCorrectionDate] = useState(null);
  const [refreshKey, setRefreshKey] = useState(0);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError("");
    (async () => {
      try {
        const [profileResult, historyResult] = await Promise.all([
          requestJson(session, "GET", `/api/attendance-analytics/staff/${personId}/?period=${period}`),
          requestJson(session, "GET", `/api/attendance-analytics/staff/${personId}/history/?period=${period}`),
        ]);
        if (cancelled) return;
        setProfile(profileResult);
        setHistory(historyResult);
      } catch (err) {
        if (!cancelled) setError(err.message || "Could not load this staff member's attendance.");
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => { cancelled = true; };
  }, [session, personId, period, refreshKey]);

  const [kind, rawId] = personId.split(":");

  return (
    <section className="screen-grid">
      <div className="screen-hero">
        <button type="button" className="table-action" onClick={onBack}>&larr; Back</button>
        <h2>{profile?.person?.name || "Staff Attendance"}</h2>
        {profile ? (
          <p>
            {profile.person.designation || "Staff"}
            {profile.person.department ? ` - ${profile.person.department}` : ""}
            {profile.kind === "non_teaching" ? " (manually marked attendance)" : ""}
          </p>
        ) : null}
      </div>
      <div className="segmented-toggle">
        {ATTENDANCE_PERIOD_OPTIONS.map(([value, label]) => (
          <button key={value} type="button" className={period === value ? "active" : ""} onClick={() => setPeriod(value)}>{label}</button>
        ))}
      </div>
      <AttendanceReportExportButtons
        session={session}
        pdfEndpoint={`/api/attendance-analytics/reports/staff/${personId}.pdf?period=${period}`}
        csvEndpoint={`/api/attendance-analytics/reports/staff/${personId}.csv?period=${period}`}
        filenameBase={`attendance-staff-${rawId}-${period}`}
      />
      <ScreenState loading={loading && !profile} error={error} />
      {profile ? (
        <>
          <article className="app-panel">
            <DonutChart
              segments={[{ key: "present", value: profile.stats.days_present, color: ATTENDANCE_DONUT_COLORS.onTime, label: "Present" }]}
              total={profile.stats.expected_working_days}
              centerLabel={`${profile.stats.attendance_percent}%`}
              centerSubLabel="attendance"
              showLegend={false}
            />
          </article>
          <AttendancePeriodStatsGrid stats={profile.stats} />
        </>
      ) : null}
      {history && history.results.length > 1 ? (
        <article className="app-panel">
          <h3>Attendance performance over time</h3>
          <TrendChart points={cumulativeAttendanceTrend(history.results)} />
        </article>
      ) : null}
      {history ? (
        <article className="app-panel">
          <AttendanceRegisterTable
            rows={history.results.map((r) => ({ ...r, name: r.date, identifier: "" }))}
            onCorrect={(row) => setCorrectionDate(row.date)}
          />
        </article>
      ) : null}
      {correctionDate ? (
        <AttendanceCorrectionModal
          session={session} kind={kind === "teacher" ? "teacher" : "staff"} personId={rawId} date={correctionDate}
          onClose={() => setCorrectionDate(null)}
          onSaved={() => { setCorrectionDate(null); setRefreshKey((k) => k + 1); }}
        />
      ) : null}
    </section>
  );
}

function StudentAttendanceProfile({ session, studentId, onBack }) {
  const [period, setPeriod] = useState("termly");
  const [profile, setProfile] = useState(null);
  const [history, setHistory] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [correctionDate, setCorrectionDate] = useState(null);
  const [refreshKey, setRefreshKey] = useState(0);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError("");
    (async () => {
      try {
        const [profileResult, historyResult] = await Promise.all([
          requestJson(session, "GET", `/api/attendance-analytics/students/${studentId}/?period=${period}`),
          requestJson(session, "GET", `/api/attendance-analytics/students/${studentId}/history/?period=${period}`),
        ]);
        if (cancelled) return;
        setProfile(profileResult);
        setHistory(historyResult);
      } catch (err) {
        if (!cancelled) setError(err.message || "Could not load this student's attendance.");
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => { cancelled = true; };
  }, [session, studentId, period, refreshKey]);

  return (
    <section className="screen-grid">
      <div className="screen-hero">
        <button type="button" className="table-action" onClick={onBack}>&larr; Back</button>
        <h2>{profile?.person?.name || "Student Attendance"}</h2>
        {profile ? <p>{profile.person.class_name} {profile.person.arm} - {profile.person.admission_number}</p> : null}
      </div>
      <div className="segmented-toggle">
        {ATTENDANCE_PERIOD_OPTIONS.map(([value, label]) => (
          <button key={value} type="button" className={period === value ? "active" : ""} onClick={() => setPeriod(value)}>{label}</button>
        ))}
      </div>
      <AttendanceReportExportButtons
        session={session}
        pdfEndpoint={`/api/attendance-analytics/reports/students/${studentId}.pdf?period=${period}`}
        csvEndpoint={`/api/attendance-analytics/reports/students/${studentId}.csv?period=${period}`}
        filenameBase={`attendance-student-${studentId}-${period}`}
      />
      <ScreenState loading={loading && !profile} error={error} />
      {profile ? (
        <>
          <article className="app-panel">
            <DonutChart
              segments={[{ key: "present", value: profile.stats.days_present, color: ATTENDANCE_DONUT_COLORS.onTime, label: "Present" }]}
              total={profile.stats.expected_working_days}
              centerLabel={`${profile.stats.attendance_percent}%`}
              centerSubLabel="attendance"
              showLegend={false}
            />
          </article>
          <AttendancePeriodStatsGrid stats={profile.stats} />
        </>
      ) : null}
      {history && history.results.length > 1 ? (
        <article className="app-panel">
          <h3>Attendance performance over time</h3>
          <TrendChart points={cumulativeAttendanceTrend(history.results)} />
        </article>
      ) : null}
      {history ? (
        <article className="app-panel">
          <AttendanceRegisterTable
            rows={history.results.map((r) => ({ ...r, name: r.date, identifier: "" }))}
            onCorrect={(row) => setCorrectionDate(row.date)}
          />
        </article>
      ) : null}
      {correctionDate ? (
        <AttendanceCorrectionModal
          session={session} kind="student" personId={studentId} date={correctionDate}
          onClose={() => setCorrectionDate(null)}
          onSaved={() => { setCorrectionDate(null); setRefreshKey((k) => k + 1); }}
        />
      ) : null}
    </section>
  );
}

const RANKING_LABELS = {
  most_punctual: "Most Punctual",
  highest_attendance: "Highest Attendance",
  lowest_attendance: "Lowest Attendance",
  highest_hours: "Most Hours Worked",
  most_late_arrivals: "Most Late Arrivals",
};

// Which field on a ranking entry holds its ranked value, and how to render
// it - keyed to the ranking's own name since _top() always names that field
// after the thing it ranked by (see rankings() in attendance_analytics).
const RANKING_VALUE = {
  most_punctual: (p) => `${p.late_arrivals} late`,
  highest_attendance: (p) => `${p.attendance_percent}%`,
  lowest_attendance: (p) => `${p.attendance_percent}%`,
  highest_hours: (p) => `${p.total_hours} hrs`,
  most_late_arrivals: (p) => `${p.late_arrivals} late`,
};

function AttendanceAnalyticsTermScreen({ session }) {
  const [population, setPopulation] = useState(session?.school?.attendance_analytics_scope === "staff_only" ? "staff" : "student");
  const [granularity, setGranularity] = useState("weekly");
  const [overview, setOverview] = useState(null);
  const [trends, setTrends] = useState(null);
  const [rankings, setRankings] = useState(null);
  const [groups, setGroups] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [profileTarget, setProfileTarget] = useState(null);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError("");
    (async () => {
      try {
        const [overviewResult, trendsResult, rankingsResult, groupsResult] = await Promise.all([
          requestJson(session, "GET", "/api/attendance-analytics/term/"),
          requestJson(session, "GET", `/api/attendance-analytics/term/trends/?population=${population}&granularity=${granularity}`),
          requestJson(session, "GET", `/api/attendance-analytics/term/rankings/?population=${population}`),
          requestJson(session, "GET", `/api/attendance-analytics/class-department/?population=${population}`),
        ]);
        if (cancelled) return;
        setOverview(overviewResult);
        setTrends(trendsResult);
        setRankings(rankingsResult);
        setGroups(groupsResult);
      } catch (err) {
        if (!cancelled) setError(err.message || "Could not load termly analytics.");
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => { cancelled = true; };
  }, [session, population, granularity]);

  if (profileTarget) {
    return population === "student"
      ? <StudentAttendanceProfile session={session} studentId={profileTarget} onBack={() => setProfileTarget(null)} />
      // group_label is "Teaching" only for teachers (see _teacher_people) -
      // rankings don't otherwise carry which of the two staff kinds an
      // entry is, so this is the one place that distinction is inferred
      // rather than given directly by the API.
      : <StaffAttendanceProfile session={session} personId={profileTarget} onBack={() => setProfileTarget(null)} />;
  }

  const scope = session?.school?.attendance_analytics_scope || "both";

  return (
    <section className="screen-grid">
      <div className="screen-hero">
        <h2>Termly Reports</h2>
        <p>Attendance performance across the whole term - trends, rankings, and class/department comparisons.</p>
      </div>

      <div className="attendance-analytics-filter-row">
        {scope === "both" ? (
          <div className="segmented-toggle">
            <button type="button" className={population === "student" ? "active" : ""} onClick={() => setPopulation("student")}>Students</button>
            <button type="button" className={population === "staff" ? "active" : ""} onClick={() => setPopulation("staff")}>Staff</button>
          </div>
        ) : null}
        <div className="segmented-toggle">
          <button type="button" className={granularity === "weekly" ? "active" : ""} onClick={() => setGranularity("weekly")}>Weekly</button>
          <button type="button" className={granularity === "monthly" ? "active" : ""} onClick={() => setGranularity("monthly")}>Monthly</button>
        </div>
      </div>

      <AttendanceReportExportButtons
        session={session}
        pdfEndpoint="/api/attendance-analytics/reports/termly.pdf"
        filenameBase="attendance-termly-report"
      />
      <AttendanceReportExportButtons
        session={session}
        pdfEndpoint={`/api/attendance-analytics/reports/class-department.pdf?population=${population}`}
        csvEndpoint={`/api/attendance-analytics/reports/class-department.csv?population=${population}`}
        filenameBase={`attendance-${population === "student" ? "class" : "department"}-comparison`}
      />

      <ScreenState loading={loading && !overview} error={error} />

      {overview ? (
        <article className="app-panel">
          <div className="panel-head">
            <h3>{overview.term.name || "Current term"}</h3>
            <span>{overview.term.start_date} to {overview.term.end_date} - {overview.term.expected_working_days} expected working days</span>
          </div>
          <div className="attendance-analytics-population-grid">
            {overview.staff ? (
              <article className="app-panel attendance-analytics-population-card">
                <h4>Staff</h4>
                <DonutChart
                  segments={[{ key: "present", value: overview.staff.total_days_present, color: ATTENDANCE_DONUT_COLORS.onTime, label: "Present" }]}
                  total={overview.staff.total_days_present + overview.staff.total_absences}
                  centerLabel={`${overview.staff.average_attendance_percent}%`} centerSubLabel="attendance" showLegend={false}
                />
                <div className="metric-grid">
                  <MetricCard label="Total staff" value={overview.staff.total_people} />
                  <MetricCard label="Days present" value={overview.staff.total_days_present} />
                  <MetricCard label="Absences" value={overview.staff.total_absences} />
                  {overview.staff.total_hours != null ? <MetricCard label="Total hours" value={overview.staff.total_hours} /> : null}
                </div>
              </article>
            ) : null}
            {overview.students ? (
              <article className="app-panel attendance-analytics-population-card">
                <h4>Students</h4>
                <DonutChart
                  segments={[{ key: "present", value: overview.students.total_days_present, color: ATTENDANCE_DONUT_COLORS.onTime, label: "Present" }]}
                  total={overview.students.total_days_present + overview.students.total_absences}
                  centerLabel={`${overview.students.average_attendance_percent}%`} centerSubLabel="attendance" showLegend={false}
                />
                <div className="metric-grid">
                  <MetricCard label="Total students" value={overview.students.total_people} />
                  <MetricCard label="Days present" value={overview.students.total_days_present} />
                  <MetricCard label="Absences" value={overview.students.total_absences} />
                </div>
              </article>
            ) : null}
          </div>
        </article>
      ) : null}

      {trends ? (
        <article className="app-panel">
          <h3>Attendance trend</h3>
          <TrendChart points={trends.trends.map((t) => ({ label: t.period_label.replace("Week of ", ""), value: t.attendance_percent }))} />
        </article>
      ) : null}

      {rankings ? (
        <article className="app-panel">
          <h3>Rankings</h3>
          <div className="attendance-analytics-rankings-grid">
            {Object.entries(rankings.rankings).map(([key, list]) => (
              <div key={key} className="attendance-analytics-ranking-list">
                <h4>{RANKING_LABELS[key] || key}</h4>
                {list.length ? (
                  <ol>
                    {list.map((p) => (
                      <li key={p.id}>
                        <button
                          type="button" className="table-action"
                          onClick={() => setProfileTarget(population === "student" ? p.id : `${p.group_label === "Teaching" ? "teacher" : "staff"}:${p.id}`)}
                        >
                          {p.name}
                        </button>
                        {" - "}{RANKING_VALUE[key] ? RANKING_VALUE[key](p) : ""}
                      </li>
                    ))}
                  </ol>
                ) : <p className="panel-empty">No data for this period.</p>}
              </div>
            ))}
          </div>
        </article>
      ) : null}

      {groups ? (
        <article className="app-panel">
          <h3>{population === "student" ? "Class comparison" : "Department comparison"}</h3>
          <div className="table-scroll">
            <table className="data-table">
              <thead>
                <tr><th>{population === "student" ? "Class" : "Department"}</th><th>Total</th><th>Present</th><th>Attendance %</th></tr>
              </thead>
              <tbody>
                {groups.groups.map((g) => (
                  <tr key={g.group_label}>
                    <td>{g.group_label}</td><td>{g.total_people}</td><td>{g.total_present}</td><td>{g.attendance_percent}%</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </article>
      ) : null}
    </section>
  );
}

export {
  TermTransitionPopup,
  PhoneVerificationBanner,
  BranchSwitcher,
  AdminDashboardScreen,
  AdminPerformanceHeatmapScreen,
  AttendanceAnalyticsOverviewScreen,
  AttendanceAnalyticsDailyScreen,
  AttendanceAnalyticsTermScreen,
  StaffAttendanceProfile,
  StudentAttendanceProfile,
  AdminFinanceScreen,
  AdminExamResultsScreen,
  AdminTimetablesScreen,
  AdminResultsScreen,
  AdminTableScreen,
  AdminClassesScreen,
  AdminHRPayrollScreen,
  AdminPayrollScreen,
  AdminNonTeachingStaffScreen,
  AdminHRActivityScreen,
  AdminIdCardsScreen,
  AdminDocumentsScreen,
  AdminDocumentCustomizationScreen,
  AdminSettingsScreen,
  AdminParentsScreen,
  AdminStudentsScreen,
  AdminTeachersScreen,
  AdminEnrollmentsScreen,
  AdminMessagesScreen,
  AdminDatabaseImportScreen,
  AdminLoanApplicationScreen,
  AdminComplianceScreen,
  AdminServiceAgreementScreen,
  AdminSmsWalletScreen,
  AdminLicenseScreen,
  CbtLicenseLockScreen,
};

// ─── Child Monitor (standalone, kept for reference) ──────────────────────────

function usePaystackPopup() {
  const [loaded, setLoaded] = useState(!!window.PaystackPop);
  useEffect(() => {
    if (window.PaystackPop) { setLoaded(true); return; }
    const script = document.createElement("script");
    script.src = "https://js.paystack.co/v1/inline.js";
    script.onload = () => setLoaded(true);
    document.head.appendChild(script);
    return () => {};
  }, []);
  return loaded;
}

function AdminKidsMonitorScreen({ data, loading, error, onRetry, onInitiate, onVerify, onDeactivate, session }) {
  const [confirm, confirmDialog] = useConfirm();
  const [paying, setPaying] = useState(null);
  const paystackReady = usePaystackPopup();

  const parents = data?.parents || [];
  const publicKey = data?.paystack_public_key || "";
  const price = data?.price || 1000;

  if (loading && !data) return <section className="screen-grid"><div className="panel"><p className="panel-empty">Loading Kids Monitor…</p></div></section>;
  if (error) return (
    <section className="screen-grid">
      <div className="panel">
        <p className="panel-empty">{error}</p>
        <button type="button" className="btn" onClick={onRetry}>Retry</button>
      </div>
    </section>
  );

  const handleToggleOn = async (parent) => {
    if (!paystackReady) {
      alert("Payment system not ready yet. Please wait a moment and try again.");
      return;
    }
    setPaying(parent.id);
    try {
      const result = await onInitiate(parent.id);
      if (!result?.success) {
        alert(result?.message || "Failed to initiate payment.");
        return;
      }
      if (result.already_paid && result.monitor_active) {
        alert(result.message || "Child Monitor activated from your previous payment.");
        await onVerify(parent.id, result.reference);
        return;
      }
      const verifyPayment = (tx) => {
        const ref = tx?.reference || result.reference;
        onVerify(parent.id, ref).then((verifyResult) => {
          if (!verifyResult?.success) {
            alert(verifyResult?.message || "Payment verification failed. Contact support.");
          }
        });
      };
      const handler = window.PaystackPop.setup({
        key: publicKey,
        email: parent.email,
        amount: price * 100,
        ref: result.reference,
        metadata: { parent_id: parent.id, type: "kids_monitor" },
        // Paystack inline v1 fires `callback`; keep onSuccess for v2 compatibility.
        callback: verifyPayment,
        onSuccess: verifyPayment,
        onClose: () => {},
        onCancel: () => {},
      });
      handler.openIframe();
    } catch {
      alert("An error occurred. Please try again.");
    } finally {
      setPaying(null);
    }
  };

  const handleToggleOff = async (parent) => {
    const ok = await confirm({
      title: "Deactivate Kids Monitor",
      message: `Stop SMS attendance alerts for ${parent.name}? You'll need to pay again to re-enable.`,
      confirmLabel: "Deactivate",
      danger: true,
    });
    if (!ok) return;
    const result = await onDeactivate(parent.id);
    if (!result?.success) alert(result?.message || "Failed to deactivate.");
  };

  return (
    <section className="screen-grid">
      {confirmDialog}
      <div className="panel km-header-panel">
        <div className="km-header">
          <div>
            <h2 className="panel-title">Kids Monitor</h2>
            <p className="panel-subtitle">
              Enable SMS attendance alerts for parents — ₦{price.toLocaleString()} per parent.
              When a child&apos;s attendance is marked (present, absent or late), the parent receives an instant SMS.
            </p>
          </div>
          <div className="km-stats">
            <div className="km-stat-card">
              <span className="km-stat-num">{parents.filter((p) => p.monitor_active).length}</span>
              <span className="km-stat-label">Active</span>
            </div>
            <div className="km-stat-card">
              <span className="km-stat-num">{parents.length}</span>
              <span className="km-stat-label">Total Parents</span>
            </div>
          </div>
        </div>
      </div>

      <div className="panel">
        {!parents.length ? (
          <p className="panel-empty">No parents in the directory yet. Add parents first.</p>
        ) : (
          <div className="table-responsive">
            <table className="data-table km-table">
              <thead>
                <tr>
                  <th>Parent</th>
                  <th>Phone</th>
                  <th>Ward(s)</th>
                  <th>Kids Monitor</th>
                </tr>
              </thead>
              <tbody>
                {parents.map((parent) => (
                  <tr key={parent.id}>
                    <td>
                      <strong>{parent.name}</strong>
                      <small>{parent.email}</small>
                    </td>
                    <td>{parent.phone || <span className="text-muted">—</span>}</td>
                    <td>
                      {parent.wards.length ? (
                        <div className="km-wards">
                          {parent.wards.map((w, i) => (
                            <span key={i} className="km-ward-chip">
                              {w.name} <em>{w.class_name}</em>
                            </span>
                          ))}
                        </div>
                      ) : (
                        <span className="text-muted">No wards linked</span>
                      )}
                    </td>
                    <td>
                      <div className="km-toggle-cell">
                        {parent.monitor_active ? (
                          <>
                            <span className="km-badge km-badge--active">Active</span>
                            <button
                              type="button"
                              className="btn btn-sm btn-outline-danger"
                              onClick={() => handleToggleOff(parent)}
                            >
                              Deactivate
                            </button>
                          </>
                        ) : (
                          <button
                            type="button"
                            className={`btn btn-sm btn-primary km-enable-btn${paying === parent.id ? " loading" : ""}`}
                            onClick={() => handleToggleOn(parent)}
                            disabled={paying === parent.id || !parent.phone}
                            title={!parent.phone ? "Parent has no phone number on file" : ""}
                          >
                            {paying === parent.id ? <><Spinner size={12} /> Processing...</> : `Enable — ₦${price.toLocaleString()}`}
                          </button>
                        )}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </section>
  );
}



