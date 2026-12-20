import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  LayoutDashboard, TrendingUp, DollarSign, Receipt, CalendarCheck,
  Briefcase, UserCheck, GraduationCap, Users, CreditCard, FileText,
  BookOpen, School, FileCheck, BarChart2, Upload, MessageSquare,
  Settings, LogOut, Bell, ChevronDown, ChevronRight, Menu, X,
  Banknote, LifeBuoy, CalendarClock, MessageCircle, ShieldCheck, FileSignature,
  Package, Archive, Palette, KeyRound, Wallet, Trophy, Search, Pencil,
  FilePlus2, ClipboardList, Monitor, PieChart,
} from "lucide-react";
import Signin from "./Schooldom/src/SignIn";
import DeveloperPortal from "./DeveloperPortal";

import ResourceCenter from "./ResourceCenter";

import FAQPage from "./FAQPage";
import PrivacyPolicyPage from "./PrivacyPolicyPage.jsx";

import TermsConditionsPage from "./TermsConditionsPage";
import PricingPage from "./PricingPage";
import AiChatWidget from "./AiChatWidget";
import AccentPickerWidget from "./AccentPickerWidget";
import { AttendanceModule, IdCardAttendanceScanner, ScannerAppDownloadBanner, StudentQrAttendanceScanner, TeacherQRCodeAttendancePage } from "./components/Attendance";
import ExamCBT from "./components/ExamCBT/ExamCBT";
import ExamsList from "./components/ExamCBT/ExamsList";
import ExamResult from "./components/ExamCBT/ExamResult";
import ExamGroupPicker from "./components/ExamCBT/ExamGroupPicker";
import FormattedTextarea from "./components/FormattedTextarea";
import ExamSubmissionModal from "./components/ExamSubmissionModal";
import SidebarSearch from "./components/SidebarSearch";
import SignaturePad from "./components/SignaturePad";
import NotepadEditor from "./components/NotepadEditor";
import RichQuizText from "./components/RichQuizText";
import {
  SESSION_KEY,
  LEGACY_SESSION_KEY,
  UI_THEME_KEY,
  PENDING_AUTH_REDIRECT_KEY,
  API_BASE_URL,
  ID_CARD_VERIFY_PATH,
  PUBLIC_ROUTES,
  AUTH_ROUTES,
  STUDENT_POLL_INTERVAL_MS,
  TEACHER_POLL_INTERVAL_MS,
  DEFAULT_POLL_INTERVAL_MS,
  MESSAGE_POLL_INTERVAL_MS,
  TEACHER_ATTENDANCE_PREFIX,
  ADMIN_ROUTES,
  ACCOUNTANT_ROUTES,
  ADMIN_ROUTE_SET,
  ADMIN_ROUTE_REDIRECTS,
  ADMIN_ENDPOINTS,
  STUDENT_ROUTES,
  STUDENT_ROUTE_SET,
  RECOMMENDED_SUBJECT_GROUPS,
} from "./appConstants";
import {
  MultiSelectBox,
  normalizePath,
  isTeacherAttendanceScanPath,
  isStudentExamPath,
  getTeacherAttendanceToken,
  readStoredSession,
  clearStoredSession,
  writeStoredSession,
  readStoredTheme,
  refreshAccessToken,
  isFileLike,
  payloadContainsFile,
  buildFormData,
  formatApiError,
  requestJson,
  SCHOOL_DATA_MUTATED_EVENT,
  AUTH_EXPIRED_EVENT,
  fetchDashboardSnapshot,
  postJson,
  copyToClipboard,
  formatDate,
  DateOfBirthInput,
  userDisplayName,
  userInitials,
  userRoleLabel,
  resolveSchoolBrand,
  SchoolBrand,
  roleLabel,
  BellIcon,
  FilterIcon,
  ThemeModeIcon,
  DashboardIcon,
  MetricCard,
  academicGroupLabels,
  ScreenState,
  OFFLINE_DRAFTS_KEY,
  OFFLINE_EXAM_CREATE_QUEUE_KEY,
  readOfflineDrafts,
  writeOfflineDrafts,
  readOfflineExamCreateQueue,
  writeOfflineExamCreateQueue,
  queueOfflineExamCreate,
  MessageInboxPanel,
  OngoingMeetingsBanner,
  GlobalNotificationBell,
  GlobalHomeButton,
  StudentOfflineExamPage,
  TimetableGridTable,
  Spinner,
  ReportCardSheet,
  resolveDocumentTheme,
  downloadPrintablePng,
  downloadPrintablePdf,
  CurrentTermBadge,
  TermCountdownWidget,
  TopbarClock,
  describeReceiptOutcome,
  LanguageSwitcher,
  traitSelectionToMap,
  traitMapToEntries,
} from "./AppShared";
import { TeacherExamManager, TeacherExamBuilder, TeacherPastExamsPanel, ClassMessageComposer, TheoryGradingPanel } from "./TeacherExamPanels";
import { getLastActiveExamId, clearLastActiveExamId } from "./examBuilderDraft";
import TeacherShell from "./teacher/TeacherShell";
import TeacherHome from "./teacher/TeacherHome";
import TeacherTimetable from "./teacher/TeacherTimetable";
import TeacherAttendance, { TeacherAttendanceInfo } from "./teacher/TeacherAttendance";
import { Avatar, EmptyState, MetricTile, PageHeader, pluralize, toneIndex } from "./teacher/TeacherKit";
import { TeacherLoading, TeacherLoadError } from "./teacher/TeacherLoading";
const AdminAiAssistantScreen = lazy(() => import("./AiAssistantScreen"));
const AdminExpenseTrackerScreen = lazy(() => import("./ExpenseTracker"));
const AdminInventoryScreen = lazy(() => import("./components/Inventory/InventoryScreen"));
const AdminAlumniScreen = lazy(() => import("./components/Alumni/AlumniScreen"));
const lazyAdminScreen = (exportName) =>
  lazy(() => import("./AdminScreens").then((module) => ({ default: module[exportName] })));
const ProprietorShell = lazy(() => import("./ProprietorScreens").then((module) => ({ default: module.ProprietorShell })));

const IdCardVerificationPage = lazyAdminScreen("IdCardVerificationPage");
const StudentIdCardPreview = lazyAdminScreen("IdCardPreview");
const AdminPerformanceHeatmapScreen = lazyAdminScreen("AdminPerformanceHeatmapScreen");
const AttendanceAnalyticsOverviewScreen = lazyAdminScreen("AttendanceAnalyticsOverviewScreen");
const AttendanceAnalyticsDailyScreen = lazyAdminScreen("AttendanceAnalyticsDailyScreen");
const AttendanceAnalyticsTermScreen = lazyAdminScreen("AttendanceAnalyticsTermScreen");
const AdminFinanceScreen = lazyAdminScreen("AdminFinanceScreen");
const AdminExamResultsScreen = lazyAdminScreen("AdminExamResultsScreen");
const AdminTimetablesScreen = lazyAdminScreen("AdminTimetablesScreen");
const AdminResultsScreen = lazyAdminScreen("AdminResultsScreen");
const AdminTableScreen = lazyAdminScreen("AdminTableScreen");
const AdminClassesScreen = lazyAdminScreen("AdminClassesScreen");
const TermTransitionPopup = lazyAdminScreen("TermTransitionPopup");
const PhoneVerificationBanner = lazyAdminScreen("PhoneVerificationBanner");
const BranchSwitcher = lazyAdminScreen("BranchSwitcher");
const AdminHRPayrollScreen = lazyAdminScreen("AdminHRPayrollScreen");
const AdminPayrollScreen = lazyAdminScreen("AdminPayrollScreen");
const AdminNonTeachingStaffScreen = lazyAdminScreen("AdminNonTeachingStaffScreen");
const AdminHRActivityScreen = lazyAdminScreen("AdminHRActivityScreen");
const AdminIdCardsScreen = lazyAdminScreen("AdminIdCardsScreen");
const AdminDocumentsScreen = lazyAdminScreen("AdminDocumentsScreen");
const AdminDocumentCustomizationScreen = lazyAdminScreen("AdminDocumentCustomizationScreen");
const AdminSettingsScreen = lazyAdminScreen("AdminSettingsScreen");
const AdminLicenseScreen = lazyAdminScreen("AdminLicenseScreen");
const CbtLicenseLockScreen = lazyAdminScreen("CbtLicenseLockScreen");
const AdminStudentsScreen = lazyAdminScreen("AdminStudentsScreen");
const AdminParentsScreen = lazyAdminScreen("AdminParentsScreen");
const AdminTeachersScreen = lazyAdminScreen("AdminTeachersScreen");
const AdminEnrollmentsScreen = lazyAdminScreen("AdminEnrollmentsScreen");
const AdminMessagesScreen = lazyAdminScreen("AdminMessagesScreen");
const AdminDatabaseImportScreen = lazyAdminScreen("AdminDatabaseImportScreen");
const AdminLoanApplicationScreen = lazyAdminScreen("AdminLoanApplicationScreen");
const AdminComplianceScreen = lazyAdminScreen("AdminComplianceScreen");
const AdminServiceAgreementScreen = lazyAdminScreen("AdminServiceAgreementScreen");
const AdminSmsWalletScreen = lazyAdminScreen("AdminSmsWalletScreen");
const SupportCenterPanel = lazyAdminScreen("SupportCenterPanel");

const NAIRA_SYMBOL = "\u20A6";
const DAILY_PERSONAL_QUESTION_LIMIT = 20;
// Rows the admin Students directory loads per page (matches students_snapshot).
const STUDENT_DIRECTORY_PAGE_SIZE = 15;
const ADMIN_ACTIVITY_LOG_KEY = "schooldom.admin_activity_notifications";
const STUDENT_CBT_DESKTOP_PATH = "/student-cbt";
const TEACHER_TAB_STORAGE_KEY = "schooldom.teacher_active_tab";
const APP_BASE_PATH = import.meta.env.VITE_APP_BASE_PATH || "/app";
const LANDING_PAGE_URL =
  import.meta.env.VITE_LANDING_PAGE_URL ||
  (import.meta.env.DEV ? "http://localhost:5175/" : "/");

function getBrowserPath(targetPath) {
  const nextPath = normalizePath(targetPath || "/");
  if (nextPath === "/") {
    return APP_BASE_PATH === "/" ? "/" : `${APP_BASE_PATH}/`;
  }
  const base = APP_BASE_PATH.replace(/\/+$/, "") || "";
  return `${base}${nextPath}`;
}

function getClientRoute(pathname) {
  const browserPath = normalizePath(pathname || "/");
  const base = APP_BASE_PATH.replace(/\/+$/, "") || "";
  if (browserPath === "/") {
    return "/";
  }
  if (base && browserPath.startsWith(`${base}/`)) {
    return browserPath.slice(base.length) || "/";
  }
  return browserPath;
}

function isMobileQuizViewport() {
  if (typeof window === "undefined" || !window.matchMedia) return false;
  return window.matchMedia("(max-width: 900px) and (pointer: coarse)").matches;
}

async function requestLandscapeForPersonalQuiz() {
  if (!isMobileQuizViewport()) return;
  try {
    await window.screen?.orientation?.lock?.("landscape");
  } catch {
    // Mobile browsers may only allow orientation lock for installed/fullscreen apps.
  }
}

function collectAttendanceDeviceInfo() {
  const screenSize = window.screen ? `${window.screen.width}x${window.screen.height}` : "unknown-screen";
  return [
    navigator.userAgent,
    `platform=${navigator.platform || "unknown"}`,
    `language=${navigator.language || "unknown"}`,
    `timezone=${Intl.DateTimeFormat().resolvedOptions().timeZone || "unknown"}`,
    `screen=${screenSize}`,
  ].join(" | ");
}

function requestAttendancePosition() {
  return new Promise((resolve, reject) => {
    if (!("geolocation" in navigator)) {
      reject(new Error("This device does not support browser location services."));
      return;
    }
    navigator.geolocation.getCurrentPosition(resolve, reject, {
      enableHighAccuracy: true,
      timeout: 15000,
      maximumAge: 0,
    });
  });
}

async function getTeacherAttendanceLocationPayload() {
  let position;
  try {
    position = await requestAttendancePosition();
  } catch (locationError) {
    if (locationError?.code === 1) {
      throw new Error("Location permission was denied. Enable location access before marking attendance.");
    }
    if (locationError?.code === 2) {
      throw new Error("Location is unavailable. Turn on GPS/location services before marking attendance.");
    }
    if (locationError?.code === 3) {
      throw new Error("Location request timed out. Move to an open area and try again.");
    }
    throw new Error(locationError?.message || "Enable location services before marking attendance.");
  }

  const { latitude, longitude, accuracy } = position.coords;
  return {
    latitude,
    longitude,
    accuracy,
    address: `${latitude.toFixed(6)}, ${longitude.toFixed(6)}`,
    device_info: collectAttendanceDeviceInfo(),
  };
}

function adminActivityLogKey(session) {
  const schoolCode =
    session?.school_code ||
    session?.schoolCode ||
    session?.school?.school_code ||
    session?.school?.schoolCode ||
    session?.user?.tenant?.schema_name ||
    session?.user?.tenant?.school_code ||
    session?.user?.tenant_id ||
    session?.user?.tenant ||
    "global";
  const userId = session?.user?.id || session?.user?.email || "anonymous";
  return `${ADMIN_ACTIVITY_LOG_KEY}.${String(schoolCode).toLowerCase()}.${userId}`;
}

function readAdminActivityLog(session) {
  if (typeof window === "undefined") return [];
  const storageKey = adminActivityLogKey(session);
  try {
    return JSON.parse(window.localStorage.getItem(storageKey) || "[]");
  } catch {
    window.localStorage.removeItem(storageKey);
    return [];
  }
}

function writeAdminActivityLog(session, items) {
  if (typeof window === "undefined") return;
  window.localStorage.setItem(adminActivityLogKey(session), JSON.stringify(items.slice(0, 80)));
}

function createAdminActivityNotification(payload = {}, actor = {}) {
  return {
    id: `activity-${Date.now()}-${Math.random().toString(16).slice(2)}`,
    category: payload.category || "System",
    module: payload.module || "Admin Activity",
    user: payload.user || userDisplayName(actor) || "SchoolDom Admin",
    role: payload.role || roleLabel(actor?.role) || "Admin",
    action: payload.action || "Updated platform records.",
    status: payload.status || "Success",
    priority: payload.priority || "Medium",
    tone: payload.tone || "info",
    createdAt: new Date().toISOString(),
    isRead: false,
    source: "admin-activity",
  };
}

function idCardDate(value) {
  if (!value) {
    return "";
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
  return value || "";
}

const CBT_ENTRY_CACHE_KEY = "schooldom.student_cbt_entry_cache";

function cbtEntryCacheKey(studentId, pin) {
  return `${String(studentId || "").trim().toLowerCase()}::${String(pin || "").trim().toUpperCase()}`;
}

function readCbtEntryCache() {
  try {
    return JSON.parse(window.localStorage.getItem(CBT_ENTRY_CACHE_KEY) || "{}");
  } catch {
    window.localStorage.removeItem(CBT_ENTRY_CACHE_KEY);
    return {};
  }
}

function writeCbtEntryCache(cache) {
  window.localStorage.setItem(CBT_ENTRY_CACHE_KEY, JSON.stringify(cache));
}

function StudentCbtEntry({ onEntry }) {
  const [studentId, setStudentId] = useState("");
  const [examPin, setExamPin] = useState("");
  const [error, setError] = useState("");
  const [offlineNotice, setOfflineNotice] = useState("");
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    clearStoredSession();
  }, []);

  const canSubmit = studentId.trim().length > 0 && examPin.trim().length > 0 && !submitting;

  const handleSubmit = async (event) => {
    event.preventDefault();
    if (!canSubmit) return;
    setSubmitting(true);
    setError("");
    setOfflineNotice("");
    const normalizedPin = examPin.trim().toUpperCase();
    const cacheKey = cbtEntryCacheKey(studentId, normalizedPin);

    try {
      const response = await fetch(`${API_BASE_URL}/api/exams/cbt-entry/`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          student_id: studentId.trim(),
          exam_pin: normalizedPin,
          is_offline: false,
          device_id: window.schoolDomDesktop?.client || window.navigator.userAgent,
        }),
      });
      const payload = await response.json().catch(() => ({}));
      // A group PIN entry deliberately has no attempt_id yet - the student
      // hasn't picked a subject - so that check must not apply to it.
      if (!response.ok || !payload?.success || !payload?.session || !(payload?.is_group ? payload?.exams : payload?.attempt_id)) {
        throw new Error(payload?.message || payload?.error || "Could not open this CBT exam.");
      }
      const nextSession = {
        ...payload.session,
        auth_mode: "cbt_entry",
        ...(payload.is_group ? { group_exams: payload.exams, group_title: payload.group?.title || "" } : {}),
      };
      window.sessionStorage.setItem(SESSION_KEY, JSON.stringify(nextSession));
      const cache = readCbtEntryCache();
      cache[cacheKey] = payload.is_group
        ? {
            is_group: true,
            group: payload.group,
            exams: payload.exams,
            session: nextSession,
            student_id: studentId.trim(),
            exam_pin: normalizedPin,
            cached_at: new Date().toISOString(),
          }
        : {
            attempt_id: payload.attempt_id,
            exam_id: payload.exam_id,
            session: nextSession,
            student_id: studentId.trim(),
            exam_pin: normalizedPin,
            cached_at: new Date().toISOString(),
          };
      writeCbtEntryCache(cache);
      onEntry?.(nextSession, payload.attempt_id, payload);
    } catch (entryError) {
      const cached = readCbtEntryCache()[cacheKey];
      if (cached?.is_group && cached?.session) {
        window.sessionStorage.setItem(SESSION_KEY, JSON.stringify(cached.session));
        setOfflineNotice("Offline mode: reopening the last exam group saved on this computer.");
        onEntry?.({ ...cached.session, auth_mode: "cbt_entry" }, null, { is_group: true, group: cached.group, exams: cached.exams });
        return;
      }
      if (cached?.attempt_id && cached?.session) {
        window.sessionStorage.setItem(SESSION_KEY, JSON.stringify(cached.session));
        setOfflineNotice("Offline mode: reopening the last exam package saved on this computer.");
        onEntry?.({ ...cached.session, auth_mode: "cbt_entry" }, cached.attempt_id);
        return;
      }
      setError(entryError.message || "Could not open this CBT exam. Check the admin server connection.");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <main className="student-cbt-entry-page">
      <section className="student-cbt-entry-card">
        <SchoolBrand school={{ name: "SchoolDom" }} subtitle="Student Exam App" compact />
        <form onSubmit={handleSubmit} className="student-cbt-entry-form">
          <label>
            Student ID
            <input
              value={studentId}
              onChange={(event) => {
                setStudentId(event.target.value);
                setError("");
              }}
              autoComplete="off"
              autoFocus
            />
          </label>
          <label>
            Exam PIN
            <input
              value={examPin}
              onChange={(event) => {
                setExamPin(event.target.value.replace(/\D/g, ""));
                setError("");
              }}
              autoComplete="one-time-code"
              inputMode="numeric"
              pattern="[0-9]*"
            />
          </label>
          {error ? <p className="form-feedback error">{error}</p> : null}
          {offlineNotice ? <p className="form-feedback success">{offlineNotice}</p> : null}
          <button type="submit" disabled={!canSubmit}>
            {submitting ? <><Spinner /> Opening exam...</> : "Open Exam"}
          </button>
        </form>
      </section>
    </main>
  );
}

// "25 Sep" from an ISO date; falls back to the raw text.
function shortDate(value) {
  const parsed = new Date(`${String(value || "").slice(0, 10)}T00:00:00`);
  return Number.isNaN(parsed.getTime()) ? String(value || "") : parsed.toLocaleDateString(undefined, { day: "numeric", month: "short" });
}

// A coloured status chip for HR rows (approved / pending / rejected ...).
function StatusChip({ status }) {
  const { t } = useTranslation();
  const value = String(status || "").toLowerCase();
  const tone = ["approved", "paid", "present", "completed"].includes(value)
    ? "approved"
    : ["pending", "late", "processing"].includes(value)
      ? "pending"
      : ["rejected", "absent", "declined", "cancelled"].includes(value)
        ? "rejected"
        : "unknown";
  return <span className={`pill status-${tone} ts-statuschip`}>{value ? t(value.replace(/_/g, " ")) : "—"}</span>;
}

function RecordList({ title, rows = [], render, onSelect, emptyText }) {
  const { t } = useTranslation();
  return (
    <article className="app-panel">
      <h3>{title}</h3>
      {rows.length > 0 ? (
        <ul className="panel-list">
          {rows.map((item, index) => (
            <li key={item.id ?? `${title}-${index}`}>
              {onSelect ? (
                <button type="button" className="table-action ghost" onClick={() => onSelect(item)}>
                  {render(item)}
                </button>
              ) : (
                render(item)
              )}
            </li>
          ))}
        </ul>
      ) : (
        <p className="panel-empty">{emptyText || t("No records found.")}</p>
      )}
    </article>
  );
}

function AutoGrowTextarea({ value, onChange, rows = 2, className = "", ...props }) {
  const textareaRef = useRef(null);

  useEffect(() => {
    const textarea = textareaRef.current;
    if (!textarea) return;
    textarea.style.height = "auto";
    textarea.style.height = `${textarea.scrollHeight}px`;
  }, [value]);

  return (
    <textarea
      {...props}
      ref={textareaRef}
      className={`auto-grow-textarea ${className}`.trim()}
      value={value}
      onChange={onChange}
      rows={rows}
    />
  );
}

function LessonPlanDetailDialog({ plan, onClose, itemLabel = "Lesson plan", title }) {
  if (!plan) return null;
  const resolvedTitle = title || `${itemLabel} details`;
  const sections = [
    ["Summary", plan.description || plan.body || plan.content],
    ["Objectives", plan.objectives],
    ["Activities", plan.activities],
    ["Resources", plan.resources],
    ["Assessment", plan.assessment],
    [`Teacher ${itemLabel.toLowerCase()}`, plan.notes],
  ].filter(([, content]) => content);

  return (
    <div className="lesson-plan-dialog-backdrop" role="presentation" onClick={onClose}>
      <article
        className="lesson-plan-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="lesson-plan-dialog-title"
        onClick={(event) => event.stopPropagation()}
      >
        <div className="lesson-plan-dialog-head">
          <div>
            <p className="quiz-kicker">Week {plan.week_number}</p>
            <h3 id="lesson-plan-dialog-title">{plan.title || resolvedTitle}</h3>
            <small>
              {[plan.subject, plan.class_name, plan.term, plan.academic_year].filter(Boolean).join(" - ")}
            </small>
          </div>
          <button type="button" className="table-action ghost" onClick={onClose}>Close</button>
        </div>
        <div className="lesson-plan-dialog-meta">
          <span>{plan.status || "planned"}</span>
          <span>{plan.teacher ? `Teacher: ${plan.teacher}` : resolvedTitle}</span>
          {plan.updated_at ? <span>Updated: {formatDate(plan.updated_at)}</span> : null}
        </div>
        {plan.attachment_url ? (
          <a className="table-action" href={plan.attachment_url} target="_blank" rel="noreferrer">
            📎 {plan.attachment_name || "Attached file"}
          </a>
        ) : null}
        {sections.length ? (
          <div className="lesson-plan-dialog-sections">
            {sections.map(([label, content]) => (
              <section key={label} className="scheme-plan-section">
                <h5>{label}</h5>
                <p><RichQuizText text={content} /></p>
              </section>
            ))}
          </div>
        ) : (
          <p className="panel-empty">No additional details have been added for this week.</p>
        )}
      </article>
    </div>
  );
}

function StudentSchemeOfWorkPanel({ session, onNavigate, standalone = false }) {
  const [planning, setPlanning] = useState(null);
  const [error, setError] = useState("");
  const [selectedPlan, setSelectedPlan] = useState(null);

  const loadPlanning = useCallback(async () => {
    setError("");
    try {
      const response = await requestJson(session, "GET", "/api/app/academic/planning/");
      setPlanning(response || {});
    } catch (loadError) {
      setError(loadError.message || "Could not load scheme of work.");
    }
  }, [session]);

  useEffect(() => {
    if (session) {
      loadPlanning();
    }
  }, [loadPlanning, session]);

  const nonK12 = isNonK12School(session, planning);
  const planningItemLabel = nonK12 ? "Course outline" : "Lesson plan";
  const plans = planning?.lesson_plans || [];
  const grouped = plans.reduce((acc, plan) => {
    const key = plan.subject || "General";
    acc[key] = acc[key] || [];
    acc[key].push(plan);
    return acc;
  }, {});

  return (
    <section className={standalone ? "academic-page" : "student-panel academic-plan-panel"}>
      {standalone ? (
        <header className="academic-page-hero">
          <div>
            <p className="quiz-kicker">Academic planning</p>
            <h1>Scheme of Work</h1>
            <p>Weekly subject plans aligned with the active term and academic year.</p>
          </div>
          <button type="button" className="pill-button ghost" onClick={() => onNavigate?.("/dashboard")}>
            Back to dashboard
          </button>
        </header>
      ) : null}
      <div className={standalone ? "student-panel academic-plan-panel" : ""}>
      <div className="student-panel-head">
        <div>
          <h3>Scheme of Work</h3>
          <p className="student-panel-sub">
            {planning?.active_term?.name || "Active term"} - {planning?.active_year?.name || "Academic year"}
          </p>
        </div>
        <span className="student-pill">
          {planning?.progress?.latest_week ? `Latest plan: Week ${planning.progress.latest_week}` : "No plans yet"}
        </span>
      </div>
      {error ? <p className="form-feedback error">{error}</p> : null}
      {!planning ? (
        <p className="panel-empty">Loading scheme of work...</p>
      ) : plans.length === 0 ? (
        <p className="panel-empty">No scheme of work has been published for your class yet.</p>
      ) : (
        <div className="scheme-subject-grid">
          {Object.entries(grouped).map(([subject, subjectPlans]) => (
            <article key={subject} className="scheme-subject-card">
              <h4>{subject}</h4>
              {subjectPlans.map((plan) => (
                <article key={plan.id} className="scheme-week-detail">
                  <button type="button" className="scheme-week-row scheme-week-button" onClick={() => setSelectedPlan(plan)}>
                    <span>Week {plan.week_number}</span>
                    <strong>{plan.title}</strong>
                    <small>{plan.status}</small>
                    <em>View full details</em>
                  </button>
                </article>
              ))}
            </article>
          ))}
        </div>
      )}
      </div>
      <LessonPlanDetailDialog plan={selectedPlan} onClose={() => setSelectedPlan(null)} itemLabel={planningItemLabel} />
    </section>
  );
}

function sameOriginMediaUrl(url) {
  if (!url) return "";
  try {
    const parsed = new URL(url, window.location.origin);
    if (parsed.pathname.startsWith("/media/")) return parsed.pathname + parsed.search;
    return url;
  } catch {
    return url;
  }
}

function StudentAvatar({ src, name, initials, className = "student-avatar" }) {
  const [failed, setFailed] = useState(false);
  useEffect(() => { setFailed(false); }, [src]);
  return (
    <div className={className}>
      {src && !failed ? (
        <img src={src} alt={`${name} avatar`} onError={() => setFailed(true)} />
      ) : (
        <span aria-hidden="true">{initials}</span>
      )}
    </div>
  );
}

// Shared by both StudentDashboard's sidebar and StudentPageShell's sidebar so
// the two independently-rendered student nav lists (and page search) can't
// drift out of sync with each other.
function buildStudentSearchItems(nonK12School, personalQuizEnabled = true) {
  const items = [{ id: "/dashboard", label: "Dashboard", icon: LayoutDashboard }];
  if (nonK12School) items.push({ id: "/attendance", label: "Attendance", icon: CalendarCheck });
  items.push(
    { id: "/fees", label: "School Fees", icon: DollarSign },
    { id: "/id-card", label: "ID Card", icon: CreditCard }
  );
  if (personalQuizEnabled) items.push({ id: "/quizzes", label: "Assessment", icon: FileCheck });
  items.push(
    { id: "/exams", label: "Exams", icon: FileText },
    { id: "/academic-planning", label: "Scheme", icon: BookOpen },
    { id: "/timetable", label: "Timetable", icon: CalendarClock },
    { id: "/messages", label: "Messages", icon: MessageSquare },
    { id: "/results", label: "Results", icon: BarChart2 }
  );
  return items.map((item) => ({ ...item, section: "Student Workspace" }));
}

function StudentDashboard({
  data = {},
  student = {},
  onPromptResponse,
  onOpenOfflineWorkspace,
  onCheckResults,
  onMessageSend,
  onMarkMessageRead,
  onDeleteMessage,
  onRefresh,
  isRefreshing,
  onSignOut,
  scrollTargets = {},
  onNavigate,
  session,
  themePreference,
  onThemeChange,
}) {
  const { t } = useTranslation();
  const dashboardData = data || {};
  const attendance = dashboardData.attendance || {};
  const school = resolveSchoolBrand(dashboardData.school, session?.school, session);
  const documentTheme = resolveDocumentTheme(dashboardData.school, session?.school);
  const nonK12School = isNonK12School(session, dashboardData);
  const personalQuizEnabled = session?.school?.personal_quiz_enabled !== false;
  const groupLabels = academicGroupLabels(school);
  const prompts = dashboardData.question_prompts || [];
  const results = dashboardData.recent_results || [];
  const exams = dashboardData.upcoming_exams || [];
  const subjects = dashboardData.subjects || [];
  const dailyQuiz = dashboardData.daily_personal_quiz || {};
  const fees = dashboardData.fees || [];
  const idCard = dashboardData.id_card || {};
  const paymentInstructions = dashboardData.payment_instructions || {};
  const currentTerm = student.term || dashboardData.active_term?.name || "No active term";

  const [reportCard, setReportCard] = useState(null);
  const [reportError, setReportError] = useState("");
  const [reportOpen, setReportOpen] = useState(false);
  const [reportLoading, setReportLoading] = useState(false);
  const [reportPdfBusy, setReportPdfBusy] = useState(false);
  const [reportPdfError, setReportPdfError] = useState("");
  // Set by the one-click "Download PDF" button: the PDF is captured from the
  // rendered report card, so when the report isn't on screen yet the download
  // has to wait until it has loaded and drawn (see the effect below).
  const [reportPdfRequested, setReportPdfRequested] = useState(false);
  const [navOpen, setNavOpen] = useState(false);
  // Lets CSS hide the floating accent / AI / bell buttons while the phone
  // drawer is open (they otherwise sit on top of it).
  useEffect(() => {
    document.body.classList.toggle("student-nav-open", navOpen);
    return () => document.body.classList.remove("student-nav-open");
  }, [navOpen]);
  const [profileOpen, setProfileOpen] = useState(false);
  const [paymentFeedback, setPaymentFeedback] = useState("");

  const today = new Date();
  const todayLabel = today.toLocaleDateString([], { weekday: "long" });
  const pendingAssignments = prompts.filter((prompt) => !prompt.is_answered).length;
  const attendanceHistory = attendance.history || [];
  const presentCount = attendanceHistory.filter((record) => record.status === "present").length;
  const attendancePercent =
    attendanceHistory.length > 0
      ? Math.round((presentCount / attendanceHistory.length) * 100)
      : attendance.today
        ? 100
        : 0;

  const sortedExams = [...exams].sort((a, b) => {
    const aDate = a.start_date || a.due_date || a.date;
    const bDate = b.start_date || b.due_date || b.date;
    return new Date(aDate || 0) - new Date(bDate || 0);
  });

  const upcomingExam = sortedExams[0];
  const examRows = sortedExams.slice(0, 5);
  const feeCurrency = NAIRA_SYMBOL;
  const expectedFees = fees.reduce((sum, fee) => sum + Number(fee.amount || 0), 0);
  const paidFees = fees.reduce((sum, fee) => sum + Number(fee.amount_paid || 0), 0);
  const remainingFees = fees.reduce((sum, fee) => sum + Number(fee.remaining_balance ?? Math.max(Number(fee.amount || 0) - Number(fee.amount_paid || 0), 0)), 0);
  const overpaymentBalance = Number(dashboardData.wallet?.balance || 0);
  const formatFeeAmount = (value) => `${feeCurrency}${Number(value || 0).toLocaleString()}`;

  const studentName = student.name || "Student";
  const schoolMotto = school.motto || school.tagline || "";
  const profilePicture = sameOriginMediaUrl(student.profile_picture);
  const initials = userInitials({ full_name: studentName });
  const activityRole = nonK12School ? "" : (student.extra_curricular_activity_title || "");
  const activityStars = student.extra_curricular_activity_star_label || (student.extra_curricular_activity_stars ? `${student.extra_curricular_activity_stars} stars` : "");
  const activityRoleLabel = activityRole ? `${activityRole}${activityStars ? ` - ${activityStars}` : ""}` : "";
  const profileRows = [
    [t("Full Name"), studentName],
    [t("Student ID"), student.student_id || student.admission_number],
    [groupLabels.singular, student.class_name],
    [t("Term"), currentTerm],
    [t("Email"), student.email],
    [t("Phone"), student.phone],
    [t("Gender"), genderDisplay(student.gender)],
    [t("Date of Birth"), idCardDate(student.date_of_birth)],
    [t("Admission Date"), idCardDate(student.admission_date)],
    [t("State of Origin"), student.state_of_origin],
    [t("Local Government"), student.local_government],
    [t("Student Type"), student.student_type],
    ...(nonK12School ? [] : [[t("Activity Role"), activityRole], [t("Activity Stars"), activityStars]]),
    [t("Blood Group"), student.blood_group],
    [t("Disability"), student.disability],
    [t("Guardian Name"), student.guardian_name],
    [t("Guardian Phone"), student.guardian_phone],
    [t("Guardian Email"), student.guardian_email],
    [t("Guardian Relation"), student.guardian_relation],
    [t("Second Guardian Name"), student.second_guardian_name],
    [t("Second Guardian Phone"), student.second_guardian_phone],
    [t("Second Guardian Email"), student.second_guardian_email],
    [t("Second Guardian Relation"), student.second_guardian_relation],
    [t("Home Address"), student.home_address],
  ];
  const unreadInbox = Number(dashboardData.metrics?.unread_inbox ?? 0);

  const fmtDate = (value) => {
    if (!value) {
      return "-";
    }
    try {
      return new Date(value).toLocaleDateString([], { month: "short", day: "numeric" });
    } catch (error) {
      return String(value);
    }
  };

  const fmtTime = (value) => {
    if (!value) {
      return "-";
    }
    try {
      return new Date(value).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
    } catch (error) {
      return String(value);
    }
  };

  const handleResultsClick = async () => {
    if (!onCheckResults) {
      return;
    }
    setReportOpen(true);
    if (reportLoading) {
      return;
    }
    setReportLoading(true);
    setReportError("");
    try {
      const payload = await onCheckResults();
      if (!payload?.report_card) {
        throw new Error("No report card is available yet. Check back soon.");
      }
      setReportCard(payload.report_card);
    } catch (loadError) {
      setReportCard(null);
      setReportError(loadError.message || "Could not load your results.");
    } finally {
      setReportLoading(false);
    }
  };

  const reportHasScores = Boolean(reportCard?.scores?.length);

  const handleDownloadReportPdf = async () => {
    setReportPdfBusy(true);
    setReportPdfError("");
    try {
      await downloadPrintablePdf(
        "student-dashboard-report-card-image",
        `report-card-${reportCard?.student?.student_id || student.student_id || "student"}.pdf`,
        "Report Card",
        resolveDocumentTheme(reportCard?.school, dashboardData.school, session?.school)
      );
    } catch (pdfError) {
      setReportPdfError(pdfError.message || "Could not generate the report card PDF.");
    } finally {
      setReportPdfBusy(false);
    }
  };

  // One-click download from the Exams panel: use the report if it is already
  // loaded, otherwise load it first, then download once it has rendered.
  const handleResultsPdfClick = () => {
    if (reportPdfBusy || reportLoading || (!onCheckResults && !reportCard)) {
      return;
    }
    setReportPdfError("");
    setReportPdfRequested(true);
    setReportOpen(true);
    if (!reportCard) {
      handleResultsClick();
    }
  };

  useEffect(() => {
    if (!reportPdfRequested || reportLoading) {
      return;
    }
    if (reportOpen && reportHasScores) {
      setReportPdfRequested(false);
      handleDownloadReportPdf();
    } else if (reportError || reportCard) {
      // Loaded, but there is nothing to print - the report panel already says
      // why ("No subjects have been scored yet" / the load error).
      setReportPdfRequested(false);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [reportPdfRequested, reportLoading, reportOpen, reportHasScores, reportError, reportCard]);

  const statCards = [
    {
      key: "assignments",
      label: "Assignments",
      value: pendingAssignments || 0,
      detail: `${prompts.length} total`,
      tone: "amber",
    },
    {
      key: "attendance",
      label: "Attendance",
      value: attendancePercent ? `${attendancePercent}%` : "-",
      detail: attendance.today ? `Today: ${attendance.today.status}` : nonK12School ? "Scan QR to mark today" : "Awaiting school attendance",
      tone: "emerald",
    },
    {
      key: "results",
      label: "CBT Exams Completed",
      value: results.length || 0,
      detail: results.length ? "Ask your teacher for your result" : "No exams completed yet",
      tone: "gold",
    },
    {
      key: "upcoming",
      label: "Upcoming Exam",
      value: upcomingExam ? upcomingExam.subject || upcomingExam.title : "None",
      detail: upcomingExam ? fmtDate(upcomingExam.start_date || upcomingExam.due_date) : "No exam scheduled",
      tone: "indigo",
    },
    {
      key: "subjects",
      label: "Subjects Offered",
      value: subjects.length || 0,
      detail: subjects.length ? subjects.slice(0, 2).map((subject) => subject.code || subject.name).join(", ") : "No subjects assigned",
      tone: "blue",
    },
    ...(nonK12School ? [] : [{
      key: "activity-role",
      label: "Activity Role",
      value: activityRole || "None",
      detail: activityStars || "No stars assigned",
      tone: "gold",
    }]),
    ...(personalQuizEnabled ? [{
      key: "daily-quiz",
      label: "Daily Assessment",
      value: `${dailyQuiz.completed_today ?? 0}/${dailyQuiz.total_subjects ?? subjects.length}`,
      detail: `Streak: ${dailyQuiz.streak_days || 0} day${Number(dailyQuiz.streak_days || 0) === 1 ? "" : "s"}`,
      tone: "indigo",
    }] : []),
    {
      key: "fees",
      label: "Fees Left",
      value: formatFeeAmount(remainingFees),
      detail: expectedFees ? `${formatFeeAmount(paidFees)} paid of ${formatFeeAmount(expectedFees)}` : "No fees assigned",
      tone: remainingFees > 0 ? "amber" : "emerald",
    },
  ];

  const go = (path) => {
    if (onNavigate) {
      onNavigate(path);
    }
  };
  const studentSearchItems = useMemo(
    () => buildStudentSearchItems(nonK12School, personalQuizEnabled),
    [nonK12School, personalQuizEnabled]
  );
  const handleStudentSearchSelect = (item) => {
    go(item.id);
    setNavOpen(false);
  };
  const copyPaymentText = async (value) => {
    if (!value) return;
    const copied = await copyToClipboard(value);
    setPaymentFeedback(copied ? "Copied to clipboard." : `Copy this: ${value}`);
  };

  return (
    <div className={`student-shell ${navOpen ? "nav-open" : ""}`}>
      <aside className="student-sidebar">
        <div className="student-sidebar-head">
          <div className="student-sidebar-head-row">
            <span>{t("Student Workspace")}</span>
            {onThemeChange ? (
              <button
                type="button"
                className="student-sidebar-theme-btn"
                onClick={() => onThemeChange(themePreference === "dark" ? "light" : "dark")}
                aria-label={`Switch to ${themePreference === "dark" ? "light" : "dark"} theme`}
                title={`Switch to ${themePreference === "dark" ? "light" : "dark"} theme`}
              >
                <ThemeModeIcon mode={themePreference} className="inline-icon" />
              </button>
            ) : null}
            <LanguageSwitcher className="student-sidebar-theme-btn" />
          </div>
          <strong>{studentName}</strong>
          <small>{student.class_name || groupLabels.unassigned} - {activityRoleLabel || school?.name || "SchoolDom"}</small>
        </div>
        <SidebarSearch items={studentSearchItems} onSelect={handleStudentSearchSelect} placeholder="Search pages..." />
        <nav className="student-nav">
          <button
            className="student-nav-item active"
            type="button"
            onClick={() => { go("/dashboard"); setNavOpen(false); }}
          >
            <DashboardIcon name="home" className="inline-icon" />
            <span>{t("Dashboard")}</span>
          </button>
          {nonK12School ? (
            <button
              className="student-nav-item"
              type="button"
              onClick={() => { go("/attendance"); setNavOpen(false); }}
            >
              <DashboardIcon name="attendance" className="inline-icon" />
              <span>{t("Attendance")}</span>
            </button>
          ) : null}
          <button
            className="student-nav-item"
            type="button"
            onClick={() => { go("/fees"); setNavOpen(false); }}
          >
            <DashboardIcon name="money" className="inline-icon" />
            <span>{t("School Fees")}</span>
          </button>
          <button
            className="student-nav-item"
            type="button"
            onClick={() => { go("/id-card"); setNavOpen(false); }}
          >
            <DashboardIcon name="id" className="inline-icon" />
            <span>{t("ID Card")}</span>
            {idCard.is_new ? <strong className="student-pill notification-badge">New</strong> : null}
          </button>
          <button
            className="student-nav-item"
            type="button"
            onClick={() => { go("/quizzes"); setNavOpen(false); }}
          >
            <DashboardIcon name="exam" className="inline-icon" />
            <span>{t("Assessment")}</span>
          </button>
          <button
            className="student-nav-item"
            type="button"
            onClick={() => { go("/exams"); setNavOpen(false); }}
          >
            <DashboardIcon name="calendar" className="inline-icon" />
            <span>{t("Exams")}</span>
          </button>
          <button
            className="student-nav-item"
            type="button"
            onClick={() => { go("/academic-planning"); setNavOpen(false); }}
          >
            <DashboardIcon name="planning" className="inline-icon" />
            <span>{t("Scheme")}</span>
          </button>
          <button
            className="student-nav-item"
            type="button"
            onClick={() => { go("/timetable"); setNavOpen(false); }}
          >
            <DashboardIcon name="clock" className="inline-icon" />
            <span>{t("Timetable")}</span>
          </button>
          <button
            className="student-nav-item"
            type="button"
            onClick={() => { go("/messages"); setNavOpen(false); }}
          >
            <BellIcon className="inline-icon" />
            <span>{t("Messages")}</span>
            {unreadInbox > 0 ? <strong className="student-pill notification-badge">{unreadInbox > 99 ? "99+" : unreadInbox}</strong> : null}
          </button>
          <button
            className="student-nav-item"
            type="button"
            onClick={() => { go("/results"); setNavOpen(false); }}
          >
            <DashboardIcon name="results" className="inline-icon" />
            <span>{t("Results")}</span>
          </button>
        </nav>
        <div className="student-sidebar-footer">
          <button
            type="button"
            className="student-sidebar-profile"
            onClick={() => {
              setProfileOpen(true);
              setNavOpen(false);
            }}
            aria-label="View profile information"
            title="View profile information"
          >
            <StudentAvatar src={profilePicture} name={studentName} initials={initials} />
            <div>
              <strong>{studentName}</strong>
              <small>{student.email || "Student"}</small>
            </div>
          </button>
          {onSignOut ? (
            <button className="student-sidebar-signout" type="button" onClick={onSignOut}>
              {t("Sign out")}
            </button>
          ) : null}
        </div>
      </aside>

      <main className="student-main">
        <div className="student-main-topbar">
          <div className="student-topbar-left">
            <button
              type="button"
              className="student-menu-toggle"
              onClick={() => setNavOpen(!navOpen)}
              aria-label="Toggle navigation menu"
            >
              <span className="menu-bars" aria-hidden="true">
                <span />
                <span />
                <span />
              </span>
            </button>
            <p className="topbar-kicker">{t("Student Workspace")}</p>
          </div>
            <div className="student-user-chip">
              <div className="student-user-meta">
                <p>{studentName}</p>
                <small>{student.email || "Student"}</small>
              </div>
            </div>
            <div className="student-topbar-actions">
              <CurrentTermBadge session={session} />
              <span className="student-status-pill">{t("Dashboard")}</span>
              {onThemeChange ? (
                <button
                  type="button"
                  className="student-topbar-theme-btn"
                  onClick={() => onThemeChange(themePreference === "dark" ? "light" : "dark")}
                  aria-label={`Switch to ${themePreference === "dark" ? "light" : "dark"} theme`}
                  title={`Switch to ${themePreference === "dark" ? "light" : "dark"} theme`}
                >
                  <ThemeModeIcon mode={themePreference} className="inline-icon" />
                </button>
              ) : null}
              <LanguageSwitcher className="student-topbar-theme-btn" />
            </div>
        </div>

        <section className="student-hero">
          <div>
            <p className="student-hero-kicker">{t("Welcome back")}</p>
            <h1>
              {studentName}
            </h1>
            <p className="student-hero-meta">
              {groupLabels.singular}: {student.class_name || groupLabels.unassigned} - Term: {currentTerm} - Today:{" "}
              {todayLabel}
            </p>
            {schoolMotto ? <p className="dashboard-school-motto">{schoolMotto}</p> : null}
          </div>
          <div className="student-hero-actions">
            <span className={`student-status-pill status-${attendance.today?.status || "unmarked"}`}>
              {attendance.today ? `Marked ${attendance.today.status}` : nonK12School ? t("Scan QR attendance") : t("Attendance not marked")}
            </span>
            {nonK12School ? (
              <button
                type="button"
                className="student-link-btn"
                onClick={() => onNavigate?.("/attendance")}
              >
                {t("Mark attendance")}
              </button>
            ) : null}
            <button
              type="button"
              className="student-primary-btn"
              onClick={() => onNavigate?.("/exams")}
            >
              {t("Open exams")}
            </button>
          </div>
        </section>

        <OngoingMeetingsBanner meetings={dashboardData.ongoing_meetings || []} />

        <TermCountdownWidget session={session} />

        <section className="student-stats-grid student-dashboard-stats">
          {statCards.map((card) => (
            <article key={card.key} className={`student-card tone-${card.tone}`}>
              <span className="student-card-label">{t(card.label)}</span>
              <strong className="student-card-value">{card.value}</strong>
              <span className="student-card-detail">{t(card.detail)}</span>
            </article>
          ))}
        </section>

        {(paymentInstructions.reference_code || fees.length > 0) ? (
          <section className="student-panel">
            <div className="student-panel-head">
              <div>
                <h3>{t("School Fees")}</h3>
                <p className="student-panel-sub">{t("Expected amount, payments received, and balance due.")}</p>
              </div>
              <button className="student-link-btn" type="button" onClick={() => go("/fees")}>
                {t("Open fees")}
              </button>
            </div>
            <div className="student-fee-mini-grid">
              <article className="student-card tone-blue">
                <span className="student-card-label">{t("Expected to Pay")}</span>
                <strong className="student-card-value">{formatFeeAmount(expectedFees)}</strong>
                <span className="student-card-detail">{fees.length ? `${fees.length} assigned fee${fees.length === 1 ? "" : "s"}` : t("No fees assigned")}</span>
              </article>
              <article className="student-card tone-emerald">
                <span className="student-card-label">{t("Amount Paid")}</span>
                <strong className="student-card-value">{formatFeeAmount(paidFees)}</strong>
                <span className="student-card-detail">{t("Confirmed by school finance")}</span>
              </article>
              <article className="student-card tone-amber">
                <span className="student-card-label">{t("Amount Left")}</span>
                <strong className="student-card-value">{formatFeeAmount(remainingFees)}</strong>
                <span className="student-card-detail">{remainingFees > 0 ? t("Outstanding balance") : t("Fully paid")}</span>
              </article>
              {overpaymentBalance > 0 ? (
                <article className="student-card tone-indigo">
                  <span className="student-card-label">{t("Overpayment")}</span>
                  <strong className="student-card-value">{formatFeeAmount(overpaymentBalance)}</strong>
                  <span className="student-card-detail">{t("Applies automatically to your next fees")}</span>
                </article>
              ) : null}
              {paymentInstructions.parent_virtual_account ? (
                <article className="student-card tone-teal">
                  <span className="student-card-label">{t("Parent Payment Account")}</span>
                  <strong className="student-card-value" style={{ letterSpacing: "0.08em" }}>
                    {paymentInstructions.parent_virtual_account.account_number}
                  </strong>
                  <span className="student-card-detail">{paymentInstructions.parent_virtual_account.bank_name}</span>
                </article>
              ) : paymentInstructions.bank_account_number ? (
                <article className="student-card tone-gold">
                  <span className="student-card-label">{t("School Payment Account")}</span>
                  <strong className="student-card-value" style={{ letterSpacing: "0.08em" }}>
                    {paymentInstructions.bank_account_number}
                  </strong>
                  <span className="student-card-detail">
                    {paymentInstructions.bank_account_name}
                    {paymentInstructions.bank_name ? ` · ${paymentInstructions.bank_name}` : ""}
                  </span>
                  {paymentInstructions.reference_code ? (
                    <span className="student-card-detail">Use reference {paymentInstructions.reference_code}</span>
                  ) : null}
                </article>
              ) : paymentInstructions.reference_code ? (
                <article className="student-card tone-gold">
                  <span className="student-card-label">{t("Transfer Reference")}</span>
                  <strong className="student-card-value">{paymentInstructions.reference_code}</strong>
                  <span className="student-card-detail">{paymentInstructions.narration}</span>
                </article>
              ) : null}
            </div>
            {paymentInstructions.parent_virtual_account ? (
              <div className="table-actions-inline">
                <button type="button" className="table-action" onClick={() => copyPaymentText(paymentInstructions.parent_virtual_account.account_number)}>{t("Copy Account No.")}</button>
                <button type="button" className="table-action" onClick={() => copyPaymentText(paymentInstructions.parent_virtual_account.bank_name)}>{t("Copy Bank")}</button>
              </div>
            ) : paymentInstructions.bank_account_number ? (
              <div className="table-actions-inline">
                <button type="button" className="table-action" onClick={() => copyPaymentText(paymentInstructions.bank_account_number)}>{t("Copy Account No.")}</button>
                <button type="button" className="table-action" onClick={() => copyPaymentText(paymentInstructions.bank_account_name)}>{t("Copy Account Name")}</button>
                {paymentInstructions.bank_name ? (
                  <button type="button" className="table-action" onClick={() => copyPaymentText(paymentInstructions.bank_name)}>{t("Copy Bank")}</button>
                ) : null}
                {paymentInstructions.reference_code ? (
                  <button type="button" className="table-action" onClick={() => copyPaymentText(paymentInstructions.reference_code)}>{t("Copy reference")}</button>
                ) : null}
              </div>
            ) : paymentInstructions.reference_code ? (
              <div className="table-actions-inline">
                <button type="button" className="table-action" onClick={() => copyPaymentText(paymentInstructions.reference_code)}>{t("Copy code")}</button>
                <button type="button" className="table-action" onClick={() => copyPaymentText(paymentInstructions.narration)}>{t("Copy narration")}</button>
              </div>
            ) : null}
            {paymentFeedback ? <p className="form-feedback success">{paymentFeedback}</p> : null}
          </section>
        ) : null}

        <section className="student-panel">
          <div className="student-panel-head">
            <div>
              <h3>{t("Quick Actions")}</h3>
              <p className="student-panel-sub">{t("Common tasks and shortcuts")}</p>
            </div>
          </div>
          <div className="quick-actions-grid">
            <button
              className="quick-action-card"
              type="button"
              onClick={() => go("/quizzes")}
            >
              <div className="quick-action-icon">Q</div>
              <div className="quick-action-content">
                <h4>{t("Assessment")}</h4>
                <p>{t("Access teacher assessments and personal quiz practice")}</p>
              </div>
            </button>
            <button
              className="quick-action-card"
              type="button"
              onClick={handleResultsClick}
            >
              <div className="quick-action-icon">R</div>
              <div className="quick-action-content">
                <h4>{t("Check Results")}</h4>
                <p>{t("View your exam scores and grades")}</p>
              </div>
            </button>
            <button
              className={`quick-action-card ${idCard.is_new ? "featured" : ""}`}
              type="button"
              onClick={() => go("/id-card")}
            >
              <div className="quick-action-icon">ID</div>
              <div className="quick-action-content">
                <h4>{t("ID Card")} {idCard.is_new ? <span className="student-pill notification-badge">New</span> : null}</h4>
                <p>{t("View and flip your SchoolDom student ID card")}</p>
              </div>
            </button>
            <button
              className="quick-action-card featured"
              type="button"
              onClick={() => go("/exams")}
            >
              <div className="quick-action-icon">E</div>
              <div className="quick-action-content">
                <h4>{t("Exam Page")}</h4>
                <p>{t("Open available CBT exams from your dashboard")}</p>
              </div>
            </button>
            <button
              className="quick-action-card"
              type="button"
              onClick={() => go("/academic-planning")}
            >
              <div className="quick-action-icon">S</div>
              <div className="quick-action-content">
                <h4>{t("Scheme of Work")}</h4>
                <p>{t("View weekly plans for each subject")}</p>
              </div>
            </button>
            <button
              className="quick-action-card"
              type="button"
              onClick={() => go("/messages")}
            >
              <div className="quick-action-icon">M</div>
              <div className="quick-action-content">
                <h4>{t("Messages")}</h4>
                <p>{t("Communicate with teachers and staff")}</p>
              </div>
            </button>
          </div>
        </section>
        <section className="student-panel">
          <div className="student-panel-head">
            <div>
              <h3>{t("Subjects Offered")}</h3>
                <p className="student-panel-sub">Subjects linked to your {groupLabels.singular.toLowerCase()}, exams, or recorded scores.</p>
            </div>
            <div className="student-panel-actions">
              <span className="student-pill">{subjects.length} total</span>
            </div>
          </div>
          {subjects.length === 0 ? (
            <p className="panel-empty">{t("No subjects have been assigned to you yet.")}</p>
          ) : (
            <div className="student-subject-grid">
              {subjects.map((subject) => (
                <article key={subject.id || subject.name} className="student-subject-card">
                  <span>{subject.code || "SUB"}</span>
                  <strong>{subject.name}</strong>
                </article>
              ))}
            </div>
          )}
        </section>

        <section className="student-panel">
          <div className="student-panel-head">
            <div>
              <h3>{t("Exams")}</h3>
            </div>
            <button className="student-link-btn" type="button" onClick={handleResultsClick} disabled={reportLoading}>
              {reportLoading ? <><Spinner size={12} /> {t("Loading...")}</> : t("Check results")}
            </button>
            <button
              className="student-link-btn"
              type="button"
              onClick={handleResultsPdfClick}
              disabled={reportLoading || reportPdfBusy}
              title={t("Download your results as a PDF")}
            >
              {reportPdfBusy ? <><Spinner size={12} /> {t("Preparing PDF...")}</> : t("Download PDF")}
            </button>
            <button className="student-link-btn" type="button" onClick={() => go("/exams")}>
              {t("View all")}
            </button>
          </div>
          {examRows.length === 0 ? (
            <p className="panel-empty">{t("No exams scheduled.")}</p>
          ) : (
            <table className="student-table">
              <thead>
                <tr>
                  <th>{t("Exam")}</th>
                  <th>{t("Subject")}</th>
                  <th>{t("Date")}</th>
                  <th>{t("Time")}</th>
                </tr>
              </thead>
              <tbody>
                {examRows.map((exam) => (
                  <tr key={(exam.id || exam.title) + "_exam"}>
                    <td>{exam.title || t("Exam")}</td>
                    <td>{exam.subject || "-"}</td>
                    <td>{fmtDate(exam.start_date || exam.due_date)}</td>
                    <td>{fmtTime(exam.start_date || exam.due_time)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </section>

        {reportOpen ? (
          <section className="student-panel">
            <div className="student-panel-head">
              <div>
                <h3>{t("Report card")}</h3>
                <p className="student-panel-sub">
                  {reportCard?.student?.class_name || student.class_name || `Your ${groupLabels.singular.toLowerCase()}`}  - {" "}
                  {reportCard?.student?.student_id || student.student_id || t("ID not set")}
                </p>
              </div>
              <div>
                {reportHasScores ? (
                  <button className="student-link-btn" type="button" onClick={handleDownloadReportPdf} disabled={reportPdfBusy || reportLoading}>
                    {reportPdfBusy ? <><Spinner size={12} /> {t("Preparing PDF...")}</> : t("Download PDF")}
                  </button>
                ) : null}
                <button className="student-link-btn" type="button" onClick={handleResultsClick} disabled={reportLoading}>
                  {reportLoading ? <><Spinner size={12} /> {t("Refreshing...")}</> : t("Refresh")}
                </button>
                <button className="student-link-btn" type="button" onClick={() => setReportOpen(false)}>
                  {t("Close")}
                </button>
              </div>
            </div>
            {reportPdfError ? <p className="form-feedback error">{reportPdfError}</p> : null}
            {reportLoading ? (
              <p className="panel-empty">{t("Loading your report...")}</p>
            ) : reportError ? (
              <p className="form-feedback error">{reportError}</p>
            ) : reportCard ? (
              <>
                {reportCard.scores && reportCard.scores.length ? (
                  <ReportCardSheet report={reportCard} gradeScales={reportCard.grade_scales || []} elementId="student-dashboard-report-card-image" />
                ) : (
                  <p className="panel-empty">{t("No subjects have been scored yet.")}</p>
                )}
              </>
            ) : (
              <p className="panel-empty">{t("Click refresh to load your report.")}</p>
            )}
          </section>
        ) : null}

        <div
          className="student-sidebar-overlay"
          onClick={() => {
            setNavOpen(false);
            setProfileOpen(false);
          }}
          style={{ display: navOpen || profileOpen ? 'block' : 'none' }}
        />
      </main>
      {profileOpen ? (
        <section className="student-profile-modal" role="dialog" aria-modal="true" aria-label="Student profile information">
          <article className="student-profile-card">
            <header className="student-profile-card-head">
              <StudentAvatar src={profilePicture} name={studentName} initials={initials} className="student-profile-photo" />
              <div>
                <p className="topbar-kicker">{t("Read-only profile")}</p>
                <h3>{studentName}</h3>
                <small>{student.class_name || groupLabels.unassigned} - {school?.name || "SchoolDom"}</small>
              </div>
              <button type="button" className="student-profile-close" onClick={() => setProfileOpen(false)} aria-label="Close profile">
                x
              </button>
            </header>
            <dl className="student-profile-details">
              {profileRows.map(([label, value]) => (
                <div key={label}>
                  <dt>{label}</dt>
                  <dd>{value || "-"}</dd>
                </div>
              ))}
            </dl>
          </article>
        </section>
      ) : null}
    </div>
  );
}

function StudentPageShell({ session, student, currentPath, onNavigate, pageKicker, pageTitle, children, themePreference, onThemeChange }) {
  const { t } = useTranslation();
  const [navOpen, setNavOpen] = useState(false);
  // See body.student-nav-open in styles.css.
  useEffect(() => {
    document.body.classList.toggle("student-nav-open", navOpen);
    return () => document.body.classList.remove("student-nav-open");
  }, [navOpen]);
  const studentName = (
    student?.name ||
    session?.user?.full_name ||
    [session?.user?.last_name, session?.user?.first_name, session?.user?.middle_name].filter(Boolean).join(" ") ||
    session?.user?.name ||
    "Student"
  );
  const studentEmail = student?.email || session?.user?.email || "";
  const profilePicture = sameOriginMediaUrl(student?.profile_picture || session?.user?.profile_picture);
  const schoolName = session?.school?.name || "SchoolDom";
  const nonK12Shell = session?.school?.school_type === "non_k12" || session?.school?.schoolType === "non_k12";
  const initials = userInitials({ full_name: studentName });
  const go = (path) => { onNavigate?.(path); setNavOpen(false); };
  const personalQuizEnabled = session?.school?.personal_quiz_enabled !== false;
  const studentSearchItems = useMemo(
    () => buildStudentSearchItems(nonK12Shell, personalQuizEnabled),
    [nonK12Shell, personalQuizEnabled]
  );

  return (
    <div className="student-page">
      <div className={`student-shell ${navOpen ? "nav-open" : ""}`}>
        <aside className="student-sidebar">
          <div className="student-sidebar-head">
            <div className="student-brand-info">
              <strong>{schoolName}</strong>
              <span>{t("Student Portal")}</span>
            </div>
            <div className="student-sidebar-head-actions">
              {onThemeChange ? (
                <button
                  type="button"
                  className="student-sidebar-theme-btn"
                  onClick={() => onThemeChange(themePreference === "dark" ? "light" : "dark")}
                  aria-label={`Switch to ${themePreference === "dark" ? "light" : "dark"} theme`}
                  title={`Switch to ${themePreference === "dark" ? "light" : "dark"} theme`}
                >
                  <ThemeModeIcon mode={themePreference} className="inline-icon" />
                </button>
              ) : null}
              <LanguageSwitcher className="student-sidebar-theme-btn" />
              <button type="button" className="sidebar-close-btn" onClick={() => setNavOpen(false)} aria-label="Close menu">
                <X size={18} />
              </button>
            </div>
          </div>

          <SidebarSearch items={studentSearchItems} onSelect={(item) => go(item.id)} placeholder="Search pages..." />

          <div className="student-nav-group-label">{t("Navigation")}</div>
          <nav className="student-nav">
            <button type="button" className={`student-nav-item${currentPath === "/dashboard" ? " active" : ""}`} onClick={() => go("/dashboard")}>
              <LayoutDashboard size={17} strokeWidth={1.8} /><span>{t("Dashboard")}</span>
            </button>
            {nonK12Shell ? (
              <button type="button" className={`student-nav-item${currentPath === "/attendance" ? " active" : ""}`} onClick={() => go("/attendance")}>
                <CalendarCheck size={17} strokeWidth={1.8} /><span>{t("Attendance")}</span>
              </button>
            ) : null}
            <button type="button" className={`student-nav-item${currentPath === "/fees" ? " active" : ""}`} onClick={() => go("/fees")}>
              <DollarSign size={17} strokeWidth={1.8} /><span>{t("School Fees")}</span>
            </button>
            <button type="button" className={`student-nav-item${currentPath === "/id-card" ? " active" : ""}`} onClick={() => go("/id-card")}>
              <CreditCard size={17} strokeWidth={1.8} /><span>{t("ID Card")}</span>
            </button>
            <button type="button" className={`student-nav-item${currentPath === "/quizzes" ? " active" : ""}`} onClick={() => go("/quizzes")}>
              <FileCheck size={17} strokeWidth={1.8} /><span>{t("Assessment")}</span>
            </button>
            <button type="button" className={`student-nav-item${currentPath === "/exams" ? " active" : ""}`} onClick={() => go("/exams")}>
              <FileText size={17} strokeWidth={1.8} /><span>{t("Exams")}</span>
            </button>
            <button type="button" className={`student-nav-item${currentPath === "/academic-planning" ? " active" : ""}`} onClick={() => go("/academic-planning")}>
              <BookOpen size={17} strokeWidth={1.8} /><span>{t("Scheme")}</span>
            </button>
            <button type="button" className={`student-nav-item${currentPath === "/timetable" ? " active" : ""}`} onClick={() => go("/timetable")}>
              <CalendarClock size={17} strokeWidth={1.8} /><span>{t("Timetable")}</span>
            </button>
            <button type="button" className={`student-nav-item${currentPath === "/messages" ? " active" : ""}`} onClick={() => go("/messages")}>
              <MessageSquare size={17} strokeWidth={1.8} /><span>{t("Messages")}</span>
            </button>
            <button type="button" className={`student-nav-item${currentPath === "/results" ? " active" : ""}`} onClick={() => go("/results")}>
              <BarChart2 size={17} strokeWidth={1.8} /><span>{t("Results")}</span>
            </button>
          </nav>

          <div className="student-sidebar-footer">
            <div className="student-sidebar-profile">
              <StudentAvatar src={profilePicture} name={studentName} initials={initials} />
              <div className="student-profile-meta">
                <strong>{studentName}</strong>
                <small>{studentEmail || "Student"}</small>
              </div>
            </div>
          </div>
        </aside>

        <main className="student-main">
          <div className="student-main-topbar">
            <div className="student-topbar-left">
              <button type="button" className="student-menu-toggle" onClick={() => setNavOpen(!navOpen)} aria-label="Toggle navigation menu">
                <Menu size={20} />
              </button>
              <p className="topbar-kicker">{t(pageKicker || "Student Workspace")}</p>
            </div>
            <div className="student-topbar-actions">
              <CurrentTermBadge session={session} />
              {pageTitle ? <span className="student-status-pill">{t(pageTitle)}</span> : null}
              {onThemeChange ? (
                <button
                  type="button"
                  className="student-topbar-theme-btn"
                  onClick={() => onThemeChange(themePreference === "dark" ? "light" : "dark")}
                  aria-label={`Switch to ${themePreference === "dark" ? "light" : "dark"} theme`}
                  title={`Switch to ${themePreference === "dark" ? "light" : "dark"} theme`}
                >
                  <ThemeModeIcon mode={themePreference} className="inline-icon" />
                </button>
              ) : null}
              <LanguageSwitcher className="student-topbar-theme-btn" />
            </div>
          </div>
          {children}
          <div className="student-sidebar-overlay" onClick={() => setNavOpen(false)} style={{ display: navOpen ? "block" : "none" }} />
        </main>
      </div>
    </div>
  );
}

function StudentAttendancePage({ session, onNavigate, themePreference, onThemeChange }) {
  const { t } = useTranslation();
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const loadAttendance = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const result = await requestJson(session, "GET", "/api/app/student/dashboard/");
      setData(result || {});
    } catch (loadError) {
      setError(loadError.message || "Could not load attendance.");
    } finally {
      setLoading(false);
    }
  }, [session]);

  useEffect(() => {
    loadAttendance();
  }, [loadAttendance]);

  const attendance = data?.attendance || {};
  const nonK12School = isNonK12School(session, data);
  const history = attendance.history || [];

  return (
    <StudentPageShell session={session} student={data?.student} currentPath="/attendance" onNavigate={onNavigate}
      themePreference={themePreference} onThemeChange={onThemeChange}
      pageKicker="Attendance" pageTitle="Attendance">
      <ScannerAppDownloadBanner />
      <ScreenState loading={loading && !data} error={error} onRetry={loadAttendance} />
      {data ? (
        nonK12School ? (
          <>
            <StudentQrAttendanceScanner
              session={session}
              attendanceToday={attendance.today}
              onRefresh={loadAttendance}
            />
            <section className="student-panel">
              <div className="student-panel-head">
                <div>
                  <h3>{t("Attendance History")}</h3>
                  <p className="student-panel-sub">{t("Your latest attendance records.")}</p>
                </div>
              </div>
              {history.length ? (
                <table className="student-table">
                  <thead>
                    <tr>
                      <th>{t("Date")}</th>
                      <th>{t("Status")}</th>
                      <th>{t("Class")}</th>
                      <th>{t("Marked By")}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {history.map((record) => (
                      <tr key={`${record.date}-${record.status}`}>
                        <td>{formatDate(record.date)}</td>
                        <td>{record.status || "-"}</td>
                        <td>{record.class_name || "-"}</td>
                        <td>{record.noted_by || t("Self scan")}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              ) : (
                <p className="panel-empty">{t("No attendance history yet.")}</p>
              )}
            </section>
          </>
        ) : (
          <article className="student-panel">
            <h3>{t("Attendance is managed by your school")}</h3>
            <p className="student-panel-sub">{t("K-12 attendance is marked by teachers or school staff.")}</p>
          </article>
        )
      ) : null}
    </StudentPageShell>
  );
}

function StudentIdCardPage({ session, onNavigate, themePreference, onThemeChange }) {
  const { t } = useTranslation();
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const loadCard = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const result = await requestJson(session, "GET", "/api/app/id-cards/my/");
      setData(result || {});
    } catch (loadError) {
      setError(loadError.message || "Could not load your ID card.");
    } finally {
      setLoading(false);
    }
  }, [session]);

  useEffect(() => {
    loadCard();
  }, [loadCard]);

  const school = resolveSchoolBrand(data?.school, session?.school, session);
  const documentTheme = resolveDocumentTheme(data?.school, session?.school);

  const handlePrint = () => {
    let styleTag = document.getElementById("id-card-page-style");
    if (!styleTag) {
      styleTag = document.createElement("style");
      styleTag.id = "id-card-page-style";
      document.head.appendChild(styleTag);
    }
    styleTag.textContent = `@page{size:${documentTheme.page_size} ${documentTheme.id_card_orientation};margin:${documentTheme.margin_mm}mm}`;
    window.print();
  };

  return (
    <StudentPageShell session={session} student={data?.person} currentPath="/id-card" onNavigate={onNavigate}
      themePreference={themePreference} onThemeChange={onThemeChange}
      pageKicker="Student ID" pageTitle="ID Card">
      <div className="student-id-card-page">
        <ScreenState loading={loading && !data} error={error} onRetry={loadCard} />
        {data?.was_new ? <p className="form-feedback success">{t("New ID card opened. The dashboard notice has been cleared.")}</p> : null}
        {data?.person ? (
          <Suspense fallback={<ScreenState loading />}>
            <StudentIdCardPreview person={data.person} school={school} qrDataUrl={data.qr_data_url} />
          </Suspense>
        ) : null}
        {data?.person ? (
          <div className="panel-form-actions id-card-actions">
            <button type="button" className="student-primary-btn" onClick={handlePrint}>{t("Print ID Card")}</button>
          </div>
        ) : null}
        {!data?.person && !loading && !error ? (
          <article className="student-panel">
            <h3>{t("No ID card yet")}</h3>
            <p className="student-panel-sub">{data?.message || t("Your school admin has not generated your ID card yet.")}</p>
          </article>
        ) : null}
      </div>
    </StudentPageShell>
  );
}

function StudentTimetablePage({ session, onNavigate, themePreference, onThemeChange }) {
  const { t } = useTranslation();
  return (
    <StudentPageShell session={session} currentPath="/timetable" onNavigate={onNavigate}
      themePreference={themePreference} onThemeChange={onThemeChange}
      pageKicker="Academics" pageTitle="Timetable">
      <TimetableWeekView
        session={session}
        title={t("My Timetable")}
        subtitle={t("Your class's weekly schedule.")}
        emptyMessage={t("Your class timetable hasn't been set up yet.")}
        showClassColumn={false}
      />
    </StudentPageShell>
  );
}

function StudentFeesPage({ session, onNavigate, themePreference, onThemeChange }) {
  const { t } = useTranslation();
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [paymentInstructions, setPaymentInstructions] = useState({});
  const [bankPayments, setBankPayments] = useState([]);
  const [fees, setFees] = useState([]);
  const [walletBalance, setWalletBalance] = useState(0);
  const [feedback, setFeedback] = useState("");
  const [copiedField, setCopiedField] = useState("");
  const [loaded, setLoaded] = useState(false);

  const loadFinance = useCallback(async () => {
    setLoading(true);
    setLoaded(false);
    setError("");
    try {
      const result = await requestJson(session, "GET", "/api/finance/wallet/");
      setPaymentInstructions(result.payment_instructions || {});
      setBankPayments(result.bank_payments || []);
      setFees(result.fees || []);
      setWalletBalance(Number(result.wallet?.balance || 0));
      setTimeout(() => setLoaded(true), 40);
    } catch (loadError) {
      setError(loadError.message || "Could not load school fees.");
    } finally {
      setLoading(false);
    }
  }, [session]);

  useEffect(() => { loadFinance(); }, [loadFinance]);

  const totalExpected = fees.reduce((s, f) => s + Number(f.amount || 0), 0);
  const totalPaid = fees.reduce((s, f) => s + Number(f.amount_paid || 0), 0);
  const totalRemaining = fees.reduce((s, f) => s + Number(f.remaining_balance ?? Math.max(Number(f.amount || 0) - Number(f.amount_paid || 0), 0)), 0);
  const paymentPct = totalExpected > 0 ? Math.min(100, Math.round((totalPaid / totalExpected) * 100)) : 0;
  const allPaid = fees.length > 0 && totalRemaining <= 0;

  const fmt = (v) => `${NAIRA_SYMBOL}${Number(v || 0).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;

  const copyText = async (value, field) => {
    if (!value) return;
    const copied = await copyToClipboard(value);
    if (copied) {
      setCopiedField(field);
      setFeedback(t("Copied to clipboard!"));
      setTimeout(() => { setCopiedField(""); setFeedback(""); }, 2200);
    } else {
      setFeedback(`${t("Copy")}: ${value}`);
    }
  };

  const pva = paymentInstructions.parent_virtual_account;

  return (
    <StudentPageShell session={session} currentPath="/fees" onNavigate={onNavigate}
      themePreference={themePreference} onThemeChange={onThemeChange}
      pageKicker="Student Payments" pageTitle="School Fees">
      {loading ? (
        <div className="fee-loading">
          <div className="fee-loading-spinner" />
          <p>{t("Loading your fees…")}</p>
        </div>
      ) : error ? (
        <div className="fee-error-block">
          <p className="form-feedback error">{error}</p>
          <button type="button" className="student-primary-btn" onClick={loadFinance}>{t("Retry")}</button>
        </div>
      ) : (
        <div className={`fee-page${loaded ? " fee-page--loaded" : ""}`}>

          {/* Overall progress hero */}
          <div className="fee-hero">
            <div className="fee-hero-left">
              <p className="fee-hero-kicker">{t("Payment Progress")}</p>
              <h2 className="fee-hero-amount">{fmt(totalPaid)}<span> of {fmt(totalExpected)}</span></h2>
              {allPaid && <span className="fee-hero-badge fee-hero-badge--paid">✓ {t("All Fees Paid")}</span>}
            </div>
            <div className="fee-hero-right">
              <div className="fee-progress-track">
                <div className="fee-progress-fill" style={{ "--pct": `${paymentPct}%` }} />
              </div>
              <p className="fee-progress-label">{paymentPct}% paid · {fmt(totalRemaining)} remaining</p>
            </div>
          </div>

          {/* Summary stat cards */}
          <div className="fee-stat-row">
            <div className="fee-stat-card fee-stat-card--blue" style={{ "--delay": "0ms" }}>
              <DollarSign size={20} className="fee-stat-icon" />
              <p className="fee-stat-label">{t("Total Billed")}</p>
              <p className="fee-stat-value">{fmt(totalExpected)}</p>
              <p className="fee-stat-sub">{fees.length} fee{fees.length !== 1 ? "s" : ""} assigned</p>
            </div>
            <div className="fee-stat-card fee-stat-card--green" style={{ "--delay": "60ms" }}>
              <TrendingUp size={20} className="fee-stat-icon" />
              <p className="fee-stat-label">{t("Amount Paid")}</p>
              <p className="fee-stat-value">{fmt(totalPaid)}</p>
              <p className="fee-stat-sub">{t("Confirmed payments")}</p>
            </div>
            <div className={`fee-stat-card ${totalRemaining > 0 ? "fee-stat-card--amber" : "fee-stat-card--green"}`} style={{ "--delay": "120ms" }}>
              <Receipt size={20} className="fee-stat-icon" />
              <p className="fee-stat-label">{t("Outstanding")}</p>
              <p className="fee-stat-value">{fmt(totalRemaining)}</p>
              <p className="fee-stat-sub">{totalRemaining > 0 ? t("Balance due") : t("Fully settled")}</p>
            </div>
            {walletBalance > 0 ? (
              <div className="fee-stat-card fee-stat-card--green" style={{ "--delay": "180ms" }}>
                <CreditCard size={20} className="fee-stat-icon" />
                <p className="fee-stat-label">{t("Overpayment")}</p>
                <p className="fee-stat-value">{fmt(walletBalance)}</p>
                <p className="fee-stat-sub">{t("Applies automatically to your next fees")}</p>
              </div>
            ) : null}
          </div>

          {/* Payment account / reference card */}
          {pva ? (
            <div className="fee-payment-card fee-payment-card--teal" style={{ "--delay": "180ms" }}>
              <div className="fee-payment-header">
                <Banknote size={16} />
                <span>{t("Parent Payment Account")}</span>
              </div>
              <p className="fee-payment-sub">{t("Your parent should bank-transfer fees to this account")}</p>
              <div className="fee-account-number">{pva.account_number}</div>
              <p className="fee-account-details">{pva.bank_name} · {pva.account_name}</p>
              <div className="fee-copy-row">
                <button type="button" className={`fee-copy-btn${copiedField === "acct" ? " fee-copy-btn--copied" : ""}`} onClick={() => copyText(pva.account_number, "acct")}>
                  {copiedField === "acct" ? `✓ ${t("Copied")}` : t("Copy Account No.")}
                </button>
                <button type="button" className={`fee-copy-btn${copiedField === "bank" ? " fee-copy-btn--copied" : ""}`} onClick={() => copyText(pva.bank_name, "bank")}>
                  {copiedField === "bank" ? `✓ ${t("Copied")}` : t("Copy Bank Name")}
                </button>
              </div>
              <p className="fee-payment-note">{t("Payments are matched automatically. Your parent will receive a receipt via email.")}</p>
            </div>
          ) : (
            <div className="fee-payment-card fee-payment-card--blue" style={{ "--delay": "180ms" }}>
              <div className="fee-payment-header">
                <CreditCard size={16} />
                <span>{t("Bank Transfer Reference")}</span>
              </div>
              <p className="fee-payment-sub">{t("Include this code in your bank transfer narration")}</p>
              <div className="fee-account-number">{paymentInstructions.bank_account_number || t("Contact school office")}</div>
              <p className="fee-account-details">
                {paymentInstructions.bank_account_name || "—"}
                {paymentInstructions.bank_name ? ` · ${paymentInstructions.bank_name}` : ""}
              </p>
              <p className="fee-account-details">
                Reference: {paymentInstructions.reference_code || "—"}
              </p>
              <div className="fee-copy-row">
                <button type="button" className={`fee-copy-btn${copiedField === "ref" ? " fee-copy-btn--copied" : ""}`} onClick={() => copyText(paymentInstructions.reference_code, "ref")}>
                  {copiedField === "ref" ? `✓ ${t("Copied")}` : t("Copy Reference")}
                </button>
                <button type="button" className={`fee-copy-btn${copiedField === "nar" ? " fee-copy-btn--copied" : ""}`} onClick={() => copyText(paymentInstructions.narration, "nar")}>
                  {copiedField === "nar" ? `✓ ${t("Copied")}` : t("Copy Narration")}
                </button>
              </div>
            </div>
          )}
          {feedback && <p className="fee-feedback">{feedback}</p>}

          {/* Fee breakdown cards */}
          <div className="fee-section" style={{ "--delay": "240ms" }}>
            <h3 className="fee-section-title">{t("Fee Breakdown")}</h3>
            {fees.length ? (
              <div className="fee-list">
                {fees.map((fee, idx) => {
                  const paid = Number(fee.amount_paid || 0);
                  const total = Number(fee.amount || 0);
                  const remaining = Number(fee.remaining_balance ?? Math.max(total - paid, 0));
                  const pct = total > 0 ? Math.min(100, Math.round((paid / total) * 100)) : 0;
                  const statusLabel = fee.payment_status || (remaining <= 0 ? "paid" : paid > 0 ? "partial" : fee.status || "pending");
                  const barColor = statusLabel === "paid" ? "#16a34a" : statusLabel === "partial" ? "#0284c7" : statusLabel === "overdue" ? "#dc2626" : "#f59e0b";
                  return (
                    <div key={fee.id} className="fee-item" style={{ "--item-delay": `${idx * 45}ms` }}>
                      <div className="fee-item-top">
                        <div className="fee-item-info">
                          <span className="fee-item-title">{fee.title}</span>
                          <span className={`fee-item-badge status-${statusLabel}`}>{t(statusLabel)}</span>
                        </div>
                        <div className="fee-item-amounts">
                          <span className="fee-item-paid">{fmt(paid)}</span>
                          <span className="fee-item-total">of {fmt(total)}</span>
                        </div>
                      </div>
                      <div className="fee-item-bar-track">
                        <div className="fee-item-bar-fill" style={{ "--pct": `${pct}%`, "--status": barColor }} />
                      </div>
                      <div className="fee-item-bottom">
                        <span className="fee-item-due">{t("Due")} {formatDate(fee.due_date)}</span>
                        {remaining > 0 && <span className="fee-item-remaining">{fmt(remaining)} left</span>}
                      </div>
                      {fee.items && fee.items.length > 0 && (
                        <div className="fee-item-breakdown">
                          {fee.items.map((item) => (
                            <div key={item.id} className="fee-item-breakdown-row">
                              <span className="fee-item-breakdown-label">{item.description}</span>
                              <span className="fee-item-breakdown-amount">{fmt(item.amount)}</span>
                            </div>
                          ))}
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            ) : (
              <p className="fee-empty">{t("No fees have been assigned to your class yet.")}</p>
            )}
          </div>

          {/* Payment history */}
          {bankPayments.length > 0 && (
            <div className="fee-section" style={{ "--delay": "300ms" }}>
              <h3 className="fee-section-title">{t("Payment History")}</h3>
              <div className="fee-history-list">
                {bankPayments.map((p) => (
                  <div key={p.id} className="fee-history-item">
                    <div className="fee-history-left">
                      <span className="fee-history-ref">{p.bank_reference || p.reference_code || "—"}</span>
                      <span className="fee-history-date">{p.received_on ? new Date(`${p.received_on}T00:00:00`).toLocaleDateString([], { year: "numeric", month: "short", day: "numeric" }) : formatDate(p.created_at)}</span>
                    </div>
                    <div className="fee-history-right">
                      <span className="fee-history-amount">{fmt(p.amount)}</span>
                      <span className={`fee-item-badge status-${p.status || "pending"}`}>{t(p.status || "pending")}</span>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}

          <div className="fee-refresh-row">
            <button type="button" className="fee-refresh-btn" onClick={loadFinance}>
              {t("Refresh")}
            </button>
          </div>
        </div>
      )}
    </StudentPageShell>
  );
}

function normalizeRecipientRole(item = {}) {
  return String(item.role || item.user_role || item.type || item.person_type || "").toLowerCase();
}

function recipientClassKey(item = {}) {
  return String(item.class_id || item.class_group_id || item.class_name || item.class_group || "").toLowerCase();
}

function filterRecipientsForRole(recipients = [], viewer = {}, fallbackClass = "") {
  const viewerRole = String(viewer?.role || "").toLowerCase();
  const viewerClass = String(viewer?.class_id || viewer?.class_name || viewer?.class_group || fallbackClass || "").toLowerCase();
  const schoolType = String(viewer?.school_type || viewer?.schoolType || viewer?.tenant?.school_type || viewer?.tenant?.schoolType || "").toLowerCase();
  const isNonK12Student = viewerRole === "student" && schoolType === "non_k12";
  return recipients.filter((item) => {
    const role = normalizeRecipientRole(item);
    // In-app messaging is staff and students only - parents never show up here.
    if (role === "parent") return false;
    const isAdmin = ["admin", "school_admin", "principal", "super_admin"].includes(role) || (!role && item?.email);
    const isTeacher = role === "teacher";
    const isStudent = role === "student";
    if (["school_admin", "principal", "super_admin"].includes(viewerRole)) return true;
    if (viewerRole === "teacher") return isAdmin || isStudent;
    if (viewerRole === "student") {
      return isAdmin || isTeacher || (isNonK12Student && isStudent);
    }
    if (["staff", "accountant"].includes(viewerRole)) {
      return true;
    }
    return isAdmin;
  });
}

function StudentMessagesPage({ session, data, onMessageSend, onNavigate, themePreference, onThemeChange }) {
  const { t } = useTranslation();
  const [messageData, setMessageData] = useState(data || { inbox: [], admin_contacts: [] });
  const [messages, setMessages] = useState((data?.inbox || []).slice(0, 50));
  const [loading, setLoading] = useState(false);
  const availableRecipients = filterRecipientsForRole(
    messageData?.recipients || messageData?.admin_contacts || [],
    { ...(session?.user || {}), school_type: session?.school?.school_type || session?.school?.schoolType },
    messageData?.student?.class_name || data?.student?.class_name
  );
  const recipientOptions = availableRecipients.map((item) => ({
    value: item.email,
    label: `${item.name || item.email}${normalizeRecipientRole(item) ? ` - ${roleLabel(normalizeRecipientRole(item))}` : ""}`,
  }));
  const groups = messageData?.groups || [];
  const loadMessages = useCallback(async () => {
    setLoading(true);
    try {
      const snapshot = await requestJson(session, "GET", "/api/app/messages/");
      setMessageData(snapshot || { inbox: [], admin_contacts: [] });
      setMessages((snapshot?.inbox || []).slice(0, 50));
    } finally {
      setLoading(false);
    }
  }, [session]);

  useEffect(() => {
    loadMessages().catch(() => {});
    const pollId = window.setInterval(() => {
      if (document.visibilityState === "visible") {
        loadMessages().catch(() => {});
      }
    }, MESSAGE_POLL_INTERVAL_MS);
    return () => window.clearInterval(pollId);
  }, [loadMessages]);

  const handleComposeMessage = async (recipient, subject, body, _selectedRecipient, attachments = []) => {
    if (!onMessageSend) return;
    await onMessageSend(recipient, subject, body, attachments);
    await loadMessages();
  };

  const handleMarkRead = async (messageId) => {
    await requestJson(session, "POST", `/api/app/messages/${messageId}/read/`);
    await loadMessages();
  };

  const handleDelete = async (messageId) => {
    await requestJson(session, "DELETE", `/api/app/messages/${messageId}/`);
    await loadMessages();
  };

  const handleLoadGroupDetail = useCallback(
    async (groupId) => (await requestJson(session, "GET", `/api/app/messages/groups/${groupId}/`))?.group || null,
    [session]
  );
  const handleSendGroupMessage = useCallback(
    async (groupId, payload) => {
      const result = await requestJson(session, "POST", `/api/app/messages/groups/${groupId}/messages/`, payload);
      await loadMessages();
      return result;
    },
    [session, loadMessages]
  );
  const handleMarkGroupRead = useCallback(
    async (groupId) => {
      await requestJson(session, "POST", `/api/app/messages/groups/${groupId}/read/`);
      await loadMessages();
    },
    [session, loadMessages]
  );

  return (
    <StudentPageShell session={session} currentPath="/messages" onNavigate={onNavigate}
      themePreference={themePreference} onThemeChange={onThemeChange}
      pageKicker="Messages" pageTitle="Messages">
      <section className="student-panel">
        <MessageInboxPanel
          title={t("Your Messages")}
          messages={messages}
          groups={groups}
          onLoadGroupDetail={handleLoadGroupDetail}
          onSendGroupMessage={handleSendGroupMessage}
          onMarkGroupRead={handleMarkGroupRead}
          recipientOptions={recipientOptions}
          sessionScope={`${session?.school?.id || session?.school?.school_code || messageData?.school?.id || messageData?.school?.school_code || "school"}:${session?.user?.id || session?.user?.email || "user"}`}
          onComposeSubmit={handleComposeMessage}
          onMarkRead={handleMarkRead}
          onDelete={handleDelete}
          onRefresh={loadMessages}
        />
        {loading ? <p className="panel-empty compact">{t("Checking for new messages...")}</p> : null}
      </section>
    </StudentPageShell>
  );
}

function StudentResultsPage({ session, data, onNavigate, themePreference, onThemeChange }) {
  const { t } = useTranslation();
  const [reportCard, setReportCard] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [pngBusy, setPngBusy] = useState(false);
  const [pngError, setPngError] = useState("");
  const [pdfBusy, setPdfBusy] = useState(false);
  const [pdfError, setPdfError] = useState("");
  const documentTheme = resolveDocumentTheme(reportCard?.school, data?.school, session?.school);

  const handleLoadResults = async () => {
    setLoading(true);
    setError("");
    try {
      const result = await requestJson(session, "GET", "/api/app/results/my/");
      setReportCard(result.report_card || result);
    } catch (err) {
      setError(err.message || "Could not load results.");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    handleLoadResults();
  }, []);

  const handleDownloadReportPng = async () => {
    if (!reportCard) return;
    setPngBusy(true);
    setPngError("");
    try {
      await downloadPrintablePng(
        "student-results-report-card-image",
        `report-card-${reportCard?.student?.student_id || "student"}.png`,
        "Report Card",
        documentTheme
      );
    } catch (err) {
      setPngError(err.message || "Could not generate the report card image.");
    } finally {
      setPngBusy(false);
    }
  };

  const handleDownloadReportPdf = async () => {
    if (!reportCard) return;
    setPdfBusy(true);
    setPdfError("");
    try {
      await downloadPrintablePdf(
        "student-results-report-card-image",
        `report-card-${reportCard?.student?.student_id || "student"}.pdf`,
        "Report Card",
        documentTheme
      );
    } catch (err) {
      setPdfError(err.message || "Could not generate the report card PDF.");
    } finally {
      setPdfBusy(false);
    }
  };

  return (
    <StudentPageShell session={session} currentPath="/results" onNavigate={onNavigate}
      themePreference={themePreference} onThemeChange={onThemeChange}
      pageKicker="Academic Performance" pageTitle="Results">
      <section className="student-panel">
        {loading && !reportCard ? (
          <p className="panel-empty">{t("Loading results...")}</p>
        ) : error ? (
          <>
            <p className="form-feedback error">{error}</p>
            <button type="button" className="student-primary-btn" onClick={handleLoadResults}>{t("Retry")}</button>
          </>
        ) : reportCard ? (
          <>
            {pngError ? <p className="form-feedback error">{pngError}</p> : null}
            {pdfError ? <p className="form-feedback error">{pdfError}</p> : null}
            {reportCard.scores && reportCard.scores.length ? (
              <ReportCardSheet report={reportCard} gradeScales={reportCard.grade_scales || []} elementId="student-results-report-card-image" />
            ) : (
              <p className="panel-empty">{t("No subjects have been scored yet.")}</p>
            )}
          </>
        ) : (
          <p className="panel-empty">{t("Click refresh to load your results.")}</p>
        )}
        <div className="panel-form-actions">
          {reportCard && reportCard.scores && reportCard.scores.length ? (
            <>
              <button type="button" className="student-link-btn" onClick={handleDownloadReportPdf} disabled={pdfBusy}>
                {pdfBusy ? <><Spinner size={12} /> {t("Generating...")}</> : t("Download as PDF")}
              </button>
              <button type="button" className="student-link-btn" onClick={handleDownloadReportPng} disabled={pngBusy}>
                {pngBusy ? <><Spinner size={12} /> {t("Generating...")}</> : t("Download as Image")}
              </button>
            </>
          ) : null}
          <button type="button" className="student-link-btn" onClick={handleLoadResults} disabled={loading}>
            {loading ? <><Spinner size={12} /> {t("Refreshing...")}</> : t("Refresh Results")}
          </button>
        </div>
      </section>
    </StudentPageShell>
  );
}
 
function StudentWorkspace({
  session,
  data = {},
  onPromptResponse,
  onMessageSend,
  onMarkMessageRead,
  onDeleteMessage,
  onOfflineSubmit,
  onCheckResults,
  onSignOut,
  isRefreshing,
  onRefresh,
  onNavigate,
  themePreference,
  onThemeChange,
}) {
  const student = data?.student || {};

  return (
    <StudentDashboard
      data={data}
      student={student}
      onPromptResponse={onPromptResponse}
      onOpenOfflineWorkspace={onOfflineSubmit}
      onCheckResults={onCheckResults}
      onMessageSend={onMessageSend}
      onMarkMessageRead={onMarkMessageRead}
      onDeleteMessage={onDeleteMessage}
      onRefresh={onRefresh}
      onNavigate={onNavigate}
      isRefreshing={isRefreshing}
      onSignOut={onSignOut}
      session={session}
      themePreference={themePreference}
      onThemeChange={onThemeChange}
    />
  );
}

function TeacherQuizPage({ session, onNavigate, embedded = false }) {
  const [quizzes, setQuizzes] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [builder, setBuilder] = useState({
    title: "",
    description: "",
    is_published: false,
    allow_multiple_attempts: false,
    time_limit_minutes: 10,
    questions: [
      {
        text: "",
        explanation: "",
        points: 1,
        choices: [
          { text: "Option A", is_correct: true },
          { text: "Option B", is_correct: false },
        ],
      },
    ],
  });
  const [saving, setSaving] = useState(false);
  const [mutatingId, setMutatingId] = useState("");

  const loadQuizzes = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const response = await requestJson(session, "GET", "/api/quizzes/teacher/");
      setQuizzes(response || []);
    } catch (loadError) {
      setError(loadError.message || "Could not load quizzes.");
    } finally {
      setLoading(false);
    }
  }, [session]);

  useEffect(() => {
    loadQuizzes();
  }, [loadQuizzes]);

  const updateQuestion = (index, payload) => {
    setBuilder((prev) => {
      const questions = prev.questions.map((q, i) => (i === index ? { ...q, ...payload } : q));
      return { ...prev, questions };
    });
  };

  const updateChoice = (qIndex, cIndex, payload) => {
    setBuilder((prev) => {
      const questions = prev.questions.map((question, idx) => {
        if (idx !== qIndex) return question;
        const choices = question.choices.map((choice, ci) => (ci === cIndex ? { ...choice, ...payload } : choice));
        return { ...question, choices };
      });
      return { ...prev, questions };
    });
  };

  const addQuestion = () => {
    setBuilder((prev) => ({
      ...prev,
      questions: [
        ...prev.questions,
        {
          text: "",
          explanation: "",
          points: 1,
          choices: [
            { text: "Option A", is_correct: true },
            { text: "Option B", is_correct: false },
          ],
        },
      ],
    }));
  };

  const addChoice = (qIndex) => {
    setBuilder((prev) => {
      const questions = prev.questions.map((question, idx) => {
        if (idx !== qIndex) return question;
        return {
          ...question,
          choices: [...question.choices, { text: `Option ${question.choices.length + 1}`, is_correct: false }],
        };
      });
      return { ...prev, questions };
    });
  };

  const setCorrectChoice = (qIndex, cIndex) => {
    setBuilder((prev) => {
      const questions = prev.questions.map((question, idx) => {
        if (idx !== qIndex) return question;
        return {
          ...question,
          choices: question.choices.map((choice, ci) => ({ ...choice, is_correct: ci === cIndex })),
        };
      });
      return { ...prev, questions };
    });
  };

  const handleCreate = async (event) => {
    event.preventDefault();
    setSaving(true);
    setError("");
    try {
      const payload = {
        title: builder.title.trim(),
        description: builder.description.trim(),
        allow_multiple_attempts: builder.allow_multiple_attempts,
        is_published: builder.is_published,
        time_limit_minutes: Number(builder.time_limit_minutes) || 0,
        questions: builder.questions.map((question, idx) => ({
          text: question.text.trim(),
          explanation: (question.explanation || "").trim(),
          points: Number(question.points) || 1,
          order: idx + 1,
          choices: question.choices.map((choice) => ({ text: choice.text.trim(), is_correct: !!choice.is_correct })),
        })),
      };
      await requestJson(session, "POST", "/api/quizzes/teacher/", payload);
      setBuilder((prev) => ({ ...prev, title: "", description: "", time_limit_minutes: 10 }));
      loadQuizzes();
    } catch (submitError) {
      setError(submitError.message || "Could not save quiz.");
    } finally {
      setSaving(false);
    }
  };

  const handlePublishToggle = async (quiz) => {
    setMutatingId(`publish-${quiz.id}`);
    try {
      await requestJson(session, "PATCH", `/api/quizzes/teacher/${quiz.id}/`, { is_published: !quiz.is_published });
      await loadQuizzes();
    } catch (toggleError) {
      setError(toggleError.message || "Could not update quiz.");
    } finally {
      setMutatingId("");
    }
  };

  const handleDelete = async (quizId) => {
    setMutatingId(`delete-${quizId}`);
    try {
      await requestJson(session, "DELETE", `/api/quizzes/teacher/${quizId}/`);
      await loadQuizzes();
    } catch (deleteError) {
      setError(deleteError.message || "Could not delete quiz.");
    } finally {
      setMutatingId("");
    }
  };

  return (
    <section className={`quiz-layout${embedded ? " is-embedded" : ""}`}>
      {embedded ? null : (
        <header className="quiz-hero">
          <div>
            <p className="quiz-kicker">Quick quizzes</p>
            <h1>Quick quizzes</h1>
            <p>Write a short check, publish it to your students and see how they did.</p>
          </div>
          <div className="quiz-actions">
            <button type="button" className="pill-button ghost" onClick={() => onNavigate?.("/dashboard")}>
              Back to dashboard
            </button>
          </div>
        </header>
      )}

      <form className="quiz-builder" onSubmit={handleCreate}>
        <div className="quiz-builder-head">
          <div>
            <p className="quiz-kicker">New quiz</p>
            <h3>Write your questions</h3>
          </div>
          <div className="quiz-switches">
            <label className="switch">
              <input
                type="checkbox"
                checked={builder.allow_multiple_attempts}
                onChange={(event) => setBuilder((prev) => ({ ...prev, allow_multiple_attempts: event.target.checked }))}
              />
              <span>Let students retry</span>
            </label>
            <label className="switch">
              <input
                type="checkbox"
                checked={builder.is_published}
                onChange={(event) => setBuilder((prev) => ({ ...prev, is_published: event.target.checked }))}
              />
              <span>Publish as soon as I save</span>
            </label>
          </div>
        </div>

        <div className="quiz-field-grid">
          <label className="quiz-field">
            <span>Title</span>
            <input
              value={builder.title}
              onChange={(event) => setBuilder((prev) => ({ ...prev, title: event.target.value }))}
              placeholder="e.g. Week 3 checkpoint"
              required
            />
          </label>
          <label className="quiz-field">
            <span>Description</span>
            <FormattedTextarea
              value={builder.description}
              onChange={(event) => setBuilder((prev) => ({ ...prev, description: event.target.value }))}
              placeholder="A short note for students (optional)"
            />
          </label>
          <label className="quiz-field">
            <span>Time limit (minutes)</span>
            <input
              type="number"
              min="1"
              value={builder.time_limit_minutes}
              onChange={(event) => setBuilder((prev) => ({ ...prev, time_limit_minutes: Number(event.target.value) || 0 }))}
              placeholder="Enter minutes"
              required
            />
          </label>
        </div>

        <div className="quiz-questions">
          {builder.questions.map((question, qIndex) => (
            <article key={qIndex} className="quiz-question-card">
              <div className="quiz-question-head">
                <div>
                  <p className="quiz-kicker">Question {qIndex + 1}</p>
                  <FormattedTextarea
                    value={question.text}
                    onChange={(event) => updateQuestion(qIndex, { text: event.target.value })}
                    placeholder="Type your question"
                    rows={2}
                  />
                  <FormattedTextarea
                    value={question.explanation}
                    onChange={(event) => updateQuestion(qIndex, { explanation: event.target.value })}
                    placeholder="Explanation students see after they submit (optional)"
                    className="quiz-explanation"
                  />
                </div>
                <label className="quiz-points">
                  <span>Points</span>
                  <input
                    type="number"
                    min="1"
                    value={question.points}
                    onChange={(event) => updateQuestion(qIndex, { points: event.target.value })}
                  />
                </label>
              </div>
              <div className="quiz-choice-grid">
                {question.choices.map((choice, cIndex) => (
                  <label key={cIndex} className={`quiz-choice ${choice.is_correct ? "correct" : ""}`}>
                    <input
                      type="radio"
                      name={`q-${qIndex}-correct`}
                      checked={choice.is_correct}
                      onChange={() => setCorrectChoice(qIndex, cIndex)}
                    />
                    <input
                      value={choice.text}
                      onChange={(event) => updateChoice(qIndex, cIndex, { text: event.target.value })}
                      placeholder="Type an answer option"
                    />
                  </label>
                ))}
              </div>
              <div className="quiz-choice-actions">
                <button type="button" onClick={() => addChoice(qIndex)}>
                  + Add option
                </button>
              </div>
            </article>
          ))}
          <div className="quiz-question-actions">
            <button type="button" onClick={addQuestion}>
              + Add another question
            </button>
          </div>
        </div>

        {error ? <p className="form-feedback error">{error}</p> : null}
        <div className="quiz-submit-row">
          <button className="pill-button" type="submit" disabled={saving}>
            {saving ? <><Spinner /> Saving…</> : "Save quiz"}
          </button>
        </div>
      </form>

      <section className="quiz-list-section">
        <div className="quiz-list-head">
          <h3>Your quizzes</h3>
          <span className="pill muted">{quizzes.length} in all</span>
        </div>
        {loading ? (
          <p className="panel-empty">Fetching your quizzes…</p>
        ) : quizzes.length === 0 ? (
          <p className="panel-empty">No quizzes yet. Write your first one above and it will appear here.</p>
        ) : (
          <div className="quiz-grid">
            {quizzes.map((quiz) => (
              <article key={quiz.id} className="quiz-card">
                <div className="quiz-card-head">
                  <div>
                    <p className="quiz-kicker">{quiz.is_published ? "Published" : "Draft"}</p>
                    <h4>{quiz.title}</h4>
                    <small>{quiz.description || "No description"}</small>
                  </div>
                  <button
                    type="button"
                    className="pill-button ghost"
                    onClick={() => handlePublishToggle(quiz)}
                    disabled={mutatingId === `publish-${quiz.id}`}
                  >
                    {mutatingId === `publish-${quiz.id}` ? (
                      <><Spinner size={12} /> {quiz.is_published ? "Unpublishing..." : "Publishing..."}</>
                    ) : quiz.is_published ? "Unpublish" : "Publish"}
                  </button>
                </div>
                <div className="quiz-card-meta">
                  <span>{quiz.question_count} question{Number(quiz.question_count) === 1 ? "" : "s"}</span>
                  <span>{quiz.submission_count} submission{Number(quiz.submission_count) === 1 ? "" : "s"}</span>
                </div>
                <div className="quiz-card-actions">
                  {embedded ? null : (
                    <button type="button" onClick={() => onNavigate?.(`/quizzes?quiz=${quiz.id}`)}>
                      Open
                    </button>
                  )}
                  <button
                    type="button"
                    className="danger"
                    onClick={() => handleDelete(quiz.id)}
                    disabled={mutatingId === `delete-${quiz.id}`}
                  >
                    {mutatingId === `delete-${quiz.id}` ? <><Spinner size={12} /> Deleting…</> : "Delete"}
                  </button>
                </div>
              </article>
            ))}
          </div>
        )}
      </section>
    </section>
  );
}

function StudentQuizPage({ session, onNavigate }) {
  const [activeQuiz, setActiveQuiz] = useState(null);
  const [quizSource, setQuizSource] = useState("personal");
  const [teacherQuizzes, setTeacherQuizzes] = useState([]);
  const [answers, setAnswers] = useState({});
  const [assessmentNote, setAssessmentNote] = useState("");
  const [noteSaved, setNoteSaved] = useState(false);
  const noteSavedTimerRef = useRef(null);
  const [result, setResult] = useState(null);
  const [timeLeft, setTimeLeft] = useState(null);
  const [currentQuestionIndex, setCurrentQuestionIndex] = useState(0);
  const timerRef = useRef(null);
  const [loading, setLoading] = useState(true);
  const [generating, setGenerating] = useState(false);
  const [error, setError] = useState("");
  const [options, setOptions] = useState({ subjects: [], history: [], stats: {}, max_questions: 20, class_group: {} });
  const [selectedSubject, setSelectedSubject] = useState("");
  const [flagModalOpen, setFlagModalOpen] = useState(false);
  const [flagReason, setFlagReason] = useState("");
  const [flagStatus, setFlagStatus] = useState({ busy: false, error: "", success: "" });
  const [flagCount, setFlagCount] = useState(0);
  const [instructionsOpen, setInstructionsOpen] = useState(false);
  const [showAllPersonalHistory, setShowAllPersonalHistory] = useState(false);
  const [screenSecurityWarning, setScreenSecurityWarning] = useState("");
  const flagFeedbackTimerRef = useRef(null);
  const assessmentNoteKey = useMemo(
    () => `schooldom.assessment.notepad.${session?.user?.id || session?.user?.email || "student"}`,
    [session?.user?.email, session?.user?.id]
  );

  // The nav item is already hidden when this school has Personal Quiz
  // turned off, so the only way to land here is a stale bookmark/URL - in
  // that case, leave quietly instead of surfacing the backend's 403
  // message as an on-page error.
  useEffect(() => {
    if (session?.school?.personal_quiz_enabled === false) {
      onNavigate?.("/dashboard");
    }
  }, [session?.school?.personal_quiz_enabled, onNavigate]);

  useEffect(() => {
    try {
      setAssessmentNote(window.localStorage.getItem(assessmentNoteKey) || "");
    } catch {
      setAssessmentNote("");
    }
  }, [assessmentNoteKey]);

  useEffect(() => {
    try {
      window.localStorage.setItem(assessmentNoteKey, assessmentNote);
    } catch {
      // Local storage can be disabled in some browsers.
    }
  }, [assessmentNote, assessmentNoteKey]);

  useEffect(() => {
    return () => {
      if (noteSavedTimerRef.current) {
        window.clearTimeout(noteSavedTimerRef.current);
        noteSavedTimerRef.current = null;
      }
    };
  }, []);

  const saveAssessmentNote = () => {
    try {
      window.localStorage.setItem(assessmentNoteKey, assessmentNote);
    } catch {
      // Local storage can be disabled in some browsers.
    }
    setNoteSaved(true);
    if (noteSavedTimerRef.current) {
      window.clearTimeout(noteSavedTimerRef.current);
    }
    noteSavedTimerRef.current = window.setTimeout(() => {
      setNoteSaved(false);
      noteSavedTimerRef.current = null;
    }, 2000);
  };

  const loadPersonalQuizData = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const [response, publishedQuizzes] = await Promise.all([
        requestJson(session, "GET", "/api/quizzes/personal/options/"),
        requestJson(session, "GET", "/api/quizzes/student/"),
      ]);
      setOptions(response || {});
      setTeacherQuizzes(publishedQuizzes || []);
      if (!selectedSubject && response?.subjects?.length) {
        const firstAvailable = response.subjects.find((subject) => subject.today_status !== "unavailable") || response.subjects[0];
        setSelectedSubject(String(firstAvailable.id));
      }
    } catch (loadError) {
      setError(loadError.message || "Could not load assessment data.");
    } finally {
      setLoading(false);
    }
  }, [session, selectedSubject]);

  useEffect(() => {
    loadPersonalQuizData();
  }, [loadPersonalQuizData]);

  useEffect(() => {
    if (!flagStatus.success) {
      return undefined;
    }
    if (flagFeedbackTimerRef.current) {
      window.clearTimeout(flagFeedbackTimerRef.current);
    }
    flagFeedbackTimerRef.current = window.setTimeout(() => {
      setFlagStatus((prev) => ({ ...prev, success: "" }));
      flagFeedbackTimerRef.current = null;
    }, 2000);
    return () => {
      if (flagFeedbackTimerRef.current) {
        window.clearTimeout(flagFeedbackTimerRef.current);
        flagFeedbackTimerRef.current = null;
      }
    };
  }, [flagStatus.success]);

  const generateQuiz = async (subjectId = selectedSubject) => {
    if (!subjectId) {
      setError("Choose a subject before generating a quiz.");
      return;
    }
    const subject = options.subjects?.find((item) => String(item.id) === String(subjectId));
    if (subject?.today_status === "completed") {
      setError("You have already completed this subject quiz today. It will reset tomorrow.");
      return;
    }
    if (subject?.today_status === "unavailable" || Number(subject?.available_question_count || 0) <= 0) {
      setError(`${subject?.name || "This subject"} has no personal quiz questions yet. Add questions to a matching Personal Quiz Folder or CBT question bank.`);
      return;
    }
    setGenerating(true);
    setError("");
    try {
      const quiz = await requestJson(session, "POST", "/api/quizzes/personal/generate/", {
        subject_id: Number(subjectId),
        question_count: DAILY_PERSONAL_QUESTION_LIMIT,
      });
      requestLandscapeForPersonalQuiz();
      setActiveQuiz(quiz);
      setQuizSource("personal");
      setAnswers({});
      setFlagStatus({ busy: false, error: "", success: "" });
      setFlagCount(0);
      setResult(null);
      setCurrentQuestionIndex(0);
    } catch (loadError) {
      setError(loadError.message || "Could not generate quiz.");
    } finally {
      setGenerating(false);
    }
  };

  const startTeacherQuiz = async (quizId) => {
    setGenerating(true);
    setError("");
    try {
      const detail = await requestJson(session, "GET", `/api/quizzes/student/${quizId}/`);
      setActiveQuiz(detail);
      setQuizSource("teacher");
      setAnswers({});
      setFlagStatus({ busy: false, error: "", success: "" });
      setFlagCount(0);
      setResult(null);
      setCurrentQuestionIndex(0);
    } catch (loadError) {
      setError(loadError.message || "Could not load teacher quiz.");
    } finally {
      setGenerating(false);
    }
  };

  useEffect(() => {
    if (timerRef.current) {
      clearInterval(timerRef.current);
      timerRef.current = null;
    }

    if (!activeQuiz || result || !activeQuiz.time_limit_minutes) {
      setTimeLeft(null);
      return;
    }

    const dueTime = activeQuiz.due_at ? new Date(activeQuiz.due_at).getTime() : null;
    const initialSeconds = dueTime
      ? Math.max(0, Math.floor((dueTime - Date.now()) / 1000))
      : Math.max(0, Math.floor(activeQuiz.time_limit_minutes) * 60);
    setTimeLeft(initialSeconds);
    timerRef.current = window.setInterval(() => {
      setTimeLeft((prev) => {
        if (prev === null) return null;
        if (prev <= 1) {
          if (timerRef.current) {
            clearInterval(timerRef.current);
            timerRef.current = null;
          }
          return 0;
        }
        return prev - 1;
      });
    }, 1000);

    return () => {
      if (timerRef.current) {
        clearInterval(timerRef.current);
        timerRef.current = null;
      }
    };
  }, [activeQuiz, result]);

  useEffect(() => {
    if (!activeQuiz || result) {
      setScreenSecurityWarning("");
      return undefined;
    }

    const warnCaptureBlocked = (message = "Screenshots, screen recording, printing, and copying are disabled during this assessment.") => {
      setScreenSecurityWarning(message);
    };
    const clearClipboard = () => {
      if (navigator.clipboard?.writeText) {
        navigator.clipboard.writeText("").catch(() => {});
      }
    };
    const blockInteraction = (event) => {
      event.preventDefault();
      warnCaptureBlocked();
    };
    const blockKeys = (event) => {
      const key = String(event.key || "").toLowerCase();
      const isPrintScreen = event.key === "PrintScreen";
      const isMacCapture = event.metaKey && event.shiftKey && ["3", "4", "5", "s"].includes(key);
      const isScreenRecorder = (event.metaKey || event.ctrlKey) && event.altKey && key === "r";
      const isRestricted =
        isPrintScreen ||
        isMacCapture ||
        isScreenRecorder ||
        ((event.ctrlKey || event.metaKey) && ["p", "s", "c", "x", "v"].includes(key));

      if (isRestricted) {
        event.preventDefault();
        if (isPrintScreen) clearClipboard();
        warnCaptureBlocked(isPrintScreen ? "Screenshot capture is disabled during this assessment." : undefined);
      }
    };
    const blockPrint = (event) => {
      event.preventDefault();
      warnCaptureBlocked("Printing is disabled during this assessment.");
    };

    document.addEventListener("contextmenu", blockInteraction);
    document.addEventListener("copy", blockInteraction);
    document.addEventListener("cut", blockInteraction);
    document.addEventListener("paste", blockInteraction);
    document.addEventListener("keydown", blockKeys);
    document.addEventListener("keyup", blockKeys);
    window.addEventListener("beforeprint", blockPrint);

    return () => {
      document.removeEventListener("contextmenu", blockInteraction);
      document.removeEventListener("copy", blockInteraction);
      document.removeEventListener("cut", blockInteraction);
      document.removeEventListener("paste", blockInteraction);
      document.removeEventListener("keydown", blockKeys);
      document.removeEventListener("keyup", blockKeys);
      window.removeEventListener("beforeprint", blockPrint);
    };
  }, [activeQuiz, result]);

  useEffect(() => {
    const shouldUseMobileLandscape = Boolean(activeQuiz && quizSource === "personal" && !result);
    if (!shouldUseMobileLandscape) {
      document.body.classList.remove("personal-quiz-mobile-landscape");
      try {
        window.screen?.orientation?.unlock?.();
      } catch {
        // Some browsers do not expose orientation unlock.
      }
      return undefined;
    }

    const syncLandscapeClass = () => {
      document.body.classList.toggle("personal-quiz-mobile-landscape", isMobileQuizViewport());
    };

    syncLandscapeClass();
    requestLandscapeForPersonalQuiz();
    window.addEventListener("resize", syncLandscapeClass);
    window.addEventListener("orientationchange", syncLandscapeClass);

    return () => {
      window.removeEventListener("resize", syncLandscapeClass);
      window.removeEventListener("orientationchange", syncLandscapeClass);
      document.body.classList.remove("personal-quiz-mobile-landscape");
      try {
        window.screen?.orientation?.unlock?.();
      } catch {
        // Some browsers do not expose orientation unlock.
      }
    };
  }, [activeQuiz, quizSource, result]);

  const selectAnswer = (questionId, value) => {
    setAnswers((prev) => ({ ...prev, [questionId]: value }));
  };

  const clearAnswer = (questionId) => {
    setAnswers((prev) => {
      const next = { ...prev };
      delete next[questionId];
      return next;
    });
  };

  const handleFlagCurrentQuestion = async (event) => {
    event.preventDefault();
    if (!activeQuiz || !currentQuestion || result) return;
    if (flagCount >= 2) {
      setFlagStatus({ busy: false, error: "You can only flag 2 questions in this quiz.", success: "" });
      setFlagModalOpen(false);
      return;
    }
    const reason = flagReason.trim();
    if (!reason) {
      setFlagStatus({ busy: false, error: "Please describe why this question is inappropriate.", success: "" });
      return;
    }

    const isTeacherQuiz = quizSource === "teacher";
    setFlagStatus({ busy: true, error: "", success: "" });
    try {
      const response = await requestJson(
        session,
        "POST",
        isTeacherQuiz ? `/api/quizzes/student/${activeQuiz.id}/flag-question/` : `/api/quizzes/personal/${activeQuiz.id}/flag-question/`,
        {
          question_id: currentQuestion.id,
          answer: answers[currentQuestion.id],
          reason,
        }
      );
      setFlagReason("");
      setFlagModalOpen(false);
      setFlagCount((count) => count + 1);
      setFlagStatus({ busy: false, error: "", success: response.message || "Question report sent." });
    } catch (reportError) {
      setFlagStatus({ busy: false, error: reportError.message || "Could not send the question report.", success: "" });
    }
  };

  const handleSubmit = async (autoSubmitted = false) => {
    if (!activeQuiz || result) return;
    const shouldAutoSubmit = autoSubmitted === true;

    if (timerRef.current) {
      clearInterval(timerRef.current);
      timerRef.current = null;
    }

    const isTeacherQuiz = quizSource === "teacher";
    const payload = isTeacherQuiz
      ? {
          answers: Object.entries(answers).map(([question, choice]) => ({
            question: Number(question),
            choice: Number(choice),
          })),
        }
      : {
          answers: Object.entries(answers).map(([question, answer]) => ({
            question: Number(question),
            answer,
          })),
          auto_submitted: shouldAutoSubmit,
        };

    setLoading(true);
    setError("");
    try {
      const submission = await requestJson(
        session,
        "POST",
        isTeacherQuiz ? `/api/quizzes/student/${activeQuiz.id}/submit/` : `/api/quizzes/personal/${activeQuiz.id}/submit/`,
        payload
      );
      setResult({ ...submission, source: quizSource, title: activeQuiz.title, subject: activeQuiz.subject || activeQuiz.description });
      setActiveQuiz((prev) => ({ ...prev, ...submission }));
      setTimeLeft(0);
      if (!isTeacherQuiz) {
        const history = await requestJson(session, "GET", "/api/quizzes/personal/history/");
        setOptions((prev) => ({ ...prev, history: history.history || [], stats: history.stats || prev.stats }));
      }
    } catch (submitError) {
      setError(submitError.message || "Could not submit quiz.");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (timeLeft === 0 && activeQuiz && !result) {
      handleSubmit(true);
    }
  }, [timeLeft, activeQuiz, result]);

  const answeredCount = Object.keys(answers).length;
  const totalQuestions = activeQuiz?.questions?.length || 0;
  const currentQuestion = activeQuiz?.questions?.[currentQuestionIndex] || null;
  const studentName = userDisplayName(session?.user);
  const studentId = session?.user?.student_id || session?.user?.admission_number || session?.user?.username || session?.user?.email || "Student";
  const studentInitials = userInitials(session?.user);
  const studentAvatar = session?.user?.profile_picture || "";
  const stats = options.stats || {};
  const metrics = options.metrics || {};
  const weeklyStreak = metrics.weekly_streak || {};
  const monthlyMetrics = metrics.monthly || {};
  const termMetrics = metrics.term || {};
  const activeMetricsTerm = metrics.active_term || {};
  const subjectMetrics = monthlyMetrics.subjects || [];
  const progressTrends = monthlyMetrics.progress_trends || [];
  const termHistory = termMetrics.history || [];
  const history = options.history || [];
  const visiblePersonalHistory = showAllPersonalHistory ? history : history.slice(0, 3);
  const hasMorePersonalHistory = history.length > 3;
  const dailySubjects = options.subjects || [];

  const renderQuizText = (value) => <RichQuizText text={value} />;

  const formatTime = (seconds) => {
    if (seconds === null || seconds === undefined) return "--:--";
    const hours = Math.floor(seconds / 3600);
    const mins = Math.floor((seconds % 3600) / 60)
      .toString()
      .padStart(2, "0");
    const secs = (seconds % 60).toString().padStart(2, "0");
    return hours > 0 ? `${String(hours).padStart(2, "0")}:${mins}:${secs}` : `${mins}:${secs}`;
  };

  const goToQuestion = (index) => {
    if (index < 0 || index >= totalQuestions) {
      return;
    }
    setCurrentQuestionIndex(index);
  };

  const saveAndNext = () => {
    if (currentQuestionIndex < totalQuestions - 1) {
      setCurrentQuestionIndex((prev) => prev + 1);
    }
  };

  const renderQuestionInput = (question, currentAnswer) => {
    if (quizSource === "teacher") {
      return (
        <div className="cbt-options">
          {(question.choices || []).map((choice, index) => {
            const selected = Number(currentAnswer) === choice.id;
            return (
              <label key={choice.id} className={`cbt-option ${selected ? "selected" : ""}`}>
                <input
                  type="radio"
                  name={`question-${question.id}`}
                  checked={selected}
                  onChange={() => selectAnswer(question.id, choice.id)}
                />
                <span className="cbt-radio" aria-hidden="true" />
                <span className="cbt-option-text">
                  {String.fromCharCode(65 + index)}. {renderQuizText(choice.text)}
                </span>
              </label>
            );
          })}
        </div>
      );
    }

    if (question.question_type === "fill_blank") {
      return (
        <input
          className="personal-fill-input"
          value={currentAnswer || ""}
          onChange={(event) => selectAnswer(question.id, event.target.value)}
          placeholder="Type your answer"
          disabled={!!result}
        />
      );
    }

    const optionsList = question.question_type === "true_false" ? ["True", "False"] : question.options || [];
    return (
      <div className="cbt-options">
        {optionsList.map((option, index) => {
          const selected = currentAnswer === option;
          return (
            <label key={option} className={`cbt-option ${selected ? "selected" : ""}`}>
              <input
                type="radio"
                name={`question-${question.id}`}
                checked={selected}
                onChange={() => selectAnswer(question.id, option)}
                disabled={!!result}
              />
              <span className="cbt-radio" aria-hidden="true" />
              <span className="cbt-option-text">
                {question.question_type === "objective" ? `${String.fromCharCode(65 + index)}. ` : ""}{renderQuizText(option)}
              </span>
            </label>
          );
        })}
      </div>
    );
  };

  const teacherAssessmentsSection = (
    <section className="quiz-list-section teacher-quiz-section teacher-assessment-priority">
      <div className="quiz-list-head">
        <div>
          <p className="quiz-kicker">Teacher Assessment</p>
          <h3>Teacher&apos;s Tests</h3>
        </div>
        <span className="pill muted">{teacherQuizzes.length} available</span>
      </div>
      {teacherQuizzes.length === 0 ? (
        <p className="panel-empty">No teacher-published assessments are available yet.</p>
      ) : (
        <div className="quiz-grid">
          {teacherQuizzes.map((quiz) => (
            <article key={quiz.id} className="quiz-card teacher-quiz-card">
              <div className="quiz-card-head">
                <div>
                  <p className="quiz-kicker">{quiz.allow_multiple_attempts ? "Multiple attempts" : "Single attempt"}</p>
                  <h4>{quiz.title}</h4>
                  <small>{quiz.description || "Teacher assessment"}</small>
                </div>
                <button type="button" className="pill-button ghost" onClick={() => startTeacherQuiz(quiz.id)} disabled={generating}>
                  {generating ? <><Spinner size={12} /> Starting...</> : "Start"}
                </button>
              </div>
              <div className="quiz-card-meta">
                <span>{quiz.questions?.length || 0} questions</span>
                <span>{quiz.time_limit_minutes ? `${quiz.time_limit_minutes} mins` : "No timer"}</span>
              </div>
            </article>
          ))}
        </div>
      )}
    </section>
  );

  if (activeQuiz) {
    const currentAnswer = currentQuestion ? answers[currentQuestion.id] : undefined;
    const questionTitle = activeQuiz.title || "Personal Quiz";

    if (result) {
      const resultPercentage =
        result.percentage !== undefined
          ? result.percentage
          : Math.round((Number(result.score || 0) / Math.max(Number(result.total_points || 0), 1)) * 100);
      return (
        <section className="personal-score-page">
          <header className="personal-score-hero">
            <div>
          <p className="quiz-kicker">Assessment completed</p>
              <h1>Your Score</h1>
              <p>{result.subject || activeQuiz.subject || "Teacher Assessment"} - {result.class_group || activeQuiz.class_group || "Assessment"}</p>
            </div>
            <div className="personal-score-ring">
              <strong>{resultPercentage || 0}%</strong>
              <span>{result.score} / {result.total_points}</span>
            </div>
          </header>

          <section className="personal-score-actions">
            <button type="button" className="pill-button ghost" onClick={() => onNavigate?.("/dashboard")}>
              Back to dashboard
            </button>
            <button
              type="button"
              className="pill-button"
              onClick={() => {
                setActiveQuiz(null);
                setResult(null);
                setAnswers({});
                loadPersonalQuizData();
              }}
            >
              Back to daily task
            </button>
          </section>

          <section className="personal-score-review">
            <div className="quiz-list-head">
              <div>
                <p className="quiz-kicker">Answer review</p>
                <h3>Question breakdown</h3>
              </div>
              <span className="pill success">Submitted {formatDate(result.submitted_at)}</span>
            </div>
            {result.source === "teacher"
              ? result.answers?.map((answer, index) => (
                  <article key={answer.question_id} className={`personal-review-card ${answer.is_correct ? "correct" : "wrong"}`}>
                    <div>
                      <p className="quiz-kicker">Question {index + 1}</p>
                      <h4>{renderQuizText(answer.question)}</h4>
                    </div>
                    <p>
                      Your answer: <strong>{renderQuizText(answer.selected_choice || "No answer")}</strong>
                      <br />
                      Correct answer: <strong>{renderQuizText(answer.correct_choices?.map((choice) => choice.text).join(", ") || "-")}</strong>
                    </p>
                    {answer.explanation ? <small>{answer.explanation}</small> : null}
                  </article>
                ))
              : result.questions?.map((question) => (
                  <article key={question.id} className={`personal-review-card ${question.is_correct ? "correct" : "wrong"}`}>
                    <div>
                      <p className="quiz-kicker">Question {question.order}</p>
                      <h4>{renderQuizText(question.prompt)}</h4>
                    </div>
                    <p>
                      Your answer: <strong>{renderQuizText(question.answer_text || "No answer")}</strong>
                      <br />
                      Correct answer: <strong>{renderQuizText(question.correct_answer)}</strong>
                    </p>
                    <small>{renderQuizText(question.explanation)}</small>
                  </article>
                ))}
          </section>
        </section>
      );
    }

    return (
      <section className={`cbt-page ${quizSource === "personal" ? "personal-cbt-page" : "teacher-cbt-page"}`}>
        <header className="cbt-topbar">
          <div className="cbt-brand">
            <span className="cbt-monitor-icon" aria-hidden="true">
              <span />
            </span>
            <strong>ASSESSMENT</strong>
          </div>
          <h1>{questionTitle}</h1>
          <div className="cbt-top-actions">
            <div className="cbt-student-identity">
              <div className="cbt-student-avatar">
                {studentAvatar ? <img src={studentAvatar} alt={studentName} /> : <span>{studentInitials}</span>}
              </div>
              <div>
                <strong>{studentName}</strong>
                <span>{studentId}</span>
              </div>
            </div>
            <div className="cbt-time">
              <span className="cbt-clock" aria-hidden="true" />
              <span>Time Left</span>
              <strong>{timeLeft !== null ? formatTime(timeLeft) : "N/A"}</strong>
            </div>
          </div>
        </header>

        <div className="cbt-shell">
          <aside className="cbt-leftnav">
            <p>Assessment Navigation</p>
            <button type="button" onClick={() => setInstructionsOpen(true)}>
              <span aria-hidden="true">I</span>
              Instructions
            </button>
            <button type="button" className="active">
              <span aria-hidden="true">Q</span>
              Questions
            </button>
            <button
              type="button"
              onClick={() => {
                setActiveQuiz(null);
                setResult(null);
                setAnswers({});
                setFlagModalOpen(false);
                setInstructionsOpen(false);
                setFlagStatus({ busy: false, error: "", success: "" });
                setFlagCount(0);
                loadPersonalQuizData();
              }}
            >
              <span aria-hidden="true">B</span>
              Back to List
            </button>
            <section className="cbt-notepad">
              <div>
                <strong>Notepad</strong>
                <small>{noteSaved ? "Notes saved" : "Private scratch notes"}</small>
              </div>
              <textarea
                value={assessmentNote}
                onChange={(event) => setAssessmentNote(event.target.value)}
                placeholder="Write rough work or reminders here..."
                aria-label="Assessment notepad"
              />
              <div className="cbt-notepad-actions">
                <button type="button" onClick={saveAssessmentNote} disabled={!assessmentNote.trim()}>
                  {noteSaved ? "Saved ✓" : "Save Notes"}
                </button>
                <button type="button" onClick={() => setAssessmentNote("")} disabled={!assessmentNote.trim()}>
                  Clear Notes
                </button>
              </div>
            </section>
            <button
              type="button"
              className="cbt-leftnav-flag"
              onClick={() => {
                if (flagCount >= 2) {
                  setFlagStatus({ busy: false, error: "You can only flag 2 questions in this quiz.", success: "" });
                  return;
                }
                setFlagReason("");
                setFlagStatus({ busy: false, error: "", success: "" });
                setFlagModalOpen(true);
              }}
              disabled={!currentQuestion || !!result || flagCount >= 2}
            >
              <span aria-hidden="true">!</span>
              Flag Inappropriate ({flagCount}/2)
            </button>
          </aside>

          <main className="cbt-main">
            <div className="cbt-question-meta">
              <p>
                Section: <strong>{activeQuiz.subject || "Personal Quiz"}</strong>
              </p>
              <p>Question {Math.min(currentQuestionIndex + 1, Math.max(totalQuestions, 1))} of {totalQuestions}</p>
            </div>
            <div className="cbt-feedback-slot">
              {error ? <p className="form-feedback error">{error}</p> : null}
              {flagStatus.error ? <p className="form-feedback error">{flagStatus.error}</p> : null}
              {flagStatus.success ? <p className="form-feedback success">{flagStatus.success}</p> : null}
              {screenSecurityWarning ? <p className="form-feedback error">{screenSecurityWarning}</p> : null}
            </div>

            <section className="cbt-question-panel">
              {currentQuestion ? (
                <>
                  <h2>{renderQuizText(currentQuestion.prompt || currentQuestion.text)}</h2>
                  <p className="personal-question-type">{quizSource === "teacher" ? "teacher assessment" : currentQuestion.question_type?.replace("_", " ")}</p>
                  {renderQuestionInput(currentQuestion, currentAnswer)}
                  <button
                    type="button"
                    className="cbt-clear-btn"
                    onClick={() => clearAnswer(currentQuestion.id)}
                    disabled={currentAnswer === undefined || !!result}
                  >
                    Clear Response
                  </button>
                </>
              ) : (
                <p className="panel-empty">No questions are available for this test.</p>
              )}
            </section>

            <footer className="cbt-footer">
              <button
                type="button"
                className="cbt-secondary-btn"
                onClick={() => goToQuestion(currentQuestionIndex - 1)}
                disabled={currentQuestionIndex === 0}
              >
                Previous
              </button>
              <button
                type="button"
                className="cbt-primary-btn"
                onClick={saveAndNext}
                disabled={currentQuestionIndex >= totalQuestions - 1}
              >
                Save & Next
              </button>
              <button
                type="button"
                className="cbt-submit-btn footer-submit"
                onClick={() => handleSubmit(false)}
                disabled={loading || totalQuestions === 0}
              >
                {loading ? <><Spinner /> Submitting...</> : "Submit Assessment"}
              </button>
            </footer>
          </main>

          <aside className="cbt-rightbar">
            <div className="cbt-question-map">
              {activeQuiz.questions.map((question, index) => {
                const isAnswered = answers[question.id] !== undefined;
                const isCurrent = index === currentQuestionIndex;
                return (
                  <button
                    type="button"
                    key={question.id}
                    className={`${isAnswered ? "answered" : ""} ${isCurrent ? "current" : ""}`}
                    onClick={() => goToQuestion(index)}
                  >
                    {index + 1}
                  </button>
                );
              })}
            </div>
          </aside>
        </div>
        {flagModalOpen ? (
          <div className="cbt-flag-modal" role="dialog" aria-modal="true" aria-labelledby="cbt-flag-title">
            <form className="cbt-flag-card" onSubmit={handleFlagCurrentQuestion}>
              <h3 id="cbt-flag-title">Flag inappropriate question</h3>
              <p>Describe what is inappropriate or wrong with question {currentQuestionIndex + 1}.</p>
              <textarea
                value={flagReason}
                onChange={(event) => setFlagReason(event.target.value)}
                maxLength={2000}
                required
                autoFocus
              />
              {flagStatus.error ? <p className="form-feedback error">{flagStatus.error}</p> : null}
              <div className="cbt-flag-actions">
                <button type="button" onClick={() => setFlagModalOpen(false)} disabled={flagStatus.busy}>
                  Cancel
                </button>
                <button type="submit" disabled={flagStatus.busy || !flagReason.trim()}>
                  {flagStatus.busy ? <><Spinner size={12} /> Sending...</> : "Send report"}
                </button>
              </div>
            </form>
          </div>
        ) : null}
        {instructionsOpen ? (
          <div className="cbt-info-modal" role="dialog" aria-modal="true" aria-labelledby="cbt-instructions-title">
            <div className="cbt-info-card">
              <p className="cbt-info-kicker">Assessment instructions</p>
              <h3 id="cbt-instructions-title">Before you continue</h3>
              <p>{activeQuiz.description || "Read each question carefully before answering."}</p>
              <button type="button" onClick={() => setInstructionsOpen(false)}>
                Continue Assessment
              </button>
            </div>
          </div>
        ) : null}
      </section>
    );
  }

  return (
    <section className="quiz-layout personal-quiz-layout">
      <header className="quiz-hero personal-quiz-hero">
        <div>
          <p className="quiz-kicker">Assessments</p>
          <h1>Teacher assessments and personal quiz</h1>
          <p>Teacher&apos;s tests are shown first. Your personal quiz stays underneath for private daily practice.</p>
        </div>
        <div className="quiz-actions">
          <button type="button" className="pill-button ghost" onClick={() => onNavigate?.("/dashboard")}>
            Back to dashboard
          </button>
        </div>
      </header>

      {error ? <p className="form-feedback error">{error}</p> : null}

      {teacherAssessmentsSection}

      <section className="personal-stats-grid">
        {[
          ["Attempts", stats.attempts || 0],
          ["Submitted", stats.submitted || 0],
          ["Average", `${stats.average_percentage || 0}%`],
          ["Best score", `${stats.best_percentage || 0}%`],
          ["Weekly streak", `${stats.weekly_streak ?? weeklyStreak.current ?? 0} days`],
          ["Today", `${stats.completed_today || 0}/${stats.total_subjects || dailySubjects.length}`],
        ].map(([label, value]) => (
          <article key={label} className="personal-stat-card">
            <span>{label}</span>
            <strong>{value}</strong>
          </article>
        ))}
      </section>

      <section className="personal-metrics-dashboard">
        <article className="personal-chart-card personal-month-card">
          <div className="personal-dashboard-head">
            <div>
              <p className="quiz-kicker">Monthly dashboard</p>
              <h3>{formatDate(monthlyMetrics.month_start) || "This month"}</h3>
            </div>
            <span className="pill muted">{activeMetricsTerm.name || "Current term"}</span>
          </div>
          <div className="personal-metric-strip">
            <div>
              <span>Total completed</span>
              <strong>{monthlyMetrics.total_completed || 0}</strong>
            </div>
            <div>
              <span>Overall average</span>
              <strong>{monthlyMetrics.overall_average_percentage || 0}%</strong>
            </div>
            <div>
              <span>Week streak</span>
              <strong>{weeklyStreak.current || 0} days</strong>
            </div>
          </div>
          <div className="personal-subject-metrics">
            {subjectMetrics.length ? subjectMetrics.map((subject) => (
              <div key={subject.subject_id || subject.subject} className="personal-subject-metric-row">
                <span>{subject.subject}</span>
                <div className="personal-chart-track">
                  <div style={{ width: `${Math.max(4, subject.average_percentage || 0)}%` }} />
                </div>
                <strong>{subject.average_percentage || 0}%</strong>
                <small>{subject.completed} quiz{Number(subject.completed) === 1 ? "" : "zes"}</small>
              </div>
            )) : <p className="panel-empty">Subject-by-subject metrics will appear after this month’s first submitted quiz.</p>}
          </div>
        </article>

        <article className="personal-chart-card">
          <div>
            <p className="quiz-kicker">Strengths & focus</p>
            <h3>Performance tracking</h3>
          </div>
          <div className="personal-rank-grid">
            <div>
              <span>Highest scoring</span>
              {(monthlyMetrics.highest_subjects || []).length ? monthlyMetrics.highest_subjects.map((subject) => (
                <p key={`high-${subject.subject_id || subject.subject}`}><strong>{subject.subject}</strong> {subject.average_percentage}%</p>
              )) : <p>No high-score records yet.</p>}
            </div>
            <div>
              <span>Weakest subjects</span>
              {(monthlyMetrics.weakest_subjects || []).length ? monthlyMetrics.weakest_subjects.map((subject) => (
                <p key={`weak-${subject.subject_id || subject.subject}`}><strong>{subject.subject}</strong> {subject.average_percentage}%</p>
              )) : <p>No weak-subject records yet.</p>}
            </div>
          </div>
          <div className="personal-trend-list">
            {progressTrends.length ? progressTrends.map((trend) => (
              <div key={trend.label} className="personal-trend-row">
                <span>{trend.label}</span>
                <div className="personal-chart-track">
                  <div style={{ width: `${Math.max(4, trend.average_percentage || 0)}%` }} />
                </div>
                <strong>{trend.average_percentage || 0}%</strong>
              </div>
            )) : <p className="panel-empty">Monthly progress trends will appear as you complete more quizzes.</p>}
          </div>
        </article>

        <article className="personal-chart-card personal-term-card">
          <div>
            <p className="quiz-kicker">Term archive</p>
            <h3>{termMetrics.total_completed || 0} quizzes this term</h3>
          </div>
          <div className="personal-term-list">
            {termHistory.length ? termHistory.map((term) => (
              <div key={term.term_id || term.term} className={term.is_active ? "active" : ""}>
                <span>{term.term}</span>
                <strong>{term.average_percentage || 0}%</strong>
                <small>{term.completed} completed {term.archived ? "archived" : "current"}</small>
              </div>
            )) : <p className="panel-empty">Past term records will stay here after each term changes.</p>}
          </div>
        </article>
      </section>

      <section className="personal-quiz-workspace">
        <form className="personal-generator" onSubmit={(event) => { event.preventDefault(); generateQuiz(); }}>
          <div>
            <p className="quiz-kicker">Daily task</p>
            <h3>{options.class_group?.name || "Your class"}</h3>
          </div>
          <div className="daily-task-card">
            <div className="daily-task-card-count">
              <strong>{DAILY_PERSONAL_QUESTION_LIMIT}</strong>
              <span>questions</span>
            </div>
            <div>
              <h4>Fixed daily challenge</h4>
              <p>Pick a subject and complete the full task. Your score and correct answers appear immediately after submission.</p>
            </div>
          </div>
          <label>
            Subject
            <select value={selectedSubject} onChange={(event) => setSelectedSubject(event.target.value)} disabled={loading || !options.subjects?.length}>
              {(options.subjects || []).map((subject) => (
                <option key={subject.id} value={subject.id}>
                  {subject.name} - {subject.today_status === "unavailable" ? "no questions yet" : subject.today_status?.replace("_", " ") || "available"}
                </option>
              ))}
            </select>
          </label>
          <button type="submit" className="pill-button" disabled={generating || loading || !selectedSubject}>
            {generating ? <><Spinner /> Opening...</> : "Start selected subject"}
          </button>
        </form>

        <article className="personal-chart-card daily-subject-card">
          <div>
            <p className="quiz-kicker">Today's subjects</p>
            <h3>{dailySubjects.length || 0} registered subjects</h3>
          </div>
          <div className="daily-subject-list">
            {dailySubjects.length ? dailySubjects.map((subject) => (
              <div key={subject.id} className={`daily-subject-row status-${subject.today_status || "available"}`}>
                <div>
                  <strong>{subject.name}</strong>
                  <small>
                    {subject.code || "Subject"} - {subject.today_status === "unavailable" ? "no questions yet" : (subject.today_status || "available").replace("_", " ")}
                  </small>
                </div>
                <button
                  type="button"
                  className="pill-button ghost"
                  disabled={generating || subject.today_status === "completed" || subject.today_status === "unavailable"}
                  onClick={() => {
                    setSelectedSubject(String(subject.id));
                    generateQuiz(subject.id);
                  }}
                >
                  {generating && String(selectedSubject) === String(subject.id) ? (
                    <><Spinner size={12} /> Opening...</>
                  ) : subject.today_status === "completed" ? "Done today" : subject.today_status === "in_progress" ? "Resume" : subject.today_status === "unavailable" ? "No questions" : "Start"}
                </button>
              </div>
            )) : <p className="panel-empty">No registered subjects found for your class.</p>}
          </div>
        </article>
      </section>

      <section className="quiz-list-section personal-history-section">
        <div className="quiz-list-head">
          <div>
            <p className="quiz-kicker">Quiz history</p>
            <h3>Recent attempts</h3>
          </div>
          <span className="pill muted">{visiblePersonalHistory.length} of {history.length} shown</span>
        </div>
        {loading ? (
          <p className="panel-empty">Loading assessment history...</p>
        ) : history.length === 0 ? (
          <p className="panel-empty">No personal quiz attempts yet.</p>
        ) : (
          <div className="personal-history-table">
            <div className="personal-history-head">
              <span>Subject</span>
              <span>Class</span>
              <span>Score</span>
              <span>Status</span>
              <span>Date</span>
            </div>
            {visiblePersonalHistory.map((attempt) => (
              <div key={attempt.id} className="personal-history-row">
                <span>{attempt.subject || "Personal quiz"}</span>
                <span>{attempt.class_group}</span>
                <span>{attempt.score} / {attempt.total_points} ({attempt.percentage || 0}%)</span>
                <span className={`pill ${attempt.is_submitted ? "success" : "muted"}`}>{attempt.is_submitted ? "Submitted" : "In progress"}</span>
                <span>{formatDate(attempt.submitted_at || attempt.started_at)}</span>
              </div>
            ))}
            {hasMorePersonalHistory ? (
              <div className="personal-history-actions">
                <button
                  type="button"
                  className="pill-button ghost"
                  onClick={() => setShowAllPersonalHistory((current) => !current)}
                >
                  {showAllPersonalHistory ? "Show less" : `More (${history.length - 3})`}
                </button>
              </div>
            ) : null}
          </div>
        )}
      </section>
    </section>
  );
}

// Old bookmarks to /quizzes: teachers now find the quizzes inside their workspace.
function TeacherQuizzesRedirect({ onNavigate }) {
  useEffect(() => {
    try {
      localStorage.setItem(TEACHER_TAB_STORAGE_KEY, "quizzes");
    } catch {}
    onNavigate("/dashboard", { replace: true });
  }, [onNavigate]);
  return null;
}

function QuizHub({ session, onNavigate }) {
  const role = session?.user?.role || "";
  const isTeacherLike = role === "teacher" || role === "school_admin" || role === "principal";

  return isTeacherLike ? (
    <TeacherQuizPage session={session} onNavigate={onNavigate} />
  ) : (
    <StudentQuizPage session={session} onNavigate={onNavigate} />
  );
}

function schoolTypeFromSession(session, data = {}) {
  return (
    data?.school?.school_type ||
    data?.school?.schoolType ||
    session?.school?.school_type ||
    session?.school?.schoolType ||
    "k12"
  );
}

function isNonK12School(session, data = {}) {
  return schoolTypeFromSession(session, data) === "non_k12";
}

// SchoolGate: a school that only signed up for the attendance-gate terminal,
// not full school management (see core.SchoolTenant.product on the backend).
// Orthogonal to school_type - a SchoolGate school can be either K-12 or
// Non-K-12. Every route outside this set renders <SchoolGateLocked/> instead
// of its real screen - see the override right before AdminShell's final
// `content` is used, below.
function isSchoolGateOnly(session) {
  return (session?.school?.product || session?.school?.productType) === "schoolgate";
}

const SCHOOLGATE_ALLOWED_PATHS = new Set([
  "/dashboard",
  "/students",
  "/teachers",
  "/non-teaching-staff",
  "/attendance",
  "/finance",
  "/expenses",
  "/sms-wallet",
  "/hr",
  "/hr/activity",
  "/hr-self-service",
  "/payroll",
  "/loan-application",
]);

// Paths a SchoolGate school can still reach even before it has paid its
// device fee and this term's subscription - /attendance is where the
// billing panel and its Pay buttons live (see SchoolGateBillingPanel in
// components/Attendance.jsx), so it can never itself be paywalled without
// creating a dead end; /dashboard stays open as a home/landing page.
const SCHOOLGATE_PAYMENT_EXEMPT_PATHS = new Set(["/dashboard", "/attendance"]);

function SchoolGateLocked({ pageTitle, reason = "plan", onActivate }) {
  const [activating, setActivating] = useState(false);
  const [activateError, setActivateError] = useState("");

  const handleActivate = async () => {
    if (!onActivate) return;
    setActivating(true);
    setActivateError("");
    try {
      await onActivate();
    } catch (err) {
      setActivateError(err.message || "Unable to activate School Management.");
    } finally {
      setActivating(false);
    }
  };

  if (reason === "unpaid") {
    return (
      <div className="flex flex-col items-center justify-center text-center py-24 px-6 max-w-md mx-auto">
        <div className="w-16 h-16 rounded-full bg-slate-100 flex items-center justify-center text-3xl mb-5" aria-hidden="true">
          🔒
        </div>
        <h2 className="text-lg font-bold text-slate-900 mb-2">{pageTitle || "This feature"} is locked until you pay</h2>
        <p className="text-sm text-slate-500">
          Pay your SchoolGate device fee and this term's subscription on the Attendance page to unlock
          {pageTitle ? ` ${pageTitle.toLowerCase()}` : " this page"}.
        </p>
      </div>
    );
  }
  return (
    <div className="flex flex-col items-center justify-center text-center py-24 px-6 max-w-md mx-auto">
      <div className="w-16 h-16 rounded-full bg-slate-100 flex items-center justify-center text-3xl mb-5" aria-hidden="true">
        🔒
      </div>
      <h2 className="text-lg font-bold text-slate-900 mb-2">
        {pageTitle || "This feature"} isn't part of your SchoolGate plan
      </h2>
      <p className="text-sm text-slate-500 mb-6">
        SchoolGate covers Attendance, Staff, Finance, and Students only. Activate School
        Management to unlock {pageTitle ? pageTitle.toLowerCase() : "this page"} and every other
        SchoolDom feature.
      </p>
      {onActivate ? (
        <>
          <button
            type="button"
            onClick={handleActivate}
            disabled={activating}
            className="inline-flex items-center justify-center rounded-lg bg-blue-600 text-white text-sm font-semibold px-5 py-2.5 hover:bg-blue-700 transition-colors disabled:opacity-60"
          >
            {activating ? "Activating..." : "Activate School Management"}
          </button>
          {activateError ? <p className="text-sm text-red-600 mt-3">{activateError}</p> : null}
        </>
      ) : (
        <a
          className="inline-flex items-center justify-center rounded-lg bg-blue-600 text-white text-sm font-semibold px-5 py-2.5 hover:bg-blue-700 transition-colors"
          href="mailto:support@schooldom.academy?subject=Activate%20School%20Management"
        >
          Activate School Management
        </a>
      )}
    </div>
  );
}

// Attendance Analytics packaging (core.SchoolTenant.attendance_analytics_scope:
// staff_only/student_only/both - the brief's Workforce/Students/Complete):
// deliberately NOT a route-level lock like SchoolGate's above. Both
// /attendance-analytics and /attendance-analytics/daily are single shared
// routes that can show either population - AttendanceAnalyticsDailyScreen's
// own population toggle only renders when scope is "both" and otherwise
// silently defaults to whichever population the scope allows, and the
// Overview screen just omits whichever of data.staff/data.students the
// backend's own scope check left out. There is currently no per-population
// URL to lock out at the router level the way SchoolGate's paths are - the
// backend's 403 (see attendance_analytics.views._check_population_scope) is
// what actually enforces this if the API is ever called directly.

const TIMETABLE_DAY_FALLBACK = [
  { value: 0, label: "Monday" },
  { value: 1, label: "Tuesday" },
  { value: 2, label: "Wednesday" },
  { value: 3, label: "Thursday" },
  { value: 4, label: "Friday" },
  { value: 5, label: "Saturday" },
];

const SCHOOL_ACTIVITY_MONTH_NAMES = [
  "January", "February", "March", "April", "May", "June",
  "July", "August", "September", "October", "November", "December",
];

function formatSchoolActivityWhen(activity) {
  const formatDate = (value) =>
    new Date(`${value}T00:00:00`).toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
  if (activity.activity_date) {
    if (activity.end_date && activity.end_date !== activity.activity_date) {
      return `${formatDate(activity.activity_date)} – ${formatDate(activity.end_date)}`;
    }
    return formatDate(activity.activity_date);
  }
  if (activity.month) {
    return `${SCHOOL_ACTIVITY_MONTH_NAMES[activity.month - 1]}${activity.year ? ` ${activity.year}` : ""}`;
  }
  return "";
}

function SchoolActivitiesList({ activities, emptyMessage }) {
  const { t } = useTranslation();
  if (!activities.length) {
    return <p className="school-activity-empty">{emptyMessage || t("No upcoming school activities yet.")}</p>;
  }
  return (
    <ul className="school-activity-list">
      {activities.map((item) => (
        <li key={item.id} className="school-activity-item" style={{ borderLeftColor: item.color || "#2563EB" }}>
          <div className="school-activity-item-head">
            <strong>{item.title}</strong>
            <span>{formatSchoolActivityWhen(item)}</span>
          </div>
          {item.description ? <p>{item.description}</p> : null}
        </li>
      ))}
    </ul>
  );
}

function TimetableWeekView({ session, title, subtitle, emptyMessage, showClassColumn = true }) {
  const [entries, setEntries] = useState([]);
  const [days, setDays] = useState(TIMETABLE_DAY_FALLBACK);
  const [timeSlots, setTimeSlots] = useState([]);
  const [activities, setActivities] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const loadTimetable = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const result = await requestJson(session, "GET", "/api/app/timetables/");
      setEntries(result?.entries || []);
      if (result?.days?.length) setDays(result.days);
      setTimeSlots(result?.time_slots || []);
      setActivities(result?.school_activities || []);
    } catch (loadError) {
      setError(loadError.message || "Could not load the timetable.");
    } finally {
      setLoading(false);
    }
  }, [session]);

  useEffect(() => {
    if (session) loadTimetable();
  }, [loadTimetable, session]);

  return (
    <section className="workspace-timetable">
      <div className="panel-head">
        <h3>{title}</h3>
        <small>{subtitle}</small>
      </div>
      <ScreenState loading={loading && !entries.length} error={error} onRetry={loadTimetable} />
      {!loading && activities.length ? (
        <div className="school-activity-banner">
          <h4>Upcoming school activities</h4>
          <SchoolActivitiesList activities={activities} />
        </div>
      ) : null}
      {!loading ? (
        <TimetableGridTable
          entries={entries}
          days={days}
          timeSlots={timeSlots}
          emptyMessage={emptyMessage}
          renderCell={(entry) => (
            <>
              <strong>{entry.display_label || entry.subject_name}</strong>
              {showClassColumn ? <span>{entry.class_name}</span> : <span>{entry.teacher_name || "Unassigned"}</span>}
              {entry.room ? <span className="timetable-grid-room">{entry.room}</span> : null}
            </>
          )}
        />
      ) : null}
    </section>
  );
}

function LessonResourcePickerDialog({ open, session, onClose, onPick, itemLabel = "Lesson plan" }) {
  const [resources, setResources] = useState([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [applyingId, setApplyingId] = useState(null);
  const [filterSubject, setFilterSubject] = useState("");
  const [filterGrade, setFilterGrade] = useState("");

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    setLoading(true);
    setError("");
    setFilterSubject("");
    setFilterGrade("");
    requestJson(session, "GET", "/api/app/academic/lesson-resources/")
      .then((response) => {
        if (!cancelled) setResources(response?.resources || []);
      })
      .catch((loadError) => {
        if (!cancelled) setError(loadError.message || "Could not load the NERDC Scheme of Work.");
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => { cancelled = true; };
  }, [open, session]);

  if (!open) return null;

  // Subject order follows the backend's own ordering (subject name, then
  // title), but within a subject the backend sorts by title alphabetically -
  // that interleaves JSS 1/2/3 (or Primary 1-6) topics together, so class
  // grouping has to be done here, with an explicit grade order rather than
  // alphabetical (which would put "JSS 1-3" - the Hausa/Igbo fallback range -
  // ahead of "JSS 1" alphabetically, which reads oddly).
  const gradeSortKey = (label) => {
    const match = /^(Primary|JSS|SS)\s+(\d+)(?:-(\d+))?$/.exec(label || "");
    if (!match) return [3, 0, label || ""];
    const bandRank = match[1] === "Primary" ? 0 : match[1] === "JSS" ? 1 : 2;
    return [bandRank, match[3] != null ? 1 : 0, Number(match[2])];
  };
  const compareGradeKeys = (a, b) => {
    for (let i = 0; i < a.length; i++) {
      if (a[i] < b[i]) return -1;
      if (a[i] > b[i]) return 1;
    }
    return 0;
  };

  const subjectOptions = Array.from(new Set(resources.map((r) => r.subject).filter(Boolean))).sort();
  const gradeOptions = Array.from(
    new Set(
      resources
        .filter((r) => !filterSubject || r.subject === filterSubject)
        .map((r) => r.grade_level)
        .filter(Boolean)
    )
  ).sort((a, b) => compareGradeKeys(gradeSortKey(a), gradeSortKey(b)));

  const filteredResources = resources.filter(
    (r) => (!filterSubject || r.subject === filterSubject) && (!filterGrade || r.grade_level === filterGrade)
  );

  const groups = [];
  const groupsBySubject = new Map();
  for (const resource of filteredResources) {
    const subjectKey = resource.subject || "Other";
    let group = groupsBySubject.get(subjectKey);
    if (!group) {
      group = { subject: subjectKey, classGroupsByLabel: new Map() };
      groupsBySubject.set(subjectKey, group);
      groups.push(group);
    }
    const gradeKey = resource.grade_level || "Other";
    let classGroup = group.classGroupsByLabel.get(gradeKey);
    if (!classGroup) {
      classGroup = { grade_level: gradeKey, items: [] };
      group.classGroupsByLabel.set(gradeKey, classGroup);
    }
    classGroup.items.push(resource);
  }
  for (const group of groups) {
    group.classGroups = Array.from(group.classGroupsByLabel.values()).sort((a, b) =>
      compareGradeKeys(gradeSortKey(a.grade_level), gradeSortKey(b.grade_level))
    );
  }

  const handlePick = async (resource) => {
    setApplyingId(resource.id);
    setError("");
    try {
      const response = await requestJson(session, "GET", `/api/app/academic/lesson-resources/${resource.id}/`);
      if (response?.resource) onPick(response.resource);
    } catch (pickError) {
      setError(pickError.message || "Could not load that NERDC Scheme of Work topic.");
    } finally {
      setApplyingId(null);
    }
  };

  return (
    <div className="lesson-plan-dialog-backdrop" role="presentation" onClick={onClose}>
      <article
        className="lesson-plan-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="lesson-resource-dialog-title"
        onClick={(event) => event.stopPropagation()}
      >
        <div className="lesson-plan-dialog-head">
          <div>
            <h3 id="lesson-resource-dialog-title">NERDC Scheme of Work</h3>
            <small>Pick a topic from the government-approved NERDC Scheme of Work to pre-fill the {itemLabel.toLowerCase()} form below - you can still edit everything and attach your own file.</small>
          </div>
          <button type="button" className="table-action ghost" onClick={onClose}>Close</button>
        </div>
        {!loading && resources.length > 0 ? (
          <div className="lesson-resource-filters">
            <label className="panel-field">
              Subject
              <select
                value={filterSubject}
                onChange={(event) => {
                  setFilterSubject(event.target.value);
                  setFilterGrade("");
                }}
              >
                <option value="">All subjects</option>
                {subjectOptions.map((name) => <option key={name} value={name}>{name}</option>)}
              </select>
            </label>
            <label className="panel-field">
              Class
              <select value={filterGrade} onChange={(event) => setFilterGrade(event.target.value)}>
                <option value="">All classes</option>
                {gradeOptions.map((label) => <option key={label} value={label}>{label}</option>)}
              </select>
            </label>
          </div>
        ) : null}
        {error ? <p className="form-feedback error">{error}</p> : null}
        {loading ? (
          <p className="panel-empty">Loading the NERDC Scheme of Work...</p>
        ) : groups.length === 0 ? (
          <p className="panel-empty">
            {resources.length === 0 ? "No NERDC Scheme of Work content available yet." : "No topics match that subject/class combination."}
          </p>
        ) : (
          <div className="lesson-resource-groups">
            {groups.map((group) => (
              <section key={group.subject} className="lesson-resource-group">
                <h4 className="lesson-resource-group-title">{group.subject}</h4>
                {group.classGroups.map((classGroup) => (
                  <div key={classGroup.grade_level} className="lesson-resource-class-group">
                    <h5 className="lesson-resource-class-title">{classGroup.grade_level}</h5>
                    <div className="lesson-plan-dialog-sections">
                      {classGroup.items.map((resource) => (
                        <section key={resource.id} className="scheme-plan-section">
                          <button
                            type="button"
                            className="lesson-resource-option"
                            disabled={applyingId === resource.id}
                            onClick={() => handlePick(resource)}
                          >
                            <div className="lesson-resource-option-head">
                              <strong>{resource.title}</strong>
                              <em>{applyingId === resource.id ? "Loading..." : "Use this"}</em>
                            </div>
                            {resource.description ? <small>{resource.description}</small> : null}
                          </button>
                        </section>
                      ))}
                    </div>
                  </div>
                ))}
              </section>
            ))}
          </div>
        )}
      </article>
    </div>
  );
}

function TeacherPlanningPanel({ session, onNavigate, standalone = false }) {
  const { t } = useTranslation();
  const [planning, setPlanning] = useState(null);
  const [notes, setNotes] = useState([]);
  const [form, setForm] = useState({ class_id: "", subject_id: "", week_number: 1, title: "", objectives: "", activities: "", resources: "", assessment: "", notes: "", status: "planned", attachment: null });
  const [noteForm, setNoteForm] = useState({ title: "Quick note", body: "", pinned: false });
  const [feedback, setFeedback] = useState("");
  const [error, setError] = useState("");
  const [selectedPlan, setSelectedPlan] = useState(null);
  const [planTab, setPlanTab] = useState("plan");
  const [resourcePickerOpen, setResourcePickerOpen] = useState(false);
  const nonK12 = isNonK12School(session, planning);
  const planningTitle = nonK12 ? t("Course Outline & Notepad") : t("Lesson Plans & Notepad");
  const planningItemLabel = nonK12 ? t("Course outline") : t("Lesson plan");

  // A success message here (saved plan, applied NERDC template, saved note)
  // is a one-off confirmation, not a status the admin needs to keep reading -
  // it had no auto-clear at all, so it just sat on screen until something
  // else overwrote it or the page was reloaded.
  useEffect(() => {
    if (!feedback) return undefined;
    const timer = window.setTimeout(() => setFeedback(""), 5000);
    return () => window.clearTimeout(timer);
  }, [feedback]);

  const loadPlanning = useCallback(async (classId, subjectId) => {
    setError("");
    try {
      // Passing the currently-selected class+subject also brings back the
      // roster of students taking that subject in that class, so the form
      // can show who this week's plan is actually for.
      const query = classId && subjectId
        ? `?class_id=${encodeURIComponent(classId)}&subject_id=${encodeURIComponent(subjectId)}`
        : "";
      const [planResponse, noteResponse] = await Promise.all([
        requestJson(session, "GET", `/api/app/academic/planning/${query}`),
        requestJson(session, "GET", "/api/app/academic/notes/"),
      ]);
      setPlanning(planResponse || {});
      setNotes(noteResponse?.notes || []);
      const classes = planResponse?.options?.classes || [];
      const subjects = planResponse?.options?.subjects || [];
      setForm((prev) => ({
        ...prev,
        class_id: prev.class_id || (classes[0]?.id ? String(classes[0].id) : ""),
        subject_id: prev.subject_id || (subjects[0]?.id ? String(subjects[0].id) : ""),
      }));
    } catch (loadError) {
      setError(loadError.message || t("Could not load academic planning."));
    }
  }, [session, t]);

  useEffect(() => {
    if (session) {
      loadPlanning();
    }
  }, [loadPlanning, session]);

  const handleClassOrSubjectChange = (nextClassId, nextSubjectId) => {
    if (nextClassId && nextSubjectId) {
      loadPlanning(nextClassId, nextSubjectId);
    }
  };

  const handlePlanSubmit = async (event) => {
    event.preventDefault();
    setFeedback("");
    setError("");
    try {
      await requestJson(session, "POST", "/api/app/academic/planning/", {
        ...form,
        class_id: Number(form.class_id),
        subject_id: Number(form.subject_id),
        week_number: Number(form.week_number || 1),
      });
      setFeedback(t("Saved. Your {{item}} is now part of this term's plan.", { item: planningItemLabel.toLowerCase() }));
      setForm((prev) => ({ ...prev, title: "", objectives: "", activities: "", resources: "", assessment: "", notes: "", attachment: null }));
      await loadPlanning(form.class_id, form.subject_id);
    } catch (saveError) {
      setError(saveError.message || t("Could not save {{item}}.", { item: planningItemLabel.toLowerCase() }));
    }
  };

  const handleUseResource = (resource) => {
    // The template's subject_id belongs to the global resource bank's own
    // Subject rows, not this teacher's school - match by name against the
    // teacher's own subject options instead of trusting the id directly.
    const matchedSubject = (planning?.options?.subjects || []).find(
      (item) => item.name?.toLowerCase() === resource.subject?.toLowerCase()
    );
    setForm((prev) => ({
      ...prev,
      subject_id: matchedSubject ? String(matchedSubject.id) : prev.subject_id,
      title: resource.title || prev.title,
      objectives: resource.objectives || prev.objectives,
      activities: resource.activities || prev.activities,
      resources: resource.resources || prev.resources,
      assessment: resource.assessment || prev.assessment,
    }));
    setResourcePickerOpen(false);
    setFeedback(
      matchedSubject || !resource.subject
        ? t("Applied \"{{title}}\" from the NERDC Scheme of Work. Review it below, then attach your own file if you have one.", { title: resource.title })
        : t("Applied \"{{title}}\" from the NERDC Scheme of Work. Your school doesn't have a \"{{subject}}\" subject set up, so the subject field was left as-is - check it before saving.", { title: resource.title, subject: resource.subject })
    );
  };

  const handleNoteSubmit = async (event) => {
    event.preventDefault();
    setFeedback("");
    setError("");
    try {
      await requestJson(session, "POST", "/api/app/academic/notes/", noteForm);
      setFeedback(t("Note saved to your notepad."));
      setNoteForm({ title: "Quick note", body: "", pinned: false });
      await loadPlanning();
    } catch (saveError) {
      setError(saveError.message || t("Could not save note."));
    }
  };

  const plans = planning?.lesson_plans || [];
  const classes = planning?.options?.classes || [];
  const subjects = planning?.options?.subjects || [];

  return (
    <section className={standalone ? "academic-page" : ""}>
      {standalone ? (
        <header className="academic-page-hero">
          <div>
            <p className="quiz-kicker">{t("Teacher workspace")}</p>
            <h1>{planningTitle}</h1>
            <p>{nonK12 ? t("Create course outlines and keep quick academic notes.") : t("Create weekly scheme-of-work plans and keep quick academic notes.")}</p>
          </div>
          <button type="button" className="pill-button ghost" onClick={() => onNavigate?.("/dashboard")}>
            {t("Back to dashboard")}
          </button>
        </header>
      ) : null}
    <article className="app-panel academic-planning-panel">
      <div className="panel-head">
        <div>
          <h3>{nonK12 ? t("Your course plan") : t("Your term plan")}</h3>
          <small>{planning?.active_term?.name || t("Active term")} · {planning?.active_year?.name || t("Academic year")}</small>
        </div>
        {/* latest_week is the newest week that has a saved plan; "Week 0" read
            like the current week of term when nothing had been planned yet. */}
        <span className="pill">
          {planning?.progress?.latest_week ? t("Planned up to week {{week}}", { week: planning.progress.latest_week }) : t("Nothing planned yet")}
        </span>
      </div>
      {error ? <p className="form-feedback error">{error}</p> : null}
      {feedback ? <p className="form-feedback success">{feedback}</p> : null}
      <div className="segmented-control ts-planning-tabs" role="group" aria-label="What would you like to write?">
        <button type="button" className={planTab === "plan" ? "active" : ""} aria-pressed={planTab === "plan"} onClick={() => setPlanTab("plan")}>
          {t("New {{item}}", { item: planningItemLabel.toLowerCase() })}
        </button>
        <button type="button" className={planTab === "notes" ? "active" : ""} aria-pressed={planTab === "notes"} onClick={() => setPlanTab("notes")}>
          {t("Notepad")}
        </button>
      </div>
      <div className="academic-planning-grid">
        {planTab === "plan" ? (
        <form className="panel-form" onSubmit={handlePlanSubmit}>
          <div className="panel-form-actions">
            <button type="button" className="pill-button ghost" onClick={() => setResourcePickerOpen(true)}>
              {t("NERDC Scheme of Work")}
            </button>
          </div>
          <div className="panel-form-grid">
            <label className="panel-field">
              {t("Class")}
              <select
                value={form.class_id}
                onChange={(event) => {
                  const value = event.target.value;
                  setForm((prev) => ({ ...prev, class_id: value }));
                  handleClassOrSubjectChange(value, form.subject_id);
                }}
                required
              >
                {classes.map((item) => <option key={item.id} value={item.id}>{item.label}</option>)}
              </select>
            </label>
            <label className="panel-field">
              {t("Subject")}
              <select
                value={form.subject_id}
                onChange={(event) => {
                  const value = event.target.value;
                  setForm((prev) => ({ ...prev, subject_id: value }));
                  handleClassOrSubjectChange(form.class_id, value);
                }}
                required
              >
                {subjects.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
              </select>
            </label>
            <label className="panel-field">
              {t("Week")}
              <input type="number" min="1" max="20" value={form.week_number} onChange={(event) => setForm((prev) => ({ ...prev, week_number: event.target.value }))} />
            </label>
            <label className="panel-field">
              {t("Status")}
              <select value={form.status} onChange={(event) => setForm((prev) => ({ ...prev, status: event.target.value }))}>
                <option value="planned">{t("Planned")}</option>
                <option value="completed">{t("Completed")}</option>
                <option value="draft">{t("Draft")}</option>
              </select>
            </label>
            <label className="panel-field full">
              {nonK12 ? t("Course topic / outline") : t("Topic / Scheme of work")}
              <input value={form.title} onChange={(event) => setForm((prev) => ({ ...prev, title: event.target.value }))} required />
            </label>
            <label className="panel-field full">
              {t("Objectives")}
              <FormattedTextarea value={form.objectives} onChange={(event) => setForm((prev) => ({ ...prev, objectives: event.target.value }))} rows={2} />
            </label>
            <label className="panel-field full">
              {t("Activities")}
              <FormattedTextarea value={form.activities} onChange={(event) => setForm((prev) => ({ ...prev, activities: event.target.value }))} rows={2} />
            </label>
            <label className="panel-field full">
              {t("Resources")}
              <FormattedTextarea value={form.resources} onChange={(event) => setForm((prev) => ({ ...prev, resources: event.target.value }))} rows={2} />
            </label>
            <label className="panel-field full">
              {t("Assessment")}
              <FormattedTextarea value={form.assessment} onChange={(event) => setForm((prev) => ({ ...prev, assessment: event.target.value }))} rows={2} />
            </label>
            <label className="panel-field full">
              {t("Import a file (optional)")}
              <input
                type="file"
                onChange={(event) => setForm((prev) => ({ ...prev, attachment: event.target.files?.[0] || null }))}
              />
              <span className="field-note">
                {form.attachment ? t("Selected: {{name}}", { name: form.attachment.name }) : t("Attach a document (e.g. a scheme-of-work PDF or Word file) for this week's {{item}}.", { item: planningItemLabel.toLowerCase() })}
              </span>
            </label>
          </div>
          {planning?.students?.length ? (
            <div className="scheme-plan-section">
              <h5>{t("Students taking this subject")} ({planning.students.length})</h5>
              <div className="academic-planning-roster">
                {planning.students.map((student) => (
                  <span key={student.id} className="pill">{student.name}</span>
                ))}
              </div>
            </div>
          ) : null}
          <div className="panel-form-actions"><button type="submit">{t("Save {{item}}", { item: planningItemLabel.toLowerCase() })}</button></div>
        </form>
        ) : (
        <form className="notepad-shell" onSubmit={handleNoteSubmit}>
          <div className="notepad-editor-col">
            <NotepadEditor
              value={noteForm.body}
              onChange={(event) => setNoteForm((prev) => ({ ...prev, body: event.target.value }))}
              placeholder={t("Write lesson ideas, objectives, reminders or quick academic notes...")}
            />
          </div>
          <aside className="notepad-settings-col">
            <p className="notepad-settings-title">{t("Note Settings")}</p>
            <div className="notepad-settings-body">
              <label className="notepad-field">
                <span>{t("Title")}</span>
                <input
                  value={noteForm.title}
                  onChange={(event) => setNoteForm((prev) => ({ ...prev, title: event.target.value }))}
                  placeholder={t("Enter note title")}
                />
              </label>
              <label className="notepad-field">
                <span>{t("Subject")}</span>
                <select
                  value={noteForm.subject_id || ""}
                  onChange={(event) => setNoteForm((prev) => ({ ...prev, subject_id: event.target.value }))}
                >
                  <option value="">{t("Select subject")}</option>
                  {subjects.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
                </select>
              </label>
              <label className="notepad-field">
                <span>{t("Tags")}</span>
                <input
                  value={noteForm.tags || ""}
                  onChange={(event) => setNoteForm((prev) => ({ ...prev, tags: event.target.value }))}
                  placeholder={t("Add tags...")}
                />
              </label>
              <label className="notepad-toggle-row">
                <span>{t("Pin note")}</span>
                <button
                  type="button"
                  className={`notepad-toggle${noteForm.pinned ? " active" : ""}`}
                  onClick={() => setNoteForm((prev) => ({ ...prev, pinned: !prev.pinned }))}
                  aria-pressed={noteForm.pinned}
                  aria-label={t("Pin note")}
                >
                  <span className="notepad-toggle-thumb" />
                </button>
              </label>
              <label className="notepad-field">
                <span>{t("Status")}</span>
                <select
                  value={noteForm.status || "draft"}
                  onChange={(event) => setNoteForm((prev) => ({ ...prev, status: event.target.value }))}
                >
                  <option value="draft">{t("Draft")}</option>
                  <option value="in_progress">{t("In Progress")}</option>
                  <option value="completed">{t("Completed")}</option>
                </select>
              </label>
            </div>
            <button type="submit" className="notepad-save-btn">
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round"><path d="M22 2 11 13"/><path d="M22 2 15 22 11 13 2 9l20-7z"/></svg>
              {t("Save note")}
            </button>
          </aside>
        </form>
        )}
      </div>
      <section className="ts-saved" aria-label="Saved plans and notes">
        <div className="ts-saved__head">
          <h4>{t("Saved this term")}</h4>
          <small>{pluralize(plans.length, planningItemLabel.toLowerCase())} · {pluralize(notes.length, "note")}</small>
        </div>
        {plans.length === 0 && notes.length === 0 ? (
          <p className="panel-empty">{t("Nothing saved yet. Your {{item}}s and notes will line up here as you write them.", { item: planningItemLabel.toLowerCase() })}</p>
        ) : (
          <div className="scheme-subject-grid">
            {plans.map((plan) => (
              <article key={plan.id} className="scheme-subject-card ts-plancard" data-tone={toneIndex(plan.subject)}>
                <button type="button" className="scheme-plan-card-button" onClick={() => setSelectedPlan(plan)}>
                  <span className="ts-plancard__week">{t("Week")} {plan.week_number}</span>
                  <h4>{plan.title}{plan.attachment_url ? " 📎" : ""}</h4>
                  <p>{[plan.subject, plan.class_name].filter(Boolean).join(" · ")}</p>
                  <small className={`pill status-${plan.status === "completed" ? "present" : plan.status === "draft" ? "draft" : "processing"}`}>{t(plan.status)}</small>
                </button>
              </article>
            ))}
            {notes.slice(0, 6).map((note) => (
              <article key={note.id} className="scheme-subject-card note-card ts-plancard" data-tone="3">
                <span className="ts-plancard__week">{note.pinned ? t("Pinned note") : t("Note")}</span>
                <h4>{note.title}</h4>
                <p><RichQuizText text={note.body || t("No note content.")} /></p>
              </article>
            ))}
          </div>
        )}
      </section>
    </article>
    <LessonPlanDetailDialog plan={selectedPlan} onClose={() => setSelectedPlan(null)} title={planningItemLabel} itemLabel={planningItemLabel} />
    <LessonResourcePickerDialog
      open={resourcePickerOpen}
      session={session}
      onClose={() => setResourcePickerOpen(false)}
      onPick={handleUseResource}
      itemLabel={planningItemLabel}
    />
    </section>
  );
}

const escapeEmploymentLetterHtml = (value) =>
  String(value ?? "").replace(/[&<>"']/g, (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[char]));

function openPrintableDocument(elementId, title) {
  const element = document.getElementById(elementId);
  if (!element) {
    throw new Error("The document preview is not ready yet.");
  }
  const printStyles = "body{font-family:'Segoe UI',Arial,sans-serif;color:#1f2937;padding:40px;} .print-letterhead{display:flex;align-items:center;gap:14px;border-bottom:2px solid #1f2937;padding-bottom:14px;margin-bottom:24px;} .print-letterhead img{width:56px;height:56px;object-fit:contain;} .print-letterhead h1{font-size:1.15rem;margin:0;} .print-letterhead p{margin:2px 0 0;font-size:0.85rem;color:#4b5563;} .print-body p{line-height:1.7;font-size:0.95rem;} .print-meta{margin-bottom:18px;font-size:0.85rem;color:#4b5563;} .print-signature{margin-top:48px;font-size:0.9rem;}";
  const content = `<!doctype html><html><head><meta charset="utf-8" /><meta name="viewport" content="width=device-width,initial-scale=1" /><title>${escapeEmploymentLetterHtml(title)}</title><style>${printStyles}</style></head><body>${element.outerHTML}<script>window.onload=()=>{window.focus();window.print();};</script></body></html>`;

  const printWindow = window.open("", "_blank", "noopener,noreferrer,width=900,height=1100");
  if (printWindow) {
    printWindow.document.write(content);
    printWindow.document.close();
    return;
  }

  const iframe = document.createElement("iframe");
  iframe.style.position = "fixed";
  iframe.style.right = "0";
  iframe.style.bottom = "0";
  iframe.style.width = "0";
  iframe.style.height = "0";
  iframe.style.border = "0";
  document.body.appendChild(iframe);
  const iframeDoc = iframe.contentWindow?.document;
  if (!iframeDoc) {
    iframe.remove();
    throw new Error("Unable to open print preview.");
  }
  iframeDoc.open();
  iframeDoc.write(content);
  iframeDoc.close();
  iframe.onload = () => {
    iframe.contentWindow?.focus();
    iframe.contentWindow?.print();
    setTimeout(() => iframe.remove(), 1000);
  };
}

function EmploymentLetterPreview({ letter }) {
  if (!letter) return null;
  const school = letter.school || {};
  const staff = letter.staff || {};
  const generatedAt = letter.generated_at ? formatDate(letter.generated_at) : formatDate(new Date().toISOString());
  return (
    <div id="employment-letter-preview" style={{ display: "none" }}>
      <div className="print-letterhead">
        {school.logo ? <img src={school.logo} alt={`${school.name} logo`} /> : null}
        <div>
          <h1>{school.name}</h1>
          <p>{[school.address, school.phone, school.email].filter(Boolean).join(" | ")}</p>
        </div>
      </div>
      <p className="print-meta">Date: {generatedAt}</p>
      <h2 style={{ fontSize: "1rem", textDecoration: "underline" }}>TO WHOM IT MAY CONCERN</h2>
      <div className="print-body">
        <p>
          This is to confirm that <strong>{staff.name}</strong> (Staff ID: {staff.staff_code}) is a
          {" "}{staff.employment_type ? staff.employment_type.toLowerCase() : ""} staff member of {school.name},
          employed as <strong>{staff.role}</strong>{staff.department ? ` in the ${staff.department} department` : ""},
          since {staff.hire_date ? formatDate(staff.hire_date) : "the date of engagement"}.
        </p>
        <p>Current employment status: <strong>{staff.employment_status}</strong>.</p>
        <p>This letter is issued upon request for whatever legitimate purpose it may serve.</p>
      </div>
      <div className="print-signature">
        <p>_____________________________</p>
        <p>For: {school.name}</p>
      </div>
    </div>
  );
}

function StaffSchoolActivitiesPage({ session, onNavigate }) {
  const { t } = useTranslation();
  const [activities, setActivities] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const loadActivities = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const result = await requestJson(session, "GET", "/api/app/timetables/");
      setActivities(result?.school_activities || []);
    } catch (loadError) {
      setError(loadError.message || t("Could not load school activities."));
    } finally {
      setLoading(false);
    }
  }, [session, t]);

  useEffect(() => {
    if (session) loadActivities();
  }, [loadActivities, session]);

  return (
    <section className="quiz-layout personal-quiz-layout">
      <header className="quiz-hero personal-quiz-hero">
        <div>
          <p className="quiz-kicker">{t("School activities")}</p>
          <h1>{t("Upcoming school activities")}</h1>
          <p>{t("Events and activities set by your school administrator, visible to every staff member.")}</p>
        </div>
        <div className="quiz-actions">
          <button type="button" className="pill-button ghost" onClick={() => onNavigate?.("/dashboard")}>
            {t("Back to dashboard")}
          </button>
        </div>
      </header>
      <div className="app-panel">
        <ScreenState loading={loading} error={error} onRetry={loadActivities} />
        {!loading && !error ? <SchoolActivitiesList activities={activities} /> : null}
      </div>
    </section>
  );
}

function StaffSelfServicePanel({ session, initialData = null, standalone = false, showAttendance = true, showMessages = true, onRefresh, onNavigate }) {
  const { t } = useTranslation();
  const [snapshot, setSnapshot] = useState(initialData || null);
  const [employmentLetter, setEmploymentLetter] = useState(null);
  const [letterBusy, setLetterBusy] = useState(false);
  const [profileForm, setProfileForm] = useState({
    phone: "",
    gender: "",
    date_of_birth: "",
    address: "",
    emergency_contact_name: "",
    emergency_contact_phone: "",
    emergency_contact_relation: "",
    profile_picture: null,
    cv: null,
  });
  const [leaveForm, setLeaveForm] = useState({ leave_type: "Annual", start_date: "", end_date: "", reason: "" });
  const [advanceForm, setAdvanceForm] = useState({ amount: "", reason: "" });
  const [messageData, setMessageData] = useState({ inbox: [], recipients: [] });
  const [busy, setBusy] = useState("");
  const [feedback, setFeedback] = useState("");
  const [error, setError] = useState("");
  const [profileOpen, setProfileOpen] = useState(false);
  const formatMoney = (value) => `${NAIRA_SYMBOL}${Number(value || 0).toLocaleString()}`;

  useEffect(() => {
    if (initialData) {
      setSnapshot(initialData);
    }
  }, [initialData]);

  useEffect(() => {
    const staff = snapshot?.staff;
    if (!staff) return;
    setProfileForm((prev) => ({
      ...prev,
      phone: staff.phone || "",
      gender: staff.gender || "",
      date_of_birth: String(staff.date_of_birth || "").slice(0, 10),
      address: staff.address || "",
      emergency_contact_name: staff.emergency_contact_name || "",
      emergency_contact_phone: staff.emergency_contact_phone || "",
      emergency_contact_relation: staff.emergency_contact_relation || "",
      profile_picture: null,
      cv: null,
    }));
  }, [snapshot?.staff]);

  const loadSelfService = useCallback(async () => {
    if (!session) return null;
    const result = await requestJson(session, "GET", "/api/hr/me/");
    setSnapshot(result);
    return result;
  }, [session]);

  const loadMessages = useCallback(async () => {
    if (!session) return null;
    const result = await requestJson(session, "GET", "/api/app/messages/");
    setMessageData(result || { inbox: [], recipients: [] });
    return result;
  }, [session]);

  useEffect(() => {
    if (!initialData && session) {
      loadSelfService().catch((loadError) => setError(loadError.message || t("Could not load staff requests.")));
    }
  }, [initialData, loadSelfService, session, t]);

  // The inbox is optional (the teacher's HR page leaves it out - teachers have
  // Messages of their own), so don't fetch or poll for it when it isn't shown.
  useEffect(() => {
    if (!session || !showMessages) return undefined;
    loadMessages().catch(() => {});
    const pollId = window.setInterval(() => {
      if (document.visibilityState === "visible") {
        loadMessages().catch(() => {});
      }
    }, MESSAGE_POLL_INTERVAL_MS);
    return () => window.clearInterval(pollId);
  }, [loadMessages, session, showMessages]);

  const handleDownloadEmploymentLetter = async () => {
    setLetterBusy(true);
    setFeedback("");
    setError("");
    try {
      const result = await requestJson(session, "GET", "/api/hr/me/employment-letter/");
      setEmploymentLetter(result);
      await new Promise((resolve) => requestAnimationFrame(resolve));
      openPrintableDocument("employment-letter-preview", `${result?.staff?.name || "Employment"} - Employment Letter`);
    } catch (letterError) {
      setError(letterError.message || t("Could not generate employment letter."));
    } finally {
      setLetterBusy(false);
    }
  };

  const runAction = async (key, action, reset) => {
    setBusy(key);
    setFeedback("");
    setError("");
    try {
      const result = await action();
      setFeedback(result?.message || t("Request sent."));
      reset?.();
      await loadSelfService();
      await onRefresh?.();
    } catch (actionError) {
      setError(actionError.message || t("Could not send request."));
    } finally {
      setBusy("");
    }
  };

  const handleLeaveSubmit = (event) => {
    event.preventDefault();
    runAction(
      "leave",
      () => postJson(session, "/api/hr/leave/create/", leaveForm),
      () => setLeaveForm((prev) => ({ ...prev, start_date: "", end_date: "", reason: "" }))
    );
  };

  const handleAdvanceSubmit = (event) => {
    event.preventDefault();
    runAction(
      "advance",
      () => postJson(session, "/api/hr/advances/create/", advanceForm),
      () => setAdvanceForm({ amount: "", reason: "" })
    );
  };

  const handleProfileSubmit = (event) => {
    event.preventDefault();
    const formData = new FormData();
    Object.entries(profileForm).forEach(([key, value]) => {
      if (key === "cv" || key === "profile_picture") {
        if (value) formData.append(key, value);
        return;
      }
      formData.append(key, value || "");
    });
    runAction(
      "profile",
      () => requestJson(session, "PATCH", "/api/hr/me/", formData),
      () => setProfileForm((prev) => ({ ...prev, profile_picture: null, cv: null }))
    );
  };

  const staff = snapshot?.staff || {};
  const leaves = snapshot?.leaves || [];
  const advances = snapshot?.advances || [];
  const payroll = snapshot?.payroll || [];
  const attendance = snapshot?.attendance || [];
  const staffRecipientOptions = filterRecipientsForRole(messageData?.recipients || [], session?.user)
    .filter((contact) => contact?.email)
    .map((contact) => ({
      value: contact.email,
      label: `${contact.name || contact.email} - ${roleLabel(contact.role) || "Contact"}`,
    }));

  const handleStaffMessageSend = async (recipientValue, subject, body, _selectedRecipient, attachments = [], meetLink = "") => {
    await postJson(session, "/api/app/messages/send/", {
      recipient_email: recipientValue,
      subject,
      body,
      attachments,
      meet_link: meetLink || undefined,
    });
    await loadMessages();
  };

  const handleStaffMessageRead = async (messageId) => {
    await requestJson(session, "POST", `/api/app/messages/${messageId}/read/`);
    await loadMessages();
  };

  const handleStaffMessageDelete = async (messageId) => {
    await requestJson(session, "DELETE", `/api/app/messages/${messageId}/`);
    await loadMessages();
  };

  return (
    <section className={`screen-grid ${standalone ? "staff-self-service-page" : ""}`}>
      {standalone ? (
        <div className="screen-hero">
          <h2>{t("Staff Self-Service")}</h2>
          <p>{t("Request leave, request salary advances, review attendance history, and message your school team.")}</p>
        </div>
      ) : null}

      <section className="metric-grid staff-metric-grid">
        <MetricCard label={t("Staff ID")} value={staff.staff_code || "-"} trend={staff.role && !/^not specified$/i.test(String(staff.role).trim()) ? staff.role : t("Staff profile")} icon="id" tone="blue" />
        <MetricCard label={t("Salary Balance")} value={formatMoney(staff.salary_balance)} trend={t("Current HR balance")} icon="money" tone="emerald" />
        <MetricCard label={t("Pending Leave")} value={snapshot?.summary?.pending_leaves ?? 0} trend={t("Awaiting review")} icon="calendar" tone="amber" />
        <MetricCard label={t("Pending Advances")} value={snapshot?.summary?.pending_advances ?? 0} trend={t("Awaiting review")} icon="requests" tone="rose" />
      </section>

      {(feedback || error) ? (
        <article className="app-panel">
          {feedback ? <p className="form-feedback success">{feedback}</p> : null}
          {error ? <p className="form-feedback error">{error}</p> : null}
        </article>
      ) : null}

      <article className="app-panel">
        <div className="panel-head panel-head-wrap">
          <div>
            <h3>{t("My staff profile")}</h3>
            <small>{t("Keep your biodata and documents current, or download your employment letter.")}</small>
          </div>
          <div className="panel-head-actions">
            {onNavigate ? (
              <button type="button" className="table-action" onClick={() => onNavigate("/school-activities")}>
                {t("School calendar")}
              </button>
            ) : null}
            <button type="button" className="table-action" onClick={handleDownloadEmploymentLetter} disabled={letterBusy}>
              {letterBusy ? <><Spinner size={12} /> {t("Preparing…")}</> : t("Employment letter")}
            </button>
            <button type="button" className="table-action" onClick={() => setProfileOpen(true)}>
              {t("Edit my details")}
            </button>
          </div>
        </div>
      </article>
      <EmploymentLetterPreview letter={employmentLetter} />

      <EditableStaffBioProfile
        session={session}
        open={profileOpen}
        onClose={() => setProfileOpen(false)}
        onSaved={async () => {
          await loadSelfService();
          await onRefresh?.();
        }}
        fallbackProfile={staff}
        title={t("Staff profile")}
        subtitle={t("Editable biodata")}
      />

      <section className="panel-grid">
        <article className="app-panel">
          <div className="panel-head"><div><h3>{t("Ask for leave")}</h3><small>{t("HR reviews it and you'll see the decision below.")}</small></div></div>
          <form className="panel-form" onSubmit={handleLeaveSubmit}>
            <div className="panel-form-grid">
              <label className="panel-field full">
                {t("Type of leave")}
                <select value={leaveForm.leave_type} onChange={(event) => setLeaveForm((prev) => ({ ...prev, leave_type: event.target.value }))}>
                  {["Annual", "Sick", "Casual", "Maternity", "Paternity", "Study", "Compassionate", "Unpaid", "Other"].map((option) => (
                    <option key={option} value={option}>{t(option)}</option>
                  ))}
                  {leaveForm.leave_type && !["Annual", "Sick", "Casual", "Maternity", "Paternity", "Study", "Compassionate", "Unpaid", "Other"].includes(leaveForm.leave_type) ? (
                    <option value={leaveForm.leave_type}>{leaveForm.leave_type}</option>
                  ) : null}
                </select>
              </label>
              <label className="panel-field">{t("First day")}<input type="date" value={leaveForm.start_date} onChange={(event) => setLeaveForm((prev) => ({ ...prev, start_date: event.target.value }))} required /></label>
              <label className="panel-field">{t("Last day")}<input type="date" value={leaveForm.end_date} min={leaveForm.start_date || undefined} onChange={(event) => setLeaveForm((prev) => ({ ...prev, end_date: event.target.value }))} required /></label>
              <label className="panel-field full">{t("Reason")} <textarea value={leaveForm.reason} onChange={(event) => setLeaveForm((prev) => ({ ...prev, reason: event.target.value }))} rows="3" placeholder={t("A short note helps HR decide faster")} /></label>
            </div>
            <div className="panel-form-actions"><button type="submit" disabled={busy === "leave"}>{busy === "leave" ? <><Spinner size={12} /> {t("Sending…")}</> : t("Send leave request")}</button></div>
          </form>
        </article>

        <article className="app-panel">
          <div className="panel-head"><div><h3>{t("Ask for a salary advance")}</h3><small>{t("It stays pending until HR approves it.")}</small></div></div>
          <form className="panel-form" onSubmit={handleAdvanceSubmit}>
            <div className="panel-form-grid">
              <label className="panel-field full">{t("Amount ({{currency}})", { currency: NAIRA_SYMBOL })}<input type="number" min="1" step="0.01" inputMode="decimal" placeholder="e.g. 20000" value={advanceForm.amount} onChange={(event) => setAdvanceForm((prev) => ({ ...prev, amount: event.target.value }))} required /></label>
              <label className="panel-field full">{t("Reason")} <textarea value={advanceForm.reason} onChange={(event) => setAdvanceForm((prev) => ({ ...prev, reason: event.target.value }))} rows="3" placeholder={t("Tell HR what it's for")} /></label>
            </div>
            <div className="panel-form-actions"><button type="submit" disabled={busy === "advance"}>{busy === "advance" ? <><Spinner size={12} /> {t("Sending…")}</> : t("Send advance request")}</button></div>
          </form>
        </article>
      </section>

      <section className="panel-grid ts-recgrid">
        <RecordList
          title={t("Leave history")}
          rows={leaves.slice(0, 8)}
          emptyText={t("You haven't asked for any leave yet.")}
          render={(item) => (
            <span className="ts-rec"><b>{t(item.leave_type)}</b><small>{shortDate(item.start_date)} – {shortDate(item.end_date)}</small><StatusChip status={item.status} /></span>
          )}
        />
        <RecordList
          title={t("Salary advance history")}
          rows={advances.slice(0, 8)}
          emptyText={t("No advance requests yet.")}
          render={(item) => (
            <span className="ts-rec"><b>{formatMoney(item.amount)}</b><small>{t("Asked on {{date}}", { date: shortDate(item.request_date) })}</small><StatusChip status={item.status} /></span>
          )}
        />
        <RecordList
          title={t("Payroll history")}
          rows={payroll.slice(0, 8)}
          emptyText={t("Your payslips will appear here once payroll runs.")}
          render={(item) => (
            <span className="ts-rec"><b>{item.period}</b><small>{t("Net {{amount}}", { amount: formatMoney(item.net_salary) })}</small><StatusChip status={item.status} /></span>
          )}
        />
        <RecordList
          title={t("Attendance history")}
          rows={attendance.slice(0, 8)}
          emptyText={t("No attendance recorded for you yet.")}
          render={(item) => (
            <span className="ts-rec"><b>{shortDate(item.date)}</b><small>{new Date(`${String(item.date || "").slice(0, 10)}T00:00:00`).toLocaleDateString(undefined, { weekday: "long" })}</small><StatusChip status={item.status} /></span>
          )}
        />
      </section>

      {showMessages ? (
        <MessageInboxPanel
          title={t("Staff Messages")}
          messages={messageData?.inbox || []}
          recipientOptions={staffRecipientOptions}
          sessionScope={`${session?.school?.id || session?.school?.school_code || messageData?.school?.id || messageData?.school?.school_code || "school"}:${session?.user?.id || session?.user?.email || "user"}`}
          onComposeSubmit={handleStaffMessageSend}
          onMarkRead={handleStaffMessageRead}
          onDelete={handleStaffMessageDelete}
          onRefresh={loadMessages}
          canStartMeetings
        />
      ) : null}
    </section>
  );
}

function EditableStaffBioProfile({ session, open, onClose, onSaved, fallbackProfile = {}, title = "My profile", subtitle = "Update your biodata and CV." }) {
  const [staffSnapshot, setStaffSnapshot] = useState(null);
  const [profileForm, setProfileForm] = useState({
    phone: "",
    gender: "",
    date_of_birth: "",
    address: "",
    nationality: "",
    marital_status: "",
    email: "",
    emergency_contact_name: "",
    emergency_contact_phone: "",
    emergency_contact_relation: "",
    guarantor_name: "",
    guarantor_phone: "",
    guarantor_address: "",
    guarantor_relationship: "",
    profile_picture: null,
    cv: null,
    credentials: null,
    guarantor_form: null,
    signature: null,
  });
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [feedback, setFeedback] = useState("");
  const [error, setError] = useState("");
  const [signatureInputMode, setSignatureInputMode] = useState("upload");
  const [signaturePreview, setSignaturePreview] = useState("");

  const profile = staffSnapshot?.staff || fallbackProfile || {};
  const displayName = profile.name || profile.full_name || fallbackProfile.name || fallbackProfile.full_name || fallbackProfile.email || "Profile";
  const avatar = profile.profile_picture || fallbackProfile.profile_picture;
  const initials = userInitials({ full_name: displayName });

  useEffect(() => {
    if (!open || !session) return;
    setLoading(true);
    setFeedback("");
    setError("");
    requestJson(session, "GET", "/api/hr/me/")
      .then((result) => {
        setStaffSnapshot(result);
        const staff = result?.staff || {};
        setProfileForm((prev) => ({
          ...prev,
          phone: staff.phone || "",
          gender: staff.gender || "",
          date_of_birth: String(staff.date_of_birth || "").slice(0, 10),
          address: staff.address || "",
          nationality: staff.nationality || "",
          marital_status: staff.marital_status || "",
          email: staff.email || "",
          emergency_contact_name: staff.emergency_contact_name || "",
          emergency_contact_phone: staff.emergency_contact_phone || "",
          emergency_contact_relation: staff.emergency_contact_relation || "",
          guarantor_name: staff.guarantor_name || "",
          guarantor_phone: staff.guarantor_phone || "",
          guarantor_address: staff.guarantor_address || "",
          guarantor_relationship: staff.guarantor_relationship || "",
          profile_picture: null,
          cv: null,
          credentials: null,
          guarantor_form: null,
          signature: null,
        }));
        setSignaturePreview(staff.signature_url || "");
        setSignatureInputMode("upload");
      })
      .catch((loadError) => setError(loadError.message || "Could not load profile."))
      .finally(() => setLoading(false));
  }, [open, session]);

  if (!open) return null;

  const handleSubmit = async (event) => {
    event.preventDefault();
    setSaving(true);
    setFeedback("");
    setError("");
    const fileKeys = new Set(["cv", "profile_picture", "credentials", "guarantor_form", "signature"]);
    const formData = new FormData();
    Object.entries(profileForm).forEach(([key, value]) => {
      if (fileKeys.has(key)) {
        if (value) formData.append(key, value);
        return;
      }
      formData.append(key, value || "");
    });
    try {
      const result = await requestJson(session, "PATCH", "/api/hr/me/", formData);
      setStaffSnapshot((prev) => ({ ...(prev || {}), staff: result?.staff || prev?.staff }));
      setProfileForm((prev) => ({ ...prev, profile_picture: null, cv: null, credentials: null, guarantor_form: null, signature: null }));
      if (result?.staff?.signature_url) setSignaturePreview(result.staff.signature_url);
      setFeedback(result?.message || "Profile saved.");
      await onSaved?.();
    } catch (saveError) {
      setError(saveError.message || "Could not save profile.");
    } finally {
      setSaving(false);
    }
  };

  return (
    <section className="student-profile-modal teacher-profile-modal" role="dialog" aria-modal="true" aria-label={`${title} biodata`}>
      <article className="student-profile-card teacher-profile-card">
        <header className="student-profile-card-head">
          <div className="student-profile-photo">
            {avatar ? <img src={avatar} alt={`${displayName} profile`} /> : <span>{initials}</span>}
          </div>
          <div>
            <p className="topbar-kicker">{subtitle}</p>
            <h3>{displayName}</h3>
            <small>{profile.staff_code || profile.employee_id || fallbackProfile.employee_id || "Staff profile"}</small>
          </div>
          <button type="button" className="student-profile-close" onClick={onClose} aria-label="Close profile">
            x
          </button>
        </header>
        <form className="panel-form teacher-profile-edit-form" onSubmit={handleSubmit}>
          {loading ? <p className="panel-empty">Loading profile...</p> : null}
          <div className="panel-form-grid">
            <label className="panel-field">Phone<input value={profileForm.phone} onChange={(event) => setProfileForm((prev) => ({ ...prev, phone: event.target.value }))} /></label>
            <label className="panel-field">Gender<select value={profileForm.gender} onChange={(event) => setProfileForm((prev) => ({ ...prev, gender: event.target.value }))}><option value="">Select gender</option><option value="M">Male</option><option value="F">Female</option><option value="O">Other</option><option value="N">Prefer not to say</option></select></label>
            <label className="panel-field">Date of birth<DateOfBirthInput value={profileForm.date_of_birth} onChange={(value) => setProfileForm((prev) => ({ ...prev, date_of_birth: value }))} /></label>
            <label className="panel-field full">Address<textarea rows="2" value={profileForm.address} onChange={(event) => setProfileForm((prev) => ({ ...prev, address: event.target.value }))} /></label>
            <label className="panel-field">Email address<input type="email" value={profileForm.email} onChange={(event) => setProfileForm((prev) => ({ ...prev, email: event.target.value }))} /></label>
            <label className="panel-field">Nationality<input value={profileForm.nationality} onChange={(event) => setProfileForm((prev) => ({ ...prev, nationality: event.target.value }))} /></label>
            <label className="panel-field">Marital status<select value={profileForm.marital_status} onChange={(event) => setProfileForm((prev) => ({ ...prev, marital_status: event.target.value }))}><option value="">Select status</option><option value="single">Single</option><option value="married">Married</option><option value="divorced">Divorced</option><option value="widowed">Widowed</option><option value="separated">Separated</option></select></label>
            <label className="panel-field">Next of kin<input value={profileForm.emergency_contact_name} onChange={(event) => setProfileForm((prev) => ({ ...prev, emergency_contact_name: event.target.value }))} /></label>
            <label className="panel-field">Next of kin phone<input value={profileForm.emergency_contact_phone} onChange={(event) => setProfileForm((prev) => ({ ...prev, emergency_contact_phone: event.target.value }))} /></label>
            <label className="panel-field">Relationship<input value={profileForm.emergency_contact_relation} onChange={(event) => setProfileForm((prev) => ({ ...prev, emergency_contact_relation: event.target.value }))} /></label>
            <label className="panel-field">Guarantor's name<input value={profileForm.guarantor_name} onChange={(event) => setProfileForm((prev) => ({ ...prev, guarantor_name: event.target.value }))} /></label>
            <label className="panel-field">Guarantor's phone<input value={profileForm.guarantor_phone} onChange={(event) => setProfileForm((prev) => ({ ...prev, guarantor_phone: event.target.value }))} /></label>
            <label className="panel-field">Guarantor's relationship<input value={profileForm.guarantor_relationship} onChange={(event) => setProfileForm((prev) => ({ ...prev, guarantor_relationship: event.target.value }))} /></label>
            <label className="panel-field full">Guarantor's address<textarea rows="2" value={profileForm.guarantor_address} onChange={(event) => setProfileForm((prev) => ({ ...prev, guarantor_address: event.target.value }))} /></label>
            <label className="panel-field full">Profile picture<input type="file" accept="image/*" onChange={(event) => setProfileForm((prev) => ({ ...prev, profile_picture: event.target.files?.[0] || null }))} /></label>
            <label className="panel-field full">CV<input type="file" accept=".pdf,.doc,.docx,.png,.jpg,.jpeg" onChange={(event) => setProfileForm((prev) => ({ ...prev, cv: event.target.files?.[0] || null }))} /></label>
            <label className="panel-field full">Credentials (certificates/qualifications)<input type="file" accept=".pdf,.doc,.docx,.png,.jpg,.jpeg" onChange={(event) => setProfileForm((prev) => ({ ...prev, credentials: event.target.files?.[0] || null }))} /></label>
            <label className="panel-field full">Guarantor's form (completed/signed)<input type="file" accept=".pdf,.doc,.docx,.png,.jpg,.jpeg" onChange={(event) => setProfileForm((prev) => ({ ...prev, guarantor_form: event.target.files?.[0] || null }))} /></label>
            <div className="settings-logo-field full">
              <div className="settings-logo-preview settings-signature-preview">
                {signaturePreview ? <img src={signaturePreview} alt="Your signature" /> : <span>No signature</span>}
              </div>
              <div className="settings-signature-controls">
                <span className="panel-field-label">Signature</span>
                <div className="signature-mode-tabs">
                  <button type="button" className={signatureInputMode === "upload" ? "is-active" : ""} onClick={() => setSignatureInputMode("upload")}>
                    Upload Image
                  </button>
                  <button type="button" className={signatureInputMode === "draw" ? "is-active" : ""} onClick={() => setSignatureInputMode("draw")}>
                    Draw Signature
                  </button>
                </div>
                {signatureInputMode === "draw" ? (
                  <SignaturePad
                    onSave={(file) => {
                      setProfileForm((prev) => ({ ...prev, signature: file }));
                      setSignaturePreview(URL.createObjectURL(file));
                      setSignatureInputMode("upload");
                    }}
                  />
                ) : (
                  <label className="panel-field">
                    <input
                      type="file"
                      accept="image/*"
                      onChange={(event) => {
                        const file = event.target.files?.[0] || null;
                        setProfileForm((prev) => ({ ...prev, signature: file }));
                        if (file) setSignaturePreview(URL.createObjectURL(file));
                      }}
                    />
                    {profileForm.signature ? <span className="field-note">Selected: {profileForm.signature.name}</span> : null}
                  </label>
                )}
                <span className="field-note">Upload an image or draw your signature. It will appear on the Class Teacher's Signature line of report cards you compile.</span>
              </div>
            </div>
          </div>
          {profile.cv_url || profile.cv || profile.resume ? <p className="field-note">Current CV: <a href={profile.cv_url || profile.cv || profile.resume} target="_blank" rel="noreferrer">Open uploaded CV</a></p> : null}
          {profile.credentials_url ? <p className="field-note">Current credentials: <a href={profile.credentials_url} target="_blank" rel="noreferrer">Open uploaded credentials</a></p> : null}
          {profile.guarantor_form_url ? <p className="field-note">Current guarantor's form: <a href={profile.guarantor_form_url} target="_blank" rel="noreferrer">Open uploaded form</a></p> : null}
          {feedback ? <p className="form-feedback success">{feedback}</p> : null}
          {error ? <p className="form-feedback error">{error}</p> : null}
          <div className="panel-form-actions">
            <button type="button" className="table-action" onClick={onClose}>Close</button>
            <button type="submit" disabled={saving || loading}>{saving ? <><Spinner size={12} /> Saving...</> : "Save biodata"}</button>
          </div>
        </form>
      </article>
    </section>
  );
}

function TeacherDashboard({ session, data = {}, onCreatePrompt, onNotifyExam, isRefreshing, onNavigate, onTabChange, onRefresh }) {
  const { t } = useTranslation();
  const metrics = data.metrics || {};
  const exams = data.upcoming_assessments || [];
  const teacherProfile = data.profile || data.teacher || data.user || {};
  const teacherName = teacherProfile.name || teacherProfile.full_name || teacherProfile.email || "Teacher";
  const teacherAvatar = teacherProfile.profile_picture;
  const teacherInitials = userInitials({ full_name: teacherName });
  const planningItemLabel = isNonK12School(session, data) ? t("Course Outlines") : t("Lesson Plans");
  const [profileOpen, setProfileOpen] = useState(false);
  // Remember which URL failed (rather than a boolean) so uploading a new
  // picture gets a fresh attempt instead of staying stuck on initials.
  const [failedAvatarUrl, setFailedAvatarUrl] = useState("");
  const showAvatarImage = Boolean(teacherAvatar) && failedAvatarUrl !== teacherAvatar;
  const school = resolveSchoolBrand(data.school, session?.school, session);
  const schoolMotto = school.motto || school.tagline || "";
  const examResults =
    data.exam_results || data.results || data.recent_results || data.pending_submissions || [];
  const cbtResults = data.cbt_results || data.submitted_results || examResults || [];
  const cbtAverage = metrics.average_cbt_score ?? (
    cbtResults.length
      ? Math.round(cbtResults.reduce((sum, item) => sum + Number(item.percentage || 0), 0) / cbtResults.length)
      : 0
  );
  const subjectOptions = data.options?.subjects || [];
  const assignedSubjects = (() => {
    // Backends may return subjects as strings or arrays; normalize to an array of objects for rendering.
    if (Array.isArray(teacherProfile.subjects)) {
      return teacherProfile.subjects;
    }

    if (Array.isArray(teacherProfile.subjects_taught) && teacherProfile.subjects_taught.length) {
      const normalized = teacherProfile.subjects_taught.map((name) => (name || "").trim().toLowerCase()).filter(Boolean);
      const matched = subjectOptions.filter((subject) =>
        normalized.includes((subject.name || "").trim().toLowerCase())
      );
      if (matched.length) {
        return matched;
      }
      return normalized.map((name, index) => ({ id: `subject-${index}`, name }));
    }

    if (typeof teacherProfile.subjects === "string" && teacherProfile.subjects.trim()) {
      return teacherProfile.subjects
        .split(/[,;]/)
        .map((name, index) => ({ id: `subject-${index}`, name: name.trim() }))
        .filter((item) => item.name.length > 0);
    }

    return [];
  })();


  return (
    <section className="teacher-workspace">
      <EditableStaffBioProfile
        session={session}
        open={profileOpen}
        onClose={() => setProfileOpen(false)}
        onSaved={onRefresh}
        fallbackProfile={teacherProfile}
        title={t("Teacher profile")}
        subtitle={t("Editable biodata")}
      />

      <section className="screen-grid teacher-dashboard">
        <div className="screen-hero teacher-results-hero">
          <span className="teacher-results-hero-icon" aria-hidden="true">
            <LayoutDashboard size={22} strokeWidth={1.8} />
          </span>
          <div>
            <p className="topbar-kicker">{t("Welcome back")}, {teacherName}</p>
            <h2>{t("Teacher Dashboard")}</h2>
            <p>
              {teacherProfile.specialization || t("Teacher workspace")}
              {assignedSubjects.length ? ` · ${assignedSubjects.map((s) => s.name).join(", ")}` : ""}
              {schoolMotto ? ` · ${schoolMotto}` : ""}
            </p>
          </div>
          <button
            type="button"
            className="teacher-profile-button teacher-hero-profile-btn"
            onClick={() => setProfileOpen(true)}
            aria-label={t("Edit teacher profile")}
            title={t("Edit profile")}
          >
            {showAvatarImage ? (
              <img src={teacherAvatar} alt="" onError={() => setFailedAvatarUrl(teacherAvatar)} />
            ) : (
              <span>{teacherInitials}</span>
            )}
            <span className="teacher-profile-edit-indicator" aria-hidden="true">
              <Pencil strokeWidth={2.4} />
            </span>
          </button>
        </div>

        <OngoingMeetingsBanner meetings={data.ongoing_meetings || []} />

        <div className="metric-grid">
          {/* Every card opens the tab where its number comes from. */}
          <MetricCard
            label={t("Total Assessments")}
            value={metrics.total_assessments ?? 0}
            trend={`${metrics.published_assessments ?? 0} published`}
            icon="exam"
            tone="blue"
            onClick={() => onTabChange?.("past-exams")}
          />
          <MetricCard
            label={t("Upcoming")}
            value={metrics.upcoming_assessments ?? 0}
            trend={t("Scheduled ahead")}
            icon="calendar"
            tone="violet"
            onClick={() => onTabChange?.("past-exams")}
          />
          <MetricCard
            label={t("Pending Submissions")}
            value={metrics.pending_submissions ?? 0}
            trend={t("Awaiting grading")}
            icon="requests"
            tone="amber"
            onClick={() => onTabChange?.("theory-grading")}
          />
          <MetricCard
            label={t("CBT Results")}
            value={metrics.submitted_results ?? cbtResults.length}
            trend={`${cbtAverage}% average`}
            icon="results"
            tone="emerald"
            onClick={() => onTabChange?.("results")}
          />
          <MetricCard
            label={t("Pending Advances")}
            value={metrics.pending_advances ?? 0}
            trend={
              teacherProfile.salary_balance != null
                ? `Balance: ${NAIRA_SYMBOL}${Number(teacherProfile.salary_balance).toLocaleString()}`
                : t("Request via HR System")
            }
            icon="money"
            tone="rose"
            onClick={() => onTabChange?.("requests")}
          />
          {teacherProfile.advances_received != null && Number(teacherProfile.advances_received) > 0 ? (
            <MetricCard
              label={t("Advance Received")}
              value={`${NAIRA_SYMBOL}${Number(teacherProfile.advances_received).toLocaleString()}`}
              trend={
                teacherProfile.salary_balance != null
                  ? `Salary balance: ${NAIRA_SYMBOL}${Number(teacherProfile.salary_balance).toLocaleString()}`
                  : t("Approved by admin")
              }
              icon="money"
              tone="violet"
              onClick={() => onTabChange?.("requests")}
            />
          ) : null}
          {teacherProfile.monthly_salary != null && Number(teacherProfile.monthly_salary) > 0 ? (
            <MetricCard
              label={t("Monthly Salary")}
              value={`${NAIRA_SYMBOL}${Number(teacherProfile.monthly_salary).toLocaleString()}`}
              trend={t("Set by school admin")}
              icon="money"
              tone="emerald"
              onClick={() => onTabChange?.("requests")}
            />
          ) : null}
        </div>

        <article className="app-panel">
          <h3>{t("Subjects")}</h3>
          {assignedSubjects.length ? (
            <div className="pill-stack">
              {assignedSubjects.map((subject) => (
                <span key={subject.id} className="pill">
                  {subject.name} {subject.code ? ` -  ${subject.code}` : ""}
                </span>
              ))}
            </div>
          ) : (
            <p className="panel-empty">{t("No subjects provided yet.")}</p>
          )}
        </article>

        <article className="app-panel">
          <h3>{t("Quick Actions")}</h3>
          <p className="panel-sub">{t("Common teaching tasks and shortcuts")}</p>
          <div className="quick-actions-grid">
            <button
              className="quick-action-card"
              type="button"
              onClick={() => onTabChange?.("planning")}
            >
              <div className="quick-action-icon"><DashboardIcon name="planning" className="inline-icon" /></div>
              <div className="quick-action-content">
                <h4>{planningItemLabel}</h4>
                <p>{t("Open scheme of work and teacher notepad")}</p>
              </div>
            </button>
            <button
              className="quick-action-card"
              type="button"
              onClick={() => onTabChange?.("results")}
            >
              <div className="quick-action-icon"><DashboardIcon name="results" className="inline-icon" /></div>
              <div className="quick-action-content">
                <h4>{t("Grade & Rankings")}</h4>
                <p>{t("Submit marks and view class standings")}</p>
              </div>
            </button>
            <button
              className="quick-action-card"
              type="button"
              onClick={() => onTabChange?.("theory-grading")}
            >
              <div className="quick-action-icon"><DashboardIcon name="exam" className="inline-icon" /></div>
              <div className="quick-action-content">
                <h4>{t("Theory Grading")}</h4>
                <p>{t("Score written answers waiting for a grade")}</p>
              </div>
            </button>
            <button
              className="quick-action-card"
              type="button"
              onClick={() => onTabChange?.("requests")}
            >
              <div className="quick-action-icon"><DashboardIcon name="requests" className="inline-icon" /></div>
              <div className="quick-action-content">
                <h4>{t("Leave & Advances")}</h4>
                <p>{t("Send HR leave or salary advance requests")}</p>
              </div>
            </button>
          </div>
        </article>

        <div className="panel-grid">
          <article className="app-panel">
            <div className="teacher-panel-head">
              <h3>{t("Upcoming Exams")}</h3>
              <button type="button" className="teacher-panel-link" onClick={() => onTabChange?.("past-exams")}>
                {t("View all")}
              </button>
            </div>
            {exams.length === 0 ? (
              <p className="panel-empty">{t("No upcoming assessments.")}</p>
            ) : (
              <ul className="teacher-upcoming-list">
                {exams.map((exam) => (
                  <li key={exam.id} className="teacher-upcoming-item">
                    <div className="teacher-upcoming-main">
                      <strong>{exam.title || t("Untitled exam")}</strong>
                      {exam.class_name ? <span>{exam.class_name}</span> : null}
                    </div>
                    {exam.start_date ? <span className="teacher-upcoming-when">{formatDate(exam.start_date)}</span> : null}
                  </li>
                ))}
              </ul>
            )}
          </article>
        </div>
        {isRefreshing ? <p className="field-note">{t("Auto-refreshing...")}</p> : null}
      </section>
    </section>
  );
}

function TeacherSwipeAttendancePanel({ session, classOptions = [] }) {
  const { t } = useTranslation();
  const [classId, setClassId] = useState("");
  const [students, setStudents] = useState([]);
  const [history, setHistory] = useState([]);
  const [date, setDate] = useState(() => new Date().toISOString().slice(0, 10));
  const [rosterSearch, setRosterSearch] = useState("");
  const [feedback, setFeedback] = useState("");
  const [error, setError] = useState("");
  const [locationStatus, setLocationStatus] = useState("");
  const [savingStatus, setSavingStatus] = useState("");
  // Students already marked for the selected date (from the server, or just-saved locally)
  // are removed from the tap queue automatically — this also means a page reload never
  // "loses" progress: already-marked students simply won't reappear.
  const markedIds = useMemo(() => new Set(history.map((item) => item.student_id)), [history]);
  const pendingStudents = useMemo(
    () => students.filter((student) => !markedIds.has(student.student_id)),
    [students, markedIds]
  );
  const activeStudent = pendingStudents[0];
  const markedCount = students.length - pendingStudents.length;
  const selectedClass = classOptions.find((item) => String(item.id) === String(classId));
  const filteredRoster = useMemo(() => {
    const query = rosterSearch.trim().toLowerCase();
    if (!query) {
      return students;
    }
    return students.filter((student) =>
      [student.name, student.student_id, student.email, student.class_name]
        .filter(Boolean)
        .join(" ")
        .toLowerCase()
        .includes(query)
    );
  }, [rosterSearch, students]);

  useEffect(() => {
    if (!classId && classOptions.length) {
      setClassId(String(classOptions[0].id));
    }
  }, [classId, classOptions]);

  const loadStudents = useCallback(async () => {
    setError("");
    if (!classId) {
      setStudents([]);
      setHistory([]);
      return;
    }
    try {
      const params = new URLSearchParams({ class_id: classId, date });
      const result = await requestJson(session, "GET", `/api/app/attendance/class-students/?${params.toString()}`);
      setStudents(result.students || []);
      setHistory(result.attendance_records || []);
    } catch (loadError) {
      setError(loadError.message || t("Could not load class students."));
    }
  }, [classId, date, session, t]);

  useEffect(() => {
    if (session) {
      loadStudents();
    }
  }, [loadStudents, session]);

  const mark = async (statusValue) => {
    if (!activeStudent) return;
    setError("");
    setFeedback("");
    setLocationStatus(t("Saving attendance..."));
    setSavingStatus(statusValue);
    try {
      const result = await requestJson(session, "POST", "/api/app/attendance/teacher-mark/", {
        student_id: activeStudent.student_id,
        class_id: classId,
        status: statusValue,
        date,
      });
      setHistory((previous) => [
        result.attendance,
        ...previous.filter((item) => item.id !== result.attendance?.id && item.student_id !== result.attendance?.student_id),
      ]);
      setFeedback(result.message || t("Attendance saved."));
      setLocationStatus("");
    } catch (markError) {
      setError(markError.message || t("Could not save attendance."));
    } finally {
      setSavingStatus("");
    }
  };

  return (
    // .teacher-dashboard is what gives the hero (and panels) the same styling
    // as every other teacher tab; without it this hero rendered as a plain
    // white card next to the blue ones.
    <section className="screen-grid swipe-attendance-page teacher-dashboard">
      <div className="screen-hero teacher-results-hero">
        <span className="teacher-results-hero-icon" aria-hidden="true">
          <CalendarCheck size={22} strokeWidth={1.8} />
        </span>
        <div>
          <p className="topbar-kicker">{t("Tap Attendance")}</p>
          <h2>{t("Student Attendance")}</h2>
          <p>{t("Select an assigned class, then tap a status to save each student's attendance.")}</p>
        </div>
      </div>
      <article className="app-panel">
        <div className="panel-form-grid">
          <label className="panel-field">
            {t("Class")}
            <select value={classId} onChange={(event) => setClassId(event.target.value)}>
              <option value="">{t("Select assigned class")}</option>
              {classOptions.map((item) => <option key={item.id} value={item.id}>{item.label || item.name}</option>)}
            </select>
          </label>
          <label className="panel-field">
            {t("Date")}
            <input type="date" value={date} onChange={(event) => setDate(event.target.value)} />
          </label>
        </div>
      </article>

      <section className="panel-grid teacher-class-overview-grid">
        <article className="app-panel">
          <div className="panel-head">
            <h3>{t("Assigned classes")}</h3>
            <small>{classOptions.length} class{classOptions.length === 1 ? "" : "es"}</small>
          </div>
          {classOptions.length ? (
            <div className="teacher-class-chip-list">
              {classOptions.map((item) => (
                <button
                  key={item.id}
                  type="button"
                  className={String(item.id) === String(classId) ? "active" : ""}
                  onClick={() => setClassId(String(item.id))}
                >
                  {item.label || item.name}
                </button>
              ))}
            </div>
          ) : (
            <p className="panel-empty">{t("No class has been assigned to you yet.")}</p>
          )}
        </article>

        <article className="app-panel">
          <div className="panel-head">
            <h3>{t("Class roster")}</h3>
            <small>{selectedClass ? `${students.length} student${students.length === 1 ? "" : "s"} in ${selectedClass.label || selectedClass.name}` : t("Select a class")}</small>
          </div>
          <label className="panel-field roster-search-field">
            {t("Find student")}
            <input
              value={rosterSearch}
              onChange={(event) => setRosterSearch(event.target.value)}
              placeholder={t("Search name, ID, or email")}
              disabled={!students.length}
            />
          </label>
          {filteredRoster.length ? (
            <table className="data-table teacher-roster-table">
              <thead>
                <tr><th>{t("Student")}</th><th>{t("ID")}</th><th>{t("Email")}</th></tr>
              </thead>
              <tbody>
                {filteredRoster.map((student) => (
                  <tr key={student.id || student.student_id}>
                    <td>
                      <div className="table-row-person">
                        <Avatar name={student.name || "Student"} src={student.profile_picture || ""} size={30} />
                        <span>{student.name || t("Student")}<br /><small>{student.class_name || selectedClass?.label || t("Assigned class")}</small></span>
                      </div>
                    </td>
                    <td>{student.student_id}</td>
                    <td>{student.email || "-"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : (
            <p className="panel-empty">{classId ? (rosterSearch ? t("No students match your search.") : t("No students are in this class yet.")) : t("Select an assigned class to view students.")}</p>
          )}
        </article>
      </section>

      <section className="swipe-attendance-grid">
        <article className="swipe-student-card tap-attendance-card">
          {activeStudent ? (
            <>
              <span className="pill muted">{markedCount} / {students.length} marked</span>
              <div className="swipe-avatar">
                {activeStudent.profile_picture ? (
                  <img src={activeStudent.profile_picture} alt="" />
                ) : (
                  activeStudent.name?.slice(0, 2).toUpperCase()
                )}
              </div>
              <h3>{activeStudent.name}</h3>
              <p>{activeStudent.student_id} - {activeStudent.class_name}</p>
              <div className="swipe-actions">
                <button type="button" className="swipe-present" onClick={() => mark("present")} disabled={Boolean(savingStatus)}>{savingStatus === "present" ? <><Spinner size={12} /> {t("Saving...")}</> : t("Present")}</button>
                <button type="button" className="swipe-late" onClick={() => mark("late")} disabled={Boolean(savingStatus)}>{savingStatus === "late" ? <><Spinner size={12} /> {t("Saving...")}</> : t("Late")}</button>
                <button type="button" className="swipe-excused" onClick={() => mark("excused")} disabled={Boolean(savingStatus)}>{savingStatus === "excused" ? <><Spinner size={12} /> {t("Saving...")}</> : t("Excused")}</button>
                <button type="button" className="swipe-absent danger" onClick={() => mark("absent")} disabled={Boolean(savingStatus)}>{savingStatus === "absent" ? <><Spinner size={12} /> {t("Saving...")}</> : t("Absent")}</button>
              </div>
              <small>{t("Tap a status to save and move to the next student. Already-marked students won't reappear, even after a refresh.")}</small>
            </>
          ) : (
            <p className="panel-empty">{classId ? (students.length ? t("All students marked for this date.") : t("No students are in this class yet.")) : t("Select an assigned class to begin.")}</p>
          )}
          {locationStatus ? <p className="panel-empty">{locationStatus}</p> : null}
          {feedback ? <p className="form-feedback success">{feedback}</p> : null}
          {error ? <p className="form-feedback error">{error}</p> : null}
        </article>
        <article className="app-panel">
          <div className="panel-head"><h3>{t("Daily records")}</h3><small>{history.length} marked today</small></div>
          {history.length ? (
            <ul className="panel-list">
              {history.slice(0, 20).map((item) => <li key={item.id}>{item.student_name} - {item.class_name} - {item.date} - {t(item.status)}</li>)}
            </ul>
          ) : <p className="panel-empty">{t("Attendance records will appear after marking.")}</p>}
        </article>
      </section>
    </section>
  );
}

// Small dedicated helper - "Position" in the Rankings table needs an
// ordinal (1st/2nd/3rd/4th...), which nothing else in this codebase
// produces, and top-3 get a gold/silver/bronze badge matching the design
// reference rather than reusing the .pill-* status colors (those are
// semantically tied to payment/approval status, not rank).
function ordinalRank(n) {
  const rank = Number(n) || 0;
  const mod100 = rank % 100;
  if (mod100 >= 11 && mod100 <= 13) return `${rank}th`;
  switch (rank % 10) {
    case 1: return `${rank}st`;
    case 2: return `${rank}nd`;
    case 3: return `${rank}rd`;
    default: return `${rank}th`;
  }
}

function RankBadge({ rank }) {
  const tone = rank === 1 ? "gold" : rank === 2 ? "silver" : rank === 3 ? "bronze" : "plain";
  return <span className={`rank-badge rank-badge-${tone}`}>{ordinalRank(rank)}</span>;
}

export function TeacherResultsPanel({ session, school, subjects = [], classOptions = [], cbtResults = [], onSubmitScore, onLoadResults, onLoadClassStudents, onPushResults, audience = "teacher" }) {
  const isAdminAudience = audience === "admin";
  const documentTheme = resolveDocumentTheme(school, session?.school);
  const [reviewingAttempt, setReviewingAttempt] = useState(null);
  const [form, setForm] = useState({
    student_id: "",
    subject_id: subjects[0]?.id || "",
    term_id: "",
    max_score: 100,
    class_id: "",
    theory_score: "",
    cbt_score: "",
    assessment_score: "",
    assignment_score: "",
    attendance_score: "",
    other_score: "",
    remarks: "",
  });
  const [busy, setBusy] = useState(false);
  const [pushBusy, setPushBusy] = useState(false);
  const [error, setError] = useState("");
  const [feedback, setFeedback] = useState("");
  const [recent, setRecent] = useState([]);
  const [studentOptions, setStudentOptions] = useState([]);
  const [studentLoading, setStudentLoading] = useState(false);
  const [studentSearch, setStudentSearch] = useState("");
  const [resultsTab, setResultsTab] = useState("rankings");
  const [termOptions, setTermOptions] = useState([]);

  // Default the term picker to whichever term is active, else the most
  // recently started one - a teacher can still switch it before saving,
  // but a score should never go in untagged just because nobody touched
  // this field.
  useEffect(() => {
    if (form.term_id || !termOptions.length) return;
    const defaultTerm = termOptions.find((item) => item.is_active) || termOptions[0];
    if (defaultTerm) setForm((prev) => ({ ...prev, term_id: defaultTerm.id }));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [termOptions]);

  const [traitClassId, setTraitClassId] = useState("");
  const [traitStudentId, setTraitStudentId] = useState("");
  const [traitStudentOptions, setTraitStudentOptions] = useState([]);
  const [traitStudentsLoading, setTraitStudentsLoading] = useState(false);
  const [traitCatalog, setTraitCatalog] = useState({ affective: [], psychomotor: [] });
  const [traitSelected, setTraitSelected] = useState({ affective: {}, psychomotor: {} });
  const [traitTermName, setTraitTermName] = useState("");
  const [traitLoading, setTraitLoading] = useState(false);
  const [traitSaving, setTraitSaving] = useState(false);
  const [traitFeedback, setTraitFeedback] = useState("");
  const [traitError, setTraitError] = useState("");

  useEffect(() => {
    if (!traitClassId) {
      setTraitStudentOptions([]);
      setTraitStudentId("");
      return undefined;
    }
    let cancelled = false;
    setTraitStudentsLoading(true);
    (async () => {
      try {
        const result = await requestJson(
          session, "GET",
          `/api/app/attendance/class-students/?context=results&class_id=${encodeURIComponent(traitClassId)}`
        );
        if (!cancelled) setTraitStudentOptions(result?.students || []);
      } catch {
        if (!cancelled) setTraitStudentOptions([]);
      } finally {
        if (!cancelled) setTraitStudentsLoading(false);
      }
    })();
    return () => { cancelled = true; };
  }, [session, traitClassId]);

  useEffect(() => {
    if (!traitStudentId) {
      setTraitCatalog({ affective: [], psychomotor: [] });
      setTraitSelected({ affective: {}, psychomotor: {} });
      setTraitTermName("");
      return undefined;
    }
    let cancelled = false;
    setTraitLoading(true);
    setTraitError("");
    setTraitFeedback("");
    (async () => {
      try {
        const result = await requestJson(session, "GET", `/api/app/results/traits/?student_id=${encodeURIComponent(traitStudentId)}`);
        if (cancelled) return;
        setTraitCatalog(result?.catalog || { affective: [], psychomotor: [] });
        setTraitSelected(traitSelectionToMap(result?.selected));
        setTraitTermName(result?.term?.name || "");
      } catch (loadError) {
        if (!cancelled) setTraitError(loadError.message || "Could not load traits.");
      } finally {
        if (!cancelled) setTraitLoading(false);
      }
    })();
    return () => { cancelled = true; };
  }, [session, traitStudentId]);

  const toggleTrait = (category, name) => {
    setTraitSelected((prev) => {
      const current = { ...prev[category] };
      if (Object.prototype.hasOwnProperty.call(current, name)) {
        delete current[name];
      } else {
        current[name] = "";
      }
      return { ...prev, [category]: current };
    });
  };

  const setTraitRating = (category, name, rating) => {
    setTraitSelected((prev) => ({ ...prev, [category]: { ...prev[category], [name]: rating } }));
  };

  const handleSaveTraits = async () => {
    if (!traitStudentId) return;
    setTraitSaving(true);
    setTraitError("");
    setTraitFeedback("");
    try {
      await requestJson(session, "POST", "/api/app/results/traits/save/", {
        student_id: traitStudentId,
        affective: traitMapToEntries(traitSelected.affective),
        psychomotor: traitMapToEntries(traitSelected.psychomotor),
      });
      setTraitFeedback("Traits saved.");
    } catch (saveError) {
      setTraitError(saveError.message || "Could not save traits.");
    } finally {
      setTraitSaving(false);
    }
  };

  const subjectIdSet = useMemo(() => new Set(subjects.map((subject) => String(subject.id))), [subjects]);
  const subjectCbtResults = useMemo(
    () => cbtResults.filter((row) => !row.subject_id || subjectIdSet.has(String(row.subject_id))),
    [cbtResults, subjectIdSet]
  );

  useEffect(() => {
    if (!form.subject_id && subjects.length) {
      setForm((prev) => ({ ...prev, subject_id: subjects[0].id }));
    }
  }, [subjects, form.subject_id]);

  const [drafts, setDrafts] = useState([]);
  const [sendingId, setSendingId] = useState("");

  const refresh = useCallback(async () => {
    if (!onLoadResults) {
      return;
    }
    try {
      const snapshot = await onLoadResults();
      setRecent(snapshot?.leaderboard || []);
      // "Save score" always stores as a draft first (see submit_subject_score -
      // it never pushes by itself), and the only other way to send one is the
      // bulk "Send results to admin" button above, scoped to whatever class is
      // currently selected. A draft saved earlier (different class selected
      // since, or from a previous visit) had no way back to admin at all -
      // this surfaces every still-unsent draft with its own Send action.
      setDrafts((snapshot?.results || []).filter((row) => row.approval_status === "draft"));
      setTermOptions(snapshot?.options?.terms || []);
    } catch (loadError) {
      // No-op; teacher can still submit scores.
    }
  }, [onLoadResults]);

  const handleSendSingle = async (scoreId) => {
    if (!onPushResults || !scoreId) return;
    setSendingId(scoreId);
    setError("");
    setFeedback("");
    try {
      const result = await onPushResults({ score_id: scoreId });
      setFeedback(result?.message || (isAdminAudience ? "Sent for approval." : "Sent to admin."));
      refresh();
    } catch (sendError) {
      setError(sendError.message || "Could not send this result.");
    } finally {
      setSendingId("");
    }
  };

  useEffect(() => {
    refresh();
  }, [refresh]);

  useEffect(() => {
    let active = true;
    if (!onLoadClassStudents) {
      setStudentOptions([]);
      return () => {
        active = false;
      };
    }
    setStudentLoading(true);
    onLoadClassStudents(form.class_id, form.subject_id)
      .then((snapshot) => {
        if (active) setStudentOptions(snapshot?.students || []);
      })
      .catch(() => {
        if (active) setStudentOptions([]);
      })
      .finally(() => {
        if (active) setStudentLoading(false);
      });
    return () => {
      active = false;
    };
  }, [form.class_id, form.subject_id, onLoadClassStudents]);

  const filteredStudentOptions = useMemo(() => {
    const query = studentSearch.trim().toLowerCase();
    if (!query) {
      return studentOptions;
    }
    return studentOptions.filter((student) =>
      [student.student_id, student.name, student.email, student.class_name]
        .filter(Boolean)
        .join(" ")
        .toLowerCase()
        .includes(query)
    );
  }, [studentOptions, studentSearch]);

  const handleSubmit = async (event) => {
    event.preventDefault();
    if (!onSubmitScore) {
      return;
    }
    if (!form.student_id.trim()) {
      setError("Select a student before submitting.");
      return;
    }
    if (!form.subject_id) {
      setError("Select a subject.");
      return;
    }
    setBusy(true);
    setError("");
    setFeedback("");
    const payload = {
      student_id: form.student_id.trim(),
      subject_id: form.subject_id,
      max_score: Number(form.max_score || 100),
      theory_score: Number(form.theory_score || 0),
      cbt_score: Number(form.cbt_score || 0),
      assessment_score: Number(form.assessment_score || 0),
      assignment_score: Number(form.assignment_score || 0),
      attendance_score: Number(form.attendance_score || 0),
      other_score: Number(form.other_score || 0),
      remarks: form.remarks,
    };
    if (form.class_id) {
      payload.class_id = form.class_id;
    }
    if (form.term_id) {
      payload.term_id = form.term_id;
    }
    try {
      const result = await onSubmitScore(payload);
      setFeedback(result?.message || "Score recorded.");
      setForm((prev) => ({ ...prev, student_id: "", theory_score: "", cbt_score: "", assessment_score: "", assignment_score: "", attendance_score: "", other_score: "", remarks: "" }));
      refresh();
    } catch (actionError) {
      setError(actionError.message || "Could not submit score.");
    } finally {
      setBusy(false);
    }
  };

  const handlePushResults = async () => {
    setError("");
    setFeedback("");
    setPushBusy(true);
    try {
      const result = await onPushResults?.({ class_id: form.class_id, title: "Teacher compiled results" });
      setFeedback(result?.message || (isAdminAudience ? "Results submitted for approval." : "Results pushed to admin."));
      refresh();
    } catch (pushError) {
      setError(pushError.message || "Could not push results.");
    } finally {
      setPushBusy(false);
    }
  };

  const selectedClass = classOptions.find((item) => String(item.id) === String(form.class_id));
  const selectedSubject = subjects.find((subject) => String(subject.id) === String(form.subject_id));
  const scopeLabel = selectedClass ? (selectedClass.label || selectedClass.name) : selectedSubject?.name;
  const topRanked = recent[0];
  // Live running total so a teacher can see what they're about to submit
  // before pressing the button, instead of adding six numbers in their
  // head - directly answers "reduce the complexity, users don't know how
  // to operate it well".
  const scoreBreakdownKeys = ["theory_score", "cbt_score", "assessment_score", "assignment_score", "attendance_score", "other_score"];
  const scoreTotal = Math.round(scoreBreakdownKeys.reduce((sum, key) => sum + (Number(form[key]) || 0), 0) * 100) / 100;
  const maxScore = Number(form.max_score) > 0 ? Number(form.max_score) : 100;
  const selectedStudent = form.student_id ? studentOptions.find((student) => student.student_id === form.student_id) || { name: form.student_id, student_id: form.student_id } : null;

  return (
    <section className="screen-grid teacher-results">
      <PageHeader
        eyebrow="Assessment"
        title="Results & rankings"
        subtitle="Record each student's scores and see how your class is standing."
        icon={Trophy}
        tone="amber"
      />

      <div className="metric-grid teacher-results-stats">
        <MetricTile label="Students" value={studentOptions.length || "—"} note={scopeLabel ? `in ${scopeLabel}` : "Pick a subject to see them"} icon={Users} tone="emerald" />
        <MetricTile label="Subjects" value={subjects.length} note={isAdminAudience ? "in your school" : "assigned to you"} icon={BookOpen} tone="indigo" />
        <MetricTile label="CBT results" value={subjectCbtResults.length} note={isAdminAudience ? "school-wide" : "from your subjects"} icon={Monitor} tone="sky" />
        <MetricTile label="Top of the class" value={topRanked ? topRanked.student_name : "—"} note={topRanked ? `${topRanked.total_score} pts · ${ordinalRank(topRanked.rank)}` : "Awaiting results"} icon={Trophy} tone="amber" />
      </div>

      <div className="panel-grid teacher-results-grid">
        <article className="app-panel teacher-results-form-card">
          <div className="panel-head">
            <div>
              <h3>Record a score</h3>
              <small>{isAdminAudience ? "Every subject in your school is listed." : "Only the subjects you teach are listed."}</small>
            </div>
            <span className="pill">{pluralize(subjects.length || 0, "subject")}</span>
          </div>
          <form className="panel-form" onSubmit={handleSubmit}>
            <div className="ts-formstep">
              <p className="ts-formstep__label"><span>1</span> Who is it for?</p>
              <div className="panel-form-grid">
                <label className="panel-field compact-subject-field">
                  Subject
                  <select
                    className="compact-subject-select"
                    value={form.subject_id}
                    onChange={(event) => setForm((prev) => ({ ...prev, subject_id: event.target.value, student_id: "" }))}
                    disabled={subjects.length === 1}
                  >
                    {subjects.length === 0 ? <option value="">No subjects assigned</option> : null}
                    {subjects.map((subject) => (
                      <option key={subject.id} value={subject.id}>
                        {subject.name}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="panel-field">
                  Term
                  <select
                    value={form.term_id}
                    onChange={(event) => setForm((prev) => ({ ...prev, term_id: event.target.value }))}
                  >
                    {termOptions.length === 0 ? <option value="">No terms set up yet</option> : null}
                    {termOptions.map((item) => (
                      <option key={item.id} value={item.id}>
                        {item.name}{item.is_active ? " (active)" : ""}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="panel-field">
                  <span>Class <span className="ts-optional">(optional)</span></span>
                  <select
                    value={form.class_id}
                    onChange={(event) => setForm((prev) => ({ ...prev, class_id: event.target.value, student_id: "" }))}
                  >
                    <option value="">All my classes</option>
                    {classOptions.map((item) => (
                      <option key={item.id} value={item.id}>
                        {item.label || item.name}
                      </option>
                    ))}
                  </select>
                </label>
                <div className="panel-field full ts-student-field">
                  <span className="student-picker-label">Student</span>
                  {selectedStudent ? (
                    <div className="ts-picked">
                      <Avatar name={selectedStudent.name} src={selectedStudent.profile_picture || ""} size={42} />
                      <span className="ts-picked__text">
                        <strong>{selectedStudent.name}</strong>
                        <small>{[selectedStudent.student_id, selectedStudent.class_name].filter(Boolean).join(" · ")}</small>
                      </span>
                      <button type="button" className="table-action" onClick={() => { setForm((prev) => ({ ...prev, student_id: "" })); setStudentSearch(""); }}>Change</button>
                    </div>
                  ) : (
                    <div className="ts-picker">
                      <label className="ts-search">
                        <Search size={15} aria-hidden="true" />
                        <input
                          value={studentSearch}
                          onChange={(event) => setStudentSearch(event.target.value)}
                          placeholder={studentLoading ? "Loading students…" : "Search by name or student ID"}
                          disabled={studentLoading || studentOptions.length === 0}
                          aria-label="Search students"
                        />
                      </label>
                      {studentOptions.length === 0 && !studentLoading ? (
                        <p className="field-note">No students yet. Students appear once you teach the chosen subject.</p>
                      ) : (
                        <ul className="ts-picker__list" aria-label="Matching students">
                          {filteredStudentOptions.slice(0, 40).map((student) => (
                            <li key={student.id || student.student_id}>
                              <button type="button" onClick={() => { setForm((prev) => ({ ...prev, student_id: student.student_id })); setStudentSearch(""); }}>
                                <Avatar name={student.name} src={student.profile_picture || ""} size={30} />
                                <span><strong>{student.name}</strong><small>{[student.student_id, student.class_name].filter(Boolean).join(" · ")}</small></span>
                              </button>
                            </li>
                          ))}
                          {!studentLoading && filteredStudentOptions.length === 0 ? <li className="ts-picker__none">Nobody matches “{studentSearch}”.</li> : null}
                        </ul>
                      )}
                    </div>
                  )}
                </div>
              </div>
            </div>

            <div className="ts-formstep">
              <p className="ts-formstep__label"><span>2</span> The scores</p>
              <div className="ts-score-grid">
                <label className="panel-field ts-score-grid__max">
                  Maximum score
                  <input
                    type="number"
                    value={form.max_score}
                    onChange={(event) => setForm((prev) => ({ ...prev, max_score: event.target.value }))}
                    min="1"
                    step="0.01"
                  />
                </label>
                {[
                  ["theory_score", "Theory exam"],
                  ["cbt_score", "CBT exam"],
                  ["assessment_score", "Assessment"],
                  ["assignment_score", "Assignment"],
                  ["attendance_score", "Attendance"],
                  ["other_score", "Other CA"],
                ].map(([key, label]) => (
                  <label key={key} className="panel-field">
                    {label}
                    <input type="number" min="0" step="0.01" inputMode="decimal" placeholder="0" value={form[key]} onChange={(event) => setForm((prev) => ({ ...prev, [key]: event.target.value }))} />
                  </label>
                ))}
              </div>
              <div className={`ts-total${scoreTotal > maxScore ? " is-over" : ""}`} aria-live="polite">
                <div className="ts-total__row">
                  <span>Running total</span>
                  <strong>{scoreTotal} <small>/ {maxScore}</small></strong>
                </div>
                <div className="ts-total__bar"><i style={{ width: `${Math.min(100, (scoreTotal / maxScore) * 100)}%` }} /></div>
                {scoreTotal > maxScore ? <p>These add up to more than the maximum score.</p> : null}
              </div>
            </div>

            <div className="ts-formstep">
              <p className="ts-formstep__label"><span>3</span> Anything to add?</p>
              <label className="panel-field full">
                <span>Remarks <span className="ts-optional">(optional)</span></span>
                <FormattedTextarea value={form.remarks} onChange={(event) => setForm((prev) => ({ ...prev, remarks: event.target.value }))} />
              </label>
            </div>

            {error ? <p className="form-feedback error" role="alert">{error}</p> : null}
            {feedback ? <p className="form-feedback success" role="status">{feedback}</p> : null}
            <div className="panel-form-actions teacher-results-form-actions">
              <button
                type="button"
                className="table-action"
                onClick={handlePushResults}
                disabled={pushBusy}
                title={isAdminAudience ? "Move everything you've recorded into the approval queue above" : "Send everything you've recorded to the school admin"}
              >
                {pushBusy ? <><Spinner size={12} /> Sending…</> : isAdminAudience ? "Submit for approval" : "Send results to admin"}
              </button>
              <button type="submit" className="teacher-results-submit-btn" disabled={busy || subjects.length === 0}>
                {busy ? <><Spinner size={12} /> Saving…</> : "Save score"}
              </button>
            </div>
          </form>
        </article>

        <article className="app-panel teacher-results-rankings-card">
          <div className="panel-head">
            <div>
              <h3>Standings</h3>
              <small>How students rank on the scores you've recorded.</small>
            </div>
          </div>
          <div className="segmented-control teacher-results-tabs" role="group" aria-label="Standings view">
            <button type="button" className={resultsTab === "rankings" ? "active" : ""} aria-pressed={resultsTab === "rankings"} onClick={() => setResultsTab("rankings")}>
              Rankings
            </button>
            <button type="button" className={resultsTab === "cbt" ? "active" : ""} aria-pressed={resultsTab === "cbt"} onClick={() => setResultsTab("cbt")}>
              CBT results
            </button>
            <button type="button" className={resultsTab === "drafts" ? "active" : ""} aria-pressed={resultsTab === "drafts"} onClick={() => setResultsTab("drafts")}>
              Drafts{drafts.length ? ` (${drafts.length})` : ""}
            </button>
          </div>

          {resultsTab === "rankings" ? (
            recent.length ? (
              <>
                <div className={`ts-podium ts-podium--${Math.min(3, recent.length)}`}>
                  {[recent[1], recent[0], recent[2]].filter(Boolean).map((row) => (
                    <div key={row.student_id} className={`ts-podium__step is-${row.rank}`} data-tone={toneIndex(row.student_name)}>
                      <Avatar name={row.student_name} src={row.profile_picture || ""} size={row.rank === 1 ? 64 : 52} />
                      <RankBadge rank={row.rank} />
                      <strong>{row.student_name}</strong>
                      <span>{row.class_name || "—"}</span>
                      <b>{row.total_score}<small> pts</small></b>
                      <em>avg {row.average_score}</em>
                    </div>
                  ))}
                </div>
                {recent.length > 3 ? (
                  <div className="table-scroll">
                    <table className="data-table teacher-rankings-table">
                      <thead>
                        <tr><th>#</th><th>Student</th><th>Class</th><th>Total</th></tr>
                      </thead>
                      <tbody>
                        {recent.slice(3).map((row) => (
                          <tr key={row.student_id}>
                            <td><RankBadge rank={row.rank} /></td>
                            <td><strong className="theory-queue-name">{row.student_name}</strong></td>
                            <td>{row.class_name || "—"}</td>
                            <td>{row.total_score}<small>avg {row.average_score}</small></td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                ) : null}
              </>
            ) : (
              <EmptyState compact art="clipboard" title="No standings yet" message="Save a student's score and the rankings will build themselves here." />
            )
          ) : resultsTab === "drafts" ? (
            drafts.length ? (
              <div className="table-scroll">
                <table className="data-table teacher-drafts-table">
                  <thead>
                    <tr><th>Student</th><th>Subject</th><th>Score</th><th><span className="visually-hidden">Actions</span></th></tr>
                  </thead>
                  <tbody>
                    {drafts.map((row) => (
                      <tr key={row.id}>
                        <td><strong className="theory-queue-name">{row.student_name}</strong><small>{[row.student_id, row.class_name].filter(Boolean).join(" · ")}</small></td>
                        <td>{row.subject || "—"}</td>
                        <td><strong>{row.score}</strong><small>/ {row.max_score}</small></td>
                        <td className="table-action-cell">
                          <button
                            type="button"
                            className="table-action"
                            disabled={sendingId === row.id}
                            onClick={() => handleSendSingle(row.id)}
                          >
                            {sendingId === row.id ? <><Spinner size={12} /> Sending…</> : isAdminAudience ? "Submit for approval" : "Send to admin"}
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <EmptyState
                compact
                art="clipboard"
                title="Nothing waiting to send"
                message={isAdminAudience ? "Every score recorded so far is already in the approval queue." : "Every score you've saved has already been sent to admin."}
              />
            )
          ) : subjectCbtResults.length ? (
            <div className="table-scroll">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Student</th>
                    <th>Subject</th>
                    <th>Score</th>
                    <th><span className="visually-hidden">Actions</span></th>
                  </tr>
                </thead>
                <tbody>
                  {subjectCbtResults.slice(0, 30).map((row) => (
                    <tr key={row.attempt_id || row.id}>
                      <td><strong className="theory-queue-name">{row.student_name}</strong><small>{[row.student_id || row.student_email, row.class_name].filter(Boolean).join(" · ")}</small></td>
                      <td>{row.subject || "General"}</td>
                      <td><strong>{row.score ?? 0}</strong><small>out of {row.total_points ?? "—"}</small></td>
                      <td className="table-action-cell">
                        <button
                          type="button"
                          className="table-action"
                          onClick={() => setReviewingAttempt({ id: row.attempt_id || row.id, name: row.student_name })}
                        >
                          View script
                        </button>
                        <button
                          type="button"
                          className="table-action"
                          title="Copy this CBT score into the form"
                          onClick={() => {
                            setForm((prev) => ({
                              ...prev,
                              student_id: row.student_id || prev.student_id,
                              subject_id: row.subject_id || prev.subject_id,
                              class_id: row.class_id || prev.class_id,
                              cbt_score: String(row.score ?? ""),
                            }));
                            setStudentSearch("");
                          }}
                        >
                          Use score
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <EmptyState compact art="inbox" title="No CBT results yet" message="When students finish a CBT for one of your subjects, their scores show up here." />
          )}
        </article>
      </div>

      <article className="app-panel teacher-traits-card">
        <div className="panel-head">
          <div>
            <h3>Affective Traits &amp; Psychomotor Skills</h3>
            <small>Tick whichever traits apply to a student this term - they print on the report card. Add a figure or grade next to a ticked trait if you'd like one; it's optional.</small>
          </div>
        </div>
        <div className="panel-form-grid">
          <label className="panel-field">
            Class
            <select value={traitClassId} onChange={(event) => setTraitClassId(event.target.value)}>
              <option value="">Select a class</option>
              {classOptions.map((item) => (
                <option key={item.id} value={item.id}>{item.label || item.name}</option>
              ))}
            </select>
          </label>
          <label className="panel-field">
            Student
            <select value={traitStudentId} onChange={(event) => setTraitStudentId(event.target.value)} disabled={!traitClassId || traitStudentsLoading}>
              <option value="">
                {!traitClassId ? "Select a class first" : traitStudentsLoading ? "Loading students..." : "Select a student"}
              </option>
              {traitStudentOptions.map((student) => (
                <option key={student.id} value={student.student_id}>{student.name} ({student.student_id})</option>
              ))}
            </select>
          </label>
        </div>

        {traitStudentId ? (
          traitLoading ? (
            <p className="panel-empty">Loading traits...</p>
          ) : (
            <>
              {traitTermName ? (
                <p className="field-note">Term: {traitTermName}</p>
              ) : (
                <p className="form-feedback error">No term has been set up for your school - ask an admin to set one in School Settings first.</p>
              )}
              <div className="teacher-traits-grid">
                <div className="teacher-traits-col">
                  <h4>Affective Traits</h4>
                  {traitCatalog.affective.map((name) => {
                    const checked = Object.prototype.hasOwnProperty.call(traitSelected.affective, name);
                    return (
                      <label key={name} className="teacher-trait-row">
                        <input type="checkbox" checked={checked} onChange={() => toggleTrait("affective", name)} />
                        <span>{name}</span>
                        <input
                          type="text"
                          className="teacher-trait-rating-input"
                          value={traitSelected.affective[name] || ""}
                          onChange={(event) => setTraitRating("affective", name, event.target.value)}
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
                  {traitCatalog.psychomotor.map((name) => {
                    const checked = Object.prototype.hasOwnProperty.call(traitSelected.psychomotor, name);
                    return (
                      <label key={name} className="teacher-trait-row">
                        <input type="checkbox" checked={checked} onChange={() => toggleTrait("psychomotor", name)} />
                        <span>{name}</span>
                        <input
                          type="text"
                          className="teacher-trait-rating-input"
                          value={traitSelected.psychomotor[name] || ""}
                          onChange={(event) => setTraitRating("psychomotor", name, event.target.value)}
                          disabled={!checked}
                          placeholder="e.g. 5, A, Good"
                          maxLength={20}
                        />
                      </label>
                    );
                  })}
                </div>
              </div>
              {traitError ? <p className="form-feedback error">{traitError}</p> : null}
              {traitFeedback ? <p className="form-feedback success">{traitFeedback}</p> : null}
              <div className="panel-form-actions">
                <button type="button" onClick={handleSaveTraits} disabled={traitSaving || !traitTermName}>
                  {traitSaving ? <><Spinner size={12} /> Saving...</> : "Save traits"}
                </button>
              </div>
            </>
          )
        ) : null}
      </article>

      {reviewingAttempt ? (
        <ExamSubmissionModal
          session={session}
          attemptId={reviewingAttempt.id}
          studentName={reviewingAttempt.name}
          school={school}
          documentTheme={documentTheme}
          onClose={() => setReviewingAttempt(null)}
        />
      ) : null}
    </section>
  );
}

function TeacherWorkspace({
  session,
  data = {},
  onCreatePrompt,
  onNotifyExam,
  onMessageSend,
  onMarkMessageRead,
  onDeleteMessage,
  onCreateQuestion,
  onGradeSubmission,
  onClassMessageSend,
  onSubmitScore,
  onLoadResults,
  onLoadClassStudents,
  onPushResults,
  onCreateExam,
  onUpdateExam,
  isRefreshing,
  onRefresh,
  themePreference,
  onThemeChange,
  onNavigate,
  onSignOut,
}) {
  const { t } = useTranslation();
  const [activeTab, setActiveTabState] = useState(() => {
    try {
      return localStorage.getItem(TEACHER_TAB_STORAGE_KEY) || "overview";
    } catch {
      return "overview";
    }
  });
  const setActiveTab = useCallback((tab) => {
    setActiveTabState(tab);
    try {
      localStorage.setItem(TEACHER_TAB_STORAGE_KEY, tab);
    } catch {}
  }, []);
  const [navOpen, setNavOpen] = useState(false);
  const [profileOpen, setProfileOpen] = useState(false);
  const [editingExam, setEditingExam] = useState(null);
  const [loadingExamId, setLoadingExamId] = useState("");
  const [examEditError, setExamEditError] = useState("");
  const hasAttemptedDraftResumeRef = useRef(false);
  const inbox = data?.inbox || [];
  const unreadInbox = Number(data?.metrics?.unread_inbox ?? inbox.filter((item) => !item.is_read).length);
  const recipientContacts = data?.recipients || data?.admin_contacts || [];
  const classOptions = data?.options?.classes || data?.classes || [];
  const questionTemplates = data?.question_prompts || [];
  const pendingSubmissions = data?.pending_submissions || data?.submissions || [];
  const cbtResults = data?.cbt_results || data?.submitted_results || [];
  const subjectOptions = data?.options?.subjects || [];
  const taughtNames = (data?.profile?.subjects_taught || []).map((name) => (name || "").toLowerCase());
  const teacherSubjects =
    taughtNames.length === 0
      ? subjectOptions
      : subjectOptions.filter((subject) => taughtNames.includes(subject.name.toLowerCase()));
  const teacherProfile = data?.profile || data?.teacher || {};
  const teacherName = teacherProfile.name || session?.user?.full_name || session?.user?.email || "Teacher";
  const nonK12 = isNonK12School(session, data);
  // Grouped for the sidebar; the flat teacherTabs list below keeps the old
  // [key, label, icon] shape for everything that just needs the page set.
  const attendanceKey = nonK12 ? "attendance-info" : "attendance";
  const teacherNav = [
    {
      label: "Today",
      items: [
        { key: "overview", label: "Home", icon: LayoutDashboard, keywords: "dashboard overview today" },
        { key: "timetable", label: "Timetable", icon: CalendarClock, keywords: "schedule periods week classes" },
      ],
    },
    {
      label: "Classroom",
      items: [
        { key: attendanceKey, label: "Attendance", icon: CalendarCheck, keywords: "register present absent late scan qr student" },
        { key: "planning", label: nonK12 ? "Course outlines & notes" : "Lesson plans & notes", icon: BookOpen, keywords: "scheme of work notepad" },
        { key: "class-messages", label: "Messages", icon: MessageCircle, keywords: "inbox notifications parents students announce" },
      ],
    },
    {
      label: "Assessment",
      items: [
        { key: "exam-builder", label: "Exam builder", icon: FilePlus2, keywords: "create exam cbt questions test" },
        { key: "past-exams", label: "My exams", icon: FileCheck, keywords: "history published drafts edit" },
        { key: "quizzes", label: "Quick quizzes", icon: ClipboardList, keywords: "quiz question bank practice short test assessment" },
        { key: "theory-grading", label: "Theory grading", icon: FileSignature, keywords: "mark written answers queue score" },
        { key: "results", label: "Results & rankings", icon: Trophy, keywords: "scores grades positions cbt" },
      ],
    },
    {
      label: "Me",
      items: [{ key: "requests", label: "My HR", icon: Briefcase, keywords: "leave salary advance payslip letter hr" }],
    },
  ];
  const teacherTabs = teacherNav.flatMap((section) => section.items.map((item) => [item.key, item.label, item.icon]));
  const navBadges = {
    "class-messages": unreadInbox,
    "theory-grading": (data?.cbt_results || []).filter((row) => row?.needs_theory_grading).length,
  };

  const selectTeacherTab = useCallback(
    (key) => {
      if (key === "exam-builder") {
        setEditingExam(null);
        setExamEditError("");
      }
      setActiveTab(key);
      setNavOpen(false);
    },
    [setActiveTab]
  );

  const extraNav = useMemo(() => [], []);

  // "Do" entries in the Ctrl+K palette: verbs, where the pages list is nouns.
  const paletteActions = useMemo(
    () => [
      { id: "do-attendance", label: "Take attendance", hint: "Tap through today's class register", section: "Do", keywords: "mark register present absent", icon: CalendarCheck, run: () => selectTeacherTab(nonK12 ? "attendance-info" : "attendance") },
      { id: "do-exam", label: "Build a new exam", hint: "Start the exam builder", section: "Do", keywords: "create test cbt", icon: FilePlus2, run: () => selectTeacherTab("exam-builder") },
      { id: "do-mark", label: "Mark written answers", hint: "Open the theory marking queue", section: "Do", keywords: "grade score", icon: FileSignature, run: () => selectTeacherTab("theory-grading") },
      { id: "do-scores", label: "Enter scores", hint: "Record marks for a subject", section: "Do", keywords: "results grades", icon: Trophy, run: () => selectTeacherTab("results") },
      { id: "do-message", label: "Message a class", hint: "Send a note to students", section: "Do", keywords: "announce inbox", icon: MessageCircle, run: () => selectTeacherTab("class-messages") },
      { id: "do-leave", label: "Request leave", hint: "Leave and salary advances", section: "Do", keywords: "hr off absent advance", icon: Briefcase, run: () => selectTeacherTab("requests") },
    ],
    [nonK12, selectTeacherTab]
  );

  // Escape closes the phone drawer, matching a click on the overlay.
  useEffect(() => {
    if (!navOpen) return undefined;
    const closeOnEscape = (event) => {
      if (event.key === "Escape") setNavOpen(false);
    };
    document.addEventListener("keydown", closeOnEscape);
    return () => document.removeEventListener("keydown", closeOnEscape);
  }, [navOpen]);

  // The floating accent / AI / bell buttons live outside this component and
  // sit above the phone drawer, so CSS hides them while it is open (see
  // body.teacher-nav-open near the end of styles.css).
  useEffect(() => {
    document.body.classList.toggle("teacher-nav-open", navOpen);
    return () => document.body.classList.remove("teacher-nav-open");
  }, [navOpen]);

  // The sidebar list scrolls on short screens, so keep the current page's link
  // in view - otherwise picking e.g. "HR System" left its highlight hidden
  // below the fold.
  useEffect(() => {
    document
      .querySelector(".teacher-sidebar-nav button[aria-current='page']")
      ?.scrollIntoView?.({ block: "nearest" });
  }, [activeTab, navOpen]);

  useEffect(() => {
    if (!teacherTabs.some(([key]) => key === activeTab)) {
      setActiveTab("overview");
    }
    // Only re-validate when the available tab set changes (e.g. nonK12 toggles attendance/attendance-info).
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [nonK12]);

  const recipientOptions = useMemo(
    () =>
      filterRecipientsForRole(recipientContacts, session?.user)
        .filter((contact) => contact?.email)
        .map((contact) => ({
          value: contact.email,
          label: `${contact.name || contact.email} - ${contact.role || "Contact"}`,
        })),
    [recipientContacts, session?.user]
  );

  const handleCompose = useCallback(
    (recipientValue, subject, body, _selectedRecipient, attachments = [], meetLink = "") => {
      return onMessageSend(recipientValue, subject, body, attachments, meetLink);
    },
    [onMessageSend]
  );

  const handleEditExam = useCallback(
    async (examId) => {
      hasAttemptedDraftResumeRef.current = true;
      setLoadingExamId(examId);
      setExamEditError("");
      try {
        const result = await requestJson(session, "GET", `/api/app/exams/${examId}/`);
        setEditingExam(result.exam || null);
        setActiveTab("exam-builder");
        setNavOpen(false);
      } catch (loadError) {
        setExamEditError(loadError.message || "Could not open exam.");
      } finally {
        setLoadingExamId("");
      }
    },
    [session]
  );

  // Resumes whatever draft the teacher was last actively working on - the
  // fix for "refreshing the Exam Builder creates a duplicate exam": without
  // this, a fresh page load always starts editingExam at null, so the
  // builder (and its auto-save) has no idea a draft already exists
  // server-side and creates a second one. Runs once per mount, and only when
  // nothing more specific (an explicit "Continue Editing" click) got there first.
  useEffect(() => {
    if (activeTab !== "exam-builder" || editingExam || hasAttemptedDraftResumeRef.current) return;
    hasAttemptedDraftResumeRef.current = true;
    const userId = session?.user?.id;
    const pointerId = getLastActiveExamId(userId);
    if (!pointerId) return;
    (async () => {
      try {
        const result = await requestJson(session, "GET", `/api/app/exams/${pointerId}/`);
        const exam = result?.exam;
        // Only ever silently resume a still-in-progress draft - a since-
        // published exam isn't "the thing I was drafting" anymore.
        if (exam && !exam.is_published) {
          setEditingExam(exam);
        } else {
          clearLastActiveExamId(userId);
        }
      } catch {
        clearLastActiveExamId(userId);
      }
    })();
  }, [activeTab, editingExam, session]);

  const handleStartNewExam = useCallback(() => {
    clearLastActiveExamId(session?.user?.id);
    setEditingExam(null);
    setExamEditError("");
  }, [session]);

  const tabTitle = teacherTabs.find(([key]) => key === activeTab)?.[1] || "Home";
  const renderTeacherContent = () => {
    if (activeTab === "overview") {
      return (
        <TeacherHome session={session} data={data} isRefreshing={isRefreshing} nonK12={nonK12} onTabChange={selectTeacherTab} onEditProfile={() => setProfileOpen(true)} />
      );
    }
    if (activeTab === "exam-builder") {
      return (
        <TeacherExamBuilder
          // Forces a remount (resetting the builder's own state, including
          // its internal exam id) when switching between a specific draft
          // and a brand-new one - without this, the id would stay stuck on
          // the old exam after "+ New Exam" (its useState initializer only
          // runs once, not on prop changes).
          key={editingExam?.id || "new-exam"}
          session={session}
          classOptions={classOptions}
          subjectOptions={subjectOptions}
          teacherName={teacherName}
          initialExam={editingExam}
          onCreateExam={onCreateExam}
          onUpdateExam={onUpdateExam}
          onStartNewExam={handleStartNewExam}
          onBackToList={() => {
            setEditingExam(null);
            setActiveTab("past-exams");
          }}
        />
      );
    }
    if (activeTab === "past-exams") {
      return (
        <section className="screen-grid">
          <PageHeader
            eyebrow={t("Assessment")}
            title={t("My exams")}
            subtitle={t("Everything you've set: drafts, live exams and past ones. Open any of them to review or edit its setup.")}
            icon={FileCheck}
            tone="violet"
          />
          <TeacherPastExamsPanel
            session={session}
            onEditExam={handleEditExam}
            onCreateExam={() => selectTeacherTab("exam-builder")}
            loadingExamId={loadingExamId}
            editError={examEditError}
          />
        </section>
      );
    }
    if (activeTab === "attendance") {
      return <TeacherAttendance session={session} classOptions={classOptions} />;
    }
    if (activeTab === "attendance-info") {
      return <TeacherAttendanceInfo session={session} />;
    }
    if (activeTab === "planning") {
      return (
        <section className="screen-grid">
          <PageHeader
            eyebrow={t("Classroom")}
            title={nonK12 ? t("Course outlines & notes") : t("Lesson plans & notes")}
            subtitle={nonK12 ? t("Map out your courses week by week, and keep quick notes close by.") : t("Plan the weeks ahead and capture ideas before they slip away.")}
            icon={BookOpen}
            tone="sky"
          />
          <TeacherPlanningPanel session={session} onNavigate={onNavigate} />
        </section>
      );
    }
    if (activeTab === "timetable") {
      return <TeacherTimetable session={session} />;
    }
    if (activeTab === "class-messages") {
      return (
        <section className="screen-grid">
          <PageHeader
            eyebrow={t("Classroom")}
            title={t("Messages")}
            subtitle={t("Write to a whole class in one go, and keep up with everything your school has sent you.")}
            icon={MessageCircle}
            tone="rose"
          />
          <div className="workspace-inbox">
            <ClassMessageComposer classOptions={classOptions} onSend={onClassMessageSend} />
            <MessageInboxPanel
              title={t("Inbox")}
              messages={inbox}
              recipientOptions={recipientOptions}
              sessionScope={`${session?.school?.id || session?.school?.school_code || data?.school?.id || data?.school?.school_code || "school"}:${session?.user?.id || session?.user?.email || "user"}`}
              onComposeSubmit={handleCompose}
              onMarkRead={onMarkMessageRead}
              onDelete={onDeleteMessage}
              onRefresh={onRefresh}
              canStartMeetings
            />
          </div>
        </section>
      );
    }
    if (activeTab === "results") {
      return (
        <TeacherResultsPanel
          session={session}
          school={data?.school}
          subjects={teacherSubjects}
          classOptions={classOptions}
          cbtResults={cbtResults}
          onSubmitScore={onSubmitScore}
          onLoadResults={onLoadResults}
          onLoadClassStudents={onLoadClassStudents}
          onPushResults={onPushResults}
        />
      );
    }
    if (activeTab === "quizzes") {
      return (
        <section className="screen-grid">
          <PageHeader
            eyebrow={t("Assessment")}
            title={t("Quick quizzes")}
            subtitle={t("Short checks you can write in a few minutes, publish to your students and track.")}
            icon={ClipboardList}
            tone="rose"
          />
          <TeacherQuizPage session={session} onNavigate={onNavigate} embedded />
        </section>
      );
    }
    if (activeTab === "theory-grading") {
      return (
        <section className="screen-grid">
          <PageHeader
            eyebrow={t("Assessment")}
            title={t("Theory grading")}
            subtitle={t("Written answers waiting for a score. Open a script, mark it and move on to the next.")}
            icon={FileSignature}
            tone="amber"
          />
          <TheoryGradingPanel session={session} />
        </section>
      );
    }
    if (activeTab === "requests") {
      return (
        <section className="screen-grid">
          <PageHeader
            eyebrow={t("Me")}
            title={t("My HR")}
            subtitle={t("Ask for leave or a salary advance, and keep track of your pay and attendance.")}
            icon={Briefcase}
            tone="emerald"
          />
          <StaffSelfServicePanel session={session} showAttendance={false} showMessages={false} onRefresh={null} onNavigate={onNavigate} />
        </section>
      );
    }
    return null;
  };

  return (
    <>
      <TeacherShell
        session={session}
        schoolName={data?.school?.name || session?.school?.name || "SchoolDom"}
        teacherName={teacherName}
        teacherRole={teacherProfile.specialization && !/^not specified$/i.test(String(teacherProfile.specialization).trim()) ? teacherProfile.specialization : "Teacher"}
        avatarUrl={teacherProfile.profile_picture || ""}
        sections={teacherNav}
        extraNav={extraNav}
        badges={navBadges}
        activeTab={activeTab}
        onSelectTab={selectTeacherTab}
        tabTitle={tabTitle}
        navOpen={navOpen}
        onToggleNav={() => setNavOpen((current) => !current)}
        onCloseNav={() => setNavOpen(false)}
        themePreference={themePreference}
        onThemeChange={onThemeChange}
        onSignOut={onSignOut}
        onOpenProfile={() => setProfileOpen(true)}
        paletteActions={paletteActions}
      >
        {renderTeacherContent()}
      </TeacherShell>
      <EditableStaffBioProfile
        session={session}
        open={profileOpen}
        onClose={() => setProfileOpen(false)}
        onSaved={onRefresh}
        fallbackProfile={teacherProfile}
        title="My profile"
        subtitle="Keep your details up to date"
      />
    </>
  );
}

const ADMIN_NOTIFICATION_FILTERS = ["All", "Students", "Teachers", "Finance", "Exams", "Security", "System"];

function formatNotificationTime(value) {
  const date = value ? new Date(value) : new Date();
  if (Number.isNaN(date.getTime())) {
    return { date: "Today", time: "Now" };
  }
  return {
    date: date.toLocaleDateString([], { month: "short", day: "numeric", year: "numeric" }),
    time: date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
  };
}

function mapMessageNotification(item) {
  const body = `${item.subject || ""} ${item.body || ""} ${item.title || ""} ${item.message || ""}`.toLowerCase();
  let category = "System";
  let tone = "info";
  let priority = "Medium";
  let module = "Messages";

  if (body.includes("payment") || body.includes("fee") || body.includes("wallet")) {
    category = "Finance";
    module = "Payments";
  } else if (body.includes("exam") || body.includes("result") || body.includes("quiz") || body.includes("cbt")) {
    category = "Exams";
    module = "Exams";
  } else if (body.includes("teacher") || body.includes("staff")) {
    category = "Teachers";
    module = "Teacher Actions";
  } else if (body.includes("student") || body.includes("assignment") || body.includes("profile")) {
    category = "Students";
    module = "Student Activity";
  } else if (body.includes("login") || body.includes("password") || body.includes("security")) {
    category = "Security";
    module = "Security";
    tone = "warning";
    priority = "High";
  }

  return {
    id: `message-${item.id}`,
    sourceId: item.id,
    category,
    module,
    user: item.from || item.from_name || "SchoolDom",
    role: item.from_role || "User",
    action: item.subject || item.body || item.title || item.message || "New platform message received.",
    status: item.is_read ? "Read" : "Unread",
    priority,
    tone,
    createdAt: item.created_at || item.sent_at || new Date().toISOString(),
    isRead: Boolean(item.is_read),
  };
}

function AdminNotificationsCenter({ session, data = {}, activityRecords = [], loading, error, onRetry, onMarkRead, onMarkActivityRead, isPopup = false, onClose }) {
  const notifications = data?.notifications || [];
  const inbox = data?.inbox || data?.messages || [];
  const announcements = data?.announcements || [];
  const messageItems = useMemo(
    () => [
      ...notifications.filter(Boolean).map((item) => ({ ...mapMessageNotification(item), source: "notification" })),
      ...inbox.filter(Boolean).map((item) => ({ ...mapMessageNotification(item), source: "message" })),
      ...announcements.filter(Boolean).map((item) => ({
        id: `announcement-${item.id}`,
        sourceId: item.id,
        source: "announcement",
        category: "System",
        module: "Broadcast",
        user: "SchoolDom",
        role: "Announcement",
        action: item.title || item.message || "Broadcast announcement.",
        status: "Published",
        priority: item.priority || "Normal",
        tone: item.priority === "urgent" || item.priority === "high" ? "warning" : "info",
        createdAt: item.published_at || item.created_at || new Date().toISOString(),
        isRead: true,
      })),
    ],
    [notifications, inbox, announcements]
  );
  const [filter, setFilter] = useState("All");
  const [searchTerm, setSearchTerm] = useState("");
  const [readIds, setReadIds] = useState(() => new Set());
  const [soundEnabled, setSoundEnabled] = useState(false);
  const [busyId, setBusyId] = useState("");

  const playNotificationTone = useCallback(() => {
    if (!soundEnabled || typeof window === "undefined") return;
    const AudioContext = window.AudioContext || window.webkitAudioContext;
    if (!AudioContext) return;
    const context = new AudioContext();
    const oscillator = context.createOscillator();
    const gain = context.createGain();
    oscillator.type = "sine";
    oscillator.frequency.value = 720;
    gain.gain.setValueAtTime(0.0001, context.currentTime);
    gain.gain.exponentialRampToValueAtTime(0.08, context.currentTime + 0.02);
    gain.gain.exponentialRampToValueAtTime(0.0001, context.currentTime + 0.18);
    oscillator.connect(gain);
    gain.connect(context.destination);
    oscillator.start();
    oscillator.stop(context.currentTime + 0.2);
  }, [soundEnabled]);

  useEffect(() => {
    playNotificationTone();
  }, [activityRecords, data, playNotificationTone]);

  const allItems = useMemo(() => {
    const merged = [...activityRecords, ...messageItems];
    return merged
      .map((item) => ({ ...item, isRead: readIds.has(item.id) || Boolean(item.isRead) }))
      .sort((a, b) => new Date(b.createdAt || 0) - new Date(a.createdAt || 0));
  }, [activityRecords, messageItems, readIds]);

  const filteredItems = useMemo(() => {
    const query = searchTerm.trim().toLowerCase();
    return allItems.filter((item) => {
      const matchesFilter = filter === "All" || item.category === filter;
      const haystack = `${item.user} ${item.role} ${item.action} ${item.module} ${item.status} ${item.priority}`.toLowerCase();
      return matchesFilter && (!query || haystack.includes(query));
    });
  }, [allItems, filter, searchTerm]);

  const unreadCount = allItems.filter((item) => !item.isRead).length;
  const markRead = async (item) => {
    setBusyId(item.id);
    setReadIds((prev) => {
      const next = new Set(prev);
      next.add(item.id);
      return next;
    });
    try {
      if (item.source === "message" && item.sourceId && onMarkRead && !item.isRead) {
        await onMarkRead(item.sourceId, { refresh: false });
      }
      if (item.source === "notification" && item.sourceId && !item.isRead) {
        await requestJson(session, "POST", `/api/app/notifications/${item.sourceId}/read/`);
      }
      if (item.source === "admin-activity") {
        onMarkActivityRead?.(item.id);
      }
      onRetry?.();
    } finally {
      setBusyId("");
    }
  };

  const markVisibleRead = async () => {
    const unreadItems = allItems.filter((item) => !item.isRead);
    if (!unreadItems.length) return;
    setBusyId("__all__");
    try {
      const unreadMessages = unreadItems.filter((item) => item.source === "message" && item.sourceId && onMarkRead);
      const unreadNotifications = unreadItems.filter((item) => item.source === "notification" && item.sourceId);
      await Promise.all([
        ...unreadMessages.map((item) => onMarkRead(item.sourceId, { refresh: false }).catch(() => null)),
        ...unreadNotifications.map((item) => requestJson(session, "POST", `/api/app/notifications/${item.sourceId}/read/`).catch(() => null)),
      ]);
      setReadIds((prev) => {
        const next = new Set(prev);
        unreadItems.forEach((item) => next.add(item.id));
        return next;
      });
      unreadItems.filter((item) => item.source === "admin-activity").forEach((item) => onMarkActivityRead?.(item.id));
      onRetry?.();
    } finally {
      setBusyId("");
    }
  };

  return (
    <section className={`screen-grid admin-notification-center ${isPopup ? "notification-popup-center" : ""}`}>
      <ScreenState loading={loading} error={error} onRetry={onRetry} />
      <header className="notification-center-hero">
        <div>
          <p className="topbar-kicker">Real-time activity monitor</p>
          <h2>{isPopup ? "Notifications" : "Admin Notifications Center"}</h2>
          <p>Live operational log for registrations, exams, payments, classroom updates, security events, settings, attendance, and system health.</p>
        </div>
        {isPopup ? (
          <button type="button" className="notification-close-button" onClick={onClose}>
            Close
          </button>
        ) : null}
      </header>

      <div className="notification-layout">
        <section className="app-panel notification-feed-panel">
          <div className="notification-toolbar">
            <div className="notification-search">
              <FilterIcon className="inline-icon" />
              <input value={searchTerm} onChange={(event) => setSearchTerm(event.target.value)} placeholder="Search user, action, module, status..." />
            </div>
            <button type="button" className="table-action notification-mark-all" disabled={unreadCount === 0 || busyId === "__all__"} onClick={markVisibleRead}>
              {busyId === "__all__" ? <><Spinner size={12} /> Clearing...</> : "Mark all as read"}
            </button>
          </div>

          <div className="notification-card-list">
            {filteredItems.length === 0 ? (
              <p className="panel-empty">No notifications match this view.</p>
            ) : (
              filteredItems.map((item) => {
                const time = formatNotificationTime(item.createdAt);
                return (
                  <article key={item.id} className={`admin-notification-card tone-${item.tone} ${item.isRead ? "is-read" : "is-unread"}`}>
                    <div className="notification-card-marker" />
                    <div className="notification-card-body">
                      <div className="notification-card-topline">
                        <div>
                          <h3>{item.user}</h3>
                          <p>{item.role} - {item.module}</p>
                        </div>
                        <div className="notification-badge-row">
                          <span className={`notification-status status-${item.tone}`}>{item.status}</span>
                          <span className={`notification-priority priority-${String(item.priority).toLowerCase()}`}>{item.priority}</span>
                        </div>
                      </div>
                      <p className="notification-action">{item.action}</p>
                      <div className="notification-card-footer">
                        <span>{time.date}</span>
                        <span>{time.time}</span>
                        <span>{item.category}</span>
                      </div>
                    </div>
                    <button type="button" className="table-action" disabled={item.isRead || busyId === item.id} onClick={() => markRead(item)}>
                      {item.isRead ? "Read" : busyId === item.id ? <><Spinner size={12} /> Saving...</> : "Mark read"}
                    </button>
                  </article>
                );
              })
            )}
          </div>
        </section>

      </div>
    </section>
  );
}

const ADMIN_ROUTE_ICONS = {
  "/dashboard": LayoutDashboard,
  "/performance-heatmap": TrendingUp,
  "/finance": DollarSign,
  "/expenses": Receipt,
  "/sms-wallet": MessageCircle,
  "/attendance": CalendarCheck,
  "/hr/activity": Briefcase,
  "/payroll": Wallet,
  "/hr-self-service": UserCheck,
  "/students": GraduationCap,
  "/parents": Users,
  "/id-cards": CreditCard,
  "/documents": FileText,
  "/document-customization": Palette,
  "/inventory": Package,
  "/alumni": Archive,
  "/people-group": Users,
  "/teachers": BookOpen,
  "/non-teaching-staff": Briefcase,
  "/classes": School,
  "/academics-group": School,
  "/attendance-analytics-group": PieChart,
  "/attendance-analytics": PieChart,
  "/attendance-analytics/daily": CalendarCheck,
  "/attendance-analytics/term": TrendingUp,
  "/exams": FileCheck,
  "/timetables": CalendarClock,
  "/results": BarChart2,
  "/database-import": Upload,
  "/messages": MessageSquare,
  "/loan-application": Banknote,
  "/settings": Settings,
  "/license": KeyRound,
  "/finance-group": DollarSign,
  "/admin-group": CreditCard,
  "/compliance": ShieldCheck,
  "/service-agreement": FileSignature,
  "/legal-group": ShieldCheck,
};

const ADMIN_NAV_SECTIONS = [
  { label: "Overview", paths: ["/dashboard", "/performance-heatmap"] },
  { label: "People", paths: ["/people-group"] },
  { label: "Academics", paths: ["/academics-group"] },
  { label: "Attendance Analytics", paths: ["/attendance-analytics-group"] },
  { label: "Finance & HR", paths: ["/finance-group"] },
  { label: "Administration", paths: ["/admin-group", "/legal-group"] },
];

const ACCOUNTANT_NAV_SECTIONS = [
  { label: "Overview", paths: ["/performance-heatmap"] },
  { label: "People", paths: ["/students"] },
  { label: "Finance & HR", paths: ["/finance", "/expenses", "/sms-wallet", "/hr-self-service"] },
  { label: "Administration", paths: ["/messages", "/settings"] },
];

function AdminShell({ session, currentPath, onNavigate, onSignOut, themePreference, onThemeChange, onSessionUpdate }) {
  const { t } = useTranslation();
  const isAccountant = session?.user?.role === "accountant";
  const visibleRoutes = isAccountant ? ACCOUNTANT_ROUTES : ADMIN_ROUTES;
  const visibleRouteSet = useMemo(
    () =>
      new Set([
        ...visibleRoutes.map((item) => item.path),
        ...visibleRoutes.filter((item) => item.children).flatMap((item) => item.children.map((child) => child.path)),
      ]),
    [visibleRoutes]
  );
  const activePath = visibleRouteSet.has(currentPath) ? currentPath : visibleRoutes[0]?.path || "/dashboard";
  const [screenData, setScreenData] = useState({});
  const [screenLoading, setScreenLoading] = useState({});
  const [screenError, setScreenError] = useState({});
  // Finance's "Account Statement" lookup result - lifted here (rather than
  // local state inside AdminFinanceScreen) because that screen is lazy-loaded
  // and fully unmounts whenever the admin navigates to another section, which
  // was silently wiping a statement they'd just looked up the moment they
  // clicked away and back.
  const [financeStatementState, setFinanceStatementState] = useState({
    query: "", picked: null, range: { from: "", to: "" }, data: null, error: "",
  });
  const handleFinanceStatementStateChange = useCallback((updates) => {
    setFinanceStatementState((current) => ({ ...current, ...updates }));
  }, []);
  // Students directory: the class picked in its filter, and the newest request
  // that may write the list. The screen is refreshed every few seconds and after
  // every edit, so every reload must re-apply the filter and an older, slower
  // response must never overwrite a newer one.
  const [studentClassFilter, setStudentClassFilter] = useState("");
  const studentClassFilterRef = useRef("");
  // Search is server-side (the whole tenant, not just the loaded page - see
  // students_snapshot's ?q=), so it needs the same "re-apply on every reload"
  // treatment as the class filter above.
  const [studentSearchTerm, setStudentSearchTerm] = useState("");
  const studentSearchRef = useRef("");
  const studentsRequestRef = useRef(0);
  const studentsLoadingMoreRef = useRef(false);
  const [adminActivityRecords, setAdminActivityRecords] = useState(() => readAdminActivityLog(session));
  const [countriesList, setCountriesList] = useState([]);
  const [navOpen, setNavOpen] = useState(false);
  const [notificationsOpen, setNotificationsOpen] = useState(false);
  // Set when the phone-verification banner's "Add phone number" button
  // navigates to /settings, so AdminSettingsScreen knows to scroll to and
  // pulse the phone field - cleared once it's done that (see
  // onHighlightConsumed below), not on every settings visit.
  const [settingsHighlight, setSettingsHighlight] = useState("");
  const [helpOpen, setHelpOpen] = useState(false);
  const [helpTickets, setHelpTickets] = useState(null);
  const [helpTicketsLoading, setHelpTicketsLoading] = useState(false);
  const [dropdownOpen, setDropdownOpen] = useState(null);
  const messagesPollRef = useRef(null);
  const adminPollRef = useRef(null);
  const MESSAGES_POLL_MS = 20000;
  const ADMIN_ACTIVE_POLL_MS = 5000;
  const isSchoolGateSchool = isSchoolGateOnly(session);
  const [schoolGateBilling, setSchoolGateBilling] = useState(null);

  useEffect(() => {
    if (!isSchoolGateSchool) return undefined;
    let cancelled = false;
    const loadBilling = () => {
      requestJson(session, "GET", "/api/finance/schoolgate/billing-summary/")
        .then((result) => {
          if (!cancelled) setSchoolGateBilling(result);
        })
        .catch(() => {});
    };
    loadBilling();
    const intervalId = window.setInterval(loadBilling, 15000);
    return () => {
      cancelled = true;
      window.clearInterval(intervalId);
    };
  }, [isSchoolGateSchool, session]);

  const handleSchoolGateActivate = useCallback(async () => {
    const result = await requestJson(session, "POST", "/api/finance/schoolgate/activate/", {});
    const nextSession = {
      ...session,
      school: { ...(session?.school || {}), product: "full", schoolgate_plan: null },
    };
    writeStoredSession(nextSession);
    onSessionUpdate?.(nextSession);
    return result;
  }, [onSessionUpdate, session]);

  useEffect(() => {
    if (currentPath !== activePath) {
      onNavigate(activePath, { replace: true });
    }
  }, [activePath, currentPath, onNavigate]);

  useEffect(() => {
    setAdminActivityRecords(readAdminActivityLog(session));
  }, [session]);

  useEffect(() => {
    if (!helpOpen) {
      return;
    }
    let cancelled = false;
    setHelpTicketsLoading(true);
    requestJson(session, "GET", "/api/app/support-tickets/")
      .then((result) => {
        if (!cancelled) {
          setHelpTickets(result?.tickets || []);
        }
      })
      .catch(() => {
        if (!cancelled) {
          setHelpTickets((current) => current || []);
        }
      })
      .finally(() => {
        if (!cancelled) {
          setHelpTicketsLoading(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [helpOpen, session]);

  const loadScreen = useCallback(
    async (path, force = false, silent = false, query = "") => {
      const endpoint = ADMIN_ENDPOINTS[path];
      if (!endpoint) {
        return;
      }

      if (!force && screenData[path]) {
        return;
      }

      let requestQuery = query;
      let requestId = 0;
      if (path === "/students") {
        // Don't let a background refresh race a "View more" that is still loading.
        if (silent && studentsLoadingMoreRef.current) {
          return;
        }
        requestId = ++studentsRequestRef.current;
        if (!requestQuery) {
          const params = new URLSearchParams();
          if (studentClassFilterRef.current) {
            params.set("class_id", studentClassFilterRef.current);
          }
          if (studentSearchRef.current) {
            params.set("q", studentSearchRef.current);
          }
          // Keep the pages the admin already opened with "View more".
          const loaded = screenData[path]?.students?.length || 0;
          if (loaded > STUDENT_DIRECTORY_PAGE_SIZE) {
            params.set("limit", String(loaded));
          }
          requestQuery = params.toString() ? `?${params.toString()}` : "";
        }
      }
      const isSuperseded = () => path === "/students" && requestId !== studentsRequestRef.current;

      if (!silent || !screenData[path]) {
        setScreenLoading((prev) => ({ ...prev, [path]: true }));
      }
      setScreenError((prev) => ({ ...prev, [path]: "" }));
      try {
        let data = await requestJson(session, "GET", `${endpoint}${requestQuery}`);
        // /api/app/exams/ already includes submitted_results and auto_submitted_exams.
        if (path === "/finance") {
          try {
            const hrData = await requestJson(session, "GET", "/api/hr/overview/");
            data = {
              ...data,
              hr_snapshot: hrData,
            };
          } catch (hrError) {
            data = {
              ...data,
              hr_snapshot: { staff: [] },
            };
          }
        }
        if (isSuperseded()) {
          return;
        }
        setScreenData((prev) => {
          // query is only set for an EXPLICIT filter/search change (see
          // buildStudentsQuery) - any other /students load here is an
          // implicit refresh (background poll, or the data-mutation
          // listener's "refresh every loaded screen" sweep, which fires on
          // literally any unrelated POST/PUT/PATCH/DELETE finishing
          // anywhere in the app). Those can race a "View more" append that
          // reads a larger `loaded` count than this fetch's own stale
          // snapshot did, returning fewer students - never let an implicit
          // refresh shrink a list the admin already expanded.
          if (path === "/students" && !query) {
            const existingCount = prev[path]?.students?.length || 0;
            const incomingCount = data?.students?.length || 0;
            if (incomingCount < existingCount) {
              return { ...prev, [path]: { ...data, students: prev[path].students } };
            }
          }
          return { ...prev, [path]: data };
        });
      } catch (requestError) {
        if (!isSuperseded()) {
          setScreenError((prev) => ({ ...prev, [path]: requestError.message || "Could not load data." }));
        }
      } finally {
        if (!isSuperseded()) {
          setScreenLoading((prev) => ({ ...prev, [path]: false }));
        }
      }
    },
    [screenData, session]
  );

  // Always an explicit query (even when both are empty) so this loads a fresh
  // first page instead of reusing the "keep what is already loaded" size of
  // a plain reload.
  const buildStudentsQuery = useCallback((classId, q) => {
    const params = new URLSearchParams();
    if (classId) params.set("class_id", classId);
    if (q) params.set("q", q);
    const qs = params.toString();
    return qs ? `?${qs}` : "?offset=0";
  }, []);

  const handleStudentClassFilterChange = useCallback(
    (classId) => {
      const next = classId ? String(classId) : "";
      studentClassFilterRef.current = next;
      setStudentClassFilter(next);
      return loadScreen("/students", true, false, buildStudentsQuery(next, studentSearchRef.current));
    },
    [loadScreen, buildStudentsQuery]
  );

  const handleStudentSearchChange = useCallback(
    (term) => {
      const next = term ? String(term).trim() : "";
      studentSearchRef.current = next;
      setStudentSearchTerm(next);
      return loadScreen("/students", true, false, buildStudentsQuery(studentClassFilterRef.current, next));
    },
    [loadScreen, buildStudentsQuery]
  );

  useEffect(() => {
    loadScreen(activePath);
  }, [activePath, loadScreen]);

  useEffect(() => {
    if (!screenData["/settings"] && !screenLoading["/settings"] && !screenError["/settings"]) {
      loadScreen("/settings");
    }
  }, [loadScreen, screenData, screenError, screenLoading]);

  useEffect(() => {
    if (!session?.access || countriesList.length > 0) return;
    requestJson(session, "GET", "/api/app/countries/")
      .then((result) => { if (result?.countries?.length) setCountriesList(result.countries); })
      .catch(() => {});
  }, [session, countriesList.length]);

  useEffect(() => {
    if (!screenData["/messages"] && !screenLoading["/messages"] && !screenError["/messages"]) {
      loadScreen("/messages");
    }
  }, [loadScreen, screenData, screenError, screenLoading]);

  // Loaded regardless of the active route so a pending term_transition (see
  // dashboard_snapshot) surfaces on first load even if the admin's current
  // page isn't Dashboard - same reasoning as /settings and /messages above.
  useEffect(() => {
    if (!screenData["/dashboard"] && !screenLoading["/dashboard"] && !screenError["/dashboard"]) {
      loadScreen("/dashboard");
    }
  }, [loadScreen, screenData, screenError, screenLoading]);

  // SMS Wallet's Bulk Messaging panel needs the parent directory - only fetch it
  // once the admin actually visits that screen, not on every session.
  useEffect(() => {
    if (activePath === "/sms-wallet" && !screenData["/parents"] && !screenLoading["/parents"] && !screenError["/parents"]) {
      loadScreen("/parents");
    }
  }, [activePath, loadScreen, screenData, screenError, screenLoading]);

  const handleRetry = useCallback(() => {
    loadScreen(activePath, true);
  }, [activePath, loadScreen]);

  const handleNotificationsRefresh = useCallback(() => {
    loadScreen("/messages", true);
  }, [loadScreen]);

  // Silent so the live transaction feed can poll without flashing the whole
  // Finance screen back into its loading state every time it ticks.
  const handleFinanceLiveRefresh = useCallback(
    () => loadScreen("/finance", true, true),
    [loadScreen]
  );

  useEffect(() => {
    let refreshTimer = null;
    const handleDataMutation = () => {
      window.clearTimeout(refreshTimer);
      refreshTimer = window.setTimeout(() => {
        const paths = new Set([...Object.keys(screenData), activePath, "/dashboard", "/messages"]);
        Promise.all(
          Array.from(paths)
            .filter((path) => ADMIN_ENDPOINTS[path])
            .map((path) => loadScreen(path, true))
        ).catch(() => null);
      }, 120);
    };
    window.addEventListener(SCHOOL_DATA_MUTATED_EVENT, handleDataMutation);
    return () => {
      window.clearTimeout(refreshTimer);
      window.removeEventListener(SCHOOL_DATA_MUTATED_EVENT, handleDataMutation);
    };
  }, [activePath, loadScreen, screenData]);

  const addAdminNotification = useCallback(
    (payload) => {
      const nextItem = createAdminActivityNotification(payload, session?.user);
      setAdminActivityRecords((previous) => {
        const next = [nextItem, ...previous].slice(0, 80);
        writeAdminActivityLog(session, next);
        return next;
      });
      return nextItem;
    },
    [session]
  );

  const markAdminActivityRead = useCallback((notificationId) => {
    setAdminActivityRecords((previous) => {
      const next = previous.map((item) => (item.id === notificationId ? { ...item, isRead: true } : item));
      writeAdminActivityLog(session, next);
      return next;
    });
  }, [session]);

  const handleSendMessage = useCallback(
    async (payload, options = {}) => {
      const { refresh = true } = options;
      const result = await requestJson(session, "POST", "/api/app/messages/send/", payload);
      if (refresh) {
        await loadScreen("/messages", true);
      }
      if (["students_teachers_announcement", "school_broadcast"].includes(payload?.target)) {
        await loadScreen("/dashboard", true);
      }
      return result;
    },
    [loadScreen, session]
  );

  const handleLoadMessageDepartments = useCallback(async () => {
    const result = await requestJson(session, "GET", "/api/app/messages/departments/");
    return result?.departments || [];
  }, [session]);

  // Poll messages inbox so updates arrive without manual refresh
  useEffect(() => {
    if (messagesPollRef.current) {
      clearInterval(messagesPollRef.current);
    }
    messagesPollRef.current = setInterval(() => {
      loadScreen("/messages", true, true);
    }, MESSAGES_POLL_MS);
    return () => {
      if (messagesPollRef.current) {
        clearInterval(messagesPollRef.current);
      }
    };
  }, [loadScreen]);

  useEffect(() => {
    if (adminPollRef.current) {
      clearInterval(adminPollRef.current);
    }
    adminPollRef.current = setInterval(() => {
      if (document.visibilityState !== "visible") return;
      const paths = new Set([activePath, "/dashboard"]);
      if (activePath === "/results" || activePath === "/exams") {
        paths.add("/results");
        paths.add("/exams");
      }
      Promise.all(
        Array.from(paths)
          .filter((path) => ADMIN_ENDPOINTS[path])
          .map((path) => loadScreen(path, true, true))
      ).catch(() => null);
    }, ADMIN_ACTIVE_POLL_MS);
    return () => {
      if (adminPollRef.current) {
        clearInterval(adminPollRef.current);
      }
    };
  }, [activePath, loadScreen]);

  const handleMarkMessageRead = useCallback(
    async (messageId, options = {}) => {
      const { refresh = true } = options;
      const result = await requestJson(session, "POST", `/api/app/messages/${messageId}/read/`);
      if (refresh) {
        await loadScreen("/messages", true);
      }
      return result;
    },
    [loadScreen, session]
  );

  const handleDeleteMessage = useCallback(
    async (messageId, options = {}) => {
      const { refresh = true } = options;
      const result = await requestJson(session, "DELETE", `/api/app/messages/${messageId}/`);
      if (refresh) {
        await loadScreen("/messages", true);
      }
      return result;
    },
    [loadScreen, session]
    );

  const handleLoadGroupDetail = useCallback(
    async (groupId) => (await requestJson(session, "GET", `/api/app/messages/groups/${groupId}/`))?.group || null,
    [session]
  );

  const handleSendGroupMessage = useCallback(
    async (groupId, payload) => {
      const result = await requestJson(session, "POST", `/api/app/messages/groups/${groupId}/messages/`, payload);
      await loadScreen("/messages", true);
      return result;
    },
    [loadScreen, session]
  );

  const handleMarkGroupRead = useCallback(
    async (groupId) => {
      const result = await requestJson(session, "POST", `/api/app/messages/groups/${groupId}/read/`);
      await loadScreen("/messages", true);
      return result;
    },
    [loadScreen, session]
  );

  const handleCreateGroup = useCallback(
    async (payload) => {
      const result = await requestJson(session, "POST", "/api/app/messages/groups/", payload);
      await loadScreen("/messages", true);
      return result;
    },
    [loadScreen, session]
  );

  const handleUpdateGroup = useCallback(
    async (groupId, payload) => {
      const result = await requestJson(session, "PATCH", `/api/app/messages/groups/${groupId}/`, payload);
      await loadScreen("/messages", true);
      return result;
    },
    [loadScreen, session]
  );

  const handleDeleteGroup = useCallback(
    async (groupId) => {
      const result = await requestJson(session, "DELETE", `/api/app/messages/groups/${groupId}/`);
      await loadScreen("/messages", true);
      return result;
    },
    [loadScreen, session]
  );

  const handleAddGroupMembers = useCallback(
    async (groupId, staffUserIds) => {
      const result = await requestJson(session, "POST", `/api/app/messages/groups/${groupId}/members/`, {
        staff_user_ids: staffUserIds,
      });
      await loadScreen("/messages", true);
      return result;
    },
    [loadScreen, session]
  );

  const handleRemoveGroupMember = useCallback(
    async (groupId, userId) => {
      const result = await requestJson(session, "DELETE", `/api/app/messages/groups/${groupId}/members/${userId}/`);
      await loadScreen("/messages", true);
      return result;
    },
    [loadScreen, session]
  );

  const handleAddGroupClass = useCallback(
    async (groupId, classId) => {
      const result = await requestJson(session, "POST", `/api/app/messages/groups/${groupId}/add-class/`, { class_id: classId });
      await loadScreen("/messages", true);
      return result;
    },
    [loadScreen, session]
  );

  const handleSearchGroupStaffOptions = useCallback(
    async ({ q = "" } = {}) => {
      const params = new URLSearchParams();
      if (q) params.set("q", q);
      const query = params.toString();
      const result = await requestJson(session, "GET", `/api/app/messages/groups/staff-options/${query ? `?${query}` : ""}`);
      return result?.staff || [];
    },
    [session]
  );

  const handleCreateStudent = useCallback(
    async (payload) => {
      const result = await requestJson(session, "POST", "/api/app/students/create/", payload);
      const studentName = payload?.first_name || payload?.name || result?.student?.name || "record";
      if (result?.token_message) {
        addAdminNotification({
          category: "Students",
          module: "Student Registration",
          action: `Registered student ${studentName}, but no activation token was available - ${result.token_message} Assign one manually before they can log in.`,
          status: "Action Needed",
          priority: "High",
          tone: "warning",
        });
      } else {
        addAdminNotification({
          category: "Students",
          module: "Student Registration",
          action: result?.token_assigned
            ? `Registered student ${studentName} and assigned their first activation token.`
            : `Registered student ${studentName} on the platform.`,
          status: "Success",
          priority: "Medium",
          tone: "success",
        });
      }
      await       Promise.all([
        loadScreen("/students", true),
        loadScreen("/parents", true),
        loadScreen("/enrollments", true),
        loadScreen("/dashboard", true),
      ]);
      return result;
    },
    [addAdminNotification, loadScreen, session]
    );

  const handleSaveStudentActivityTitle = useCallback(
    async (titleId, payload) => {
      const method = titleId ? "PATCH" : "POST";
      const endpoint = titleId ? `/api/app/students/activity-titles/${titleId}/` : "/api/app/students/activity-titles/";
      const result = await requestJson(session, method, endpoint, payload);
      addAdminNotification({
        category: "Students",
        module: "Admission Settings",
        action: `Saved student activity title ${payload?.name || result?.title?.name || "record"}.`,
        status: "Success",
        priority: "Low",
        tone: "success",
      });
      await loadScreen("/students", true);
      return result;
    },
    [addAdminNotification, loadScreen, session]
  );

  const handleDeactivateStudentActivityTitle = useCallback(
    async (titleId) => {
      const result = await requestJson(session, "DELETE", `/api/app/students/activity-titles/${titleId}/`);
      addAdminNotification({
        category: "Students",
        module: "Admission Settings",
        action: "Deactivated a student activity title.",
        status: "Updated",
        priority: "Low",
        tone: "warning",
      });
      await loadScreen("/students", true);
      return result;
    },
    [addAdminNotification, loadScreen, session]
  );

  const handleCreateTeacher = useCallback(
    async (payload) => {
      const result = await requestJson(session, "POST", "/api/app/teachers/create/", payload);
      await       Promise.all([
        loadScreen("/teachers", true),
        loadScreen("/dashboard", true),
        loadScreen("/messages", true),
      ]);
      return result;
    },
    [loadScreen, session]
    );

  const handleCreateEnrollment = useCallback(
    async (payload) => {
      const result = await requestJson(session, "POST", "/api/app/enrollments/create/", payload);
      addAdminNotification({
        category: "Students",
        module: "Enrollments",
        action: "Created a new student enrollment record.",
        status: "Success",
        priority: "Medium",
        tone: "success",
      });
      await Promise.all([
        loadScreen("/enrollments", true),
        loadScreen("/students", true),
      loadScreen("/messages", true),
      loadScreen("/dashboard", true),
    ]);
    return result;
  },
    [addAdminNotification, loadScreen, session]
  );

  const handleAdminWithdraw = useCallback(
    async (payload) => {
      const result = await requestJson(session, "POST", "/api/finance/admin/withdraw/", payload);
      addAdminNotification({
        category: "Finance",
        module: "Withdrawals",
        action: `Recorded withdrawal request${payload?.amount ? ` of ${NAIRA_SYMBOL}${payload.amount}` : ""}.`,
        status: "Pending",
        priority: "High",
        tone: "warning",
      });
      await Promise.all([loadScreen("/finance", true), loadScreen("/dashboard", true)]);
      return result;
    },
    [addAdminNotification, loadScreen, session]
  );

  const handleAdminPaymentAccountSave = useCallback(
    async (payload) => {
      const result = await requestJson(session, "POST", "/api/finance/admin/payment-account/", payload);
      addAdminNotification({
        category: "Finance",
        module: "Payment Accounts",
        action: "Updated school payment account settings.",
        status: "Success",
        priority: "High",
        tone: "success",
      });
      await Promise.all([loadScreen("/finance", true), loadScreen("/dashboard", true)]);
      return result;
    },
    [addAdminNotification, loadScreen, session]
  );

  const handleAdminPaystackSubaccountSetup = useCallback(
    async (payload) => {
      const result = await requestJson(session, "POST", "/api/finance/admin/paystack/split/setup/", payload);
      addAdminNotification({
        category: "Finance",
        module: "Payment Accounts",
        action: payload.current_password ? "Changed the settlement bank account." : "Created subaccount for split payments.",
        status: "Success",
        priority: "High",
        tone: "success",
      });
      await Promise.all([loadScreen("/finance", true), loadScreen("/dashboard", true)]);
      return result;
    },
    [addAdminNotification, loadScreen, session]
  );

  // Emails the signed-in admin a one-time code before they're allowed to
  // change where an already-live Paystack subaccount settles - see
  // AdminFinanceScreen's "Settlement Bank Account" card.
  const handleAdminRequestSubaccountOtp = useCallback(
    async () => requestJson(session, "POST", "/api/finance/admin/paystack/split/request-otp/", {}),
    [session]
  );

  const handleAdminClassFeeSave = useCallback(
    async (payload) => {
      const method = payload.id ? "PATCH" : "POST";
      const url = payload.id ? `/api/finance/admin/class-fees/${payload.id}/` : "/api/finance/admin/class-fees/";
      const { id, ...body } = payload;
      const result = await requestJson(session, method, url, body);
      addAdminNotification({
        category: "Finance",
        module: "Class Fees",
        action: `${payload.id ? "Updated" : "Created"} class fee record${payload?.amount ? ` for ${NAIRA_SYMBOL}${payload.amount}` : ""}.`,
        status: "Success",
        priority: "High",
        tone: "success",
      });
      await Promise.all([loadScreen("/finance", true), loadScreen("/expenses", true), loadScreen("/students", true), loadScreen("/dashboard", true)]);
      return result;
    },
    [addAdminNotification, loadScreen, session]
  );

  const handleAdminClassFeeDelete = useCallback(
    async (feeId) => {
      const result = await requestJson(session, "DELETE", `/api/finance/admin/class-fees/${feeId}/`);
      await Promise.all([loadScreen("/finance", true), loadScreen("/expenses", true), loadScreen("/dashboard", true)]);
      return result;
    },
    [loadScreen, session]
  );

  const handleAdminBillsLoad = useCallback(
    async (params) => {
      const query = new URLSearchParams(Object.fromEntries(Object.entries(params || {}).filter(([, v]) => v))).toString();
      const result = await requestJson(session, "GET", `/api/finance/admin/bills/${query ? `?${query}` : ""}`);
      return result?.bills || [];
    },
    [session]
  );

  const handleAdminBillSave = useCallback(
    async (payload) => {
      const { id, ...body } = payload;
      const method = id ? "PATCH" : "POST";
      const url = id ? `/api/finance/admin/bills/${id}/` : "/api/finance/admin/bills/";
      const result = await requestJson(session, method, url, body);
      addAdminNotification({
        category: "Finance",
        module: "Bills",
        action: `${id ? "Updated" : "Created"} bill '${payload?.title || ""}'.`,
        status: "Success",
        priority: "High",
        tone: "success",
      });
      return result;
    },
    [addAdminNotification, session]
  );

  const handleAdminBillPublish = useCallback(
    async (billId) => {
      const result = await requestJson(session, "POST", `/api/finance/admin/bills/${billId}/publish/`);
      const sendResult = result?.send_result;
      addAdminNotification({
        category: "Finance",
        module: "Bills",
        action: sendResult
          ? `Published bill (${result?.synced_count || 0} invoice(s) synced) and sent it to ${sendResult.sent} parent(s)${sendResult.failed ? `, ${sendResult.failed} failed` : ""}.`
          : `Published bill (${result?.synced_count || 0} invoice(s) synced).`,
        status: "Success",
        priority: "High",
        tone: "success",
      });
      await Promise.all([loadScreen("/finance", true), loadScreen("/dashboard", true)]);
      return result;
    },
    [addAdminNotification, loadScreen, session]
  );

  const handleAdminBillDuplicate = useCallback(
    async (billId) => requestJson(session, "POST", `/api/finance/admin/bills/${billId}/duplicate/`),
    [session]
  );

  const handleAdminBillDelete = useCallback(
    async (billId) => {
      const result = await requestJson(session, "DELETE", `/api/finance/admin/bills/${billId}/`);
      await Promise.all([
        loadScreen("/finance", true),
        loadScreen("/dashboard", true),
      ]);
      return result;
    },
    [loadScreen, session]
  );

  const handleAdminBillRecipientsLoad = useCallback(
    async (billId) => {
      const result = await requestJson(session, "GET", `/api/finance/admin/bills/${billId}/recipients/`);
      return result?.parents || [];
    },
    [session]
  );

  const handleAdminBillSend = useCallback(
    async (billId, payload) => {
      const result = await requestJson(session, "POST", `/api/finance/admin/bills/${billId}/send/`, payload);
      addAdminNotification({
        category: "Finance",
        module: "Bills",
        action: `Sent bill to ${result?.sent || 0} parent(s) (${result?.failed || 0} failed).`,
        status: "Success",
        priority: "High",
        tone: "success",
      });
      await Promise.all([loadScreen("/finance", true), loadScreen("/dashboard", true)]);
      return result;
    },
    [addAdminNotification, loadScreen, session]
  );

  const handleAdminRecurringPlansLoad = useCallback(
    async () => {
      const result = await requestJson(session, "GET", "/api/finance/admin/recurring-plans/");
      return result?.plans || [];
    },
    [session]
  );

  const handleAdminRecurringPlanSave = useCallback(
    async (payload) => {
      const { id, ...body } = payload;
      const method = id ? "PATCH" : "POST";
      const url = id ? `/api/finance/admin/recurring-plans/${id}/` : "/api/finance/admin/recurring-plans/";
      const result = await requestJson(session, method, url, body);
      addAdminNotification({
        category: "Finance",
        module: "Recurring Billing",
        action: `${id ? "Updated" : "Created"} recurring plan '${payload?.title || ""}'.`,
        status: "Success",
        priority: "High",
        tone: "success",
      });
      await Promise.all([loadScreen("/finance", true), loadScreen("/dashboard", true)]);
      return result;
    },
    [addAdminNotification, loadScreen, session]
  );

  const handleAdminRecurringPlanDelete = useCallback(
    async (planId) => {
      const result = await requestJson(session, "DELETE", `/api/finance/admin/recurring-plans/${planId}/`);
      await Promise.all([loadScreen("/finance", true), loadScreen("/dashboard", true)]);
      return result;
    },
    [loadScreen, session]
  );

  const handleAdminRecurringPlanEnroll = useCallback(
    async (planId, studentIds) => {
      const result = await requestJson(session, "POST", `/api/finance/admin/recurring-plans/${planId}/enroll/`, { student_ids: studentIds });
      addAdminNotification({
        category: "Finance",
        module: "Recurring Billing",
        action: result?.message || "Enrolled student(s) into a recurring plan.",
        status: "Success",
        priority: "High",
        tone: "success",
      });
      await Promise.all([loadScreen("/finance", true), loadScreen("/dashboard", true)]);
      return result;
    },
    [addAdminNotification, loadScreen, session]
  );

  const handleAdminOneTimeChargesLoad = useCallback(
    async () => {
      const result = await requestJson(session, "GET", "/api/finance/admin/one-time-charges/");
      return result?.charges || [];
    },
    [session]
  );

  const handleAdminOneTimeChargeSave = useCallback(
    async (payload) => {
      const { id, ...body } = payload;
      const method = id ? "PATCH" : "POST";
      const url = id ? `/api/finance/admin/one-time-charges/${id}/` : "/api/finance/admin/one-time-charges/";
      const result = await requestJson(session, method, url, body);
      addAdminNotification({
        category: "Finance",
        module: "Recurring Billing",
        action: `${id ? "Updated" : "Created"} one-time charge '${payload?.title || ""}'.`,
        status: "Success",
        priority: "High",
        tone: "success",
      });
      await Promise.all([loadScreen("/finance", true), loadScreen("/dashboard", true)]);
      return result;
    },
    [addAdminNotification, loadScreen, session]
  );

  const handleAdminOneTimeChargeDelete = useCallback(
    async (chargeId) => {
      const result = await requestJson(session, "DELETE", `/api/finance/admin/one-time-charges/${chargeId}/`);
      await Promise.all([loadScreen("/finance", true), loadScreen("/dashboard", true)]);
      return result;
    },
    [loadScreen, session]
  );

  const handleAdminOneTimeChargeApply = useCallback(
    async (chargeId, studentIds) => {
      const result = await requestJson(session, "POST", `/api/finance/admin/one-time-charges/${chargeId}/apply/`, { student_ids: studentIds });
      addAdminNotification({
        category: "Finance",
        module: "Recurring Billing",
        action: result?.message || "Applied one-time charge to student(s).",
        status: "Success",
        priority: "High",
        tone: "success",
      });
      await Promise.all([loadScreen("/finance", true), loadScreen("/dashboard", true)]);
      return result;
    },
    [addAdminNotification, loadScreen, session]
  );

  const handleAdminStudentFeeSave = useCallback(
    async (payload) => {
      const { id, ...body } = payload;
      const result = await requestJson(session, "PATCH", `/api/finance/admin/fees/${id}/`, body);
      addAdminNotification({
        category: "Finance",
        module: "Student Fees",
        action: `Updated a student fee${payload?.amount ? ` to ${NAIRA_SYMBOL}${payload.amount}` : ""}.`,
        status: "Success",
        priority: "High",
        tone: "success",
      });
      await Promise.all([loadScreen("/finance", true), loadScreen("/dashboard", true)]);
      return result;
    },
    [addAdminNotification, loadScreen, session]
  );

  const handleAdminApplyWalletCreditToFee = useCallback(
    async (feeId) => {
      const result = await requestJson(session, "POST", `/api/finance/admin/fees/${feeId}/apply-wallet-credit/`);
      addAdminNotification({
        category: "Finance",
        module: "Student Fees",
        action: result?.message || "Applied a student's wallet credit to their fee.",
        status: "Success",
        priority: "High",
        tone: "success",
      });
      await Promise.all([loadScreen("/finance", true), loadScreen("/dashboard", true)]);
      return result;
    },
    [addAdminNotification, loadScreen, session]
  );

  const handleAdminExpenseCreate = useCallback(
    async (payload) => {
      const result = await requestJson(session, "POST", "/api/finance/admin/expenses/", payload);
      addAdminNotification({
        category: "Finance",
        module: "Expenses",
        action: `Created expense record${payload?.amount ? ` of ${NAIRA_SYMBOL}${payload.amount}` : ""}.`,
        status: "Success",
        priority: "Medium",
        tone: "info",
      });
      await loadScreen("/expenses", true);
      return result;
    },
    [addAdminNotification, loadScreen, session]
  );

  const handleAdminExpenseDelete = useCallback(
    async (recordId) => {
      const result = await requestJson(session, "DELETE", `/api/finance/admin/expenses/${recordId}/`);
      await loadScreen("/expenses", true);
      return result;
    },
    [loadScreen, session]
  );

  const handleAdminExpenseSettle = useCallback(
    async (recordId) => {
      const result = await requestJson(session, "PATCH", `/api/finance/admin/expenses/${recordId}/`, { status: "paid" });
      addAdminNotification({
        category: "Finance",
        module: "Expenses",
        action: "Marked expense record as settled.",
        status: "Success",
        priority: "Medium",
        tone: "info",
      });
      await loadScreen("/expenses", true);
      return result;
    },
    [addAdminNotification, loadScreen, session]
  );

  const handleAdminExpenseCreatePayslip = useCallback(
    async (payload) => {
      const result = await requestJson(session, "POST", "/api/finance/admin/expenses/payslip/", payload);
      addAdminNotification({
        category: "Finance",
        module: "Expenses",
        action: `Generated payslip for ${result?.payslip?.staff_name || "staff"} (${result?.payslip?.period || ""}).`,
        status: "Success",
        priority: "Medium",
        tone: "info",
      });
      await loadScreen("/expenses", true);
      return result;
    },
    [addAdminNotification, loadScreen, session]
  );

  const handleAdminExpensePayslipSend = useCallback(
    async (recordId, payload) => requestJson(session, "POST", `/api/finance/admin/expenses/payslip/${recordId}/send/`, payload),
    [session]
  );

  const handleLoadHrStaffOptions = useCallback(
    async () => {
      const result = await requestJson(session, "GET", "/api/hr/overview/");
      return result.staff || [];
    },
    [session]
  );

  const handleBankPaymentsIngest = useCallback(
    async (payload) => {
      const result = await requestJson(session, "POST", "/api/finance/admin/bank-payments/ingest/", payload);
      addAdminNotification({
        category: "Finance",
        module: "Bank Payments",
        action: "Imported bank payment records for reconciliation.",
        status: "Success",
        priority: "High",
        tone: "info",
      });
      await Promise.all([loadScreen("/finance", true), loadScreen("/dashboard", true)]);
      return result;
    },
    [addAdminNotification, loadScreen, session]
  );

  const handleCashPaymentRecord = useCallback(
    async (payload) => {
      const result = await requestJson(session, "POST", "/api/finance/admin/cash-payments/record/", payload);
      // The receipt goes out during this request, so the response already says
      // what happened to it - report that rather than assuming it was sent.
      const receipt = describeReceiptOutcome(result?.payment);
      addAdminNotification({
        category: "Finance",
        module: "Payments",
        action: `Recorded a ${(payload.payment_method || "cash").replace("_", " ")} payment for a student. ${receipt.text}`,
        status: receipt.ok ? "Success" : "Pending",
        priority: "High",
        tone: receipt.ok ? "success" : "warning",
      });
      await Promise.all([loadScreen("/finance", true), loadScreen("/dashboard", true)]);
      // A channel that failed is retried by the server a few seconds later
      // (20s, then two minutes); one refresh after the first retry lets that
      // outcome show without the admin reloading.
      const receiptStillOpen = ["failed", "pending"].some(
        (state) => result?.payment?.receipt_sms_status === state || result?.payment?.receipt_email_status === state
      );
      if (receiptStillOpen) {
        setTimeout(() => { loadScreen("/finance", true); }, 30000);
      }
      return result;
    },
    [addAdminNotification, loadScreen, session]
  );

  // The message a Resend would send, fetched for the confirmation dialog. Read
  // only on the server: nothing is sent, and no receipt link is created.
  const handlePaymentReceiptPreview = useCallback(
    async (paymentId) => requestJson(session, "GET", `/api/finance/admin/payments/${paymentId}/receipt-preview/`),
    [session]
  );

  const handlePaymentReceiptResend = useCallback(
    async (paymentId) => {
      const result = await requestJson(session, "POST", `/api/finance/admin/payments/${paymentId}/resend-receipt/`, {});
      const receipt = describeReceiptOutcome(result?.payment);
      addAdminNotification({
        category: "Finance",
        module: "Payment Receipts",
        action: `Re-sent a payment receipt. ${receipt.text}`,
        status: receipt.ok ? "Success" : "Pending",
        priority: "Medium",
        tone: receipt.ok ? "success" : "warning",
      });
      await loadScreen("/finance", true);
      return result;
    },
    [addAdminNotification, loadScreen, session]
  );

  const handleActivationCreditPurchase = useCallback(
    async (payload) => {
      const result = await requestJson(session, "POST", "/api/finance/admin/activation-credits/purchase/", payload);
      addAdminNotification({
        category: "Finance",
        module: "Activation Tokens",
        action: `Started activation token purchase${payload?.credits ? ` for ${payload.credits} tokens` : ""}.`,
        status: "Pending",
        priority: "High",
        tone: "warning",
      });
      return result;
    },
    [addAdminNotification, session]
  );

  const handleActivationCreditVerify = useCallback(
    async (payload) => {
      const result = await requestJson(session, "POST", "/api/finance/admin/activation-credits/verify/", payload);
      addAdminNotification({
        category: "Finance",
        module: "Activation Tokens",
        action: "Verified activation token purchase.",
        status: "Success",
        priority: "High",
        tone: "success",
      });
      await loadScreen("/finance", true);
      return result;
    },
    [addAdminNotification, loadScreen, session]
  );

  const handleLicenseActivate = useCallback(
    async (payload) => {
      const result = await requestJson(session, "POST", "/api/app/license/activate/", payload);
      addAdminNotification({
        category: "CBT License",
        module: "License",
        action: "Activated a CBT license key.",
        status: "Success",
        priority: "High",
        tone: "success",
      });
      await Promise.all([loadScreen("/exams", true), loadScreen("/license", true)]);
      return result;
    },
    [addAdminNotification, loadScreen, session]
  );

  const handleLicensePurchase = useCallback(
    async () => {
      const result = await requestJson(session, "POST", "/api/app/license/purchase/");
      addAdminNotification({
        category: "CBT License",
        module: "License",
        action: "Started a ₦20,000 CBT license purchase.",
        status: "Pending",
        priority: "High",
        tone: "warning",
      });
      return result;
    },
    [addAdminNotification, session]
  );

  const handleLicenseVerifyPurchase = useCallback(
    async (reference) => {
      const result = await requestJson(session, "POST", `/api/app/license/purchase/verify/${encodeURIComponent(reference)}/`);
      addAdminNotification({
        category: "CBT License",
        module: "License",
        action: "Verified CBT license payment.",
        status: "Success",
        priority: "High",
        tone: "success",
      });
      await Promise.all([loadScreen("/exams", true), loadScreen("/license", true)]);
      return result;
    },
    [addAdminNotification, loadScreen, session]
  );

  const handleActivationCreditAssign = useCallback(
    async (payload) => {
      const result = await requestJson(session, "POST", "/api/finance/admin/activation-credits/assign/", payload);
      addAdminNotification({
        category: "Finance",
        module: "Activation Tokens",
        action: "Assigned activation tokens to student accounts.",
        status: "Success",
        priority: "High",
        tone: "success",
      });
      await loadScreen("/finance", true);
      return result;
    },
    [addAdminNotification, loadScreen, session]
  );

  const handleActivationCreditSettings = useCallback(
    async (payload) => {
      const result = await requestJson(session, "POST", "/api/finance/admin/activation-credits/settings/", payload);
      await loadScreen("/finance", true);
      return result;
    },
    [loadScreen, session]
  );

  const handleActivationCreditRunAuto = useCallback(
    async () => {
      const result = await requestJson(session, "POST", "/api/finance/admin/activation-credits/run-auto/", {});
      addAdminNotification({
        category: "System",
        module: "Auto Activation",
        action: "Ran automatic student activation token deductions.",
        status: "Success",
        priority: "High",
        tone: "info",
      });
      await loadScreen("/finance", true);
      return result;
    },
    [addAdminNotification, loadScreen, session]
  );

  const handleActivationCreditInclude = useCallback(
    async (payload) => {
      const result = await requestJson(session, "POST", "/api/finance/admin/activation-credits/include/", payload);
      await loadScreen("/finance", true);
      return result;
    },
    [loadScreen, session]
  );

  const refreshHr = useCallback(async () => {
    await Promise.all([loadScreen("/hr/activity", true), loadScreen("/non-teaching-staff", true), loadScreen("/dashboard", true)]);
  }, [loadScreen]);

  const handleCreateHrStaff = useCallback(
    async (payload) => {
      const result = await requestJson(session, "POST", "/api/hr/staff/create/", payload);
      await refreshHr();
      return result;
    },
    [refreshHr, session]
  );

  const handleUpdateHrStaff = useCallback(
    async (staffId, payload) => {
      const result = await requestJson(session, "PATCH", `/api/hr/staff/${staffId}/`, payload);
      await refreshHr();
      return result;
    },
    [refreshHr, session]
  );

  const handleMarkHrAttendance = useCallback(
    async (payload) => {
      const result = await requestJson(session, "POST", "/api/hr/attendance/mark/", payload);
      await refreshHr();
      return result;
    },
    [refreshHr, session]
  );

  const handleMarkHrAttendanceManual = useCallback(
    async (payload) => {
      const result = await requestJson(session, "POST", "/api/hr/attendance/mark-manual/", payload);
      await refreshHr();
      return result;
    },
    [refreshHr, session]
  );

  const handleCreateHrPayroll = useCallback(
    async (payload) => {
      const result = await requestJson(session, "POST", "/api/hr/payroll/create/", payload);
      await refreshHr();
      return result;
    },
    [refreshHr, session]
  );

  const handleCreateHrLeave = useCallback(
    async (payload) => {
      const result = await requestJson(session, "POST", "/api/hr/leave/create/", payload);
      await refreshHr();
      return result;
    },
    [refreshHr, session]
  );

  const handleReviewHrLeave = useCallback(
    async (leaveId, nextStatus) => {
      const result = await requestJson(session, "POST", `/api/hr/leave/${leaveId}/review/`, { status: nextStatus });
      await refreshHr();
      return result;
    },
    [refreshHr, session]
  );

  const handleCreateHrAdvance = useCallback(
    async (payload) => {
      const result = await requestJson(session, "POST", "/api/hr/advances/create/", payload);
      await refreshHr();
      return result;
    },
    [refreshHr, session]
  );

  const handleReviewHrAdvance = useCallback(
    async (advanceId, nextStatus) => {
      const result = await requestJson(session, "POST", `/api/hr/advances/${advanceId}/review/`, { status: nextStatus });
      await refreshHr();
      return result;
    },
    [refreshHr, session]
  );

  const downloadHrFile = useCallback(
    async (endpoint, filename) => {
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
    },
    [session]
  );

  const handleDownloadHrTeachers = useCallback(
    () => downloadHrFile("/api/hr/staff/download/?type=teaching", "teaching_staff_data.csv"),
    [downloadHrFile]
  );

  const handleDownloadSharedStaffQr = useCallback(
    () => downloadHrFile(`/api/attendance/qr-code/download/?user_id=${encodeURIComponent(session?.user?.id || "")}`, "staff_attendance_qr.png"),
    [downloadHrFile, session]
  );

  const handleCreateClass = useCallback(
    async (payload) => {
      const result = await requestJson(session, "POST", "/api/app/classes/create/", payload);
      addAdminNotification({
        category: "System",
        module: "Classes",
        action: `Created class ${payload?.name || payload?.class_name || "record"}.`,
        status: "Success",
        priority: "Medium",
        tone: "success",
      });
      await loadScreen("/classes", true);
      await loadScreen("/dashboard", true);
      return result;
    },
    [addAdminNotification, loadScreen, session]
  );

  const handleUpdateClass = useCallback(
    async (classId, payload) => {
      const result = await requestJson(session, "PATCH", `/api/app/classes/${classId}/`, payload);
      addAdminNotification({
        category: "System",
        module: "Classes",
        action: `Updated class ${payload?.name || payload?.class_name || classId}.`,
        status: "Success",
        priority: "Medium",
        tone: "info",
      });
      await loadScreen("/classes", true);
      await loadScreen("/dashboard", true);
      return result;
    },
    [addAdminNotification, loadScreen, session]
  );

  const handleBulkClassPromotion = useCallback(
    async (payload) => {
      const result = await requestJson(session, "POST", "/api/app/classes/promotions/", payload);
      if (payload?.action === "apply") {
        addAdminNotification({
          category: "Students",
          module: "Class Promotions",
          action: result?.message || "Applied bulk class promotion.",
          status: "Success",
          priority: "High",
          tone: "success",
        });
        await Promise.all([
          loadScreen("/classes", true),
          loadScreen("/students", true),
          loadScreen("/dashboard", true),
          loadScreen("/results", true),
        ]);
      }
      return result;
    },
    [addAdminNotification, loadScreen, session]
  );

  const handleCreateSubject = useCallback(
    async (payload) => {
      const result = await requestJson(session, "POST", "/api/app/subjects/create/", payload);
      const savedSubject = result?.subject;
      if (savedSubject?.id) {
        const addSubject = (subjects = []) => {
          const exists = subjects.some((subject) => String(subject.id) === String(savedSubject.id));
          return exists ? subjects : [...subjects, savedSubject].sort((a, b) => (a.name || "").localeCompare(b.name || ""));
        };
        setScreenData((previous) => ({
          ...previous,
          "/classes": previous["/classes"]
            ? { ...previous["/classes"], subjects: addSubject(previous["/classes"].subjects || []) }
            : previous["/classes"],
          "/teachers": previous["/teachers"]
            ? {
                ...previous["/teachers"],
                options: {
                  ...(previous["/teachers"].options || {}),
                  subjects: addSubject(previous["/teachers"].options?.subjects || []),
                },
              }
            : previous["/teachers"],
          "/exams": previous["/exams"]
            ? {
                ...previous["/exams"],
                options: {
                  ...(previous["/exams"].options || {}),
                  subjects: addSubject(previous["/exams"].options?.subjects || []),
                },
              }
            : previous["/exams"],
          "/results": previous["/results"]
            ? {
                ...previous["/results"],
                options: {
                  ...(previous["/results"].options || {}),
                  subjects: addSubject(previous["/results"].options?.subjects || []),
                },
              }
            : previous["/results"],
        }));
      }
      await Promise.all([
        loadScreen("/classes", true),
        loadScreen("/teachers", true),
        loadScreen("/exams", true),
        loadScreen("/results", true),
      ]);
      return result;
    },
    [loadScreen, session]
  );

  const handleDeleteSubject = useCallback(
    async (subjectId) => {
      const result = await requestJson(session, "DELETE", `/api/app/subjects/${subjectId}/`);
      await Promise.all([
        loadScreen("/classes", true),
        loadScreen("/teachers", true),
      ]);
      return result;
    },
    [loadScreen, session]
  );

  const handleDeleteClass = useCallback(
    async (classId) => {
      const result = await requestJson(session, "DELETE", `/api/app/classes/${classId}/`);
      await Promise.all([
        loadScreen("/classes", true),
        loadScreen("/dashboard", true),
        loadScreen("/students", true),
      ]);
      return result;
    },
    [loadScreen, session]
  );

  const handleUpdateStudent = useCallback(
    async (studentId, payload) => {
      const result = await requestJson(session, "PATCH", `/api/app/students/${studentId}/`, payload);
      addAdminNotification({
        category: "Students",
        module: "Profile Updates",
        action: `Updated student profile record ${payload?.student_id || studentId}.`,
        status: "Success",
        priority: "Medium",
        tone: "info",
      });
      await Promise.all([
        loadScreen("/students", true),
        loadScreen("/parents", true),
        loadScreen("/enrollments", true),
        loadScreen("/dashboard", true),
      ]);
      return result;
    },
    [addAdminNotification, loadScreen, session]
  );

  const handleDeleteStudent = useCallback(
    async (studentId) => {
      const result = await requestJson(session, "DELETE", `/api/app/students/${studentId}/`);
      addAdminNotification({
        category: "Students",
        module: "Profile Updates",
        action: `Deleted student profile record ${studentId}.`,
        status: "Deleted",
        priority: "High",
        tone: "warning",
      });
      await Promise.all([
        loadScreen("/students", true),
        loadScreen("/parents", true),
        loadScreen("/enrollments", true),
        loadScreen("/dashboard", true),
      ]);
      return result;
    },
    [addAdminNotification, loadScreen, session]
  );

  const handleUpdateParent = useCallback(
    async (parentId, payload) => {
      const result = await requestJson(session, "PATCH", `/api/app/parents/${parentId}/`, payload);
      addAdminNotification({
        category: "Students",
        module: "Parent Directory",
        action: `Updated parent directory record ${payload?.email || parentId}.`,
        status: "Success",
        priority: "Medium",
        tone: "info",
      });
      await Promise.all([
        loadScreen("/parents", true),
        loadScreen("/students", true),
      ]);
      return result;
    },
    [addAdminNotification, loadScreen, session]
  );

  const handleDeleteParent = useCallback(
    async (parentId) => {
      const result = await requestJson(session, "DELETE", `/api/app/parents/${parentId}/`);
      addAdminNotification({
        category: "Students",
        module: "Parent Directory",
        action: `Deleted parent directory record ${parentId}.`,
        status: "Deleted",
        priority: "High",
        tone: "warning",
      });
      await loadScreen("/parents", true);
      return result;
    },
    [addAdminNotification, loadScreen, session]
  );

  const handleSmsBundlePurchase = useCallback(
    async (units) => {
      const result = await requestJson(session, "POST", "/api/finance/admin/sms-wallet/purchase/", { units });
      return result;
    },
    [session]
  );

  const handleSmsBundleVerify = useCallback(
    async (reference) => {
      const result = await requestJson(session, "POST", `/api/finance/admin/sms-wallet/verify/${reference}/`);
      await loadScreen("/sms-wallet", true);
      return result;
    },
    [loadScreen, session]
  );

  const handleSmsBundleCancel = useCallback(
    async (reference) => {
      const result = await requestJson(session, "POST", `/api/finance/admin/sms-wallet/cancel/${reference}/`);
      await loadScreen("/sms-wallet", true);
      return result;
    },
    [loadScreen, session]
  );

  const handleUpdateTeacher = useCallback(
    async (teacherId, payload) => {
      const result = await requestJson(session, "PATCH", `/api/app/teachers/${teacherId}/`, payload);
      await Promise.all([
        loadScreen("/teachers", true),
        loadScreen("/dashboard", true),
        loadScreen("/messages", true),
      ]);
      return result;
    },
    [loadScreen, session]
  );

  const handleDeleteTeacher = useCallback(
    async (teacherId) => {
      const result = await requestJson(session, "DELETE", `/api/app/teachers/${teacherId}/`);
      await Promise.all([
        loadScreen("/teachers", true),
        loadScreen("/dashboard", true),
        loadScreen("/messages", true),
      ]);
      return result;
    },
    [loadScreen, session]
  );

  const handleSaveSettings = useCallback(
    async (payload) => {
      const result = await requestJson(session, "PATCH", "/api/app/school/settings/", payload);
      if (result?.school) {
        const nextSession = {
          ...session,
          school: result.school,
          school_code: result.school.school_code || session?.school_code || "",
        };
        writeStoredSession(nextSession);
        onSessionUpdate?.(nextSession);
      }
      setScreenData((previous) => ({ ...previous, "/settings": result }));
      addAdminNotification({
        category: "System",
        module: "Admin Settings",
        action: "Updated school administration settings.",
        status: "Success",
        priority: "High",
        tone: "warning",
      });
      await Promise.all(Object.keys(ADMIN_ENDPOINTS).map((path) => loadScreen(path, true)));
      return result;
    },
    [addAdminNotification, loadScreen, onSessionUpdate, session]
    );

  const handleSaveDocumentTheme = useCallback(
    async (payload) => {
      const result = await requestJson(session, "PATCH", "/api/app/document-theme/", payload);
      if (result?.theme) {
        const nextSession = {
          ...session,
          school: { ...(session?.school || {}), document_theme: result.theme },
        };
        writeStoredSession(nextSession);
        onSessionUpdate?.(nextSession);
      }
      setScreenData((previous) => ({ ...previous, "/document-customization": result }));
      addAdminNotification({
        category: "System",
        module: "Admin Settings",
        action: "Updated the Document Customization theme.",
        status: "Success",
        priority: "Normal",
        tone: "success",
      });
      return result;
    },
    [addAdminNotification, onSessionUpdate, session]
  );

  const handleSubmitSupportTicket = useCallback(
    async (payload) => {
      const result = await requestJson(session, "POST", "/api/app/support-tickets/", payload);
      if (result?.ticket) {
        setScreenData((previous) => ({
          ...previous,
          "/settings": {
            ...(previous["/settings"] || {}),
            support_tickets: [
              result.ticket,
              ...((previous["/settings"]?.support_tickets || []).filter((item) => item.id !== result.ticket.id)),
            ].slice(0, 8),
          },
        }));
      }
      addAdminNotification({
        category: "System",
        module: "Support Center",
        action: `Submitted support ticket: ${payload.subject || "School support request"}.`,
        status: "Open",
        priority: "High",
        tone: "info",
      });
      return result;
    },
    [addAdminNotification, session]
  );

  const handleSubmitLoanApplication = useCallback(
    async (payload) => {
      const result = await requestJson(session, "POST", "/api/app/loan-applications/", payload);
      if (result?.loan) {
        setScreenData((previous) => ({
          ...previous,
          "/loan-application": {
            ...(previous["/loan-application"] || {}),
            loans: [
              result.loan,
              ...((previous["/loan-application"]?.loans || []).filter((item) => item.id !== result.loan.id)),
            ].slice(0, 20),
          },
        }));
      }
      addAdminNotification({
        category: "Finance",
        module: "Loan Application",
        action: `Submitted a loan application for ${payload.amount_requested || "an unspecified amount"}.`,
        status: "Pending",
        priority: "High",
        tone: "info",
      });
      return result;
    },
    [addAdminNotification, session]
  );

  const handleSaveServiceAgreement = useCallback(
    async (payload) => {
      const result = await requestJson(session, "POST", "/api/app/legal/service-agreement/", payload);
      if (result?.agreement) {
        setScreenData((previous) => ({
          ...previous,
          "/service-agreement": {
            ...(previous["/service-agreement"] || {}),
            agreements: [
              result.agreement,
              ...((previous["/service-agreement"]?.agreements || []).filter((item) => item.id !== result.agreement.id)),
            ].slice(0, 20),
          },
        }));
      }
      addAdminNotification({
        category: "System",
        module: "Legal & Compliance",
        action: `Saved a signed copy of the Service Agreement (${payload.school_legal_name || "school"}).`,
        status: "Saved",
        priority: "High",
        tone: "warning",
      });
      return result;
    },
    [addAdminNotification, session]
  );

  const handleUploadExamResults = useCallback(
    async (examId, file) => {
      const parsedId = Number(examId);
      if (!parsedId || Number.isNaN(parsedId)) {
        throw new Error("Select a valid exam before uploading.");
      }
      const formData = new FormData();
      formData.append("file", file);
      const result = await requestJson(session, "POST", `/api/app/exams/${parsedId}/results/upload/`, formData);
      addAdminNotification({
        category: "Exams",
        module: "Result Uploads",
        action: `Uploaded result file for exam ${parsedId}.`,
        status: "Success",
        priority: "High",
        tone: "success",
      });
      await loadScreen("/exams", true);
      return result;
    },
    [addAdminNotification, loadScreen, session]
  );

  const handleDeleteExamResult = useCallback(
    async (attemptId) => {
      const result = await requestJson(session, "DELETE", `/api/app/exams/results/${attemptId}/`);
      addAdminNotification({
        category: "Exams",
        module: "CBT Results",
        action: `Deleted CBT result attempt ${attemptId}; retake is now available.`,
        status: "Deleted",
        priority: "High",
        tone: "warning",
      });
      await Promise.all([loadScreen("/exams", true), loadScreen("/dashboard", true)]);
      return result;
    },
    [addAdminNotification, loadScreen, session]
  );

  const handlePublishAllResultsPreview = useCallback(
    async (examId) => {
      const query = examId ? `?exam_id=${encodeURIComponent(examId)}` : "";
      return requestJson(session, "GET", `/api/exams/attempt/publish-all/preview/${query}`);
    },
    [session]
  );

  const handlePublishAllResults = useCallback(
    async (examId) => {
      const result = await requestJson(session, "POST", "/api/exams/attempt/publish-all/", examId ? { exam_id: examId } : {});
      addAdminNotification({
        category: "Exams",
        module: "CBT Results",
        action: result?.message || "Published results in bulk.",
        status: "Published",
        priority: "High",
        tone: "success",
      });
      await Promise.all([loadScreen("/exams", true), loadScreen("/dashboard", true)]);
      return result;
    },
    [addAdminNotification, loadScreen, session]
  );

  const handleDatabaseImportUpload = useCallback(
    async (payload) => {
      const result = await requestJson(session, "POST", "/api/app/database-imports/", payload);
      addAdminNotification({
        category: "System",
        module: "Database Import",
        action: `Uploaded ${payload?.file?.name || "migration file"} for validation.`,
        status: result?.success ? "Validated" : "Needs Review",
        priority: "High",
        tone: result?.success ? "success" : "warning",
      });
      await loadScreen("/database-import", true);
      return result;
    },
    [addAdminNotification, loadScreen, session]
  );

  const handleDatabaseImportClear = useCallback(
    async () => {
      const result = await requestJson(session, "DELETE", "/api/app/database-imports/");
      await loadScreen("/database-import", true);
      return result;
    },
    [loadScreen, session]
  );

  const handleAdminCreateExam = useCallback(
    async (payload) => {
      const result = await requestJson(session, "POST", "/api/app/exams/create/", payload);
      addAdminNotification({
        category: "Exams",
        module: "CBT Exam Builder",
        action: `Created exam ${payload?.title || "record"}.`,
        status: payload?.is_published ? "Published" : "Draft",
        priority: "High",
        tone: "success",
      });
      await Promise.all([loadScreen("/exams", true), loadScreen("/dashboard", true)]);
      return result;
    },
    [addAdminNotification, loadScreen, session]
  );

  const handleAdminUpdateExam = useCallback(
    async (examId, payload) => {
      const result = await requestJson(session, "PATCH", `/api/app/exams/${examId}/`, payload);
      addAdminNotification({
        category: "Exams",
        module: "CBT Exam Builder",
        action: `Updated exam ${payload?.title || examId}.`,
        status: payload?.is_published ? "Published" : "Updated",
        priority: "High",
        tone: "info",
      });
      await Promise.all([loadScreen("/exams", true), loadScreen("/dashboard", true)]);
      return result;
    },
    [addAdminNotification, loadScreen, session]
  );

  const handleCreateExamGroup = useCallback(
    async (payload) => {
      const result = await requestJson(session, "POST", "/api/app/exam-groups/create/", payload);
      addAdminNotification({
        category: "Exams",
        module: "Exam Group Builder",
        action: `Created exam group ${payload?.title || "record"}.`,
        status: payload?.is_published ? "Published" : "Draft",
        priority: "High",
        tone: "success",
      });
      await Promise.all([loadScreen("/exams", true), loadScreen("/dashboard", true)]);
      return result;
    },
    [addAdminNotification, loadScreen, session]
  );

  const handleLoadGradingScales = useCallback(
    async () => requestJson(session, "GET", "/api/app/results/grades/"),
    [session]
  );

  const handleSaveGradingScale = useCallback(
    async (payload) => {
      const result = await requestJson(session, "POST", "/api/app/results/grades/", payload);
      addAdminNotification({
        category: "Exams",
        module: "Grading System",
        action: `Saved grade ${payload?.letter || ""}.`,
        status: "Saved",
        priority: "Normal",
        tone: "success",
      });
      return result;
    },
    [addAdminNotification, session]
  );

  const handleDeleteGradingScale = useCallback(
    async (scaleId) => {
      const result = await requestJson(session, "DELETE", `/api/app/results/grades/${scaleId}/`);
      addAdminNotification({
        category: "Exams",
        module: "Grading System",
        action: result?.message || "Deleted a grade band.",
        status: "Deleted",
        priority: "Normal",
        tone: "warning",
      });
      return result;
    },
    [addAdminNotification, session]
  );

  const handleCreateTimetableEntry = useCallback(
    async (payload) => {
      const result = await requestJson(session, "POST", "/api/app/timetables/create/", payload);
      addAdminNotification({
        category: "Academics",
        module: "Timetable",
        action: `Added a timetable entry for ${result?.entry?.class_name || "a class"}.`,
        status: "Scheduled",
        priority: "Normal",
        tone: "success",
      });
      await loadScreen("/timetables", true);
      return result;
    },
    [addAdminNotification, loadScreen, session]
  );

  const handleUpdateTimetableEntry = useCallback(
    async (entryId, payload) => {
      const result = await requestJson(session, "PATCH", `/api/app/timetables/${entryId}/`, payload);
      await loadScreen("/timetables", true);
      return result;
    },
    [loadScreen, session]
  );

  const handleDeleteTimetableEntry = useCallback(
    async (entryId) => {
      const result = await requestJson(session, "DELETE", `/api/app/timetables/${entryId}/`);
      addAdminNotification({
        category: "Academics",
        module: "Timetable",
        action: "Removed a timetable entry.",
        status: "Removed",
        priority: "Low",
        tone: "info",
      });
      await loadScreen("/timetables", true);
      return result;
    },
    [addAdminNotification, loadScreen, session]
  );

  // Delete every lesson of one class. There is no bulk endpoint, so the existing
  // per-lesson DELETE is called one after another (never in parallel, which some
  // databases turn into lock errors) and the screen reloads once at the end.
  const handleDeleteClassTimetable = useCallback(
    async (entryIds) => {
      let removed = 0;
      for (const entryId of entryIds) {
        try {
          // eslint-disable-next-line no-await-in-loop
          await requestJson(session, "DELETE", `/api/app/timetables/${entryId}/`);
          removed += 1;
        } catch {
          // keep going: the summary below reports how many were removed
        }
      }
      if (removed) {
        addAdminNotification({
          category: "Academics",
          module: "Timetable",
          action: `Deleted a class timetable (${removed} ${removed === 1 ? "lesson" : "lessons"}).`,
          status: "Removed",
          priority: "Low",
          tone: "info",
        });
      }
      await loadScreen("/timetables", true);
      if (removed < entryIds.length) {
        throw new Error(`Only ${removed} of ${entryIds.length} lessons could be deleted. Please try again.`);
      }
      return { removed };
    },
    [addAdminNotification, loadScreen, session]
  );

  const handleSaveTimetableSettings = useCallback(
    async (payload) => {
      const result = await requestJson(session, "PATCH", "/api/app/timetables/settings/", payload);
      await loadScreen("/timetables", true);
      return result;
    },
    [loadScreen, session]
  );

  const handleGenerateTimetable = useCallback(
    async (payload) => {
      const result = await requestJson(session, "POST", "/api/app/timetables/generate/", payload || {});
      addAdminNotification({
        category: "Academics",
        module: "Timetable",
        action: result?.message || "Generated timetable entries for empty slots.",
        status: "Scheduled",
        priority: "Normal",
        tone: "success",
      });
      await loadScreen("/timetables", true);
      return result;
    },
    [addAdminNotification, loadScreen, session]
  );

  const handleAccountDeletionRequest = useCallback(async () => {
    const result = await requestJson(session, "POST", "/api/app/account/deletion-request/");
    setScreenData((previous) => ({
      ...previous,
      "/settings": {
        ...(previous["/settings"] || {}),
        account_deletion: result.account_deletion,
      },
    }));
    return result;
  }, [session]);

  const handleAccountDeletionCancel = useCallback(async () => {
    const result = await requestJson(session, "DELETE", "/api/app/account/deletion-request/");
    setScreenData((previous) => ({
      ...previous,
      "/settings": {
        ...(previous["/settings"] || {}),
        account_deletion: result.account_deletion,
      },
    }));
    return result;
  }, [session]);

  const handleAdminDeleteExam = useCallback(
    async (examId) => {
      const result = await requestJson(session, "DELETE", `/api/app/exams/${examId}/`);
      addAdminNotification({
        category: "Exams",
        module: "CBT Exam Builder",
        action: `Deleted exam ${examId}.`,
        status: "Deleted",
        priority: "High",
        tone: "warning",
      });
      await Promise.all([loadScreen("/exams", true), loadScreen("/results", true), loadScreen("/dashboard", true)]);
      return result;
    },
    [addAdminNotification, loadScreen, session]
  );

  const handleSearchReport = useCallback(
    async (studentId, termId) => {
      const trimmed = String(studentId || "").trim();
      if (!trimmed) {
        throw new Error("Enter a student ID first.");
      }
      const params = new URLSearchParams({ student_id: trimmed });
      if (termId) params.set("term_id", termId);
      const result = await requestJson(session, "GET", `/api/app/results/?${params.toString()}`);
      setScreenData((previous) => ({ ...previous, "/results": result }));
      return result;
    },
    [session]
  );

  // Admin-facing twins of the teacher dashboard's own result handlers
  // (handleTeacherSubmitScore/handleTeacherPushResults/
  // handleTeacherClassStudents, further below) - same backend endpoints,
  // now admin-accessible too (see submit_subject_score/
  // push_results_to_admin), but refreshed through the admin app's
  // per-route screenData cache instead of the teacher app's single
  // loadDashboard(). Declared here (not alongside their teacher twins)
  // because AdminResultsScreen's render below needs them in scope.
  const handleAdminSubmitScore = useCallback(
    async (payload) => {
      const result = await postJson(session, "/api/app/results/submit/", payload);
      await loadScreen("/results", true);
      return result;
    },
    [loadScreen, session]
  );

  const handleAdminPushResults = useCallback(
    async (payload) => {
      const result = await postJson(session, "/api/app/results/push/", payload);
      await loadScreen("/results", true);
      return result;
    },
    [loadScreen, session]
  );

  const handleAdminResultsSnapshot = useCallback(
    async () => requestJson(session, "GET", "/api/app/results/"),
    [session]
  );

  const handleAdminClassStudents = useCallback(
    async (classId = "", subjectId = "") => {
      const params = new URLSearchParams();
      if (classId) params.set("class_id", classId);
      if (subjectId) {
        params.set("context", "results");
        params.set("subject_id", subjectId);
      }
      const query = params.toString() ? `?${params.toString()}` : "";
      return requestJson(session, "GET", `/api/app/attendance/class-students/${query}`);
    },
    [session]
  );

  const handleSendReportSms = useCallback(
    async ({ phones, report }) => {
      const result = await requestJson(session, "POST", "/api/app/messages/send/", {
        target: "report_card_sms",
        phone: phones[0],
        report_data: report,
      });
      return result;
    },
    [session]
  );

  const handleStudentSearch = useCallback(
    async (query) => requestJson(session, "GET", `/api/app/students/search/?q=${encodeURIComponent(query)}`),
    [session]
  );

  // SMS Wallet -> "Send report cards to a whole class". With no ids it returns
  // just the class/term pickers and the wallet balance.
  const handleLoadReportCardRecipients = useCallback(
    async (classId, termId) => {
      const params = new URLSearchParams();
      if (classId) params.set("class_id", classId);
      if (termId) params.set("term_id", termId);
      const query = params.toString();
      return requestJson(session, "GET", `/api/app/results/report-cards/recipients/${query ? `?${query}` : ""}`);
    },
    [session]
  );

  const handleSendReportCardBatch = useCallback(
    async ({ classId, termId, studentIds }) =>
      requestJson(session, "POST", "/api/app/results/report-cards/send/", {
        class_id: classId,
        term_id: termId,
        student_ids: studentIds,
      }),
    [session]
  );

  const handleReportCardsSent = useCallback(
    async (totals) => {
      addAdminNotification({
        category: "Results",
        module: "SMS Wallet",
        action: `Sent report cards to ${totals?.sent || 0} guardian(s) by SMS.`,
        status: totals?.failed || totals?.not_sent ? "Partial" : "Success",
        priority: "Medium",
        tone: totals?.failed || totals?.not_sent ? "warning" : "success",
      });
      // The wallet balance and the recent-transactions list just changed.
      await loadScreen("/sms-wallet", true);
    },
    [addAdminNotification, loadScreen]
  );

  const handleLoadBroadsheet = useCallback(
    async (classId, termId) => {
      const result = await requestJson(
        session, "GET",
        `/api/app/results/?class_id=${encodeURIComponent(classId)}&term_id=${encodeURIComponent(termId)}`
      );
      setScreenData((previous) => ({ ...previous, "/results": result }));
      return result;
    },
    [session]
  );

  const handleLoadBroadsheetParents = useCallback(
    async (classId) => requestJson(session, "GET", `/api/app/results/broadsheet/parents/?class_id=${encodeURIComponent(classId)}`),
    [session]
  );

  const handleSendBroadsheet = useCallback(
    async ({ classId, termId, parentIds }) => {
      const result = await requestJson(session, "POST", "/api/app/results/broadsheet/send/", {
        class_id: classId,
        term_id: termId,
        parent_ids: parentIds,
      });
      addAdminNotification({
        category: "Results",
        module: "Class Broadsheet",
        action: `Shared the class broadsheet with ${result?.sent || 0} parent(s).`,
        status: "Success",
        priority: "Medium",
        tone: "success",
      });
      return result;
    },
    [addAdminNotification, session]
  );

  const handleReviewResultBatch = useCallback(
    async (batchId, nextStatus) => {
      const result = await requestJson(session, "POST", `/api/app/results/batches/${batchId}/review/`, { status: nextStatus });
      addAdminNotification({
        category: "Exams",
        module: "Published Student Results",
        action: nextStatus === "published"
          ? `Published student result batch ${batchId}. Students can now view the result.`
          : `Reviewed student result batch ${batchId} and set status to ${nextStatus}.`,
        status: nextStatus === "published" ? "Success" : "Info",
        priority: nextStatus === "published" ? "High" : "Medium",
        tone: nextStatus === "published" ? "success" : "info",
      });
      await Promise.all([loadScreen("/results", true), loadScreen("/dashboard", true)]);
      return result;
    },
    [addAdminNotification, loadScreen, session]
  );

  const handleDeleteResultBatch = useCallback(
    async (batchId) => {
      const result = await requestJson(session, "DELETE", `/api/app/results/batches/${batchId}/`);
      await Promise.all([loadScreen("/results", true), loadScreen("/dashboard", true)]);
      return result;
    },
    [loadScreen, session]
  );

  const handleViewResultBatch = useCallback(
    async (batchId) => requestJson(session, "GET", `/api/app/results/batches/${batchId}/`),
    [session]
  );

  const handleEditResultBatchScore = useCallback(
    async (batchId, scoreId, payload) => requestJson(session, "PATCH", `/api/app/results/batches/${batchId}/scores/${scoreId}/`, payload),
    [session]
  );

  const handleLoadTranscript = useCallback(
    async (studentId, options = {}) => requestJson(session, "GET", `/api/app/documents/transcripts/${studentId}/${options.generate ? "?generate=true" : ""}`),
    [session]
  );

  const handleSaveTranscript = useCallback(
    async (studentId, payload) => requestJson(session, "PATCH", `/api/app/documents/transcripts/${studentId}/`, payload),
    [session]
  );

  const handleLoadTestimonial = useCallback(
    async (studentId, options = {}) => requestJson(session, "GET", `/api/app/documents/testimonials/${studentId}/${options.generate ? "?generate=true" : ""}`),
    [session]
  );

  const handleSaveTestimonial = useCallback(
    async (studentId, payload) => requestJson(session, "PATCH", `/api/app/documents/testimonials/${studentId}/`, payload),
    [session]
  );

  const data = screenData[activePath];
  const loading = Boolean(screenLoading[activePath]);
  const error = screenError[activePath] || "";
  const handleLoadMoreStudents = useCallback(
    async (classId, offset) => {
      const params = new URLSearchParams({ offset: String(offset) });
      if (classId) params.set("class_id", classId);
      const searchAtRequestTime = studentSearchRef.current;
      if (searchAtRequestTime) params.set("q", searchAtRequestTime);
      studentsLoadingMoreRef.current = true;
      try {
        const result = await requestJson(session, "GET", `/api/app/students/?${params.toString()}`);
        // Only drop this page if the admin actually switched class/search while
        // it was on its way - appending it now would mix results. An unrelated
        // background refresh of the same view (the active-screen poll, or the
        // data-mutation sweep after some other save finishing anywhere in the
        // app) also reloads "/students" and bumps the shared request counter,
        // but that alone isn't a reason to discard this page - it used to be
        // checked here too, which silently dropped "View more" any time a save
        // elsewhere landed while this fetch was in flight.
        if (
          String(classId || "") !== studentClassFilterRef.current ||
          searchAtRequestTime !== studentSearchRef.current
        ) {
          return result;
        }
        setScreenData((previous) => {
          const current = previous["/students"] || {};
          const known = new Set((current.students || []).map((student) => student.id));
          return {
            ...previous,
            "/students": {
              ...current,
              ...result,
              students: [...(current.students || []), ...(result.students || []).filter((student) => !known.has(student.id))],
            },
          };
        });
        return result;
      } finally {
        studentsLoadingMoreRef.current = false;
      }
    },
    [session]
  );
  const activeSchool = data?.school || data?.local_data?.school || null;
  const schoolName =
    activeSchool?.name ||
    screenData["/settings"]?.school?.name ||
    session?.schoolName ||
    session?.school_code ||
session?.schoolCode ||
    "School OS";
  const schoolBrand = resolveSchoolBrand(activeSchool, screenData["/settings"]?.school, screenData["/dashboard"]?.school, session?.school, session);
  const adminGroupLabels = academicGroupLabels(schoolBrand);
  const displayRoutes = useMemo(
    () =>
      visibleRoutes.map((route) => ({
        ...route,
        label: route.path === "/classes" ? adminGroupLabels.plural : route.label,
        children: route.children?.map((child) => ({
          ...child,
          label: child.path === "/classes" ? adminGroupLabels.plural : child.label,
        })),
      })),
    [adminGroupLabels.plural, visibleRoutes]
  );

  useEffect(() => {
    document.title = schoolBrand.name;
    document.querySelector('meta[name="apple-mobile-web-app-title"]')?.setAttribute("content", schoolBrand.name);
    window.schoolDomPWA?.setBrand?.(schoolBrand);
  }, [schoolBrand.name, schoolBrand.logo]);

const unreadNotificationsCount =
    Number(screenData["/messages"]?.summary?.unread_notifications ?? screenData["/dashboard"]?.metrics?.unread_notifications ?? 0) +
    Number(screenData["/messages"]?.summary?.unread_inbox ?? 0) +
    adminActivityRecords.filter((item) => !item.isRead).length;

const unreadInboxCount = Number(screenData["/messages"]?.summary?.unread_inbox ?? 0);

  let content = null;
  if (activePath === "/dashboard") {
    // The admin home page is now the AI-first assistant screen (product
    // decision) rather than the metrics/announcements view. That older
    // view still exists as AdminScreens.jsx's AdminDashboardScreen if it's
    // ever needed again - just swap the component below. It still reads
    // the same /api/app/dashboard/ payload (data/loading/error below) for
    // the stat cards at the top of the page.
    content = (
      <AdminAiAssistantScreen
        session={session}
        data={data}
        loading={loading}
        error={error}
        onRetry={handleRetry}
        onSignOut={onSignOut}
      />
    );
  } else if (activePath === "/performance-heatmap") {
    content = (
      <AdminPerformanceHeatmapScreen
        data={data}
        loading={loading}
        error={error}
        onRetry={handleRetry}
      />
    );
  } else if (activePath === "/attendance-analytics") {
    // Self-fetches via its own date-driven requestJson calls rather than the
    // generic screenData/loadScreen flow, since the admin controls which
    // date is being viewed client-side - same pattern as the trait-catalog
    // self-fetch elsewhere in AdminScreens.jsx.
    content = <AttendanceAnalyticsOverviewScreen session={session} />;
  } else if (activePath === "/attendance-analytics/daily") {
    content = <AttendanceAnalyticsDailyScreen session={session} />;
  } else if (activePath === "/attendance-analytics/term") {
    content = <AttendanceAnalyticsTermScreen session={session} />;
  } else if (activePath === "/finance") {
    content = (
      <AdminFinanceScreen
        data={data}
        school={screenData["/settings"]?.school || screenData["/dashboard"]?.school || session?.school}
        loading={loading}
        error={error}
        onRetry={handleRetry}
        onWithdraw={handleAdminWithdraw}
        onPaymentAccountSave={handleAdminPaymentAccountSave}
        onPaystackSubaccountSetup={handleAdminPaystackSubaccountSetup}
        onRequestSubaccountOtp={handleAdminRequestSubaccountOtp}
        onClassFeeSave={handleAdminClassFeeSave}
        onClassFeeDelete={handleAdminClassFeeDelete}
        onBillsLoad={handleAdminBillsLoad}
        onBillSave={handleAdminBillSave}
        onBillPublish={handleAdminBillPublish}
        onBillDuplicate={handleAdminBillDuplicate}
        onBillDelete={handleAdminBillDelete}
        onBillRecipientsLoad={handleAdminBillRecipientsLoad}
        onBillSend={handleAdminBillSend}
        onRecurringPlansLoad={handleAdminRecurringPlansLoad}
        onRecurringPlanSave={handleAdminRecurringPlanSave}
        onRecurringPlanDelete={handleAdminRecurringPlanDelete}
        onRecurringPlanEnroll={handleAdminRecurringPlanEnroll}
        onOneTimeChargesLoad={handleAdminOneTimeChargesLoad}
        onOneTimeChargeSave={handleAdminOneTimeChargeSave}
        onOneTimeChargeDelete={handleAdminOneTimeChargeDelete}
        onOneTimeChargeApply={handleAdminOneTimeChargeApply}
        onStudentFeeSave={handleAdminStudentFeeSave}
        onApplyWalletCredit={handleAdminApplyWalletCreditToFee}
        onPurchaseCredits={handleActivationCreditPurchase}
        onVerifyCredits={handleActivationCreditVerify}
        onAssignCredits={handleActivationCreditAssign}
        onCreditSettings={handleActivationCreditSettings}
        onRunAutoCredits={handleActivationCreditRunAuto}
        onIncludeCredit={handleActivationCreditInclude}
        onBankPaymentsIngest={handleBankPaymentsIngest}
        onCashPaymentRecord={handleCashPaymentRecord}
        onPaymentReceiptPreview={handlePaymentReceiptPreview}
        onPaymentReceiptResend={handlePaymentReceiptResend}
        onLiveRefresh={handleFinanceLiveRefresh}
        statementState={financeStatementState}
        onStatementStateChange={handleFinanceStatementStateChange}
        session={session}
      />
    );
  } else if (activePath === "/expenses") {
    content = (
      <AdminExpenseTrackerScreen
        data={data}
        school={screenData["/settings"]?.school || screenData["/dashboard"]?.school || session?.school}
        loading={loading}
        error={error}
        onRetry={handleRetry}
        onCreate={handleAdminExpenseCreate}
        onDelete={handleAdminExpenseDelete}
        onSettle={handleAdminExpenseSettle}
        onCreatePayslip={handleAdminExpenseCreatePayslip}
        onSendPayslip={handleAdminExpensePayslipSend}
        onLoadStaffOptions={handleLoadHrStaffOptions}
      />
    );
  } else if (activePath === "/inventory") {
    content = (
      <AdminInventoryScreen
        data={data}
        loading={loading}
        error={error}
        onRetry={handleRetry}
        session={session}
      />
    );
  } else if (activePath === "/alumni") {
    content = (
      <AdminAlumniScreen
        data={data}
        loading={loading}
        error={error}
        onRetry={handleRetry}
        session={session}
      />
    );
  } else if (activePath === "/hr-self-service") {
    content = (
      <StaffSelfServicePanel
        session={session}
        initialData={data}
        standalone
        onRefresh={() => loadScreen("/hr-self-service", true)}
      />
    );
  } else if (activePath === "/hr") {
    content = (
      <AdminHRPayrollScreen
        data={data}
        loading={loading}
        error={error}
        onRetry={handleRetry}
        onMarkAttendance={handleMarkHrAttendance}
        onMarkAttendanceManual={handleMarkHrAttendanceManual}
        onCreateLeave={handleCreateHrLeave}
        onReviewLeave={handleReviewHrLeave}
        onCreateAdvance={handleCreateHrAdvance}
        onReviewAdvance={handleReviewHrAdvance}
      />
    );
  } else if (activePath === "/payroll") {
    content = (
      <AdminPayrollScreen
        data={data}
        loading={loading}
        error={error}
        onRetry={handleRetry}
        session={session}
      />
    );
  } else if (activePath === "/non-teaching-staff") {
    content = (
      <AdminNonTeachingStaffScreen
        data={data}
        loading={loading}
        error={error}
        onRetry={handleRetry}
        onCreateStaff={handleCreateHrStaff}
        onUpdateStaff={handleUpdateHrStaff}
        onDownloadTeachers={handleDownloadHrTeachers}
        onDownloadSharedQr={handleDownloadSharedStaffQr}
        countries={countriesList}
        defaultCountryCode={screenData["/settings"]?.school?.country || "NG"}
      />
    );
  } else if (activePath === "/hr/activity") {
    content = (
      <AdminHRPayrollScreen
        data={data}
        loading={loading}
        error={error}
        onRetry={handleRetry}
        onMarkAttendance={handleMarkHrAttendance}
        onMarkAttendanceManual={handleMarkHrAttendanceManual}
        onCreateLeave={handleCreateHrLeave}
        onReviewLeave={handleReviewHrLeave}
        onCreateAdvance={handleCreateHrAdvance}
        onReviewAdvance={handleReviewHrAdvance}
      />
    );
  } else if (activePath === "/attendance") {
    content = <AttendanceModule session={session} />;
  } else if (activePath === "/messages") {
    content = (
      <AdminMessagesScreen
        user={session?.user}
        data={data}
        loading={loading}
        error={error}
        onRetry={handleRetry}
        onSendMessage={handleSendMessage}
        onMarkRead={handleMarkMessageRead}
        onDelete={handleDeleteMessage}
        onLoadGroupDetail={handleLoadGroupDetail}
        onSendGroupMessage={handleSendGroupMessage}
        onMarkGroupRead={handleMarkGroupRead}
        onCreateGroup={handleCreateGroup}
        onUpdateGroup={handleUpdateGroup}
        onDeleteGroup={handleDeleteGroup}
        onAddGroupMembers={handleAddGroupMembers}
        onRemoveGroupMember={handleRemoveGroupMember}
        onAddGroupClass={handleAddGroupClass}
        onSearchStaffOptions={handleSearchGroupStaffOptions}
        onLoadDepartments={handleLoadMessageDepartments}
      />
    );
  } else if (activePath === "/students") {
    content = (
      <AdminStudentsScreen
        data={data}
        loading={loading}
        error={error}
        onRetry={handleRetry}
        onCreate={handleCreateStudent}
        onUpdate={handleUpdateStudent}
        onDelete={handleDeleteStudent}
        initialClassFilter={studentClassFilter}
        onClassFilterChange={handleStudentClassFilterChange}
        initialSearchTerm={studentSearchTerm}
        onSearchChange={handleStudentSearchChange}
        onLoadMoreStudents={handleLoadMoreStudents}
        onActivityTitleSave={handleSaveStudentActivityTitle}
        onActivityTitleDeactivate={handleDeactivateStudentActivityTitle}
        session={session}
        school={screenData["/settings"]?.school || screenData["/dashboard"]?.school || session?.school}
        countries={countriesList}
        defaultCountryCode={screenData["/settings"]?.school?.country || "NG"}
      />
    );
  } else if (activePath === "/parents") {
    content = (
      <AdminParentsScreen
        data={data}
        loading={loading}
        error={error}
        onRetry={handleRetry}
        onUpdate={handleUpdateParent}
        onDelete={handleDeleteParent}
        school={screenData["/settings"]?.school || screenData["/dashboard"]?.school || session?.school}
        session={session}
        countries={countriesList}
        defaultCountryCode={screenData["/settings"]?.school?.country || "NG"}
      />
    );
  } else if (activePath === "/sms-wallet") {
    content = (
      <AdminSmsWalletScreen
        data={data}
        loading={loading}
        error={error}
        onRetry={handleRetry}
        onPurchase={handleSmsBundlePurchase}
        onVerifyPurchase={handleSmsBundleVerify}
        onCancelPurchase={handleSmsBundleCancel}
        session={session}
        school={screenData["/settings"]?.school || screenData["/dashboard"]?.school || session?.school}
        parentsData={screenData["/parents"]}
        onSearchReport={handleSearchReport}
        onSendReportSms={handleSendReportSms}
        onLoadReportCardRecipients={handleLoadReportCardRecipients}
        onSendReportCardBatch={handleSendReportCardBatch}
        onReportCardsSent={handleReportCardsSent}
      />
    );
  } else if (activePath === "/id-cards") {
    content = (
      <AdminIdCardsScreen
        data={data}
        loading={loading}
        error={error}
        onRetry={handleRetry}
        session={session}
        school={schoolBrand}
      />
    );
  } else if (activePath === "/documents") {
    content = (
      <AdminDocumentsScreen
        data={data}
        loading={loading}
        error={error}
        onRetry={handleRetry}
        school={schoolBrand}
        onLoadTranscript={handleLoadTranscript}
        onLoadTestimonial={handleLoadTestimonial}
        onSaveTranscript={handleSaveTranscript}
        onSaveTestimonial={handleSaveTestimonial}
        onStudentSearch={handleStudentSearch}
      />
    );
  } else if (activePath === "/document-customization") {
    content = (
      <AdminDocumentCustomizationScreen
        data={data}
        loading={loading}
        error={error}
        onRetry={handleRetry}
        school={schoolBrand}
        session={session}
        onSave={handleSaveDocumentTheme}
      />
    );
  } else if (activePath === "/teachers") {
    content = (
      <AdminTeachersScreen
        data={data}
        loading={loading}
        error={error}
        onRetry={handleRetry}
        onCreate={handleCreateTeacher}
        onUpdate={handleUpdateTeacher}
        onDelete={handleDeleteTeacher}
        school={screenData["/settings"]?.school || screenData["/dashboard"]?.school || session?.school}
        countries={countriesList}
        defaultCountryCode={screenData["/settings"]?.school?.country || "NG"}
      />
    );
  } else if (activePath === "/enrollments") {
    content = (
      <AdminEnrollmentsScreen
        data={data}
        loading={loading}
        error={error}
        onRetry={handleRetry}
        onCreate={handleCreateEnrollment}
      />
    );
  } else if (activePath === "/classes") {
    content = (
      <AdminClassesScreen
        data={data}
        loading={loading}
        error={error}
        onRetry={handleRetry}
        onCreate={handleCreateClass}
        onUpdate={handleUpdateClass}
        onDelete={handleDeleteClass}
        onBulkPromotion={handleBulkClassPromotion}
        onCreateSubject={handleCreateSubject}
        onDeleteSubject={handleDeleteSubject}
        school={screenData["/settings"]?.school || screenData["/dashboard"]?.school || session?.school}
      />
    );
  } else if (activePath === "/exams") {
    const examLicense = data?.license;
    const cbtLicenseLocked = Boolean(data) && Boolean(examLicense) && !examLicense.is_active;
    content = cbtLicenseLocked ? (
      <CbtLicenseLockScreen
        license={examLicense}
        onActivate={handleLicenseActivate}
        onPurchase={handleLicensePurchase}
        onVerifyPurchase={handleLicenseVerifyPurchase}
      />
    ) : (
      <AdminExamResultsScreen
        data={data}
        loading={loading}
        error={error}
        onRetry={handleRetry}
        onUpload={handleUploadExamResults}
        onDeleteResult={handleDeleteExamResult}
        onDeleteExam={handleAdminDeleteExam}
        session={session}
        onCreateExam={handleAdminCreateExam}
        onUpdateExam={handleAdminUpdateExam}
        onCreateExamGroup={handleCreateExamGroup}
        onLoadGradingScales={handleLoadGradingScales}
        onSaveGradingScale={handleSaveGradingScale}
        onDeleteGradingScale={handleDeleteGradingScale}
        onPublishAllPreview={handlePublishAllResultsPreview}
        onPublishAll={handlePublishAllResults}
      />
    );
  } else if (activePath === "/timetables") {
    content = (
      <AdminTimetablesScreen
        data={data}
        loading={loading}
        error={error}
        onRetry={handleRetry}
        onCreate={handleCreateTimetableEntry}
        onUpdate={handleUpdateTimetableEntry}
        onDelete={handleDeleteTimetableEntry}
        onDeleteClass={handleDeleteClassTimetable}
        onSaveSettings={handleSaveTimetableSettings}
        onGenerate={handleGenerateTimetable}
      />
    );
  } else if (activePath === "/results") {
    content = (
      <AdminResultsScreen
        data={data}
        loading={loading}
        error={error}
        onRetry={handleRetry}
        onSearch={handleSearchReport}
        onReviewBatch={handleReviewResultBatch}
        onDeleteBatch={handleDeleteResultBatch}
        onViewBatch={handleViewResultBatch}
        onEditBatchScore={handleEditResultBatchScore}
        onSendSms={handleSendReportSms}
        onLoadBroadsheet={handleLoadBroadsheet}
        onLoadBroadsheetParents={handleLoadBroadsheetParents}
        onSendBroadsheet={handleSendBroadsheet}
        onSubmitScore={handleAdminSubmitScore}
        onPushResults={handleAdminPushResults}
        onLoadResultsSnapshot={handleAdminResultsSnapshot}
        onLoadClassStudents={handleAdminClassStudents}
        session={session}
      />
    );
  } else if (activePath === "/database-import") {
    content = (
      <AdminDatabaseImportScreen
        data={data}
        loading={loading}
        error={error}
        onRetry={handleRetry}
        onUpload={handleDatabaseImportUpload}
        onClear={handleDatabaseImportClear}
      />
    );
  } else if (activePath === "/loan-application") {
    content = (
      <AdminLoanApplicationScreen
        data={data}
        loading={loading}
        error={error}
        onRetry={handleRetry}
        onSubmit={handleSubmitLoanApplication}
      />
    );
  } else if (activePath === "/compliance") {
    content = (
      <AdminComplianceScreen
        data={data}
        user={session?.user}
        loading={loading}
        error={error}
        onRetry={handleRetry}
        onSave={handleSaveSettings}
      />
    );
  } else if (activePath === "/license") {
    content = (
      <AdminLicenseScreen
        data={data}
        loading={loading}
        error={error}
        onRetry={handleRetry}
        onActivate={handleLicenseActivate}
        onPurchase={handleLicensePurchase}
        onVerifyPurchase={handleLicenseVerifyPurchase}
      />
    );
  } else if (activePath === "/service-agreement") {
    content = (
      <AdminServiceAgreementScreen
        data={data}
        loading={loading}
        error={error}
        onRetry={handleRetry}
        onSave={handleSaveServiceAgreement}
      />
    );
  } else {
    content = (
      <AdminSettingsScreen
        data={data}
        user={session?.user}
        session={session}
        loading={loading}
        error={error}
        onRetry={handleRetry}
        onSave={handleSaveSettings}
        onRequestAccountDeletion={handleAccountDeletionRequest}
        onCancelAccountDeletion={handleAccountDeletionCancel}
        themePreference={themePreference}
        onThemeChange={onThemeChange}
        countries={countriesList}
        highlightField={settingsHighlight}
        onHighlightConsumed={() => setSettingsHighlight("")}
      />
            );
  }

  const currentPageTitle = (() => {
    const route = displayRoutes.find((item) => item.path === activePath);
    if (route) return route.label;
    for (const parentRoute of displayRoutes) {
      if (parentRoute.children) {
        const childRoute = parentRoute.children.find((child) => child.path === activePath);
        if (childRoute) return childRoute.label;
      }
    }
    return "Dashboard";
  })();

  // SchoolGate gating - overrides whatever screen the chain above picked,
  // regardless of which branch matched, so every current and future route
  // is covered by this one check rather than needing its own guard.
  if (isSchoolGateSchool && !SCHOOLGATE_ALLOWED_PATHS.has(activePath)) {
    content = <SchoolGateLocked pageTitle={currentPageTitle} onActivate={handleSchoolGateActivate} />;
  } else if (
    isSchoolGateSchool &&
    !SCHOOLGATE_PAYMENT_EXEMPT_PATHS.has(activePath) &&
    schoolGateBilling &&
    !schoolGateBilling.is_unlocked
  ) {
    // Hard block until paid - device fee + this term's subscription both
    // clear - even for the four modules the plan itself allows.
    content = <SchoolGateLocked pageTitle={currentPageTitle} reason="unpaid" />;
  }

  const routeByPath = useMemo(() => {
    const map = {};
    for (const r of displayRoutes) {
      map[r.path] = r;
      if (r.children) for (const c of r.children) map[c.path] = c;
    }
    return map;
  }, [displayRoutes]);

  const sectionedNav = useMemo(() => {
    const used = new Set();
    const navSections = isAccountant ? ACCOUNTANT_NAV_SECTIONS : ADMIN_NAV_SECTIONS;
    const sections = navSections.map(({ label, paths }) => {
      const routes = paths.map((p) => routeByPath[p]).filter(Boolean);
      routes.forEach((r) => used.add(r.path));
      return { label, routes };
    }).filter((s) => s.routes.length > 0);
    const remaining = displayRoutes.filter((r) => !used.has(r.path));
    if (remaining.length) sections.push({ label: "More", routes: remaining });
    return sections;
  }, [displayRoutes, routeByPath]);

  const sidebarSearchItems = useMemo(() => {
    const items = [];
    for (const { label: sectionLabel, routes } of sectionedNav) {
      for (const route of routes) {
        if (route.children) {
          for (const child of route.children) {
            items.push({
              id: child.path,
              label: child.label,
              section: sectionLabel,
              group: route.label,
              icon: ADMIN_ROUTE_ICONS[child.path],
            });
          }
        } else {
          items.push({
            id: route.path,
            label: route.label,
            section: sectionLabel,
            icon: ADMIN_ROUTE_ICONS[route.path],
          });
        }
      }
    }
    return items;
  }, [sectionedNav]);

  const handleSidebarSearchSelect = useCallback(
    (item) => {
      onNavigate(item.id);
      setNavOpen(false);
      setDropdownOpen(null);
    },
    [onNavigate]
  );

  const renderNavRoute = (route, isChild = false) => {
    const IconComp = ADMIN_ROUTE_ICONS[route.path];
    if (route.children) {
      const isOpen = dropdownOpen === route.path;
      const hasActive = route.children.some((c) => activePath === c.path);
      const hasUnreadMessages = route.children.some((c) => c.path === "/messages") && unreadInboxCount > 0;
      return (
        <div key={route.path} className="nav-dropdown">
          <button
            type="button"
            className={`nav-item nav-item-parent ${isOpen ? "dropdown-open" : ""} ${hasActive ? "active" : ""}`}
            onClick={() => setDropdownOpen(isOpen ? null : route.path)}
          >
            <span className="nav-item-icon">
              {IconComp ? <IconComp size={17} strokeWidth={1.8} /> : null}
            </span>
            <span className="nav-item-label">{t(route.label)}</span>
            {hasUnreadMessages ? (
              <strong className="nav-badge">{unreadInboxCount > 99 ? "99+" : unreadInboxCount}</strong>
            ) : null}
            <span className="nav-chevron">
              {isOpen ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
            </span>
          </button>
          {isOpen && (
            <div className="nav-dropdown-content">
              {route.children.map((child) => {
                const ChildIcon = ADMIN_ROUTE_ICONS[child.path];
                return (
                  <button
                    key={child.path}
                    type="button"
                    className={`nav-item nav-dropdown-item ${activePath === child.path ? "active" : ""}`}
                    onClick={() => { onNavigate(child.path); setNavOpen(false); setDropdownOpen(null); }}
                  >
                    <span className="nav-item-icon">
                      {ChildIcon ? <ChildIcon size={15} strokeWidth={1.8} /> : null}
                    </span>
                    <span className="nav-item-label">{t(child.label)}</span>
                    {child.path === "/messages" && unreadInboxCount > 0 ? (
                      <strong className="nav-badge">{unreadInboxCount > 99 ? "99+" : unreadInboxCount}</strong>
                    ) : null}
                  </button>
                );
              })}
            </div>
          )}
        </div>
      );
    }
    return (
      <button
        key={route.path}
        type="button"
        className={`nav-item ${isChild ? "nav-dropdown-item" : ""} ${activePath === route.path ? "active" : ""}`}
        onClick={() => { onNavigate(route.path); setNavOpen(false); }}
      >
        <span className="nav-item-icon">
          {IconComp ? <IconComp size={17} strokeWidth={1.8} /> : null}
        </span>
        <span className="nav-item-label">{t(route.label)}</span>
        {route.path === "/messages" && unreadInboxCount > 0 ? (
          <strong className="nav-badge">{unreadInboxCount > 99 ? "99+" : unreadInboxCount}</strong>
        ) : null}
      </button>
    );
  };

  return (
    <main className={`app-shell-page ${navOpen ? "nav-open" : ""}`}>
      <aside className="app-sidebar">
        <div className="sidebar-brand">
          <SchoolBrand school={schoolBrand} subtitle={userRoleLabel(session?.user) || "Staff"} compact />
          <button type="button" className="sidebar-close-btn" onClick={() => setNavOpen(false)} aria-label="Close menu">
            <X size={18} />
          </button>
        </div>

        <SidebarSearch items={sidebarSearchItems} onSelect={handleSidebarSearchSelect} placeholder="Search pages..." />

        <nav className="app-nav" aria-label="Main navigation">
          {sectionedNav.map(({ label, routes }) => {
            const hideLabel = routes.length === 1 && routes[0].label === label;
            return (
              <div key={label} className="nav-section">
                {!hideLabel ? <p className="nav-section-label">{t(label)}</p> : null}
                {routes.map((route) => renderNavRoute(route))}
              </div>
            );
          })}
        </nav>

        <button type="button" className="sidebar-help-btn" onClick={() => setHelpOpen(true)}>
          <LifeBuoy size={15} strokeWidth={2} />
          Get Help
        </button>

        <div className="sidebar-footer">
          <div className="sidebar-user-row">
            <div className="sidebar-avatar">
              {session?.user?.profile_picture
                ? <img src={session.user.profile_picture} alt={userDisplayName(session?.user)} />
                : <span>{userInitials(session?.user)}</span>
              }
            </div>
            <div className="sidebar-user-meta">
              <p>{userDisplayName(session?.user)}</p>
              <span>{userRoleLabel(session?.user)}</span>
            </div>
            <button type="button" className="sidebar-signout-btn" onClick={onSignOut} title="Sign out">
              <LogOut size={16} strokeWidth={2} />
            </button>
          </div>
        </div>
      </aside>

      <div className="app-sidebar-overlay" role="presentation" onClick={() => setNavOpen(false)} />

      <section className="app-main">
        <header className="app-topbar">
          <div className="topbar-left">
            <button type="button" className="menu-toggle" onClick={() => setNavOpen((prev) => !prev)} aria-label="Toggle navigation">
              <Menu size={20} />
            </button>
            <div className="topbar-title-block">
              <p className="topbar-kicker">SchoolDom Platform</p>
              <h2 className="topbar-title">{t(currentPageTitle)}</h2>
            </div>
          </div>
          <div className="topbar-actions">
            <TopbarClock />
            <CurrentTermBadge session={session} showWhenEmpty />
            <Suspense fallback={null}>
              <BranchSwitcher session={session} />
            </Suspense>
            <LanguageSwitcher className="topbar-icon-btn" />
            <button
              type="button"
              className="topbar-icon-btn theme-toggle-btn"
              onClick={() => onThemeChange(themePreference === "dark" ? "light" : "dark")}
              aria-label="Toggle theme"
              title={themePreference === "dark" ? "Switch to light mode" : "Switch to dark mode"}
            >
              <ThemeModeIcon mode={themePreference === "dark" ? "light" : "dark"} className="inline-icon" />
            </button>
            <button
              type="button"
              className={`topbar-icon-btn notification-btn${unreadNotificationsCount > 0 ? " has-unread" : ""}`}
              onClick={() => setNotificationsOpen(true)}
              aria-label="Notifications"
            >
              <Bell size={18} strokeWidth={1.8} />
              {unreadNotificationsCount > 0 && (
                <strong className="topbar-badge">{unreadNotificationsCount > 99 ? "99+" : unreadNotificationsCount}</strong>
              )}
            </button>
            <div className="topbar-user-chip">
              <div className="topbar-avatar">
                {session?.user?.profile_picture
                  ? <img src={session.user.profile_picture} alt={userDisplayName(session?.user)} />
                  : <span>{userInitials(session?.user)}</span>
                }
              </div>
              <div className="topbar-user-meta">
                <p>{userDisplayName(session?.user)}</p>
                <span>{session?.user?.email}</span>
              </div>
            </div>
          </div>
        </header>

        <Suspense fallback={<ScreenState loading />}>
          {content}
        </Suspense>

        <Suspense fallback={null}>
          <TermTransitionPopup
            data={screenData["/dashboard"]?.term_transition}
            session={session}
            onNavigate={onNavigate}
            onResolved={() => loadScreen("/dashboard", true)}
          />
        </Suspense>

        <Suspense fallback={null}>
          <PhoneVerificationBanner
            visible={Boolean(screenData["/dashboard"]?.phone_verification_needed)}
            onGoToSettings={() => {
              setSettingsHighlight("phone");
              onNavigate("/settings");
            }}
          />
        </Suspense>

        {notificationsOpen ? (
          <div className="notification-drawer-overlay" role="presentation" onClick={() => setNotificationsOpen(false)}>
            <aside className="notification-drawer" role="dialog" aria-modal="true" aria-label="Admin notifications" onClick={(event) => event.stopPropagation()}>
              <AdminNotificationsCenter
                session={session}
                data={screenData["/messages"]}
                activityRecords={adminActivityRecords}
                loading={Boolean(screenLoading["/messages"])}
                error={screenError["/messages"] || ""}
                onRetry={handleNotificationsRefresh}
                onMarkRead={handleMarkMessageRead}
                onMarkActivityRead={markAdminActivityRead}
                isPopup
                onClose={() => setNotificationsOpen(false)}
              />
            </aside>
          </div>
        ) : null}

        {helpOpen ? (
          <div className="notification-drawer-overlay" role="presentation" onClick={() => setHelpOpen(false)}>
            <aside className="notification-drawer help-drawer" role="dialog" aria-modal="true" aria-label="Get help" onClick={(event) => event.stopPropagation()}>
              <div className="help-drawer-head">
                <h3>Get Help</h3>
                <button type="button" className="notification-close-button" onClick={() => setHelpOpen(false)}>
                  Close
                </button>
              </div>
              {helpTicketsLoading && !helpTickets ? <ScreenState loading /> : null}
              <Suspense fallback={<ScreenState loading />}>
                <SupportCenterPanel
                  school={screenData["/settings"]?.school || session?.school || {}}
                  tickets={helpTickets || []}
                  canEdit={screenData["/settings"]?.can_edit ?? true}
                  onSubmit={handleSubmitSupportTicket}
                />
              </Suspense>
            </aside>
          </div>
        ) : null}
      </section>
    </main>
  );
}

function DashboardHome({ session, onSignOut, themePreference, onThemeChange, onNavigate }) {
    const [data, setData] = useState(null);
const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [lastUpdated, setLastUpdated] = useState(null);
  const [isRefreshing, setIsRefreshing] = useState(false);
  const initialLoadRef = useRef(false);
  const inflightRequestRef = useRef(null);
  const role = session?.user?.role;

  useEffect(() => {
    if (typeof document === "undefined") return undefined;
    const isErrorPage = Boolean(error && !loading);
    document.body.classList.toggle("dashboard-error-active", isErrorPage);
    return () => document.body.classList.remove("dashboard-error-active");
  }, [error, loading]);

  const pollIntervalMs = useMemo(() => {
    if (role === "student") {
      return STUDENT_POLL_INTERVAL_MS;
    }
    if (role === "teacher") {
      return TEACHER_POLL_INTERVAL_MS;
    }
    return DEFAULT_POLL_INTERVAL_MS;
  }, [role]);

  const loadDashboard = useCallback(async () => {
    if (inflightRequestRef.current) {
      return inflightRequestRef.current;
    }

    setIsRefreshing(true);
    setError("");
    
      const pending = fetchDashboardSnapshot(session)
      .then((snapshot) => {
      setData(snapshot);
        setLastUpdated(new Date());
    return snapshot;
      })
      .catch((requestError) => {
      if (requestError?.authExpired || requestError?.status === 401 || requestError?.statusCode === 401) {
        onSignOut();
        return null;
      }
      setError(requestError.message || "Could not load dashboard.");
    throw requestError;
      })
      .finally(() => {
      setLoading(false);
    setIsRefreshing(false);
        inflightRequestRef.current = null;
      });

    inflightRequestRef.current = pending;
    return pending;
  }, [onSignOut, session]);

  useEffect(() => {
    if (initialLoadRef.current) {
      return;
    }
    initialLoadRef.current = true;
    loadDashboard();
  }, [loadDashboard]);

  useEffect(() => {
    const handle = setInterval(() => {
      if (document.visibilityState === "visible") {
        loadDashboard();
      }
    }, pollIntervalMs);
    return () => clearInterval(handle);
  }, [loadDashboard, pollIntervalMs]);

  useEffect(() => {
    let refreshTimer = null;
    const handleDataMutation = () => {
      window.clearTimeout(refreshTimer);
      refreshTimer = window.setTimeout(() => {
        if (document.visibilityState === "visible") {
          loadDashboard();
        }
      }, 120);
    };
    window.addEventListener(SCHOOL_DATA_MUTATED_EVENT, handleDataMutation);
    return () => {
      window.clearTimeout(refreshTimer);
      window.removeEventListener(SCHOOL_DATA_MUTATED_EVENT, handleDataMutation);
    };
  }, [loadDashboard]);

  const handlePromptResponse = useCallback(
    async (promptId, responseText) => {
      await postJson(session, "/api/app/questions/answer/", {
        prompt_id: promptId,
        response_text: responseText,
      });
      await loadDashboard();
  },
    [loadDashboard, session]
  );

  const handleCreatePrompt = useCallback(
    async (payload) => {
      const result = await postJson(session, "/api/app/questions/create/", payload);
      await loadDashboard();
      return result;
    },
    [loadDashboard, session]
  );

  const handleNotifyExam = useCallback(
async (examId, payload) => {
const result =     await postJson(session, `/api/app/exams/${examId}/notify/`, payload);
    await loadDashboard();
      return result;
  },
    [loadDashboard, session]
  );

  const handleCreateExam = useCallback(
    async (payload) => {
      try {
        const result = await postJson(session, "/api/app/exams/create/", payload);
        await loadDashboard();
        return result;
      } catch (createError) {
        if (!navigator.onLine || String(createError.message || "").toLowerCase().includes("network")) {
          queueOfflineExamCreate(payload);
          return { success: true, offline: true, message: "Exam saved offline. It will sync when internet is available." };
        }
        throw createError;
      }
    },
    [loadDashboard, session]
  );

  useEffect(() => {
    if (!session || session?.user?.role !== "teacher") return undefined;
    let syncing = false;
    const syncOfflineExamCreates = async () => {
      if (syncing || !navigator.onLine) return;
      const queue = readOfflineExamCreateQueue();
      if (!queue.length) return;
      syncing = true;
      const remaining = [];
      for (const item of queue) {
        try {
          await postJson(session, "/api/app/exams/create/", item.payload);
        } catch {
          remaining.push(item);
        }
      }
      writeOfflineExamCreateQueue(remaining);
      syncing = false;
      if (remaining.length !== queue.length) {
        await loadDashboard();
      }
    };
    window.addEventListener("online", syncOfflineExamCreates);
    syncOfflineExamCreates();
    return () => window.removeEventListener("online", syncOfflineExamCreates);
  }, [loadDashboard, session]);

  const handleUpdateExam = useCallback(
    async (examId, payload) => {
      const result = await requestJson(session, "PATCH", `/api/app/exams/${examId}/`, payload);
      await loadDashboard();
      return result;
    },
    [loadDashboard, session]
  );

  const handleMessageSend = useCallback(
async (recipientValue, subject, body, attachments = [], meetLink = "") => {
    const payload = {
        subject,
        body,
      };
      if (recipientValue) {
        payload.recipient_email = recipientValue;
      }
      if (meetLink) {
        payload.meet_link = meetLink;
      }
      attachments.forEach((file) => {
        if (!payload.attachments) payload.attachments = [];
        payload.attachments.push(file);
      });
      const result = await postJson(session, "/api/app/messages/send/", payload);
    await loadDashboard();
      return result;
  },
    [loadDashboard, session]
  );

  const handleMarkMessageRead = useCallback(
async (messageId) => {
    await requestJson(session, "POST", `/api/app/messages/${messageId}/read/`);
      await loadDashboard();
    },
    [loadDashboard, session]
  );

  const handleDeleteMessage = useCallback(
    async (messageId) => {
      await requestJson(session, "DELETE", `/api/app/messages/${messageId}/`);
    await loadDashboard();
  },
    [loadDashboard, session]
  );

  const handleStudentOfflineSubmit = useCallback(
async (examId, payload) => {
const result =     await postJson(session, `/api/app/exams/${examId}/offline-submit/`, payload);
      await loadDashboard();
      return result;
    },
    [loadDashboard, session]
  );

  const handleStudentResults = useCallback(async () => {
    return requestJson(session, "GET", "/api/app/results/my/");
  }, [session]);

  const handleTeacherCreateQuestion = useCallback(
    async (payload) => {
      const result = await postJson(session, "/api/app/exams/questions/", payload);
    await loadDashboard();
      return result;
  },
    [loadDashboard, session]
  );

  const handleTeacherGradeSubmission = useCallback(
    async (submissionId, payload) => {
      const result = await postJson(session, `/api/app/exams/submissions/${submissionId}/grade/`, payload);
      await loadDashboard();
      return result;
    },
    [loadDashboard, session]
  );

  const handleTeacherSendClassMessage = useCallback(
    async (payload) => {
      const result = await postJson(session, "/api/app/messages/send/", { ...payload, target: "class" });
      await loadDashboard();
      return result;
    },
    [loadDashboard, session]
  );

  const handleTeacherSubmitScore = useCallback(
    async (payload) => {
      const result = await postJson(session, "/api/app/results/submit/", payload);
      await loadDashboard();
      return result;
    },
    [loadDashboard, session]
  );

  const handleTeacherResultsSnapshot = useCallback(
    async () => {
      return requestJson(session, "GET", "/api/app/results/?teacher_only=1");
    },
    [session]
  );

  const handleTeacherClassStudents = useCallback(
    async (classId = "", subjectId = "") => {
      const params = new URLSearchParams();
      if (classId) params.set("class_id", classId);
      if (subjectId) {
        params.set("context", "results");
        params.set("subject_id", subjectId);
      }
      const query = params.toString() ? `?${params.toString()}` : "";
      return requestJson(session, "GET", `/api/app/attendance/class-students/${query}`);
    },
    [session]
  );

  const handleTeacherPushResults = useCallback(
    async (payload) => {
      const result = await postJson(session, "/api/app/results/push/", payload);
      await loadDashboard();
      return result;
    },
    [loadDashboard, session]
  );

  const formatLastUpdated = lastUpdated ? formatDate(lastUpdated) : null;
  const schoolBrand = resolveSchoolBrand(data?.school, session?.school, session);

  useEffect(() => {
    document.title = schoolBrand.name;
    document.querySelector('meta[name="apple-mobile-web-app-title"]')?.setAttribute("content", schoolBrand.name);
    window.schoolDomPWA?.setBrand?.(schoolBrand);
  }, [schoolBrand.name, schoolBrand.logo]);

  if (role === "student") {
    return (
<main className="student-page">
        {loading && !data ? (
          <DashboardLoader />
        ) : error ? (
      <section className="student-error-scene" aria-live="polite">
        <div className="student-error-bubbles" aria-hidden="true">
          <span className="student-error-bubble bubble-one" />
          <span className="student-error-bubble bubble-two" />
          <span className="student-error-bubble bubble-three" />
          <span className="student-error-bubble bubble-four" />
          <span className="student-error-bubble bubble-five" />
          <span className="student-error-bubble bubble-six" />
        </div>
        <article className="student-error-card">
          <div className="student-error-icon" aria-hidden="true">
            <span />
          </div>
          <p className="topbar-kicker">Connection paused</p>
          <h1>Error</h1>
          <p>{error}</p>
          <div className="student-error-actions">
            <button type="button" className="student-primary-btn" onClick={loadDashboard} disabled={isRefreshing}>
              {isRefreshing ? <><Spinner size={12} /> Checking...</> : "Try again"}
            </button>
          </div>
        </article>
      </section>
    ) : (
      <StudentWorkspace
        session={session}
        data={data}
            onPromptResponse={handlePromptResponse}
        onMessageSend={handleMessageSend}
        onMarkMessageRead={handleMarkMessageRead}
            onDeleteMessage={handleDeleteMessage}
        onOfflineSubmit={handleStudentOfflineSubmit}
        onCheckResults={handleStudentResults}
        onRefresh={loadDashboard}
        onNavigate={onNavigate}
        onSignOut={onSignOut}
        isRefreshing={isRefreshing}
        themePreference={themePreference}
        onThemeChange={onThemeChange}
      />
)}
      </main>
    );
  }

  return (
    <main className={`signup-page dashboard-page ${role === "teacher" ? "teacher-dashboard-page" : ""}`}>
      <section className="dashboard-shell">
        {role === "teacher" ? null : (
          <header className="dashboard-header">
            <div>
              <p className="topbar-kicker">{schoolBrand.name}</p>
              <h1>Dashboard</h1>
              <p>
                {session?.user?.full_name || session?.user?.email} - {role}
              </p>
              {formatLastUpdated ? <small>Updated {formatLastUpdated}</small> : null}
            </div>
            <div className="dashboard-actions">
              <button type="button" onClick={loadDashboard} disabled={isRefreshing}>
                {isRefreshing ? <><Spinner size={12} /> Refreshing...</> : "Refresh"}
              </button>
              <button type="button" onClick={onSignOut}>
                Sign out
              </button>
            </div>
          </header>
        )}

        {loading && !data ? (
          role === "teacher" ? <TeacherLoading /> : <DashboardLoader />
        ) : error ? (
          role === "teacher" ? (
            <TeacherLoadError message={error} onRetry={loadDashboard} />
          ) : (
            <div className="state-panel">
              <h3>Error</h3>
              <p>{error}</p>
            </div>
          )
        ) : role === "teacher" ? (
          <TeacherWorkspace
            session={session}
      data={data}
      onCreatePrompt={handleCreatePrompt}
            onNotifyExam={handleNotifyExam}
            onMessageSend={handleMessageSend}
            onMarkMessageRead={handleMarkMessageRead}
            onDeleteMessage={handleDeleteMessage}
            onCreateQuestion={handleTeacherCreateQuestion}
            onGradeSubmission={handleTeacherGradeSubmission}
            onClassMessageSend={handleTeacherSendClassMessage}
            onSubmitScore={handleTeacherSubmitScore}
            onLoadResults={handleTeacherResultsSnapshot}
            onLoadClassStudents={handleTeacherClassStudents}
            onPushResults={handleTeacherPushResults}
            onCreateExam={handleCreateExam}
            onUpdateExam={handleUpdateExam}
            onRefresh={loadDashboard}
            isRefreshing={isRefreshing}
            themePreference={themePreference}
            onThemeChange={onThemeChange}
            onNavigate={onNavigate}
            onSignOut={onSignOut}
          />
) : role === "staff" ? (
          <StaffSelfServicePanel
            session={session}
            initialData={data}
            standalone
            onRefresh={loadDashboard}
            onNavigate={onNavigate}
          />
) : role === "parent" ? (
          <ParentWorkspace
            session={session}
            data={data}
            onRefresh={loadDashboard}
            onSignOut={onSignOut}
            isRefreshing={isRefreshing}
            onNavigate={onNavigate}
          />
) : (
          <div className="app-panel">
            <h3>Admin dashboard ongoing</h3>
            <p>Reach out to your administrator for additional tools.</p>
          </div>
        )}
      </section>
    </main>
  );
}

// ─── Parent Dashboard ───────────────────────────────────────────────────────

function ParentWorkspace({ session, data, onRefresh, onSignOut, isRefreshing, onNavigate }) {
  return (
    <ParentDashboard
      session={session}
      data={data}
      onRefresh={onRefresh}
      onSignOut={onSignOut}
      isRefreshing={isRefreshing}
      onNavigate={onNavigate}
    />
  );
}

function ParentDashboard({ session, data, onRefresh, onSignOut, isRefreshing, onNavigate }) {
  const { t } = useTranslation();
  const dashData = data || {};
  const parent = dashData.parent || {};
  const virtualAccount = dashData.virtual_account || null;
  const summary = dashData.summary || {};
  const children = dashData.children || [];
  const recentPayments = dashData.recent_payments || [];

  const [navOpen, setNavOpen] = useState(false);
  const [activeTab, setActiveTab] = useState("dashboard");
  const [copiedField, setCopiedField] = useState("");

  const NAIRA = "₦";

  const fmt = (value) =>
    `${NAIRA}${Number(value || 0).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;

  const fmtDate = (value) => {
    if (!value) return "-";
    try { return new Date(value).toLocaleDateString([], { year: "numeric", month: "short", day: "numeric" }); }
    catch { return String(value); }
  };

  const copyField = async (value, label) => {
    if (!value) return;
    const copied = await copyToClipboard(value);
    setCopiedField(copied ? label : "");
    if (copied) setTimeout(() => setCopiedField(""), 2500);
  };

  const go = (tab) => { setActiveTab(tab); setNavOpen(false); if (onNavigate) onNavigate(`/${tab === "dashboard" ? "dashboard" : tab}`); };

  const parentSearchItems = useMemo(
    () => [
      { id: "dashboard", label: "Dashboard", icon: LayoutDashboard, section: "Parent Portal" },
      { id: "fees", label: "School Fees", icon: DollarSign, section: "Parent Portal" },
      { id: "payments", label: "Payment History", icon: BarChart2, section: "Parent Portal" },
    ],
    []
  );

  const parentName = parent.name || session?.user?.full_name || session?.user?.email || "Parent";
  const initials = userInitials({ full_name: parentName });

  const totalExpected = summary.total_expected || 0;
  const totalPaid = summary.total_paid || 0;
  const totalRemaining = summary.total_remaining || 0;
  const totalCreditBalance = summary.total_credit_balance || 0;

  return (
    <div className={`student-shell ${navOpen ? "nav-open" : ""}`}>
      <aside className="student-sidebar">
        <div className="student-sidebar-head">
          <span>{t("Parent Portal")}</span>
          <strong>{parentName}</strong>
          <small>{parent.email || session?.user?.email || "Parent"}</small>
        </div>
        <SidebarSearch items={parentSearchItems} onSelect={(item) => go(item.id)} placeholder="Search pages..." />
        <nav className="student-nav">
          <button
            type="button"
            className={`student-nav-item ${activeTab === "dashboard" ? "active" : ""}`}
            onClick={() => go("dashboard")}
          >
            <DashboardIcon name="home" className="inline-icon" />
            <span>{t("Dashboard")}</span>
          </button>
          <button
            type="button"
            className={`student-nav-item ${activeTab === "fees" ? "active" : ""}`}
            onClick={() => go("fees")}
          >
            <DashboardIcon name="money" className="inline-icon" />
            <span>{t("School Fees")}</span>
          </button>
          <button
            type="button"
            className={`student-nav-item ${activeTab === "payments" ? "active" : ""}`}
            onClick={() => go("payments")}
          >
            <DashboardIcon name="results" className="inline-icon" />
            <span>{t("Payment History")}</span>
          </button>
        </nav>
        <div className="student-sidebar-footer">
          <div className="student-sidebar-profile">
            <div className="student-avatar"><span aria-hidden="true">{initials}</span></div>
            <div>
              <strong>{parentName}</strong>
              <small>{parent.email || "Parent account"}</small>
            </div>
          </div>
          {onSignOut ? (
            <button className="student-sidebar-signout" type="button" onClick={onSignOut}>{t("Sign out")}</button>
          ) : null}
        </div>
      </aside>

      <main className="student-main">
        <div className="student-main-topbar">
          <div className="student-topbar-left">
            <button
              type="button"
              className="student-menu-toggle"
              onClick={() => setNavOpen(!navOpen)}
              aria-label="Toggle navigation menu"
            >
              <span className="menu-bars" aria-hidden="true"><span /><span /><span /></span>
            </button>
            <p className="topbar-kicker">
              {activeTab === "dashboard" ? "Parent Overview" : activeTab === "fees" ? "School Fees" : "Payment History"}
            </p>
            <h1>
              {activeTab === "dashboard" ? `Welcome, ${parentName.split(" ")[0]}` : activeTab === "fees" ? "Fee Breakdown" : "Payments"}
            </h1>
            <small>
              {activeTab === "dashboard"
                ? "Your children's fees and payment status at a glance."
                : activeTab === "fees"
                  ? "Detailed fee records per child."
                  : "Confirmed school fee payments."}
            </small>
          </div>
          <div className="dashboard-actions">
            <CurrentTermBadge session={session} />
            <LanguageSwitcher />
            <button type="button" onClick={onRefresh} disabled={isRefreshing}>
              {isRefreshing ? <><Spinner size={12} /> Refreshing...</> : t("Refresh")}
            </button>
          </div>
        </div>

        {/* ── DASHBOARD TAB ── */}
        {activeTab === "dashboard" ? (
          <>
            <TermCountdownWidget session={session} />
            {/* Virtual Account Card */}
            <article className="app-panel" style={{ borderLeft: virtualAccount ? "4px solid #14b8a6" : "4px solid #f59e0b" }}>
              <h3>
                {virtualAccount
                  ? virtualAccount.provider === "school_account"
                    ? "School Payment Account"
                    : "Your Payment Account"
                  : "Payment Account Not Assigned"}
              </h3>
              {virtualAccount ? (
                <>
                  <p className="field-note" style={{ marginBottom: "1rem" }}>
                    {virtualAccount.provider === "school_account"
                      ? "You don't have a dedicated account yet - transfer your school fees to the school's account below and include your child's name/ID as the payment narration."
                      : "Transfer your school fees to this account. Payments are matched to your children automatically."}
                  </p>
                  <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(180px, 1fr))", gap: "1rem", marginBottom: "1rem" }}>
                    <div>
                      <p className="metric-label">Account Number</p>
                      <h2 className="metric-value" style={{ fontSize: "1.6rem", letterSpacing: "0.1em" }}>
                        {virtualAccount.account_number}
                      </h2>
                    </div>
                    <div>
                      <p className="metric-label">Bank Name</p>
                      <strong style={{ fontSize: "1.1rem" }}>{virtualAccount.bank_name}</strong>
                    </div>
                    <div>
                      <p className="metric-label">Account Name</p>
                      <strong style={{ fontSize: "1.1rem" }}>{virtualAccount.account_name}</strong>
                    </div>
                  </div>
                  <div className="table-actions-inline">
                    <button type="button" className="table-action" onClick={() => copyField(virtualAccount.account_number, "account_number")}>
                      {copiedField === "account_number" ? "Copied!" : "Copy Account No."}
                    </button>
                    <button type="button" className="table-action" onClick={() => copyField(virtualAccount.bank_name, "bank_name")}>
                      {copiedField === "bank_name" ? "Copied!" : "Copy Bank Name"}
                    </button>
                    <button type="button" className="table-action" onClick={() => copyField(virtualAccount.account_name, "account_name")}>
                      {copiedField === "account_name" ? "Copied!" : "Copy Account Name"}
                    </button>
                  </div>
                  <p className="field-note" style={{ marginTop: "0.75rem" }}>
                    Payments arrive within minutes. You will receive a WhatsApp/SMS receipt after each successful payment.
                  </p>
                </>
              ) : (
                <p className="panel-empty">
                  Your payment account has not been set up yet. Please contact the school office to have a virtual account assigned to you.
                </p>
              )}
            </article>

            {/* Summary Cards */}
            <div className="metric-grid" style={{ marginTop: "1rem" }}>
              <MetricCard label="Total Fees Expected" value={fmt(totalExpected)} trend={`${summary.children_count || 0} child${summary.children_count === 1 ? "" : "ren"}`} icon="money" tone="blue" />
              <MetricCard label="Total Paid" value={fmt(totalPaid)} trend="Confirmed payments" icon="results" tone="emerald" />
              <MetricCard label="Balance Due" value={fmt(totalRemaining)} trend={totalRemaining > 0 ? "Outstanding" : "All fees cleared"} icon="money" tone={totalRemaining > 0 ? "amber" : "emerald"} />
              {totalCreditBalance > 0 ? (
                <MetricCard label="Family Credit" value={fmt(totalCreditBalance)} trend="Prepaid - applies to upcoming fees" trendUp icon="money" tone="emerald" />
              ) : null}
            </div>

            {/* Children quick summary */}
            {children.length > 0 ? (
              <article className="app-panel" style={{ marginTop: "1rem" }}>
                <h3>Children Overview</h3>
                <table className="student-table">
                  <thead>
                    <tr>
                      <th>Student</th>
                      <th>Class</th>
                      <th>Fees Expected</th>
                      <th>Paid</th>
                      <th>Remaining</th>
                      <th>Status</th>
                    </tr>
                  </thead>
                  <tbody>
                    {children.map((child) => {
                      const status = child.total_remaining <= 0 ? "paid" : child.total_paid > 0 ? "partial" : "pending";
                      return (
                        <tr key={child.id}>
                          <td>{child.name || "Student"}<br /><small>{child.student_id || ""}</small></td>
                          <td>{child.class_name || "-"}</td>
                          <td>{fmt(child.total_expected)}</td>
                          <td>{fmt(child.total_paid)}</td>
                          <td>{fmt(child.total_remaining)}</td>
                          <td><span className={`finance-status status-${status}`}>{status}</span></td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </article>
            ) : (
              <article className="app-panel" style={{ marginTop: "1rem" }}>
                <p className="panel-empty">No children linked to your account yet. Contact the school office.</p>
              </article>
            )}

            {/* Recent Payments preview */}
            {recentPayments.length > 0 ? (
              <article className="app-panel" style={{ marginTop: "1rem" }}>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                  <h3>Recent Payments</h3>
                  <button type="button" className="student-link-btn" onClick={() => go("payments")}>See all</button>
                </div>
                <table className="student-table">
                  <thead>
                    <tr><th>Date</th><th>Amount</th><th>Status</th><th>Reference</th></tr>
                  </thead>
                  <tbody>
                    {recentPayments.slice(0, 5).map((tx) => (
                      <tr key={tx.id || tx.reference}>
                        <td>{fmtDate(tx.created_at)}</td>
                        <td>{fmt(tx.amount)}</td>
                        <td><span className={`finance-status status-${tx.status || "pending"}`}>{tx.status}</span></td>
                        <td><small>{tx.paystack_ref || tx.reference || "-"}</small></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </article>
            ) : null}
          </>
        ) : null}

        {/* ── FEES TAB ── */}
        {activeTab === "fees" ? (
          <>
            {/* Virtual account reminder */}
            {virtualAccount ? (
              <article className="app-panel" style={{ borderLeft: "4px solid #14b8a6", marginBottom: "1rem" }}>
                <p className="metric-label">Pay to this account</p>
                <strong style={{ fontSize: "1.1rem" }}>{virtualAccount.account_number}</strong>
                <span style={{ marginLeft: "0.75rem", color: "#64748b" }}>{virtualAccount.bank_name} — {virtualAccount.account_name}</span>
                <button type="button" className="table-action" style={{ marginLeft: "1rem" }} onClick={() => copyField(virtualAccount.account_number, "fees_acct")}>
                  {copiedField === "fees_acct" ? "Copied!" : "Copy"}
                </button>
              </article>
            ) : null}

            {children.length ? children.map((child) => (
              <article key={child.id} className="app-panel" style={{ marginBottom: "1rem" }}>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", marginBottom: "0.75rem" }}>
                  <div style={{ display: "flex", alignItems: "center", gap: "0.65rem" }}>
                    <StudentAvatar
                      src={child.profile_picture}
                      name={child.name || "Student"}
                      initials={userInitials({ full_name: child.name })}
                      className="student-avatar"
                    />
                    <div>
                      <h3 style={{ margin: 0 }}>{child.name || "Student"}</h3>
                      <p className="field-note">{child.class_name || ""}{child.student_id ? ` — ID: ${child.student_id}` : ""}</p>
                    </div>
                  </div>
                  <div style={{ textAlign: "right" }}>
                    <p className="metric-label">Balance</p>
                    <strong style={{ color: child.total_remaining > 0 ? "#f59e0b" : "#10b981", fontSize: "1.2rem" }}>{fmt(child.total_remaining)}</strong>
                  </div>
                </div>
                {child.fees && child.fees.length ? (
                  <table className="student-table">
                    <thead>
                      <tr><th>Fee</th><th>Amount</th><th>Paid</th><th>Remaining</th><th>Status</th><th>Due Date</th></tr>
                    </thead>
                    <tbody>
                      {child.fees.flatMap((fee) => {
                        const rows = [
                          <tr key={fee.id}>
                            <td>{fee.title}</td>
                            <td>{fmt(fee.amount)}</td>
                            <td>{fmt(fee.amount_paid)}</td>
                            <td>{fmt(fee.remaining)}</td>
                            <td><span className={`finance-status status-${fee.status}`}>{fee.status}</span></td>
                            <td>{fmtDate(fee.due_date)}</td>
                          </tr>,
                        ];
                        if (fee.items && fee.items.length > 0) {
                          rows.push(
                            <tr key={`${fee.id}-breakdown`}>
                              <td colSpan={6} style={{ paddingTop: 0, paddingBottom: "0.75rem", borderTop: "none" }}>
                                <div style={{ display: "flex", flexDirection: "column", gap: "0.2rem", maxWidth: "320px" }}>
                                  {fee.items.map((item) => (
                                    <div key={item.id} style={{ display: "flex", justifyContent: "space-between", fontSize: "0.8rem", color: "#64748b" }}>
                                      <span>{item.description}</span>
                                      <span style={{ fontWeight: 600 }}>{fmt(item.amount)}</span>
                                    </div>
                                  ))}
                                </div>
                              </td>
                            </tr>
                          );
                        }
                        return rows;
                      })}
                    </tbody>
                  </table>
                ) : (
                  <p className="panel-empty">No fees assigned yet.</p>
                )}
              </article>
            )) : (
              <article className="app-panel">
                <p className="panel-empty">No children linked to your account yet.</p>
              </article>
            )}
          </>
        ) : null}

        {/* ── PAYMENTS TAB ── */}
        {activeTab === "payments" ? (
          <article className="app-panel">
            <h3>Payment History</h3>
            {recentPayments.length ? (
              <table className="student-table">
                <thead>
                  <tr>
                    <th>Date</th>
                    <th>Amount</th>
                    <th>Tuition</th>
                    <th>Status</th>
                    <th>Allocation</th>
                    <th>Reference</th>
                  </tr>
                </thead>
                <tbody>
                  {recentPayments.map((tx) => (
                    <tr key={tx.id || tx.reference}>
                      <td>{fmtDate(tx.created_at)}</td>
                      <td>{fmt(tx.amount)}</td>
                      <td>{fmt(tx.tuition_amount)}</td>
                      <td><span className={`finance-status status-${tx.status}`}>{tx.status}</span></td>
                      <td><span className={`finance-status status-${tx.allocation_status || "pending"}`}>{tx.allocation_status || "pending"}</span></td>
                      <td><small>{tx.paystack_ref || tx.reference || "-"}</small></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            ) : (
              <p className="panel-empty">No payment records yet. Payments made via your virtual account will appear here.</p>
            )}
          </article>
        ) : null}

        <div
          className="student-sidebar-overlay"
          onClick={() => setNavOpen(false)}
          style={{ display: navOpen ? "block" : "none" }}
        />
      </main>
    </div>
  );
}

export { StudentDashboard, StaffSelfServicePanel, TeacherDashboard, StudentWorkspace, TeacherWorkspace };

function PwaUpdatePrompt() {
  const [status, setStatus] = useState(() =>
    typeof window !== "undefined" && window.schoolDomPWA
      ? window.schoolDomPWA.getStatus()
      : { updateAvailable: false }
  );
  const [message, setMessage] = useState("");

  useEffect(() => {
    const handleStatus = (event) => {
      setStatus((previous) => ({
        ...previous,
        ...(window.schoolDomPWA?.getStatus?.() || {}),
        ...(event?.detail || {}),
      }));
    };
    handleStatus();
    window.addEventListener("schooldom-pwa-install-status", handleStatus);
    return () => window.removeEventListener("schooldom-pwa-install-status", handleStatus);
  }, []);

  const handleUpdate = async () => {
    setMessage("Updating...");
    const result = await window.schoolDomPWA?.updateApp?.();
    if (!result?.updated) {
      setMessage("Reloading the latest version...");
    }
  };

  if (!status.updateAvailable) {
    return null;
  }

  return (
    <div className="pwa-update-prompt" role="status" aria-live="polite">
      <span>{message || "A new SchoolDom update is ready."}</span>
      <button type="button" onClick={handleUpdate}>Update App</button>
    </div>
  );
}

function DashboardLoader({ message = "Loading dashboard..." }) {
  return (
    <div className="dashboard-loader" aria-live="polite" aria-busy="true">
      <div className="dashboard-loader-inner">
        <div className="dl-spinner">
          <div className="dl-ring dl-ring-outer" />
          <div className="dl-ring dl-ring-mid" />
          <div className="dl-ring dl-ring-inner" />
          <div className="dl-dot" />
        </div>
        <p className="dl-text">{message}</p>
        <div className="dl-dots">
          <span /><span /><span />
        </div>
      </div>
    </div>
  );
}

export default function App() {
  const [session, setSession] = useState(() => readStoredSession());
  // A Control Panel "Login as" link lands here with ?login_as=<one-time
  // code> - this holds the normal /signin redirect off until the code is
  // either exchanged for a real session or found to be dead, so the admin
  // never sees a flash of the sign-in screen first. See the exchange
  // effect below and users.views.exchange_impersonation_code.
  const [impersonationBootstrapping, setImpersonationBootstrapping] = useState(() => {
    try {
      return new URLSearchParams(window.location.search).has("login_as");
    } catch {
      return false;
    }
  });
  const [currentPath, setCurrentPath] = useState(() => getClientRoute(window.location.pathname || "/"));
  const [themePreference, setThemePreference] = useState(() => readStoredTheme());

  useEffect(() => {
    if (!impersonationBootstrapping) return undefined;
    const code = new URLSearchParams(window.location.search).get("login_as");
    if (!code) {
      setImpersonationBootstrapping(false);
      return undefined;
    }
    let cancelled = false;
    (async () => {
      try {
        const response = await fetch(`${API_BASE_URL}/api/auth/exchange-impersonation/`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ code }),
        });
        const data = await response.json().catch(() => null);
        if (!response.ok || !data?.success) {
          throw new Error(data?.message || "This login-as link has expired or already been used.");
        }
        if (cancelled) return;
        const nextSession = {
          user: data.user,
          access: data.access,
          refresh: data.refresh,
          school: data.school || null,
          school_group: data.school_group || null,
          school_code: data.school_code || "",
          redirectUrl: data.redirect_url || "/dashboard/",
          requiresVerification: Boolean(data.requires_verification),
          signedInAt: new Date().toISOString(),
          impersonated: true,
        };
        // Deliberately sessionStorage only (never "remembered") - an
        // impersonation session shouldn't outlive the tab it was opened in.
        window.sessionStorage.setItem(SESSION_KEY, JSON.stringify(nextSession));
        setSession(nextSession);
      } catch (error) {
        if (!cancelled) {
          window.alert(error.message || "Could not open this account.");
        }
      } finally {
        if (!cancelled) {
          window.history.replaceState({}, "", window.location.pathname);
          setImpersonationBootstrapping(false);
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [impersonationBootstrapping]);

  // A persistent, hard-to-miss banner for the whole life of an
  // impersonated session - this app has many separate role-specific
  // render trees below (admin/teacher/student/proprietor shells), so a
  // plain DOM banner outside React's tree is the one place guaranteed to
  // show on all of them, the same way document.title/data-dashboard-role
  // are already set imperatively elsewhere in this component. Exists so
  // the admin can never lose track of which account they're looking at.
  useEffect(() => {
    const existing = document.getElementById("schooldom-impersonation-banner");
    if (!session?.impersonated) {
      existing?.remove();
      document.body.classList.remove("schooldom-impersonating");
      return undefined;
    }
    if (existing) return undefined;
    const banner = document.createElement("div");
    banner.id = "schooldom-impersonation-banner";
    Object.assign(banner.style, {
      position: "fixed", top: "0", left: "0", right: "0", zIndex: "999999",
      background: "#b91c1c", color: "#fff", fontSize: "13px", fontWeight: "600",
      padding: "8px 16px", textAlign: "center",
      fontFamily: "-apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif",
    });
    const label = document.createElement("span");
    label.textContent = `Viewing as ${session.user?.email || session.user?.first_name || "another account"} `;
    const exitLink = document.createElement("a");
    exitLink.textContent = "Exit";
    Object.assign(exitLink.style, { color: "#fff", textDecoration: "underline", cursor: "pointer", marginLeft: "8px" });
    exitLink.addEventListener("click", () => {
      clearStoredSession();
      window.location.href = "/signin";
    });
    banner.appendChild(label);
    banner.appendChild(exitLink);
    document.body.prepend(banner);
    document.body.classList.add("schooldom-impersonating");
    return undefined;
  }, [session]);

  const navigate = useCallback((targetPath, options = {}) => {
    const { replace = false } = options;
    const nextPath = normalizePath(targetPath);
    const current = getClientRoute(window.location.pathname || "/");

    if (current === nextPath) {
      setCurrentPath(nextPath);
      return;
    }

    const browserPath = getBrowserPath(nextPath);
    if (replace) {
      window.history.replaceState({}, "", browserPath);
    } else {
      window.history.pushState({}, "", browserPath);
    }
    setCurrentPath(nextPath);
  }, []);

  useEffect(() => {
    const handlePopState = () => {
      setCurrentPath(getClientRoute(window.location.pathname || "/"));
    };
    const handleAssistantNavigate = (event) => {
      const nextRoute = event?.detail?.route || event?.detail?.path || "/dashboard";
      if (typeof nextRoute === "string" && nextRoute.trim()) {
        navigate(nextRoute, { replace: false });
      }
    };
    window.addEventListener("popstate", handlePopState);
    window.addEventListener("schooldom:assistant-navigate", handleAssistantNavigate);
    return () => {
      window.removeEventListener("popstate", handlePopState);
      window.removeEventListener("schooldom:assistant-navigate", handleAssistantNavigate);
    };
  }, [navigate]);

useEffect(() => {
  if (!session) {
    document.body.removeAttribute("data-dashboard-role");
    document.body.classList.remove("ts-on");
    return;
    }
    document.body.setAttribute("data-theme", themePreference);
    document.body.setAttribute("data-dashboard-role", session.user?.role || "");
    // "Teacher Studio" design scope (see teacher/teacher-studio.css).
    document.body.classList.toggle("ts-on", session.user?.role === "teacher");
    window.localStorage.setItem(UI_THEME_KEY, themePreference);
  }, [session, themePreference]);

  useEffect(() => {
    if (!session) return;
    const schoolBrand = resolveSchoolBrand(session?.school, session);
    document.title = schoolBrand.name;
    document.querySelector('meta[name="apple-mobile-web-app-title"]')?.setAttribute("content", schoolBrand.name);
    window.schoolDomPWA?.setBrand?.(schoolBrand);
  }, [session]);

useEffect(() => {
  let hideTimer = 0;
  let ticking = false;
  const topThreshold = 24;

  const isAtTop = () => Math.max(window.scrollY || 0, 0) <= topThreshold;

  const hideToggleBar = () => {
    window.clearTimeout(hideTimer);
    document.body.classList.add("mobile-toggle-hidden");
  };

  const showToggleBarBriefly = () => {
    if (!isAtTop()) {
      hideToggleBar();
      return;
    }

    document.body.classList.remove("mobile-toggle-hidden");
    window.clearTimeout(hideTimer);
    hideTimer = window.setTimeout(() => {
      document.body.classList.add("mobile-toggle-hidden");
    }, 2000);
  };

  const updateToggleForScroll = () => {
    if (isAtTop()) {
      showToggleBarBriefly();
    } else {
      hideToggleBar();
    }
    ticking = false;
  };

  const handleScroll = () => {
    if (!ticking) {
      window.requestAnimationFrame(updateToggleForScroll);
      ticking = true;
    }
  };

  const handlePageTouch = () => {
    showToggleBarBriefly();
  };

  showToggleBarBriefly();
  window.addEventListener("scroll", handleScroll, { passive: true });
  window.addEventListener("pointerdown", handlePageTouch, { passive: true });
  window.addEventListener("touchstart", handlePageTouch, { passive: true });

  return () => {
    window.clearTimeout(hideTimer);
    window.removeEventListener("scroll", handleScroll);
    window.removeEventListener("pointerdown", handlePageTouch);
    window.removeEventListener("touchstart", handlePageTouch);
    document.body.classList.remove("mobile-toggle-hidden");
  };
}, []);

useEffect(() => {
  if (impersonationBootstrapping) return;
  // The SchoolGate Developer Portal (/developer...) has its own, separate
  // account system (dev_portal.DeveloperAccount, not users.User) - it must
  // never be redirected by this main-session guard, in either direction,
  // or a school admin signed into the regular dashboard in the same browser
  // would get bounced out of /developer straight back to /dashboard.
  if (currentPath.startsWith("/developer")) return;
  if (!session) {
    if (currentPath !== STUDENT_CBT_DESKTOP_PATH && !PUBLIC_ROUTES.has(currentPath)) {
      if (isTeacherAttendanceScanPath(currentPath)) {
        window.sessionStorage.setItem(PENDING_AUTH_REDIRECT_KEY, currentPath);
      }
      navigate("/signin", { replace: true });
    }
    return;
  }

  if (currentPath === ID_CARD_VERIFY_PATH) {
    return;
  }

  if (currentPath !== STUDENT_CBT_DESKTOP_PATH && PUBLIC_ROUTES.has(currentPath)) {
    navigate("/dashboard", { replace: true });
    return;
  }

  if (isTeacherAttendanceScanPath(currentPath)) {
    return;
  }

  const role = session?.user?.role;
  const isAdmin =     role === "school_admin" || role === "principal" || role === "super_admin" || role === "accountant";
if (isAdmin && ADMIN_ROUTE_REDIRECTS[currentPath]) {
      navigate(ADMIN_ROUTE_REDIRECTS[currentPath], { replace: true });
      return;
    }

if (isAdmin && currentPath !== STUDENT_CBT_DESKTOP_PATH && !ADMIN_ROUTE_SET.has(currentPath)) {
      navigate("/dashboard", { replace: true });
      return;
    }

    if (!isAdmin && currentPath !== STUDENT_CBT_DESKTOP_PATH && currentPath !== "/school-activities" && !STUDENT_ROUTE_SET.has(currentPath) && !isStudentExamPath(currentPath)) {
      navigate("/dashboard", { replace: true });
    }
  }, [currentPath, navigate, session, impersonationBootstrapping]);

  const handleAuthenticated = useCallback(
    (nextSession) => {
      setSession(nextSession);
      const pendingRedirect = window.sessionStorage.getItem(PENDING_AUTH_REDIRECT_KEY);
      window.sessionStorage.removeItem(PENDING_AUTH_REDIRECT_KEY);
      if (currentPath === STUDENT_CBT_DESKTOP_PATH) {
        navigate(STUDENT_CBT_DESKTOP_PATH, { replace: true });
        return;
      }
      navigate(isTeacherAttendanceScanPath(pendingRedirect) ? pendingRedirect : "/dashboard", { replace: true });
    },
    [currentPath, navigate]
  );

  const handleCbtEntry = useCallback(
    (nextSession, attemptId, payload) => {
      setSession(nextSession);
      if (payload?.is_group) {
        navigate(`/exam-group/${payload.group?.id}`, { replace: true });
        return;
      }
      navigate(`/exam/${attemptId}`, { replace: true });
    },
    [navigate]
  );

  const handleSignOut = useCallback(() => {
    clearStoredSession();
    setSession(null);
    navigate("/signin", { replace: true });
  }, [navigate]);

  // Some screens' own fetch calls only show the error text and never call
  // onSignOut themselves (see AppShared.requestJson/refreshAccessToken), which used
  // to leave a student stuck on a dead-end error screen: storage was cleared, but
  // this component's in-memory `session` state was not, so the screen couldn't
  // recover and visiting /signin just bounced back to /dashboard (see the route
  // guard above). Listening for the shared AUTH_EXPIRED_EVENT here means ANY
  // request anywhere that gives up on the session forces a real sign-out, whether
  // or not the screen that triggered it knows to ask for one. sessionRef/handledRef
  // avoid acting twice when several requests 401 in the same moment (a dashboard
  // commonly fires a few in parallel) - one alert, one sign-out, not a stack of them.
  const sessionRef = useRef(session);
  const authExpiredHandledRef = useRef(false);
  useEffect(() => {
    sessionRef.current = session;
    if (session) authExpiredHandledRef.current = false;
  }, [session]);
  useEffect(() => {
    const handleAuthExpired = (event) => {
      if (authExpiredHandledRef.current || !sessionRef.current) return;
      authExpiredHandledRef.current = true;
      if (event?.detail?.message) {
        window.alert(event.detail.message);
      }
      handleSignOut();
    };
    window.addEventListener(AUTH_EXPIRED_EVENT, handleAuthExpired);
    return () => window.removeEventListener(AUTH_EXPIRED_EVENT, handleAuthExpired);
  }, [handleSignOut]);

  const handleStandaloneMessageSend = useCallback(
    async (recipientValue, subject, body, attachments = []) => {
      return postJson(session, "/api/app/messages/send/", {
        recipient_email: recipientValue,
        subject,
        body,
        attachments,
      });
    },
    [session]
  );

  const withGlobalNotifications = useCallback(
    (content) => (
      <>
        <PwaUpdatePrompt />
        <GlobalHomeButton session={session} currentPath={currentPath} onNavigate={navigate} />
        <GlobalNotificationBell session={session} onNavigate={navigate} />
        {session && <AiChatWidget session={session} onSignOut={handleSignOut} />}
        {session && <AccentPickerWidget session={session} />}
        {content}
      </>
    ),
    [currentPath, navigate, session, handleSignOut]
  );

  const withGlobalHome = useCallback(
    (content) => (
      <>
        <PwaUpdatePrompt />
        <GlobalHomeButton session={session} currentPath={currentPath} onNavigate={navigate} />
        {/* /quizzes is where students take personal + teacher-assigned quizzes (no
            separate route for "in progress" - same URL as browsing the quiz list).
            Neither the AI assistant nor the accent picker must be reachable while a
            quiz could be active, same reasoning as the dedicated /exam/:id CBT route
            below. */}
        {session && currentPath !== "/quizzes" && <AiChatWidget session={session} onSignOut={handleSignOut} />}
        {session && currentPath !== "/quizzes" && <AccentPickerWidget session={session} />}
        {content}
      </>
    ),
    [currentPath, navigate, session, handleSignOut]
  );

  if (currentPath.startsWith("/developer")) {
    return <DeveloperPortal currentPath={currentPath} onNavigate={navigate} />;
  }

  if (currentPath === ID_CARD_VERIFY_PATH) {
    return withGlobalHome(
      <Suspense fallback={<ScreenState loading />}>
        <IdCardVerificationPage />
      </Suspense>
    );
  }

  if (impersonationBootstrapping) {
    return <ScreenState loading />;
  }

  if (!session) {
    if (currentPath === STUDENT_CBT_DESKTOP_PATH) {
      return (
        <>
          <PwaUpdatePrompt />
          <StudentCbtEntry onEntry={handleCbtEntry} />
        </>
      );
    }
    if (currentPath === "/") {
      // The public landing page is a separate app (served by nginx at the site
      // root in production, or its own dev server locally); leave the SPA
      // entirely so client-side "back" can't resurrect the old embedded
      // landing page or just re-render this same Signin screen.
      window.location.replace(LANDING_PAGE_URL);
      return null;
    }
    if (currentPath === "/resource") {
      return withGlobalHome(<ResourceCenter onNavigate={navigate} />);
    }
    if (currentPath === "/pricing") {
      return withGlobalHome(<PricingPage onNavigate={navigate} />);
    }
    if (currentPath === "/faq") {
      return withGlobalHome(<FAQPage onNavigate={navigate} />);
    }
    if (currentPath === "/privacy") {
      return withGlobalHome(<PrivacyPolicyPage onNavigate={navigate} />);
    }
    if (currentPath === "/terms") {
      return withGlobalHome(<TermsConditionsPage onNavigate={navigate} />);
    }
    return withGlobalHome(<Signin onAuthenticated={handleAuthenticated} onBack={() => navigate("/")} />);
  }

  const role = session?.user?.role;
  const isAdmin = role === "school_admin" || role === "principal" || role === "super_admin" || role === "accountant";
  // A proprietor manages several schools under one group, not one school -
  // AdminShell/AdminScreens are hardwired to a single user.tenant, so
  // school_superadmin gets its own dedicated shell instead of joining isAdmin.
  const isProprietor = role === "school_superadmin";

  if (currentPath === STUDENT_CBT_DESKTOP_PATH) {
    return (
      <>
        <PwaUpdatePrompt />
        <StudentCbtEntry onEntry={handleCbtEntry} />
      </>
    );
  }

  if (isTeacherAttendanceScanPath(currentPath)) {
    return withGlobalNotifications(
      <TeacherQRCodeAttendancePage
        session={session}
        token={getTeacherAttendanceToken(currentPath)}
        onNavigate={navigate}
      />
    );
  }

  if (isProprietor) {
    return withGlobalHome(
      <Suspense fallback={<ScreenState loading />}>
        <ProprietorShell session={session} onSignOut={handleSignOut} />
      </Suspense>
    );
  }

  if (isAdmin) {
    if (currentPath === STUDENT_CBT_DESKTOP_PATH) {
      return withGlobalHome(
        <ScreenState error="The desktop CBT app is only for student accounts. Sign in as a student on this computer to write an exam." />
      );
    }
    return withGlobalHome(
      <AdminShell
        session={session}
        currentPath={currentPath}
        onNavigate={navigate}
        onSignOut={handleSignOut}
        themePreference={themePreference}
        onThemeChange={setThemePreference}
        onSessionUpdate={setSession}
      />
    );
  }

  if (currentPath === "/quizzes" && role === "teacher") {
    return <TeacherQuizzesRedirect onNavigate={navigate} />;
  }

  if (currentPath === "/quizzes") {
    const content = <QuizHub session={session} onNavigate={navigate} />;
    return role === "student" ? withGlobalHome(content) : withGlobalNotifications(content);
  }

  if (currentPath === "/academic-planning") {
    if (role === "teacher") {
      return withGlobalNotifications(<TeacherPlanningPanel session={session} onNavigate={navigate} standalone />);
    }
    return withGlobalNotifications(<StudentSchemeOfWorkPanel session={session} onNavigate={navigate} standalone />);
  }

  // Exam routes
  if (currentPath === "/exams") {
    const content = <ExamsList session={session} onNavigate={navigate} />;
    return role === "student" ? withGlobalHome(content) : withGlobalNotifications(content);
  }

  if (currentPath.match(/^\/exam\/\d+\/?$/)) {
    // Deliberately bypasses withGlobalHome: neither the AI assistant nor the accent
    // picker must be reachable during a live exam attempt.
    const attemptId = parseInt(currentPath.split("/")[2]);
    return (
      <>
        <PwaUpdatePrompt />
        <GlobalHomeButton session={session} currentPath={currentPath} onNavigate={navigate} />
        <ExamCBT attemptId={attemptId} session={session} onNavigate={navigate} />
      </>
    );
  }

  if (currentPath.match(/^\/exam-group\/\d+\/?$/)) {
    // Same anti-cheat-safe bypass of withGlobalHome as /exam/:id above - this
    // is the "pick a subject" step of a live kiosk exam-group session, not a
    // page a student should be able to leave via the AI/accent widgets.
    const groupId = parseInt(currentPath.split("/")[2]);
    return (
      <>
        <PwaUpdatePrompt />
        <GlobalHomeButton session={session} currentPath={currentPath} onNavigate={navigate} />
        <ExamGroupPicker groupId={groupId} session={session} onNavigate={navigate} />
      </>
    );
  }

  if (currentPath.match(/^\/exam-result\/\d+\/?$/)) {
    const attemptId = parseInt(currentPath.split("/")[2]);
    return withGlobalNotifications(<ExamResult attemptId={attemptId} session={session} onNavigate={navigate} />);
  }

  if (currentPath === "/fees") {
    return withGlobalNotifications(
      <StudentFeesPage
        session={session}
        onNavigate={navigate}
        themePreference={themePreference}
        onThemeChange={setThemePreference}
      />
    );
  }

  if (currentPath === "/attendance" && role === "student") {
    return withGlobalNotifications(
      <StudentAttendancePage
        session={session}
        onNavigate={navigate}
        themePreference={themePreference}
        onThemeChange={setThemePreference}
      />
    );
  }

  if (currentPath === "/timetable" && role === "student") {
    return withGlobalNotifications(
      <StudentTimetablePage
        session={session}
        onNavigate={navigate}
        themePreference={themePreference}
        onThemeChange={setThemePreference}
      />
    );
  }

  if (currentPath === "/school-activities" && role === "staff") {
    return withGlobalNotifications(
      <StaffSchoolActivitiesPage session={session} onNavigate={navigate} />
    );
  }

  if (currentPath === "/id-card" && role === "student") {
    return withGlobalNotifications(
      <StudentIdCardPage
        session={session}
        onNavigate={navigate}
        themePreference={themePreference}
        onThemeChange={setThemePreference}
      />
    );
  }

  if (currentPath === "/messages") {
    return withGlobalNotifications(
      <StudentMessagesPage
        session={session}
        data={null}
        onMessageSend={handleStandaloneMessageSend}
        onNavigate={navigate}
        themePreference={themePreference}
        onThemeChange={setThemePreference}
      />
    );
  }

  if (currentPath === "/results") {
    return withGlobalNotifications(
      <StudentResultsPage
        session={session}
        data={null}
        onNavigate={navigate}
        themePreference={themePreference}
        onThemeChange={setThemePreference}
      />
    );
  }

  return withGlobalNotifications(
    <DashboardHome
      session={session}
      onSignOut={handleSignOut}
      themePreference={themePreference}
      onThemeChange={setThemePreference}
      onNavigate={navigate}
    />
  );
}
