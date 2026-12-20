import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Paperclip, Smile, Send, Check, CheckCheck, Trash2, Phone, Video, MoreVertical, Search, X as XIcon, ChevronDown, Mic, Megaphone, Download, CalendarDays, Clock, AlertTriangle, UserX, Globe } from "lucide-react";
import { useTranslation } from "react-i18next";
import {
  API_BASE_URL,
  LEGACY_SESSION_KEY,
  MESSAGE_POLL_INTERVAL_MS,
  SESSION_KEY,
  TEACHER_ATTENDANCE_PREFIX,
  UI_THEME_KEY,
} from "./appConstants";
import { setLanguage } from "./i18n";
import { SUPPORTED_LANGUAGES } from "./i18n/translations";
import RichText from "./components/RichText";

// Shared popup/modal animation primitive used app-wide: a slow slide-up +
// fade-in on open, a matching slide-down + fade-out on close (real exit
// animation, not just entrance - the component delays unmounting until the
// close animation finishes). Defaults to the same `modal-overlay`/
// `edit-modal-card` classes/keyframes used by most existing modals in the
// app (see styles.css) so new consumers automatically match the established
// look; pass overlayClassName/cardClassName to drive a different existing
// overlay family (e.g. "cfm-overlay"/"cfm-card") instead of inventing a new
// visual style. Respects prefers-reduced-motion by skipping the closing
// delay entirely.
const POPUP_CLOSE_DURATION_MS = 260;

export function Popup({
  open,
  onClose,
  children,
  overlayClassName = "modal-overlay",
  cardClassName = "edit-modal-card",
  extraCardClassName = "",
  labelledBy,
  role = "dialog",
  closeOnBackdrop = true,
}) {
  const [mounted, setMounted] = useState(open);
  const [closing, setClosing] = useState(false);

  useEffect(() => {
    if (open) {
      setMounted(true);
      setClosing(false);
      return undefined;
    }
    if (!mounted) return undefined;
    const reduced = typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    if (reduced) {
      setMounted(false);
      return undefined;
    }
    setClosing(true);
    const timer = window.setTimeout(() => {
      setMounted(false);
      setClosing(false);
    }, POPUP_CLOSE_DURATION_MS);
    return () => window.clearTimeout(timer);
  }, [open, mounted]);

  useEffect(() => {
    if (!mounted) return undefined;
    const onKey = (event) => {
      if (event.key === "Escape") onClose?.();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [mounted, onClose]);

  if (!mounted) return null;

  return createPortal(
    <div
      className={`${overlayClassName}${closing ? " is-closing" : ""}`}
      role={role}
      aria-modal="true"
      aria-labelledby={labelledBy}
      onClick={(event) => {
        if (closeOnBackdrop && event.target === event.currentTarget) onClose?.();
      }}
    >
      <div className={`${cardClassName}${extraCardClassName ? ` ${extraCardClassName}` : ""}${closing ? " is-closing" : ""}`}>
        {children}
      </div>
    </div>,
    document.body
  );
}

/** groupBy (optional): (option) => group label string. When given, options
 * render under labeled sections (e.g. subjects grouped by department)
 * instead of one flat grid - every other prop/behavior is unchanged, so
 * existing callers that don't pass it are unaffected. An option whose
 * groupBy call returns falsy lands in a trailing "Other" section. */
export function MultiSelectBox({ options = [], selected = [], onChange, labelForOption, emptyText = "No options available.", groupBy }) {
  const selectedSet = new Set((selected || []).map((item) => String(item)));
  const toggleOption = (value) => {
    const normalized = String(value);
    const next = new Set(selectedSet);
    if (next.has(normalized)) {
      next.delete(normalized);
    } else {
      next.add(normalized);
    }
    onChange?.(Array.from(next));
  };

  if (!options.length) {
    return <p className="panel-empty compact">{emptyText}</p>;
  }

  const renderOption = (item) => {
    const value = String(item.id);
    const checked = selectedSet.has(value);
    return (
      <label key={value} className={`multi-select-option ${checked ? "checked" : ""}`}>
        <input
          type="checkbox"
          checked={checked}
          onChange={() => toggleOption(value)}
        />
        <span>{labelForOption ? labelForOption(item) : item.label || item.name}</span>
      </label>
    );
  };

  if (!groupBy) {
    return <div className="multi-select-box">{options.map(renderOption)}</div>;
  }

  const groups = [];
  const groupsByLabel = new Map();
  options.forEach((item) => {
    const label = groupBy(item) || "Other";
    if (!groupsByLabel.has(label)) {
      const group = { label, items: [] };
      groupsByLabel.set(label, group);
      groups.push(group);
    }
    groupsByLabel.get(label).items.push(item);
  });

  return (
    <div className="multi-select-box-grouped">
      {groups.map((group) => (
        <div className="multi-select-group" key={group.label}>
          <div className="multi-select-group-label">{group.label}</div>
          <div className="multi-select-group-options">{group.items.map(renderOption)}</div>
        </div>
      ))}
    </div>
  );
}

export function normalizePath(pathname) {
  if (!pathname || pathname === "/") {
    return "/";
  }

  const normalized = pathname.endsWith("/") && pathname.length > 1 ? pathname.slice(0, -1) : pathname;
  const appBase = "/app";

  if (normalized === appBase) {
    return "/";
  }

  if (normalized.startsWith(`${appBase}/`)) {
    return normalized.slice(appBase.length) || "/";
  }

  return normalized;
}

export function isTeacherAttendanceScanPath(pathname) {
  return normalizePath(pathname).startsWith(TEACHER_ATTENDANCE_PREFIX);
}

export function isStudentExamPath(pathname) {
  const normalized = normalizePath(pathname);
  return /^\/exam\/\d+$/.test(normalized) || /^\/exam-result\/\d+$/.test(normalized);
}

export function getTeacherAttendanceToken(pathname) {
  const normalized = normalizePath(pathname);
  if (!normalized.startsWith(TEACHER_ATTENDANCE_PREFIX)) {
    return "";
  }
  return decodeURIComponent(normalized.slice(TEACHER_ATTENDANCE_PREFIX.length));
}

export function readStoredSession() {
  const raw =
    window.localStorage.getItem(SESSION_KEY) ||
    window.sessionStorage.getItem(SESSION_KEY) ||
    window.localStorage.getItem(LEGACY_SESSION_KEY) ||
    window.sessionStorage.getItem(LEGACY_SESSION_KEY);
  if (!raw) {
    return null;
  }

  try {
    return JSON.parse(raw);
  } catch (error) {
    window.localStorage.removeItem(SESSION_KEY);
    window.sessionStorage.removeItem(SESSION_KEY);
    window.localStorage.removeItem(LEGACY_SESSION_KEY);
    window.sessionStorage.removeItem(LEGACY_SESSION_KEY);
    return null;
  }
}

export function clearStoredSession() {
  window.localStorage.removeItem(SESSION_KEY);
  window.sessionStorage.removeItem(SESSION_KEY);
  window.localStorage.removeItem(LEGACY_SESSION_KEY);
  window.sessionStorage.removeItem(LEGACY_SESSION_KEY);
  window.localStorage.removeItem("access_token");
  window.localStorage.removeItem("refresh_token");
}

// Fired the moment ANY request gives up on the current session (no refresh token,
// refresh itself rejected, or a 401 that survived a refresh+retry) - App's root
// component listens for this and forces a real sign-out (clears storage, resets its
// in-memory session state, and navigates to /signin). Without this, clearing storage
// alone left the dashboard holding a stale "logged in" React state: the screen that
// hit the 401 was stuck with no logout action (most screens only show the error text,
// they don't call onSignOut themselves), and visiting /signin bounced straight back to
// /dashboard because the app still believed a session existed - a student could get
// fully locked out with no way back to the login form. Dispatching here, in the one
// shared place every such failure already passes through, fixes every caller at once
// instead of requiring each screen to opt in.
export const AUTH_EXPIRED_EVENT = "schooldom:auth-expired";

export function forceSignOutExpired(message) {
  clearStoredSession();
  if (typeof window !== "undefined") {
    window.dispatchEvent(new CustomEvent(AUTH_EXPIRED_EVENT, { detail: { message } }));
  }
}

export function writeStoredSession(session) {
  if (!session) {
    clearStoredSession();
    return;
  }

  const serialized = JSON.stringify(session);
  const hasLocal =
    window.localStorage.getItem(SESSION_KEY) !== null ||
    window.localStorage.getItem(LEGACY_SESSION_KEY) !== null;
  const hasSession =
    window.sessionStorage.getItem(SESSION_KEY) !== null ||
    window.sessionStorage.getItem(LEGACY_SESSION_KEY) !== null;

  if (hasLocal && !hasSession) {
    window.localStorage.setItem(SESSION_KEY, serialized);
    window.sessionStorage.removeItem(SESSION_KEY);
    window.localStorage.removeItem(LEGACY_SESSION_KEY);
    window.sessionStorage.removeItem(LEGACY_SESSION_KEY);
    return;
  }

  if (hasSession && !hasLocal) {
    window.sessionStorage.setItem(SESSION_KEY, serialized);
    window.localStorage.removeItem(SESSION_KEY);
    window.localStorage.removeItem(LEGACY_SESSION_KEY);
    window.sessionStorage.removeItem(LEGACY_SESSION_KEY);
    return;
  }

  if (hasLocal && hasSession) {
    window.localStorage.setItem(SESSION_KEY, serialized);
    window.sessionStorage.setItem(SESSION_KEY, serialized);
    window.localStorage.removeItem(LEGACY_SESSION_KEY);
    window.sessionStorage.removeItem(LEGACY_SESSION_KEY);
    return;
  }

  // Fallback to localStorage when we cannot infer preference.
  window.localStorage.setItem(SESSION_KEY, serialized);
}

export function readStoredTheme() {
  const raw = (window.localStorage.getItem(UI_THEME_KEY) || "").toLowerCase();
  if (raw === "dark" || raw === "light") {
    return raw;
  }
  return "light";
}

export async function refreshAccessToken(session) {
  if (!session?.refresh) {
    const message = "Your session has timed out. Please log in again.";
    forceSignOutExpired(message);
    const error = new Error(message);
    error.status = 401;
    error.statusCode = 401;
    error.authExpired = true;
    throw error;
  }

  let response;
  try {
    response = await fetch(`${API_BASE_URL}/api/auth/refresh/`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ refresh: session.refresh }),
    });
  } catch (networkError) {
    throw new Error("Unable to refresh session. Check your connection.");
  }

  const data = await response.json().catch(() => null);
  if (!response?.ok || !data?.access) {
    const message = data?.message || "Your session has timed out. Please log in again.";
    forceSignOutExpired(message);
    const error = new Error(message);
    error.status = response?.status || 401;
    error.statusCode = response?.status || 401;
    error.authExpired = true;
    throw error;
  }

  session.access = data.access;
  if (data.refresh) {
    session.refresh = data.refresh;
  }
  session.signedInAt = new Date().toISOString();
  writeStoredSession(session);
  return session.access;
}

export function isFileLike(value) {
  if (typeof File !== "undefined" && value instanceof File) {
    return true;
  }
  if (typeof Blob !== "undefined" && value instanceof Blob) {
    return true;
  }
  return false;
}

export function payloadContainsFile(value) {
  if (isFileLike(value)) {
    return true;
  }
  if (Array.isArray(value)) {
    return value.some(payloadContainsFile);
  }
  if (value && typeof value === "object") {
    return Object.values(value).some(payloadContainsFile);
  }
  return false;
}

export function buildFormData(payload) {
  const formData = new FormData();
  Object.entries(payload || {}).forEach(([key, value]) => {
    if (value === undefined || value === null) {
      return;
    }
    if (Array.isArray(value)) {
      value.forEach((item) => formData.append(key, item));
      return;
    }
    formData.append(key, value);
  });
  return formData;
}

export function formatApiError(data, fallback) {
  if (!data) {
    return fallback;
  }
  if (typeof data === "string") {
    return data;
  }
  if (data.message || data.detail) {
    return data.message || data.detail;
  }
  if (Array.isArray(data)) {
    return data.map((item) => formatApiError(item, "")).filter(Boolean).join(" ");
  }
  if (typeof data === "object") {
    const messages = Object.entries(data).flatMap(([field, value]) => {
      const text = formatApiError(value, "");
      if (!text) return [];
      return field === "non_field_errors" ? [text] : [`${field}: ${text}`];
    });
    return messages.join(" ");
  }
  return fallback;
}

export const SCHOOL_DATA_MUTATED_EVENT = "schooldom:data-mutated";

const _inFlightMutations = new Set();

export function emitSchoolDomDataMutation(detail = {}) {
  if (typeof window === "undefined") {
    return;
  }
  window.dispatchEvent(
    new CustomEvent(SCHOOL_DATA_MUTATED_EVENT, {
      detail: {
        changed_at: new Date().toISOString(),
        ...detail,
      },
    })
  );
}

export async function requestJson(session, method, endpoint, payload = null, options = {}) {
  const { retryOnAuthFailure = true, skipDuplicateCheck = false } = options;

  const isMutation = !["GET", "HEAD", "OPTIONS"].includes(String(method || "").toUpperCase());
  const mutationKey = (isMutation && !skipDuplicateCheck) ? `${method}:${endpoint}` : null;

  if (mutationKey && _inFlightMutations.has(mutationKey)) {
    const err = new Error("Please wait — a request is already in progress.");
    err.status = 429;
    err.isDuplicate = true;
    throw err;
  }
  if (mutationKey) _inFlightMutations.add(mutationKey);

  try {
    const headers = {};
    if (session?.access) {
      headers.Authorization = `Bearer ${session.access}`;
    } else {
      const message = "Your session has timed out. Please log in again.";
      forceSignOutExpired(message);
      const error = new Error(message);
      error.status = 401;
      error.statusCode = 401;
      error.authExpired = true;
      throw error;
    }

    const shouldSendFormData = payload !== null && (payload instanceof FormData || payloadContainsFile(payload));
    const body =
      payload === null
        ? undefined
        : payload instanceof FormData
          ? payload
          : shouldSendFormData
            ? buildFormData(payload)
            : JSON.stringify(payload);

    if (payload !== null && !shouldSendFormData && !(payload instanceof FormData)) {
      headers["Content-Type"] = "application/json";
    }

    let response;
    try {
      response = await fetch(`${API_BASE_URL}${endpoint}`, { method, headers, body });
    } catch (networkError) {
      throw new Error("Network error. Please check your connection.");
    }

    const data = await response.json().catch(() => null);
    if (response?.ok) {
      if (isMutation) emitSchoolDomDataMutation({ endpoint, method });
      return data ?? {};
    }

    if (response?.status === 401 && retryOnAuthFailure) {
      try {
        await refreshAccessToken(session);
        return requestJson(session, method, endpoint, payload, {
          ...options,
          retryOnAuthFailure: false,
          skipDuplicateCheck: true,
        });
      } catch (refreshError) {
        clearStoredSession();
        throw refreshError;
      }
    }

    if (response?.status === 413) {
      const error = new Error("The selected file is too large for the server upload limit. Try a smaller image or increase MAX_UPLOAD_SIZE on the server.");
      error.status = response.status;
      error.statusCode = response.status;
      throw error;
    }

    if (response?.status === 401) {
      const message = "Your session has timed out. Please log in again.";
      forceSignOutExpired(message);
      const error = new Error(message);
      error.status = 401;
      error.statusCode = 401;
      error.authExpired = true;
      throw error;
    }

    const error = new Error(formatApiError(data, `Request failed (${response?.status || "network"}).`));
    error.status = response?.status;
    error.statusCode = response?.status;
    throw error;
  } finally {
    if (mutationKey) _inFlightMutations.delete(mutationKey);
  }
}

export async function fetchDashboardSnapshot(session) {
  const role = session?.user?.role;
  const endpoint =
    role === "student"
      ? "/api/app/student/dashboard/"
      : role === "teacher"
        ? "/api/app/teacher/dashboard/"
        : role === "staff"
          ? "/api/hr/me/"
          : role === "parent"
            ? "/api/finance/parent/dashboard/"
            : "/api/app/dashboard/";
  return requestJson(session, "GET", endpoint);
}

export async function postJson(session, endpoint, body) {
  return requestJson(session, "POST", endpoint, body);
}

export async function copyToClipboard(value) {
  const text = String(value || "");
  if (!text) {
    return false;
  }

  const textarea = document.createElement("textarea");
  textarea.value = text;
  textarea.setAttribute("readonly", "");
  textarea.style.position = "fixed";
  textarea.style.left = "0";
  textarea.style.top = "0";
  textarea.style.width = "1px";
  textarea.style.height = "1px";
  textarea.style.opacity = "0";
  document.body.appendChild(textarea);
  textarea.focus();
  textarea.select();
  textarea.setSelectionRange(0, text.length);
  let copied = false;
  try {
    copied = document.execCommand("copy");
  } catch {
    copied = false;
  } finally {
    document.body.removeChild(textarea);
  }
  if (copied) {
    return true;
  }

  if (navigator?.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      return false;
    }
  }
  return false;
}

export function formatDate(value) {
  if (!value) {
    return "-";
  }
  try {
    return new Date(value).toLocaleString([], {
      year: "numeric",
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    });
  } catch (error) {
    return String(value);
  }
}

// ── SchoolDom AI shared helpers (used by both AiChatWidget's floating panel
// and AiAssistantScreen's full-page dashboard surface, which deliberately
// don't share a component tree - these keep their text formatting and
// markdown rendering identical without duplicating/diverging logic). ───────

export function getAiTimeGreeting() {
  const hour = new Date().getHours();
  if (hour < 12) return "Good morning";
  if (hour < 17) return "Good afternoon";
  return "Good evening";
}

export function formatAiTimeRemaining(seconds) {
  if (seconds >= 60) return `${Math.ceil(seconds / 60)} min`;
  return `${Math.max(0, seconds)} sec`;
}

export function formatAiResetTime(iso) {
  try {
    return new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  } catch {
    return "";
  }
}

function renderAiInline(str, keyPrefix) {
  return str.split(/(\*\*[^*]+?\*\*)/g).map((part, idx) =>
    part.startsWith("**") && part.endsWith("**") && part.length > 4
      ? <strong key={`${keyPrefix}-${idx}`}>{part.slice(2, -2)}</strong>
      : part
  );
}

// Lightweight markdown rendering (bold + bullet lists only - AI replies use
// **bold** and "- item" lists per the system prompts, nothing fancier).
export function renderAiMarkdownLite(text) {
  if (!text) return null;
  const blocks = [];
  let currentList = null;
  const flushList = () => {
    if (currentList) {
      blocks.push({ type: "ul", items: currentList });
      currentList = null;
    }
  };

  for (const rawLine of text.split("\n")) {
    const trimmed = rawLine.trim();
    if (!trimmed) {
      flushList();
      continue;
    }
    const bulletMatch = trimmed.match(/^[-*]\s+(.*)$/);
    if (bulletMatch) {
      (currentList || (currentList = [])).push(bulletMatch[1]);
      continue;
    }
    flushList();
    blocks.push({ type: "p", text: trimmed });
  }
  flushList();

  return blocks.map((block, i) =>
    block.type === "ul" ? (
      <ul key={i} className="ai-chat-md-list">
        {block.items.map((item, j) => (
          <li key={j}>{renderAiInline(item, `${i}-${j}`)}</li>
        ))}
      </ul>
    ) : (
      <p key={i} className="ai-chat-md-p">{renderAiInline(block.text, `${i}`)}</p>
    )
  );
}

function isoToDdMmYyyy(iso) {
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(iso || ""));
  return match ? `${match[3]}/${match[2]}/${match[1]}` : "";
}

function ddMmYyyyToIso(display) {
  const match = /^(\d{2})\/(\d{2})\/(\d{4})$/.exec(display);
  if (!match) return "";
  const [, dd, mm, yyyy] = match;
  return `${yyyy}-${mm}-${dd}`;
}

/**
 * A date-of-birth field typed and read as dd/mm/yyyy.
 *
 * A native <input type="date"> shows and parses dates in whatever locale the
 * browser/OS is set to - on a US-locale machine that's mm/dd/yyyy, which
 * silently swaps day and month for anyone who types a date the way they
 * normally would (05/09 read as 9 May instead of 5 September). This is a
 * plain text field with light auto-formatting instead, so it always reads
 * dd/mm/yyyy regardless of the browser's locale.
 *
 * `value`/`onChange` still carry the ISO "YYYY-MM-DD" string every date_of_birth
 * field, form and API call already uses - only the typing/display changes.
 */
export function DateOfBirthInput({ value, onChange, className = "", ...rest }) {
  const [text, setText] = useState(() => isoToDdMmYyyy(value));

  useEffect(() => {
    setText(isoToDdMmYyyy(value));
  }, [value]);

  const handleChange = (event) => {
    const digits = event.target.value.replace(/\D/g, "").slice(0, 8);
    let day = digits.slice(0, 2);
    let month = digits.slice(2, 4);
    const year = digits.slice(4, 8);
    // Clamp to a sane range as each part is completed, rather than letting
    // "45" or "13" sit in the day/month slots while still being typed.
    if (day.length === 2 && Number(day) > 31) day = "31";
    if (month.length === 2 && Number(month) > 12) month = "12";
    const formatted = [day, month, year].filter(Boolean).join("/");
    setText(formatted);
    onChange(digits.length === 8 ? ddMmYyyyToIso(formatted) : "");
  };

  return (
    <input
      type="text"
      inputMode="numeric"
      autoComplete="off"
      placeholder="dd/mm/yyyy"
      maxLength={10}
      className={className}
      value={text}
      onChange={handleChange}
      {...rest}
    />
  );
}

// ---- Current term ----------------------------------------------------------
// One indicator, rendered in every page frame (admin, teacher, student, parent),
// so whichever page you are on - bills, receipts, results, exams, attendance -
// the term is always in view. Fed by GET /api/app/current-term/.

const CURRENT_TERM_REFRESH_MS = 15 * 60 * 1000;
// Remembered per school so moving between pages (which remount the frame)
// shows the last known term straight away instead of flashing empty.
const currentTermCache = new Map();

function formatTermDate(value) {
  if (!value) return "";
  // "YYYY-MM-DD" parsed as local midnight - parsed as UTC it can show the day before.
  const parsed = new Date(`${String(value).slice(0, 10)}T00:00:00`);
  if (Number.isNaN(parsed.getTime())) return String(value);
  return parsed.toLocaleDateString([], { year: "numeric", month: "short", day: "numeric" });
}

export function useCurrentTerm(session) {
  const cacheKey = session?.school?.school_code || session?.school_code || "";
  const [state, setState] = useState(() => currentTermCache.get(cacheKey) || { loaded: false, term: null, year: null });

  useEffect(() => {
    if (!session) return undefined;
    let cancelled = false;
    let debounce = 0;
    const load = async () => {
      try {
        const result = await requestJson(session, "GET", "/api/app/current-term/");
        if (cancelled) return;
        const next = { loaded: true, term: result?.term || null, year: result?.academic_year || null };
        currentTermCache.set(cacheKey, next);
        setState(next);
      } catch {
        // Keep whatever was last known: a missing indicator beats an error on every page.
        if (!cancelled) setState((previous) => ({ ...previous, loaded: true }));
      }
    };
    // A save in School Settings (which is where the term is set) or any other
    // school-data change re-checks it, so the chip updates without a reload.
    const reloadSoon = () => {
      window.clearTimeout(debounce);
      debounce = window.setTimeout(load, 400);
    };
    load();
    const timer = window.setInterval(load, CURRENT_TERM_REFRESH_MS);
    window.addEventListener("focus", reloadSoon);
    window.addEventListener(SCHOOL_DATA_MUTATED_EVENT, reloadSoon);
    return () => {
      cancelled = true;
      window.clearTimeout(debounce);
      window.clearInterval(timer);
      window.removeEventListener("focus", reloadSoon);
      window.removeEventListener(SCHOOL_DATA_MUTATED_EVENT, reloadSoon);
    };
  }, [session, cacheKey]);

  return state;
}

/** "First Term · 2026/2027" pill. `showWhenEmpty` is for administrators, who are
 * the ones who can set a term - everyone else just doesn't see a chip when the
 * school has none active. */
export function CurrentTermBadge({ session, showWhenEmpty = false, className = "" }) {
  const { loaded, term, year } = useCurrentTerm(session);
  if (!loaded || (!term && !showWhenEmpty)) return null;

  const yearName = year?.name || "";
  const label = term ? [term.name, yearName].filter(Boolean).join(" · ") : "No active term";
  const daysLeft = term?.days_left;
  const detail = term
    ? [
        `${term.name}${yearName ? ` (${yearName})` : ""}`,
        term.start_date || term.end_date ? `${formatTermDate(term.start_date)} to ${formatTermDate(term.end_date)}` : "",
        daysLeft === null || daysLeft === undefined ? "" : `${daysLeft} day${daysLeft === 1 ? "" : "s"} left`,
      ].filter(Boolean).join(" · ")
    : "No term is active. An administrator sets the current term in School Settings.";

  return (
    <span
      className={`current-term-chip${term ? "" : " is-empty"}${className ? ` ${className}` : ""}`}
      title={detail}
      aria-label={`Current term: ${label}`}
    >
      <CalendarDays size={14} strokeWidth={2} aria-hidden="true" />
      <span>{label}</span>
    </span>
  );
}

/** Live "135 days:54hrs:12mins:3sec"-style countdown to the end of the
 * current term, shown at the top of each role's dashboard. Term.end_date is
 * a date only (no time), so the term is treated as running through the end
 * of that day (23:59:59 local) rather than its midnight start. */
export function TermCountdownWidget({ session, className = "" }) {
  const { loaded, term } = useCurrentTerm(session);
  const [now, setNow] = useState(() => new Date());

  useEffect(() => {
    const timer = window.setInterval(() => setNow(new Date()), 1000);
    return () => window.clearInterval(timer);
  }, []);

  if (!loaded || !term) return null;

  const endOfTerm = term.end_date ? new Date(`${String(term.end_date).slice(0, 10)}T23:59:59`) : null;
  if (!endOfTerm || Number.isNaN(endOfTerm.getTime())) return null;

  const diffMs = endOfTerm.getTime() - now.getTime();
  const ended = diffMs <= 0;
  const totalSeconds = Math.max(Math.floor(diffMs / 1000), 0);
  const days = Math.floor(totalSeconds / 86400);
  const hours = Math.floor((totalSeconds % 86400) / 3600);
  const minutes = Math.floor((totalSeconds % 3600) / 60);
  const seconds = totalSeconds % 60;

  return (
    <div className={`term-countdown-widget${className ? ` ${className}` : ""}`}>
      <CalendarDays size={18} strokeWidth={2} aria-hidden="true" />
      <div className="term-countdown-widget__text">
        <span className="term-countdown-widget__label">{term.name} {ended ? "has ended" : "ends in"}</span>
        {ended ? null : (
          <strong className="term-countdown-widget__clock">
            {days} days:{hours}hrs:{minutes}mins:{seconds}sec
          </strong>
        )}
      </div>
    </div>
  );
}

/** Live clock shown in the app topbar. Formatting (date order, 12h/24h) is left
 * to the viewer's own browser locale rather than a fixed one, so it reads
 * correctly wherever the admin actually is; the time itself is the browser's
 * local wall-clock, which is also the timezone a person physically at the
 * keyboard cares about - not the school's registered address. */
export function TopbarClock() {
  const [now, setNow] = useState(() => new Date());

  useEffect(() => {
    const timer = window.setInterval(() => setNow(new Date()), 30000);
    return () => window.clearInterval(timer);
  }, []);

  const label = now.toLocaleString([], {
    weekday: "short",
    day: "numeric",
    month: "short",
    hour: "numeric",
    minute: "2-digit",
  });

  return (
    <span className="topbar-clock-chip" title={now.toLocaleString()}>
      <Clock size={14} strokeWidth={2} aria-hidden="true" />
      <span>{label}</span>
    </span>
  );
}

export function userDisplayName(user) {
  if (!user) {
    return "User";
  }
  return user.full_name || [user.last_name, user.first_name, user.middle_name].filter(Boolean).join(" ") || user.email || "User";
}

export function userInitials(user) {
  const name = userDisplayName(user);
  const parts = name.split(" ").filter(Boolean);
  if (parts.length >= 2) {
    return `${parts[0][0]}${parts[1][0]}`.toUpperCase();
  }
  return name.slice(0, 2).toUpperCase();
}

export function resolveSchoolBrand(...sources) {
  const school = sources.find((item) => item && Object.keys(item).length) || {};
  const str = (v) => (typeof v === "string" && v) || null;
  const name =
    str(school.name) ||
    str(school.school_name) ||
    str(school.schoolName) ||
    str(school.school) ||
    str(school.institution_name) ||
    str(school.institutionName) ||
    str(school.tenant?.name) ||
    str(school.user?.school_name) ||
    str(school.user?.schoolName) ||
    str(school.user?.school?.name) ||
    str(school.user?.tenant?.name) ||
    // School Superadmin (proprietor) accounts have no single school/tenant -
    // fall back to their school group's name before the generic default.
    str(school.school_group?.name) ||
    str(school.group_name) ||
    str(school.user?.school_group?.name) ||
    "SchoolDom";
  return {
    name,
    code: str(school.school_code) || str(school.schoolCode) || str(school.tenant?.schema_name) || str(school.user?.school_code) || str(school.user?.schoolCode) || str(school.user?.tenant?.schema_name) || "",
    logo: str(school.logo) || str(school.logo_url) || str(school.logoUrl) || str(school.school_logo) || str(school.schoolLogo) || str(school.logo_path) || str(school.user?.school_logo) || str(school.user?.schoolLogo) || "",
    motto: str(school.motto) || str(school.tagline) || str(school.school_motto) || str(school.schoolMotto) || str(school.school_tagline) || str(school.schoolTagline) || str(school.user?.motto) || str(school.user?.tagline) || "",
    address: str(school.address) || str(school.school_address) || str(school.schoolAddress) || str(school.user?.school_address) || str(school.user?.schoolAddress) || "",
    phone: str(school.phone) || str(school.phone_number) || str(school.phoneNumber) || str(school.school_phone) || str(school.schoolPhone) || str(school.user?.school_phone) || str(school.user?.schoolPhone) || "",
    email: str(school.email) || str(school.school_email) || str(school.schoolEmail) || str(school.user?.school_email) || str(school.user?.schoolEmail) || "",
    school_type: str(school.school_type) || str(school.schoolType) || str(school.type) || str(school.user?.school_type) || str(school.user?.schoolType) || "k12",
    signature: str(school.signature) || str(school.school_signature) || str(school.schoolSignature) || "",
    initials: name
      .split(/\s+/)
      .filter(Boolean)
      .slice(0, 2)
      .map((part) => part[0])
      .join("")
      .toUpperCase() || "SD",
  };
}

export const DEFAULT_DOCUMENT_THEME = {
  orientation: "portrait",
  id_card_orientation: "landscape",
  page_size: "A4",
  margin_mm: 15,
  font_family: "Segoe UI",
  font_size_body: 13,
  font_size_heading: 20,
  primary_color: "#0f766e",
  secondary_color: "#0f172a",
  accent_color: "#0f766e",
  table_style: "bordered",
  border_style: "solid",
  border_width: 1,
  header_note: "",
  footer_text: "",
  show_logo: true,
  show_signature: true,
  watermark_enabled: false,
  watermark_source: "text",
  watermark_text: "",
  watermark_opacity: 8,
};

/** Reads a `document_theme` payload off the first source object that has one
 * (as folded into `_school_payload`/`_school_identity_payload` server-side),
 * merged over the defaults so a school that never saved a theme still gets a
 * complete, renderable object. */
export function resolveDocumentTheme(...sources) {
  for (const source of sources) {
    const theme = source?.document_theme || source?.documentTheme;
    if (theme && Object.keys(theme).length) {
      return { ...DEFAULT_DOCUMENT_THEME, ...theme };
    }
  }
  return DEFAULT_DOCUMENT_THEME;
}

/** Maps a DocumentTheme into the CSS custom properties consumed by
 * documentStylesForExport() - the single theme -> CSS mapping shared by the
 * live preview and the real print/PDF/PNG output, so they can never drift. */
export function themeToCssVars(theme) {
  const t = { ...DEFAULT_DOCUMENT_THEME, ...(theme || {}) };
  return {
    "--doc-primary": t.primary_color,
    "--doc-secondary": t.secondary_color,
    "--doc-accent": t.accent_color,
    "--invoice-accent": t.accent_color,
    "--doc-font-family": `'${t.font_family}'`,
    "--doc-font-size-body": `${t.font_size_body}px`,
    "--doc-font-size-heading": `${t.font_size_heading}px`,
    "--doc-border-width": `${t.border_width}px`,
    "--doc-border-style": t.border_style,
    // Overrides the .id-card-workspace/.id-card-print-area class defaults
    // (inline style always wins) so ID cards pick up the school's theme too.
    "--id-card-teal": t.accent_color,
    "--id-card-green": t.primary_color,
  };
}

const escapePrintableHtml = (value) =>
  String(value ?? "").replace(/[&<>"']/g, (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[char]));

/** The single shared stylesheet for every generated document (report cards,
 * transcripts, testimonials, invoices, receipts, bills, payslips, ID cards,
 * broadsheets, service agreements) across popup-print, PDF (browser
 * print-to-PDF), and PNG (canvas rasterization) output, so a school's
 * Document Customization theme renders identically everywhere. */
export function documentStylesForExport(theme) {
  const t = { ...DEFAULT_DOCUMENT_THEME, ...(theme || {}) };
  const tableStyleCss =
    t.table_style === "striped"
      ? `.document-table tbody tr:nth-child(even),.invoice-doc-items tbody tr:nth-child(even){background:#f1f5f9}.document-table td,.document-table th,.invoice-doc-items td,.invoice-doc-items th{border-left:none;border-right:none;border-top:none}`
      : t.table_style === "minimal"
      ? `.document-table td,.document-table th,.invoice-doc-items td,.invoice-doc-items th{border-left:none;border-right:none;border-top:none}`
      : "";
  const watermarkCss = t.watermark_enabled
    ? `.doc-watermark{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;pointer-events:none;z-index:0;overflow:hidden}.doc-watermark span{font-size:64px;font-weight:800;color:var(--doc-primary);opacity:${Math.max(1, Math.min(40, Number(t.watermark_opacity) || 8))}%;transform:rotate(-30deg);white-space:nowrap}.doc-watermark img{max-width:60%;opacity:${Math.max(1, Math.min(40, Number(t.watermark_opacity) || 8))}%}.official-document,.invoice-document,.service-agreement-document{position:relative}.official-document>*:not(.doc-watermark),.invoice-document>*:not(.doc-watermark),.service-agreement-document>*:not(.doc-watermark){position:relative;z-index:1}`
    : "";
  return `
    @page{size:${t.page_size} ${t.orientation};margin:${t.margin_mm}mm}
    :root{--doc-primary:${t.primary_color};--doc-secondary:${t.secondary_color};--doc-accent:${t.accent_color};--invoice-accent:${t.accent_color};--doc-font-family:'${t.font_family}';--doc-font-size-body:${t.font_size_body}px;--doc-font-size-heading:${t.font_size_heading}px;--doc-border-width:${t.border_width}px;--doc-border-style:${t.border_style}}
    *{box-sizing:border-box}body{margin:0;background:#f3f6fb;color:#0f172a;font-family:var(--doc-font-family),'Segoe UI',Georgia,'Times New Roman',serif;font-size:var(--doc-font-size-body);padding:40px}
    .print-letterhead{display:flex;align-items:center;gap:14px;border-bottom:2px solid var(--doc-secondary);padding-bottom:14px;margin-bottom:24px}
    .print-letterhead img{width:56px;height:56px;object-fit:contain}.print-letterhead h1{font-size:1.15rem;margin:0}
    .print-letterhead p{margin:2px 0 0;font-size:0.85rem;color:#4b5563}.print-body p{line-height:1.7;font-size:0.95rem}
    .print-meta{margin-bottom:18px;font-size:0.85rem;color:#4b5563}.print-signature{margin-top:48px;font-size:0.9rem}
    .official-document{width:min(100%,850px);margin:24px auto;background:#fff;color:#111827;padding:42px;border:1px solid #d7e0ec;box-shadow:0 18px 45px rgba(15,23,42,.12)}.official-doc-header{text-align:center;border-bottom:3px double var(--doc-accent);padding-bottom:18px;margin-bottom:24px}.official-doc-logo{width:82px;height:82px;border-radius:18px;border:1px solid #cbd5e1;display:grid;place-items:center;margin:0 auto 10px;overflow:hidden;background:#f8fafc}.official-doc-logo img{width:100%;height:100%;object-fit:contain}.official-doc-logo span{font-family:Arial,sans-serif;font-weight:900;color:var(--doc-accent)}.official-doc-header h1{font-size:calc(var(--doc-font-size-heading) * 1.4);text-transform:uppercase;letter-spacing:.04em;margin:0}.official-doc-header p{margin:5px 0 0;color:#475569;font-family:Arial,sans-serif}.official-doc-motto{font-style:italic;font-weight:800;color:var(--doc-accent)}.official-doc-title{text-align:center;text-transform:uppercase;letter-spacing:.12em;font-size:var(--doc-font-size-heading);margin:20px 0;color:var(--doc-accent)}.doc-info-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px 24px;margin-bottom:22px}.doc-line{display:flex;gap:10px;border-bottom:1px solid #94a3b8;min-height:30px;align-items:flex-end}.doc-line strong{font-family:Arial,sans-serif;font-size:12px;text-transform:uppercase;white-space:nowrap;color:#334155}.doc-line span{font-weight:700}.document-table{width:100%;border-collapse:collapse;margin:14px 0 24px;font-family:Arial,sans-serif;font-size:13px}.document-table th,.document-table td{border:var(--doc-border-width) var(--doc-border-style) #cbd5e1;padding:8px;text-align:left}.document-table th{background:#eef6f3;color:var(--doc-accent);text-transform:uppercase;font-size:11px}.term-record{break-inside:avoid;margin-bottom:18px}.term-record h3{margin:0 0 8px;font-family:Arial,sans-serif;color:var(--doc-accent)}.testimonial-border{border:12px double var(--doc-accent);padding:28px;background:linear-gradient(0deg,rgba(15,118,110,.035),rgba(15,118,110,.035)),#fff}.testimonial-title{font-size:42px;color:var(--doc-accent);font-weight:900;text-align:center;font-family:var(--doc-font-family),Georgia,'Times New Roman',serif;margin:12px 0 24px}.testimonial-list{display:grid;gap:10px;counter-reset:item}.testimonial-row{display:grid;grid-template-columns:34px 190px 1fr;gap:10px;align-items:end}.testimonial-row:before{counter-increment:item;content:counter(item) ".";font-weight:800}.testimonial-row strong{font-family:Arial,sans-serif;font-size:12px}.testimonial-row span{border-bottom:1px solid #334155;min-height:24px;font-weight:700;padding:0 6px}.doc-summary-strip{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin:18px 0}.doc-summary-strip div{border:1px solid #cbd5e1;padding:10px;background:#f8fafc}.doc-summary-strip strong,.doc-summary-strip span{display:block}.doc-summary-strip strong{font-family:Arial,sans-serif;font-size:11px;color:#64748b;text-transform:uppercase}.doc-summary-strip span{font-size:18px;font-weight:900}.signature-row{display:grid;grid-template-columns:1fr 120px 1fr;gap:20px;align-items:end;margin-top:42px}.signature-line{border-top:1px solid #111827;text-align:center;padding-top:8px;font-family:Arial,sans-serif;font-weight:800;font-size:12px}.doc-signature-img{display:block;height:34px;max-width:150px;object-fit:contain;margin:0 auto 4px}.stamp-seal{width:98px;height:98px;border-radius:50%;background:#dc2626;box-shadow:inset 0 0 0 8px rgba(255,255,255,.18);margin:auto}.stamp-box{border:2px dashed #94a3b8;min-height:86px;display:grid;place-items:center;color:#64748b;font-family:Arial,sans-serif;text-transform:uppercase;font-weight:800}.document-note{font-family:Arial,sans-serif;color:#64748b;font-size:12px}.no-print{display:none}.id-card-print-area{width:100%;min-height:620px;background:#fff;display:grid;grid-template-columns:370px 370px;gap:18px;place-content:center;place-items:center;font-family:Inter,Arial,sans-serif}.id-card-flip-inner{display:contents;transform:none!important}.id-card-face{position:relative;inset:auto;backface-visibility:visible}.id-card-back{transform:none}.id-card-preview-card{width:370px;min-height:560px;background:#fff;color:#102033;border:1px solid #d7e0ec;border-radius:22px;overflow:hidden;box-shadow:none}.id-card-back{display:grid;grid-template-rows:auto 1fr auto;background:#08111f;color:#fff}.id-card-ribbon{background:var(--doc-accent);color:#fff;text-align:center;text-transform:uppercase;letter-spacing:.12em;font-size:12px;font-weight:900;padding:10px}.id-card-top,.id-card-back-head{display:flex;gap:12px;align-items:center;padding:18px 22px;background:linear-gradient(135deg,#f8fbff,#e8f2fb)}.id-card-back-head{background:#102033;color:#fff}.id-card-school-logo,.id-card-photo{display:grid;place-items:center;overflow:hidden;background:#fff;border:1px solid #d8e3ef}.id-card-school-logo{width:54px;height:54px;border-radius:16px;flex:0 0 auto}.id-card-school-logo img,.id-card-photo img,.id-card-back-qr img{width:100%;height:100%;object-fit:cover}.id-card-school-logo span,.id-card-photo span{font-weight:900;color:var(--doc-accent)}.id-card-top strong,.id-card-back-head strong{display:block;font-size:18px}.id-card-motto{display:block;color:var(--doc-accent);font-size:11px;font-style:italic;font-weight:800;margin-top:2px}.id-card-back-head .id-card-motto{color:#a7f3d0}.id-card-top span,.id-card-back-head span{display:block;color:#64748b;font-size:12px;margin-top:2px}.id-card-back-head span{color:#cbd5e1}.id-card-person{display:grid;grid-template-columns:94px 1fr;gap:16px;padding:24px 22px 18px}.id-card-photo{width:94px;height:112px;border-radius:18px}.id-card-person p{margin:4px 0 8px;font-size:24px;line-height:1.05;font-weight:900}.id-card-person strong{display:inline-flex;background:#e7f7ef;color:#0d6b3f;border-radius:999px;padding:6px 10px;font-size:13px}.id-card-person span{display:block;color:#475569;margin-top:10px;font-weight:700}.id-card-details{display:grid;grid-template-columns:1fr 1fr;gap:10px;padding:0 22px 18px}.id-card-details div{border:1px solid #e2e8f0;border-radius:12px;padding:10px;background:#f8fafc}.id-card-details dt{font-size:10px;text-transform:uppercase;letter-spacing:.08em;color:#64748b;font-weight:800}.id-card-details dd{margin:4px 0 0;font-weight:800;font-size:13px}.id-card-signature-block{display:grid;justify-items:center;gap:2px;margin:0 22px 14px}.id-card-signature-img{height:36px;max-width:140px;object-fit:contain}.id-card-signature-block span{font-size:10px;text-transform:uppercase;letter-spacing:.08em;color:#64748b;font-weight:800}.id-card-front-footer{margin:0 22px 22px;padding:16px;border-radius:18px;background:#08111f;color:#fff}.id-card-front-footer strong,.id-card-front-footer span{display:block}.id-card-front-footer span{color:#cbd5e1;font-size:12px;margin-top:6px}.id-card-back-qr-panel{display:grid;justify-items:center;padding:18px 22px 10px;text-align:center}.id-card-back-qr-panel p{margin:0 0 16px;text-transform:uppercase;letter-spacing:.12em;font-weight:900;color:#a7f3d0}.id-card-back-qr{width:250px;height:250px;border-radius:18px;background:#fff;padding:12px;display:grid;place-items:center;color:var(--doc-accent);font-weight:900}.id-card-back-qr img{object-fit:contain}.id-card-back-qr-panel strong{display:inline-flex;margin-top:12px;background:#e7f7ef;color:#0d6b3f;border-radius:999px;padding:7px 12px;font-size:14px}.id-card-back-qr-panel span{display:block;margin-top:6px;font-size:22px;line-height:1.05;font-weight:900}.id-card-back-footer{padding:0 24px 32px;text-align:center;color:#cbd5e1;font-size:12px;line-height:1.45}.id-card-flip-button{display:none}table.print-generic{width:100%;border-collapse:collapse;margin:12px 0}table.print-generic th,table.print-generic td{border-bottom:1px solid #e5e7eb;padding:8px 10px;text-align:left}table.print-generic th:last-child,table.print-generic td:last-child{text-align:right}@media print{body{background:#fff}.official-document{box-shadow:none;margin:0 auto;border:none;min-height:100vh}.testimonial-border{min-height:calc(100vh - 84px)}}@media(max-width:720px){.official-document{padding:24px}.doc-info-grid,.doc-summary-strip,.signature-row{grid-template-columns:1fr}.testimonial-row{grid-template-columns:28px 1fr}.testimonial-row span{grid-column:2}}
    .service-agreement-document{font-family:Georgia,'Times New Roman',serif;color:#1f2933;line-height:1.55;max-width:800px;margin:0 auto;padding:0 6px}
    .service-agreement-document h1{text-align:center;font-size:20px;letter-spacing:.03em;margin:0 0 4px}
    .service-agreement-document .sa-subtitle{text-align:center;color:#52606d;margin-bottom:20px}
    .service-agreement-document h2{font-size:15px;color:#1a365d;margin:20px 0 8px;page-break-inside:avoid}
    .service-agreement-document p{margin:6px 0}
    .service-agreement-document .sa-fill{border-bottom:1px solid #94a3b8;padding:0 4px;font-weight:600}
    .service-agreement-document .sa-input{display:none}
    .service-agreement-document .sa-signature-block{margin-top:32px}
    .service-agreement-document .sa-sig-row{display:flex;align-items:center;gap:12px;border-bottom:1px solid #cbd5e1;padding:10px 0}
    .service-agreement-document .sa-sig-label{flex:0 0 160px;color:#52606d;font-size:12px;text-transform:uppercase;letter-spacing:.04em}
    .service-agreement-document .sa-signature-img{max-height:60px;object-fit:contain}
    .transcript-document .doc-summary-strip{grid-template-columns:repeat(5,1fr)}
    .invoice-document{--invoice-accent:${t.accent_color};font-family:Arial,Helvetica,sans-serif;color:#1e293b}
    .invoice-doc-header{display:flex;justify-content:space-between;gap:24px;align-items:flex-start;border-bottom:2px solid var(--invoice-accent);padding-bottom:16px;margin-bottom:18px}
    .invoice-doc-brand{display:flex;gap:14px;align-items:flex-start}
    .invoice-doc-logo{width:56px;height:56px;border-radius:14px;overflow:hidden;display:grid;place-items:center;background:#f1f5f9;flex:0 0 auto}
    .invoice-doc-logo img{width:100%;height:100%;object-fit:contain}
    .invoice-doc-logo span{font-weight:900;color:var(--invoice-accent)}
    .invoice-doc-brand strong{display:block;font-size:16px;color:#0f172a;margin-bottom:3px}
    .invoice-doc-brand span{display:block;font-size:11.5px;color:#64748b;line-height:1.5}
    .invoice-doc-title-block{text-align:right}
    .invoice-doc-title-block h2{margin:0 0 8px;font-size:22px;letter-spacing:.04em;color:#0f172a}
    .invoice-doc-meta-table{border-collapse:collapse;margin-left:auto}
    .invoice-doc-meta-table td{padding:4px 10px;font-size:12px;border-bottom:1px solid #e2e8f0;text-align:left}
    .invoice-doc-meta-table td:first-child{color:#64748b}
    .invoice-doc-meta-table td:last-child{font-weight:700;color:#0f172a}
    .invoice-doc-cards{display:grid;grid-template-columns:1fr 1fr;gap:16px;margin-bottom:18px}
    .invoice-doc-card,.invoice-doc-panel{border:1px solid #e2e8f0;border-radius:10px;overflow:hidden}
    .invoice-doc-card-head,.invoice-doc-panel-head{padding:8px 14px;font-weight:800;font-size:12px;text-transform:uppercase;letter-spacing:.04em;color:#fff;background:#0f172a}
    .invoice-doc-card-head.accent{background:var(--invoice-accent)}
    .invoice-doc-card-body,.invoice-doc-panel-body{padding:12px 14px}
    .invoice-doc-card-body div{display:flex;justify-content:space-between;gap:10px;padding:4px 0;font-size:12.5px;border-bottom:1px dashed #f1f5f9}
    .invoice-doc-card-body label{color:#64748b}
    .invoice-doc-card.summary .invoice-doc-summary-total{display:flex;justify-content:space-between;align-items:baseline;padding-bottom:8px;margin-bottom:6px;border-bottom:1px solid #e2e8f0}
    .invoice-doc-summary-total span{font-size:12px;color:#64748b;text-transform:uppercase}
    .invoice-doc-summary-total strong{font-size:20px;color:var(--invoice-accent)}
    .invoice-doc-card.summary .row{display:flex;justify-content:space-between;font-size:12.5px;padding:4px 0;color:#475569}
    .invoice-doc-card.summary .row.balance{font-weight:800;color:#0f172a;border-top:1px solid #e2e8f0;margin-top:4px;padding-top:8px}
    .invoice-doc-items thead th{background:#0f172a;color:#fff}
    .invoice-doc-items tbody tr:nth-child(even){background:#f8fafc}
    .invoice-doc-items td,.invoice-doc-items th{text-align:left}
    .invoice-doc-items td:first-child,.invoice-doc-items th:first-child,.invoice-doc-items td:nth-child(3),.invoice-doc-items th:nth-child(3){text-align:center}
    .invoice-doc-items td:last-child,.invoice-doc-items th:last-child,.invoice-doc-items td:nth-child(4),.invoice-doc-items th:nth-child(4){text-align:right}
    .invoice-doc-total-row td{background:#f0fdfa;background:color-mix(in srgb,var(--invoice-accent) 12%,#ffffff);font-weight:900;font-size:14px;color:var(--invoice-accent);border-top:2px solid var(--invoice-accent);text-align:right}
    .invoice-doc-total-row td:first-child{text-align:left}
    .invoice-totals{margin:10px 0 18px;font-family:Arial,sans-serif}
    .invoice-totals .row{display:flex;justify-content:space-between;padding:6px 0;border-bottom:1px solid #e2e8f0;font-size:13px;color:#334155}
    .invoice-totals .row.discount span:last-child{color:#16a34a}
    .invoice-doc-panel.note{border-color:#fde68a}
    .invoice-doc-panel.note .invoice-doc-panel-head{background:#b45309}
    .invoice-doc-panel-body.muted{color:#64748b;font-size:12.5px}
    .invoice-doc-panel-body ul{margin:0 0 10px;padding-left:18px;font-size:12.5px;color:#475569;line-height:1.6}
    .invoice-doc-thanks{font-weight:700;font-size:12.5px;color:#0f172a;margin:0}
    .invoice-account-number{letter-spacing:.04em;color:var(--invoice-accent)}
    .invoice-doc-portal-link{display:inline-block;margin-top:8px;font-size:12px;font-weight:700;color:var(--invoice-accent);text-decoration:none}
    .invoice-doc-signoff{margin-top:34px;display:flex;justify-content:flex-end}
    .invoice-doc-signature{text-align:center}
    .invoice-doc-signature img{display:block;height:40px;max-width:160px;object-fit:contain;margin:0 auto 4px}
    .invoice-doc-signature-blank{display:block;height:40px;border-bottom:1px solid #94a3b8;width:160px;margin:0 auto 4px}
    .invoice-doc-signature span{display:block;font-size:11px;color:#64748b;text-transform:uppercase;letter-spacing:.04em}
    .invoice-doc-signature strong{display:block;font-size:12px;color:#0f172a;margin-top:2px}
    .report-sheet-inner{position:relative;border:1px solid #d6dbe4;border-radius:16px;background:#ffffff;padding:2rem 2.25rem 1.75rem;overflow:hidden}
    .report-letterhead{display:flex;align-items:center;gap:1.1rem;padding-bottom:1.1rem;margin-bottom:1rem;border-bottom:2px double #cbd5e1}
    .report-letterhead-logo{width:76px;height:76px;border-radius:14px;border:2px solid var(--doc-primary,#1d4ed8);overflow:hidden;display:flex;align-items:center;justify-content:center;background:#eef2ff;color:var(--doc-primary,#1d4ed8);font-weight:800;font-size:1.4rem;flex-shrink:0}
    .report-letterhead-logo img{width:100%;height:100%;object-fit:cover}
    .report-letterhead-text{flex:1;min-width:0;text-align:center}
    .report-letterhead-text h1{margin:0;font-size:1.5rem;letter-spacing:.03em;text-transform:uppercase;color:#111827;font-weight:800}
    .report-letterhead-line{margin:.15rem 0 0;font-size:.78rem;color:#475569}
    .report-letterhead-motto{margin:.35rem 0 0;font-size:.78rem;font-style:italic;color:var(--doc-primary,#1d4ed8)}
    .report-letterhead-seal{flex-shrink:0}
    .report-seal-ring{width:72px;height:72px;border-radius:999px;border:2px dashed #94a3b8;display:flex;align-items:center;justify-content:center;text-align:center;font-size:.6rem;font-weight:700;text-transform:uppercase;color:#64748b;letter-spacing:.04em}
    .report-title-bar{display:flex;align-items:center;justify-content:space-between;background:linear-gradient(90deg,var(--doc-primary,#1d4ed8),var(--doc-secondary,#4338ca));color:#ffffff;padding:.55rem 1rem;border-radius:8px;font-size:.78rem;font-weight:700;text-transform:uppercase;letter-spacing:.05em;margin-bottom:1.1rem}
    .report-student-block{display:flex;gap:1.25rem;align-items:center;padding:1rem;border:1px solid #e2e8f0;border-radius:12px;background:#f8fafc;margin-bottom:1.25rem;flex-wrap:wrap}
    .report-student-photo{width:96px;height:96px;border-radius:12px;overflow:hidden;flex-shrink:0;background:var(--doc-primary,#1d4ed8);color:#ffffff;display:flex;align-items:center;justify-content:center;font-weight:800;font-size:1.4rem}
    .report-student-photo img{width:100%;height:100%;object-fit:cover}
    .report-student-info{display:grid;grid-template-columns:repeat(3,minmax(140px,1fr));gap:.6rem 1.5rem;margin:0;flex:1;min-width:260px}
    .report-student-info>div{display:flex;flex-direction:column;gap:.1rem}
    .report-student-info dt{font-size:.66rem;text-transform:uppercase;letter-spacing:.05em;color:#94a3b8;font-weight:700}
    .report-student-info dd{margin:0;font-size:.92rem;font-weight:700;color:#0f172a}
    .report-table-scroll{overflow-x:auto;margin-bottom:1.25rem;border-radius:10px;border:1px solid #e2e8f0}
    .report-subject-table{width:100%;border-collapse:collapse;font-size:.86rem}
    .report-subject-table thead th{background:var(--doc-primary,#1d4ed8);color:#ffffff;text-align:left;padding:.6rem .75rem;font-size:.7rem;text-transform:uppercase;letter-spacing:.04em;font-weight:700}
    .report-subject-table tbody td{padding:.55rem .75rem;border-bottom:1px solid #eef2f7;color:#1e293b}
    .report-subject-table tbody tr:nth-child(even){background:#f8fafc}
    .report-subject-name{font-weight:700}
    .report-subject-table thead th.report-component-col{background:#eef2ff;color:var(--doc-secondary,#4338ca)}
    .report-subject-table tbody td.report-component-col{color:#64748b;font-size:.8rem;text-align:center}
    .report-subject-table thead th.report-total-col{background:var(--doc-secondary,#4338ca)}
    .report-subject-table tbody td.report-total-col{font-weight:800;font-size:.95rem;color:var(--doc-primary,#1d4ed8);background:#eef2ff;text-align:center}
    .report-grade-badge{display:inline-flex;align-items:center;justify-content:center;min-width:28px;padding:.15rem .5rem;border-radius:999px;font-weight:800;font-size:.78rem}
    .report-grade-badge.tone-excellent{background:#dcfce7;color:#15803d}
    .report-grade-badge.tone-good{background:#dbeafe;color:#1d4ed8}
    .report-grade-badge.tone-average{background:#fef3c7;color:#b45309}
    .report-grade-badge.tone-weak{background:#ffedd5;color:#c2410c}
    .report-grade-badge.tone-poor{background:#fee2e2;color:#b91c1c}
    .report-summary-strip{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:.75rem;margin-bottom:1.25rem}
    .report-summary-strip>div{border:1px solid #e2e8f0;border-radius:10px;padding:.65rem .85rem;display:flex;flex-direction:column;gap:.2rem;background:#ffffff}
    .report-summary-strip span{font-size:.66rem;text-transform:uppercase;letter-spacing:.05em;color:#94a3b8;font-weight:700}
    .report-summary-strip strong{font-size:1.15rem;color:var(--doc-primary,#1d4ed8)}
    .report-key-remarks-grid{display:grid;grid-template-columns:1fr 1fr;gap:1.25rem;margin-bottom:1.25rem}
    .report-grade-key{border:1px solid #e2e8f0;border-radius:10px;padding:.85rem 1rem}
    .report-grade-key h4{margin:0 0 .6rem;font-size:.76rem;text-transform:uppercase;letter-spacing:.05em;color:#475569}
    .report-grade-key table{width:100%;border-collapse:collapse;font-size:.8rem}
    .report-grade-key td{padding:.25rem .4rem;color:#475569}
    .report-grade-key-empty{font-size:.8rem;color:#94a3b8;margin:0}
    .report-signature-block{border:1px solid #e2e8f0;border-radius:10px;padding:.85rem 1rem;display:flex;flex-direction:column;justify-content:space-between;gap:1.4rem}
    .report-signature-line{border-bottom:1px solid #94a3b8;padding-bottom:.3rem}
    .report-signature-line span,.report-date-line span{font-size:.7rem;color:#94a3b8;text-transform:uppercase;letter-spacing:.04em}
    .report-sheet-footer{text-align:center;font-size:.78rem;font-style:italic;color:#64748b;border-top:1px dashed #cbd5e1;padding-top:.85rem}
    @media(max-width:720px){.report-key-remarks-grid{grid-template-columns:1fr}}
    .exam-script-sheet{width:min(100%,860px);margin:0 auto}
    .exam-script-inner{border:1px solid #d6dbe4;border-radius:16px;background:#ffffff;padding:2rem 2.25rem 1.75rem}
    .exam-script-head{display:flex;justify-content:space-between;align-items:flex-start;gap:1.25rem;border-bottom:2px double #cbd5e1;padding-bottom:1.1rem;margin-bottom:1.1rem;flex-wrap:wrap}
    .exam-script-brand{display:flex;align-items:center;gap:.85rem}
    .exam-script-logo{width:56px;height:56px;border-radius:12px;border:2px solid var(--doc-primary,#1d4ed8);overflow:hidden;display:flex;align-items:center;justify-content:center;background:#eef2ff;color:var(--doc-primary,#1d4ed8);font-weight:800;flex-shrink:0}
    .exam-script-logo img{width:100%;height:100%;object-fit:cover}
    .exam-script-brand h1{margin:0;font-size:1.15rem;color:#111827;font-weight:800}
    .exam-script-brand p{margin:.15rem 0 0;font-size:.75rem;color:#64748b}
    .exam-script-title-block{text-align:right}
    .exam-script-title-block h2{margin:0;font-size:1.3rem;letter-spacing:.03em;text-transform:uppercase;color:var(--doc-primary,#1d4ed8)}
    .exam-script-title-block p{margin:.2rem 0 0;font-size:.85rem;color:#475569}
    .exam-script-meta-grid{display:grid;grid-template-columns:repeat(3,minmax(140px,1fr));gap:.6rem 1.5rem;margin-bottom:1rem}
    .exam-script-meta-grid div{display:flex;flex-direction:column;gap:.1rem}
    .exam-script-meta-grid span{font-size:.66rem;text-transform:uppercase;letter-spacing:.05em;color:#94a3b8;font-weight:700}
    .exam-script-meta-grid strong{font-size:.92rem;color:#0f172a}
    .exam-script-score-strip{display:grid;grid-template-columns:repeat(auto-fit,minmax(120px,1fr));gap:.75rem;margin-bottom:1.4rem}
    .exam-script-score-strip div{border:1px solid #e2e8f0;border-radius:10px;padding:.6rem .8rem;background:#f8fafc;display:flex;flex-direction:column;gap:.15rem}
    .exam-script-score-strip span{font-size:.66rem;text-transform:uppercase;letter-spacing:.05em;color:#94a3b8;font-weight:700}
    .exam-script-score-strip strong{font-size:1.1rem;color:var(--doc-primary,#1d4ed8)}
    .exam-script-questions{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:1rem}
    .exam-script-question{border:1px solid #e2e8f0;border-left:4px solid #94a3b8;border-radius:10px;padding:.85rem 1rem;page-break-inside:avoid}
    .exam-script-question.tone-correct{border-left-color:#16a34a}
    .exam-script-question.tone-incorrect{border-left-color:#dc2626;background:#fef7f7}
    .exam-script-question.tone-partial{border-left-color:#0284c7}
    .exam-script-question.tone-unanswered{border-left-color:#94a3b8;background:#f8fafc}
    .exam-script-question.tone-pending{border-left-color:#d97706;background:#fffbeb}
    .exam-script-question-head{display:flex;justify-content:space-between;align-items:center;font-size:.78rem;font-weight:800;color:#475569;margin-bottom:.5rem;text-transform:uppercase;letter-spacing:.03em}
    .exam-script-question-text{font-size:.92rem;color:#0f172a;margin-bottom:.5rem;line-height:1.5}
    .exam-script-question-image{max-width:280px;display:block;margin:.4rem 0;border-radius:8px;border:1px solid #e2e8f0}
    .exam-script-passage{background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px;padding:.6rem .8rem;margin-bottom:.6rem;font-size:.85rem;color:#334155}
    .exam-script-answer-row{display:grid;grid-template-columns:1fr 1fr;gap:.75rem;margin-top:.4rem;font-size:.85rem}
    .exam-script-answer-row div{border:1px solid #e2e8f0;border-radius:8px;padding:.5rem .65rem}
    .exam-script-answer-row span{display:block;font-size:.66rem;text-transform:uppercase;letter-spacing:.04em;color:#94a3b8;font-weight:700;margin-bottom:.2rem}
    .exam-script-feedback{margin-top:.5rem;font-size:.82rem;color:#475569;font-style:italic}
    .exam-script-footer{text-align:center;font-size:.75rem;color:#94a3b8;margin-top:1.4rem;padding-top:.8rem;border-top:1px dashed #cbd5e1}
    @media(max-width:640px){.exam-script-meta-grid{grid-template-columns:1fr 1fr}.exam-script-answer-row{grid-template-columns:1fr}.exam-script-head{flex-direction:column}.exam-script-title-block{text-align:left}}
    ${tableStyleCss}
    ${watermarkCss}
  `;
}

export function OfficialDocHeader({ school, title }) {
  const brand = resolveSchoolBrand(school);
  return (
    <header className="official-doc-header">
      <div className="official-doc-logo">
        {brand.logo ? <img src={brand.logo} alt={`${brand.name} logo`} /> : <span>{brand.initials}</span>}
      </div>
      <h1>{brand.name}</h1>
      {brand.motto ? <p className="official-doc-motto">{brand.motto}</p> : null}
      <p>{school?.address || brand.code || "Official School Record"}</p>
      {brand.email ? <p>{brand.email}</p> : null}
      <h2 className="official-doc-title">{title}</h2>
    </header>
  );
}

/** The letterhead report-card sheet - shared by the admin's "Results &
 * Report Cards" screen and the student's own Results page, so a student
 * sees exactly the same document an admin generates for them (same markup,
 * same data), not a simplified stand-in. `report` is the report_card
 * payload from either /api/app/results/report/<code>/ (admin) or
 * /api/app/results/my/ (student) - both come from the same
 * _student_result_report() on the backend. `elementId` is what
 * downloadPrintablePng() rasterizes, so each caller needs a unique one if
 * more than one copy could ever be on the page at once. */
const REPORT_COMPONENT_COLUMNS = [
  ["theory", "Theory"],
  ["cbt", "CBT"],
  ["assessment", "Assessment"],
  ["assignment", "Assignment"],
  ["attendance", "Attendance"],
  ["other", "Other"],
];

const tidyReportMark = (value) => {
  const number = Number(value || 0);
  return Number.isInteger(number) ? String(number) : number.toFixed(2).replace(/\.?0+$/, "");
};

// StudentTraitRecord's wire shape, on both sides of the trait-rating UI
// (teacher and admin panels in App.jsx / AdminScreens.jsx): the API's GET
// `selected.affective/psychomotor` and the report card's
// `affective_traits`/`psychomotor_skills` are each a list of {name, rating}
// for whichever traits are flagged; the editing UI keeps them as a
// {name: rating} map instead, since that's what a per-row input needs to
// look up its own value. A trait is "flagged" purely by the key existing in
// the map - its rating can still be "" (flagged with no figure given, same
// as the original checkbox-only behavior) - so checking a trait and typing
// its rating are two separate actions, not one.
export function traitSelectionToMap(selected) {
  const toMap = (list) => Object.fromEntries((list || []).map((item) => [item.name, item.rating || ""]));
  return { affective: toMap(selected?.affective), psychomotor: toMap(selected?.psychomotor) };
}

// Inverse of traitSelectionToMap for the save payload - every key present in
// the map is flagged (regardless of whether its rating is blank); a trait
// is un-flagged by removing its key, not by clearing its rating.
export function traitMapToEntries(map) {
  return Object.entries(map || {}).map(([name, rating]) => ({ name, rating: (rating || "").trim() }));
}

export function ReportCardSheet({ report, gradeScales = [], elementId }) {
  const brand = resolveSchoolBrand(report?.school);
  const student = report?.student || {};
  const scores = report?.scores || [];
  const termLabel = scores.find((row) => row.term)?.term || "";
  const gradeTone = (letter) => {
    const first = (letter || "").trim().charAt(0).toUpperCase();
    if (first === "A") return "excellent";
    if (first === "B") return "good";
    if (first === "C") return "average";
    if (first === "D") return "weak";
    return "poor";
  };
  // A school either grades with a straight score or breaks it into a
  // theory/CBT/assessment/assignment/attendance/other mark sheet - only
  // show the columns a subject actually has marks in, so a school that
  // just uses "score" doesn't get a table full of misleading zero columns.
  const activeComponents = REPORT_COMPONENT_COLUMNS.filter(([key]) =>
    scores.some((row) => Number(row.components?.[key]) > 0)
  );
  // A Non K-12 school can switch grading off: no Grade column, no grading key.
  const gradingOn = report?.grading_enabled !== false;
  // S/N, Subject, [...components], Total, Max, %, [Grade], Teacher, Remark
  const columnCount = (gradingOn ? 8 : 7) + activeComponents.length;

  return (
    <div className="report-sheet" id={elementId}>
      <div className="report-sheet-inner">
        <header className="report-letterhead">
          <div className="report-letterhead-logo">
            {brand.logo ? <img src={brand.logo} alt={`${brand.name} logo`} /> : <span>{brand.initials}</span>}
          </div>
          <div className="report-letterhead-text">
            <h1>{brand.name}</h1>
            {brand.address ? <p className="report-letterhead-line">{brand.address}</p> : null}
            {(brand.phone || brand.email) ? (
              <p className="report-letterhead-line">
                {[brand.phone, brand.email].filter(Boolean).join("  ·  ")}
              </p>
            ) : null}
            {brand.motto ? <p className="report-letterhead-motto">&ldquo;{brand.motto}&rdquo;</p> : null}
          </div>
          <div className="report-letterhead-seal">
            <div className="report-seal-ring">
              <span>Academic<br />Report</span>
            </div>
          </div>
        </header>

        <div className="report-title-bar">
          <span>Student Academic Report</span>
          <span>{termLabel || "Current Term"}</span>
        </div>

        <section className="report-student-block">
          <div className="report-student-photo">
            {student.profile_picture ? (
              <img src={student.profile_picture} alt={student.name || "Student"} />
            ) : (
              <span>{(student.name || "Student").slice(0, 2).toUpperCase()}</span>
            )}
          </div>
          <dl className="report-student-info">
            <div><dt>Name</dt><dd>{student.name || "-"}</dd></div>
            <div><dt>Student ID</dt><dd>{student.student_id || "-"}</dd></div>
            <div><dt>Class</dt><dd>{student.class_name || "-"}</dd></div>
            <div><dt>Gender</dt><dd>{student.gender || "-"}</dd></div>
            <div><dt>Term</dt><dd>{termLabel || "-"}</dd></div>
            <div><dt>Position</dt><dd>{report?.class_position ? `${report.class_position} of ${report.class_size}` : "N/A"}</dd></div>
          </dl>
        </section>

        <div className="report-table-scroll">
          <table className="report-subject-table">
            <thead>
              <tr>
                <th>S/N</th>
                <th>Subject</th>
                {activeComponents.map(([key, label]) => <th key={key} className="report-component-col">{label}</th>)}
                <th className="report-total-col">{activeComponents.length ? "Total" : "Score"}</th>
                <th>Max</th>
                <th>%</th>
                {gradingOn ? <th>Grade</th> : null}
                <th>Teacher</th>
                <th>Remark</th>
              </tr>
            </thead>
            <tbody>
              {scores.length ? (
                scores.map((row, index) => (
                  <tr key={row.id}>
                    <td>{index + 1}</td>
                    <td className="report-subject-name">{row.subject}</td>
                    {activeComponents.map(([key]) => (
                      <td key={key} className="report-component-col">{tidyReportMark(row.components?.[key])}</td>
                    ))}
                    <td className="report-total-col">{tidyReportMark(row.score)}</td>
                    <td>{tidyReportMark(row.max_score)}</td>
                    <td>{row.percentage != null ? `${row.percentage}%` : "-"}</td>
                    {gradingOn ? (
                      <td>
                        <span className={`report-grade-badge tone-${gradeTone(row.grade)}`}>{row.grade || "-"}</span>
                      </td>
                    ) : null}
                    <td>{row.teacher || "-"}</td>
                    <td>{row.performance_remark || "-"}</td>
                  </tr>
                ))
              ) : (
                <tr>
                  <td colSpan={columnCount}>No subject scores found.</td>
                </tr>
              )}
            </tbody>
          </table>
        </div>

        <div className="report-summary-strip">
          <div><span>Grand Total</span><strong>{report?.total_score ?? 0}</strong></div>
          <div><span>Average</span><strong>{report?.average_score ?? 0}%</strong></div>
          <div><span>Subjects</span><strong>{scores.length}</strong></div>
          <div><span>Class Position</span><strong>{report?.class_position ? `${report.class_position} / ${report.class_size}` : "N/A"}</strong></div>
        </div>

        {(report?.affective_traits?.length || report?.psychomotor_skills?.length) ? (
          <div className="report-traits-grid">
            {report.affective_traits?.length ? (
              <div className="report-traits-col">
                <h4>Affective Traits</h4>
                <table className="report-traits-table">
                  <tbody>
                    {report.affective_traits.map((trait) => (
                      <tr key={trait.name}><td>{trait.name}</td><td>{trait.rating}</td></tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : null}
            {report.psychomotor_skills?.length ? (
              <div className="report-traits-col">
                <h4>Psychomotor Skills</h4>
                <table className="report-traits-table">
                  <tbody>
                    {report.psychomotor_skills.map((trait) => (
                      <tr key={trait.name}><td>{trait.name}</td><td>{trait.rating}</td></tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : null}
          </div>
        ) : null}

        <div className={`report-key-remarks-grid${gradingOn ? "" : " no-grade-key"}`}>
          {gradingOn ? (
            <div className="report-grade-key">
              <h4>Grading Key</h4>
              {gradeScales.length ? (
                <table>
                  <tbody>
                    {gradeScales.map((scale) => (
                      <tr key={scale.letter}>
                        <td><span className={`report-grade-badge tone-${gradeTone(scale.letter)}`}>{scale.letter}</span></td>
                        <td>{scale.min_percentage}&ndash;{scale.max_percentage}%</td>
                        <td>{scale.remark || ""}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              ) : (
                <p className="report-grade-key-empty">No grading scale configured.</p>
              )}
            </div>
          ) : null}
          <div className="report-signature-block">
            <div className="report-signature-line">
              {report?.class_teacher_signature ? <img src={report.class_teacher_signature} alt="Class Teacher's signature" className="doc-signature-img" /> : null}
              <span>Class Teacher&apos;s Signature</span>
            </div>
            <div className="report-signature-line">
              {brand.signature ? <img src={brand.signature} alt="Head Teacher's signature" className="doc-signature-img" /> : null}
              <span>Head Teacher&apos;s Signature</span>
            </div>
            <div className="report-date-line"><span>Date Issued: {formatDate(new Date())}</span></div>
          </div>
        </div>

        <footer className="report-sheet-footer">
          {brand.motto || `${brand.name} · Excellence in Education`}
        </footer>
      </div>
    </div>
  );
}

const EXAM_SCRIPT_TONE = {
  correct: "correct",
  incorrect: "incorrect",
  partial: "partial",
  unanswered: "unanswered",
  pending: "pending",
};

const tidyScriptMark = (value) => {
  const number = Number(value || 0);
  return Number.isInteger(number) ? String(number) : number.toFixed(2).replace(/\.?0+$/, "");
};

/** The printable, letterhead version of a single student's CBT exam script -
 * every question, their answer, the correct answer, and marks awarded, laid
 * out as a standalone document rather than the compact review list
 * ExamSubmissionModal shows on screen. `review` is the payload from
 * GET /api/exams/attempt/<id>/review/ (attempt_review) - same shape that
 * modal already renders, so this is just a second, exportable presentation
 * of the same data, always covering every question regardless of any
 * on-screen filter the reviewer had active. `school` drives the letterhead
 * via resolveSchoolBrand, same as ReportCardSheet. */
export function ExamScriptSheet({ review, school, elementId }) {
  const brand = resolveSchoolBrand(school);
  const questions = review?.questions || [];

  return (
    <div className="exam-script-sheet" id={elementId}>
      <div className="exam-script-inner">
        <header className="exam-script-head">
          <div className="exam-script-brand">
            <div className="exam-script-logo">
              {brand.logo ? <img src={brand.logo} alt={`${brand.name} logo`} /> : <span>{brand.initials}</span>}
            </div>
            <div>
              <h1>{brand.name}</h1>
              {brand.address ? <p>{brand.address}</p> : null}
            </div>
          </div>
          <div className="exam-script-title-block">
            <h2>Exam Script</h2>
            <p>{review?.exam_title || "Exam"}{review?.subject ? ` · ${review.subject}` : ""}</p>
          </div>
        </header>

        <div className="exam-script-meta-grid">
          <div><span>Student</span><strong>{review?.student_name || "-"}</strong></div>
          <div><span>Student ID</span><strong>{review?.student_id || "-"}</strong></div>
          <div><span>Class</span><strong>{review?.class_name || "-"}</strong></div>
          <div><span>Exam Type</span><strong>{review?.exam_type || "-"}</strong></div>
          <div><span>Submitted</span><strong>{formatDate(review?.submitted_at)}</strong></div>
          <div><span>Questions</span><strong>{review?.answered_questions ?? 0} of {review?.total_questions ?? 0} answered</strong></div>
        </div>

        <div className="exam-script-score-strip">
          <div><span>Score</span><strong>{tidyScriptMark(review?.score)} / {tidyScriptMark(review?.total_marks)}</strong></div>
          <div><span>Percentage</span><strong>{review?.percentage ?? 0}%</strong></div>
          {review?.grade ? <div><span>Grade</span><strong>{review.grade}{review.grade_remark ? ` (${review.grade_remark})` : ""}</strong></div> : null}
          <div><span>Status</span><strong>{review?.is_published ? "Published" : "Not published"}</strong></div>
        </div>

        <ol className="exam-script-questions">
          {questions.map((row) => (
            <li key={row.question_id} className={`exam-script-question tone-${EXAM_SCRIPT_TONE[row.status] || "unanswered"}`}>
              <div className="exam-script-question-head">
                <span>Question {row.number}</span>
                <span>
                  {row.status === "pending" ? "— " : `${tidyScriptMark(row.marks_awarded)} `}
                  / {tidyScriptMark(row.marks_possible)} marks
                </span>
              </div>

              {row.passage?.passage_text ? (
                <div className="exam-script-passage">
                  {row.passage.title ? <strong>{row.passage.title}</strong> : null}
                  <RichText value={row.passage.passage_text} />
                </div>
              ) : null}

              <RichText className="exam-script-question-text" value={row.question_text} placeholder={<em>(No question text)</em>} />
              {row.image ? <img className="exam-script-question-image" src={row.image} alt="" /> : null}

              <div className="exam-script-answer-row">
                <div>
                  <span>Student&apos;s answer</span>
                  {row.student_answer ? <RichText value={row.student_answer} /> : <em>No answer submitted</em>}
                </div>
                {row.status !== "pending" && row.correct_answer ? (
                  <div>
                    <span>Correct answer</span>
                    <RichText value={row.correct_answer} />
                  </div>
                ) : null}
              </div>

              {row.teacher_feedback ? (
                <p className="exam-script-feedback">Teacher feedback: {row.teacher_feedback}</p>
              ) : null}
            </li>
          ))}
        </ol>

        <footer className="exam-script-footer">
          Generated by {brand.name} via SchoolDom on {formatDate(new Date())}
        </footer>
      </div>
    </div>
  );
}

/** Opens a popup (or, if popups are blocked, a hidden iframe) containing a
 * clone of the given element's markup and triggers the browser's print
 * dialog on load - this app's "Download as PDF" is the browser's own
 * Print -> Save as PDF, there is no server-side PDF generator. Optional
 * `theme` (a DocumentTheme payload) drives colors/fonts/page setup via
 * documentStylesForExport(); omit it to fall back to the shared defaults. */
export function openPrintableDocument(elementId, title, theme) {
  const element = document.getElementById(elementId);
  if (!element) {
    throw new Error("The document preview is not ready yet.");
  }
  const content = `<!doctype html><html><head><meta charset="utf-8" /><meta name="viewport" content="width=device-width,initial-scale=1" /><title>${escapePrintableHtml(title)}</title><style>${documentStylesForExport(theme)}</style></head><body>${element.outerHTML}<script>window.onload=()=>{window.focus();window.print();};</script></body></html>`;

  const printWindow = window.open("", "_blank", "noopener,noreferrer,width=980,height=1200");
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
  iframe.style.overflow = "hidden";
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

/** Replaces every <img src> under `root` with a base64 data: URI, fetching
 * each image first. Canvas rendering taints (and permanently blocks
 * toBlob/toDataURL export) as soon as it draws an SVG that references an
 * external image URL, even a same-origin one, once that SVG is loaded via
 * a blob: URL - the browser can no longer prove the embedded image is
 * CORS-safe. Inlining as data: URIs removes the external reference
 * entirely, so there's nothing left to taint the canvas. Images that can't
 * be fetched (CORS-blocked, offline, deleted) are dropped rather than left
 * as an external URL, so the export still succeeds without them. */
async function inlineImagesAsDataUrls(root) {
  const images = Array.from(root.querySelectorAll("img"));
  await Promise.all(
    images.map(async (img) => {
      const src = img.src;
      if (!src || src.startsWith("data:")) return;
      try {
        const response = await fetch(src);
        if (!response.ok) throw new Error("Image request failed.");
        const blob = await response.blob();
        const dataUrl = await new Promise((resolve, reject) => {
          const reader = new FileReader();
          reader.onload = () => resolve(reader.result);
          reader.onerror = () => reject(reader.error || new Error("Could not read image."));
          reader.readAsDataURL(blob);
        });
        img.setAttribute("src", dataUrl);
      } catch {
        img.removeAttribute("src");
      }
    })
  );
}

// Fonts loaded via the remote Google Fonts @import in styles.css. Selectable
// in document theme settings (currently just Manrope) alongside plain system
// fonts (Segoe UI/Georgia/Arial/Times New Roman). Safe to use for print/PDF
// (openPrintableDocument opens a real browser print window - unaffected) but
// NOT for the PNG export below: the SVG foreignObject -> canvas render taints
// as soon as its embedded text needs a cross-origin font file, even one
// already cached from the page's own stylesheet, so canvas.toBlob() throws
// "Tainted canvases may not be exported" for every document using one of
// these, regardless of images. Substitute a visually-close system font for
// the canvas render only; the live preview and print/PDF output keep the
// school's actual chosen font untouched.
const CANVAS_UNSAFE_FONT_FALLBACK = {
  Manrope: "Segoe UI",
  Inter: "Segoe UI",
  Outfit: "Segoe UI",
  "JetBrains Mono": "Consolas",
};

// Pixel density of the exported canvas (2x keeps text crisp when zoomed).
const CANVAS_SCALE = 2;

/** Rasterizes the given element (via an SVG foreignObject -> canvas, no
 * external library) into an in-memory <canvas>, styled with the same
 * documentStylesForExport(theme) used by print output. Shared by both the
 * PNG and PDF export paths below, so they can never drift out of sync. */
async function renderPrintableElementToCanvas(elementId, title, theme) {
  const element = document.getElementById(elementId);
  if (!element) {
    throw new Error("The document preview is not ready yet.");
  }
  const canvasSafeTheme = {
    ...(theme || {}),
    font_family: CANVAS_UNSAFE_FONT_FALLBACK[theme?.font_family] || theme?.font_family || DEFAULT_DOCUMENT_THEME.font_family,
  };
  const clone = element.cloneNode(true);
  clone.setAttribute("xmlns", "http://www.w3.org/1999/xhtml");
  await inlineImagesAsDataUrls(clone);
  // A horizontally scrolling container (the report card's subject table when a
  // school uses every score column) would be rasterized as a clipped box with a
  // scrollbar drawn into the page and its last columns cut off. Instead let it
  // show everything and give the whole page the extra width it needs. The
  // clone has the same structure as the live element, so nodes pair by index.
  let extraWidth = 0;
  const liveNodes = Array.from(element.querySelectorAll("*"));
  const cloneNodes = Array.from(clone.querySelectorAll("*"));
  liveNodes.forEach((node, index) => {
    const overflowX = window.getComputedStyle(node).overflowX;
    if ((overflowX === "auto" || overflowX === "scroll") && node.scrollWidth > node.clientWidth + 1) {
      extraWidth = Math.max(extraWidth, node.scrollWidth - node.clientWidth);
      if (cloneNodes[index]) {
        cloneNodes[index].style.overflow = "visible";
      }
    }
  });
  const rect = element.getBoundingClientRect();
  const width = Math.max(850, Math.ceil(rect.width || element.scrollWidth || 850)) + Math.min(extraWidth, 1200);
  const height = Math.max(1100, Math.ceil(element.scrollHeight || rect.height || 1100));
  // clone.outerHTML serializes void elements (<img>, <br>, ...) HTML5-style,
  // with no self-closing slash - invalid XML. Since this markup gets
  // embedded in an SVG (an XML document) below, that silently breaks the
  // whole export for any document with an image or a <br> in it (i.e.
  // nearly all of them - every letterhead has a logo). XMLSerializer always
  // self-closes void elements correctly, unlike .outerHTML on a live node.
  const serializedClone = new XMLSerializer().serializeToString(clone);
  const html = `<div xmlns="http://www.w3.org/1999/xhtml" style="width:${width}px;background:#ffffff;">${serializedClone}</div>`;
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${height}" viewBox="0 0 ${width} ${height}"><foreignObject width="100%" height="100%"><style>${documentStylesForExport(canvasSafeTheme)}</style>${html}</foreignObject></svg>`;
  // Loaded as a data: URL, not a blob: URL. Current Chromium (Chrome / Edge)
  // marks the canvas as tainted after drawing a foreignObject SVG that came
  // from a blob: URL, so toDataURL()/toBlob() threw "Tainted canvases may not
  // be exported" for every document - report cards, invoices, CBT scripts,
  // even a one-word test page - while the same SVG as a data: URL is fine.
  const svgUrl = await new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(reader.error || new Error(`Could not render ${title || "document"}.`));
    reader.readAsDataURL(new Blob([svg], { type: "image/svg+xml;charset=utf-8" }));
  });
  const image = new Image();
  const canvas = await new Promise((resolve, reject) => {
    image.onload = () => {
      try {
        const canvas = document.createElement("canvas");
        const scale = CANVAS_SCALE;
        canvas.width = width * scale;
        canvas.height = height * scale;
        const context = canvas.getContext("2d");
        context.fillStyle = "#ffffff";
        context.fillRect(0, 0, canvas.width, canvas.height);
        context.scale(scale, scale);
        context.drawImage(image, 0, 0);
        resolve(canvas);
      } catch (renderError) {
        reject(renderError);
      }
    };
    image.onerror = () => reject(new Error(`Could not render ${title || "document"}.`));
    image.src = svgUrl;
  });
  return { canvas, width, height };
}

export async function downloadPrintablePng(elementId, filename, title, theme) {
  const { canvas } = await renderPrintableElementToCanvas(elementId, title, theme);
  const pngUrl = await new Promise((resolve, reject) => {
    canvas.toBlob((blob) => {
      if (!blob) {
        reject(new Error("Could not render PNG."));
        return;
      }
      resolve(URL.createObjectURL(blob));
    }, "image/png");
  });
  const link = document.createElement("a");
  link.href = pngUrl;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(pngUrl);
}

/** Same rasterized render as downloadPrintablePng, wrapped in a single-page
 * PDF sized to the document instead of exported as an image file. jsPDF is
 * loaded on demand so it never adds weight to the main bundle for the
 * common case where a user never clicks "Download as PDF". */
export async function downloadPrintablePdf(elementId, filename, title, theme) {
  const { canvas: fullCanvas, width } = await renderPrintableElementToCanvas(elementId, title, theme);
  // The render enforces a minimum page height, so a short document (a report
  // card with a couple of subjects) would end with a third of the page blank.
  // Crop to the last inked row instead - pixel based, so it can never clip
  // real content.
  const canvas = trimBottomWhitespace(fullCanvas);
  const height = canvas.height / CANVAS_SCALE;
  const { jsPDF } = await import("jspdf");
  const doc = new jsPDF({
    orientation: width > height ? "landscape" : "portrait",
    unit: "pt",
    format: [width, height],
    compress: true,
  });
  // The "FAST" flate pass matters: jsPDF stores a PNG's raw pixels when no
  // compression is asked for, which made a one-page report card ~13 MB.
  doc.addImage(canvas.toDataURL("image/png"), "PNG", 0, 0, width, height, undefined, "FAST");
  doc.save(filename);
}

/** Returns the canvas cropped to its last non-white row plus a margin (at
 * least MIN_PDF_HEIGHT css px tall). Returns the original if it is already
 * tight or unreadable. */
function trimBottomWhitespace(canvas, marginCssPx = 28) {
  const MIN_PDF_HEIGHT = 400;
  try {
    const context = canvas.getContext("2d");
    const { width: pixelWidth, height: pixelHeight } = canvas;
    const rowsPerRead = 32;
    let lastInkRow = -1;
    for (let end = pixelHeight; end > 0 && lastInkRow < 0; end -= rowsPerRead) {
      const start = Math.max(0, end - rowsPerRead);
      const { data } = context.getImageData(0, start, pixelWidth, end - start);
      for (let row = end - start - 1; row >= 0 && lastInkRow < 0; row -= 1) {
        const rowOffset = row * pixelWidth * 4;
        for (let x = 0; x < pixelWidth; x += 1) {
          const i = rowOffset + x * 4;
          if (data[i] < 250 || data[i + 1] < 250 || data[i + 2] < 250) {
            lastInkRow = start + row;
            break;
          }
        }
      }
    }
    if (lastInkRow < 0) return canvas;
    const targetHeight = Math.min(
      pixelHeight,
      Math.max(MIN_PDF_HEIGHT * CANVAS_SCALE, lastInkRow + 1 + marginCssPx * CANVAS_SCALE)
    );
    if (targetHeight >= pixelHeight) return canvas;
    const cropped = document.createElement("canvas");
    cropped.width = pixelWidth;
    cropped.height = targetHeight;
    cropped.getContext("2d").drawImage(canvas, 0, 0, pixelWidth, targetHeight, 0, 0, pixelWidth, targetHeight);
    return cropped;
  } catch {
    return canvas;
  }
}

export function academicGroupLabels(...sources) {
  const brand = resolveSchoolBrand(...sources);
  const isNonK12 = String(brand.school_type || "k12").toLowerCase() === "non_k12";
  return isNonK12
    ? {
        singular: "Department / Faculty",
        plural: "Departments & Faculties",
        shortPlural: "Departments",
        select: "Select department / faculty",
        unassigned: "Unassigned department",
        fee: "Department / Faculty Fee",
        feePlural: "Department / Faculty Fees",
      }
    : {
        singular: "Class",
        plural: "Classes",
        shortPlural: "Classes",
        select: "Select class",
        unassigned: "Unassigned",
        fee: "Class Fee",
        feePlural: "Class Fees",
      };
}

export function SchoolBrand({ school, subtitle = "", compact = false }) {
  const brand = resolveSchoolBrand(school);
  return (
    <div className={`school-brand ${compact ? "compact" : ""}`}>
      <div className="school-brand-logo">
        {brand.logo ? <img src={brand.logo} alt={`${brand.name} logo`} /> : <span>{brand.initials}</span>}
      </div>
      <div>
        <div className="brand-title-primary">{brand.name}</div>
        {subtitle ? <div className="brand-sub">{subtitle}</div> : null}
        {brand.motto ? <div className="brand-motto">{brand.motto}</div> : null}
      </div>
    </div>
  );
}

export function roleLabel(role) {
  if (!role) {
    return "Member";
  }
  return role
    .split("_")
    .map((chunk) => chunk[0].toUpperCase() + chunk.slice(1))
    .join(" ");
}

export function userRoleLabel(user) {
  if (!user) {
    return "Member";
  }
  return user.display_role || user.admin_title || user.adminTitle || roleLabel(user.role);
}

export function BellIcon({ className = "" }) {
    return (
      <svg className={className} viewBox="0 0 24 24" aria-hidden="true">
      <path d="M15 18h5l-1.4-1.9a2 2 0 0 1-.4-1.2V11a6.2 6.2 0 0 0-12.4 0v3.9a2 2 0 0 1-.4 1.2L4 18h5" />
      <path d="M9.6 18a2.4 2.4 0 0 0 4.8 0" />
    </svg>
  );
}

export function FilterIcon({ className = "" }) {
  return (
    <svg className={className} viewBox="0 0 24 24" aria-hidden="true">
      <path d="M4 6h16l-6.3 7.4v4.8l-3.4 1.8v-6.6L4 6z" />
    </svg>
  );
}

export function PaintbrushIcon({ className = "" }) {
  return (
    <svg className={className} viewBox="0 0 24 24" aria-hidden="true" focusable="false">
      <path d="M18.7 3.3a2.2 2.2 0 0 1 3.1 3.1l-8.9 8.9-3.1-3.1 8.9-8.9Z" />
      <path d="M8.7 13.3c-1.6.3-2.7 1.3-3.1 2.9-.2.9-.7 1.6-1.5 2.1 2.1.7 5.4.7 6.8-1.3.7-1 .7-2.3-.1-3.1l-2.1-.6Z" />
    </svg>
  );
}

export function ThemeModeIcon({ mode = "dark", className = "" }) {
  if (mode === "light") {
    return (
      <svg className={className} viewBox="0 0 24 24" aria-hidden="true">
        <circle cx="12" cy="12" r="4.5" />
        <path d="M12 2v3" />
        <path d="M12 19v3" />
        <path d="M2 12h3" />
        <path d="M19 12h3" />
        <path d="M4.9 4.9l2.1 2.1" />
        <path d="M17 17l2.1 2.1" />
        <path d="M19.1 4.9L17 7" />
        <path d="M7 17l-2.1 2.1" />
      </svg>
    );
  }

  return (
    <svg className={className} viewBox="0 0 24 24" aria-hidden="true">
      <path d="M20.4 15.4A8.5 8.5 0 0 1 8.6 3.6a8.5 8.5 0 1 0 11.8 11.8Z" />
    </svg>
  );
}

export function DashboardIcon({ name = "overview", className = "" }) {
  const paths = {
    overview: [
      <path key="1" d="M4 13h6V4H4v9Z" />,
      <path key="2" d="M14 20h6V4h-6v16Z" />,
      <path key="3" d="M4 20h6v-3H4v3Z" />,
    ],
    home: [
      <path key="1" d="M3 11.5 12 4l9 7.5" />,
      <path key="2" d="M5.5 10.5V20h13v-9.5" />,
      <path key="3" d="M9.5 20v-6h5v6" />,
    ],
    exam: [
      <path key="1" d="M7 4h10l2 2v14H5V4h2Z" />,
      <path key="2" d="M8 9h8" />,
      <path key="3" d="M8 13h6" />,
      <path key="4" d="M8 17h4" />,
    ],
    calendar: [
      <path key="1" d="M5 5h14v15H5V5Z" />,
      <path key="2" d="M8 3v4" />,
      <path key="3" d="M16 3v4" />,
      <path key="4" d="M5 10h14" />,
    ],
    attendance: [
      <path key="1" d="M9 12l2 2 4-5" />,
      <path key="2" d="M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18Z" />,
    ],
    planning: [
      <path key="1" d="M5 4h14v16H5V4Z" />,
      <path key="2" d="M8 8h8" />,
      <path key="3" d="M8 12h8" />,
      <path key="4" d="M8 16h5" />,
    ],
    message: [
      <path key="1" d="M4 6h16v12H4V6Z" />,
      <path key="2" d="m4 7 8 6 8-6" />,
    ],
    results: [
      <path key="1" d="M5 19V9" />,
      <path key="2" d="M12 19V5" />,
      <path key="3" d="M19 19v-7" />,
      <path key="4" d="M4 19h16" />,
    ],
    requests: [
      <path key="1" d="M7 4h10v16H7V4Z" />,
      <path key="2" d="M9 9h6" />,
      <path key="3" d="M9 13h4" />,
      <path key="4" d="M16 18l3 3" />,
    ],
    money: [
      <path key="1" d="M12 3v18" />,
      <path key="2" d="M17 7.5c-.8-1.1-2.2-1.8-4-1.8-2.2 0-4 .9-4 2.8 0 4.5 8 1.6 8 6 0 1.9-1.8 2.8-4 2.8-2 0-3.6-.8-4.5-2.2" />,
    ],
    id: [
      <path key="1" d="M4 6h16v12H4V6Z" />,
      <path key="2" d="M8 10h4" />,
      <path key="3" d="M8 14h8" />,
      <path key="4" d="M15 10h1" />,
    ],
    clock: [
      <path key="1" d="M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18Z" />,
      <path key="2" d="M12 7v5l3.5 2" />,
    ],
  };

  return (
    <svg className={className} viewBox="0 0 24 24" aria-hidden="true">
      {paths[name] || paths.overview}
    </svg>
  );
}

/** What happened to the receipt for a just-recorded payment, in words for the
 * admin. Reads the payment's per-channel statuses rather than its rolled-up
 * one: that treats "email sent, SMS failed" as a failure, but the admin needs
 * to know the parent did get the email. `ok` is true only when nothing failed
 * and something was actually delivered. */
export function describeReceiptOutcome(payment) {
  const sms = payment?.receipt_sms_status;
  const email = payment?.receipt_email_status;
  const delivered = [sms === "sent" ? "SMS" : "", email === "sent" ? "email" : ""].filter(Boolean);
  const failed = [sms === "failed" ? "SMS" : "", email === "failed" ? "email" : ""].filter(Boolean);
  if (delivered.length && !failed.length) {
    return { ok: true, text: `Receipt sent to the parent by ${delivered.join(" and ")}.` };
  }
  if (delivered.length) {
    return {
      ok: false,
      text: `Receipt sent by ${delivered.join(" and ")}, but ${failed.join(" and ")} failed. It will retry on its own, or use Resend.`,
    };
  }
  if (failed.length) {
    return { ok: false, text: "The receipt could not be sent yet. It will retry on its own, or use Resend on the payment." };
  }
  if (sms === "skipped" && email === "skipped") {
    return { ok: false, text: "No receipt sent: the parent has no phone number or email on file." };
  }
  return { ok: false, text: "The receipt is still being sent." };
}

// `onClick` is optional: when given, the card becomes a keyboard-reachable
// button (role/tabIndex/Enter+Space) and picks up the "clickable" styling.
// Cards without it stay plain, non-interactive articles.
export function MetricCard({ label, value, trend, trendUp, icon = "overview", tone = "blue", onClick }) {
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
    <article className={`metric-card tone-${tone}${onClick ? " metric-card-clickable" : ""}`} {...interactiveProps}>
      <div className="metric-card-head">
        <span className={`metric-icon metric-icon-${tone}`}>
          <DashboardIcon name={icon} className="inline-icon" />
        </span>
        <p className="metric-label">{label}</p>
      </div>
      <p className="metric-value">{value ?? "—"}</p>
      {trend ? (
        <p className={`metric-trend${trendUp === false ? " metric-trend-down" : ""}`}>
          {trendUp === true ? "↑ " : trendUp === false ? "↓ " : ""}{trend}
        </p>
      ) : null}
    </article>
  );
}

export function Spinner({ size = 14 }) {
  return (
    <svg className="inline-spinner" width={size} height={size} viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <circle cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="3" strokeOpacity="0.25" />
      <path d="M22 12a10 10 0 0 0-10-10" stroke="currentColor" strokeWidth="3" strokeLinecap="round" />
    </svg>
  );
}

// Shared button for anything that fires an async request: shows an inline
// spinner + swapped label and disables itself while `loading` is true.
export function LoadingButton({
  loading = false,
  disabled = false,
  loadingText,
  spinnerSize = 14,
  type = "button",
  children,
  ...rest
}) {
  return (
    <button
      type={type}
      disabled={Boolean(loading) || Boolean(disabled)}
      aria-busy={loading || undefined}
      {...rest}
    >
      {loading ? (
        <>
          <Spinner size={spinnerSize} />
          {loadingText ?? children}
        </>
      ) : (
        children
      )}
    </button>
  );
}

export function ScreenState({ loading, error, onRetry }) {
  if (loading) {
    return (
      <div className="screen-grid">
        <div className="skeleton-card" aria-busy="true" aria-label="Loading…">
          <div className="skeleton-line skeleton-line-short" />
          <div className="skeleton-line" />
          <div className="skeleton-line skeleton-line-medium" />
        </div>
        <div className="metric-grid">
          {[0,1,2,3].map((i) => (
            <div key={i} className="skeleton-card skeleton-metric" aria-hidden="true">
              <div className="skeleton-line skeleton-line-short" />
              <div className="skeleton-line skeleton-line-value" />
            </div>
          ))}
        </div>
        <div className="skeleton-card skeleton-tall" aria-hidden="true">
          <div className="skeleton-line skeleton-line-short" />
          <div className="skeleton-line" />
          <div className="skeleton-line skeleton-line-medium" />
          <div className="skeleton-line" />
        </div>
      </div>
    );
  }

  if (!error) {
    return null;
  }

  return (
    <div className="screen-grid">
      <article className="app-panel state-panel state-panel-error">
        <div className="state-panel-icon">⚠</div>
        <h3>Something went wrong</h3>
        <p>{error}</p>
        {onRetry ? (
          <div className="panel-form-actions">
            <button type="button" className="btn-primary" onClick={onRetry}>
              Try again
            </button>
          </div>
        ) : null}
      </article>
    </div>
  );
}

export function TimetableGridTable({ entries = [], days = [], timeSlots: configuredTimeSlots, renderCell, emptyMessage = "No timetable entries yet." }) {
  // Prefer the fixed periods computed from the admin's timetable settings
  // (start/end always the same, whether or not that slot has an entry yet)
  // so the grid stays a stable, full week even when mostly empty. Falls
  // back to deriving rows from whatever entries exist, for any caller that
  // hasn't wired settings-driven time_slots through yet.
  const derivedTimeSlots = useMemo(() => {
    const seen = new Map();
    entries.forEach((entry) => {
      const key = `${entry.start_time}|${entry.end_time}`;
      if (!seen.has(key)) {
        seen.set(key, { start_time: entry.start_time, end_time: entry.end_time });
      }
    });
    return Array.from(seen.values()).sort((a, b) => String(a.start_time).localeCompare(String(b.start_time)));
  }, [entries]);

  const timeSlots = configuredTimeSlots?.length ? configuredTimeSlots : derivedTimeSlots;

  if (!timeSlots.length || !days.length) {
    return <p className="panel-empty">{emptyMessage}</p>;
  }

  return (
    <div className="table-wrap timetable-grid-wrap">
      <table className="data-table timetable-grid-table">
        <thead>
          <tr>
            <th className="timetable-grid-time-col">Time</th>
            {days.map((day) => (
              <th key={day.value}>{day.label}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {timeSlots.map((slot) => (
            <tr key={`${slot.start_time}-${slot.end_time}`} className={slot.is_break ? "timetable-grid-break-row" : undefined}>
              <td className="timetable-grid-time-col">{slot.start_time} - {slot.end_time}</td>
              {days.map((day) => {
                const cellEntries = entries.filter(
                  (entry) =>
                    String(entry.day_of_week) === String(day.value) &&
                    entry.start_time === slot.start_time &&
                    entry.end_time === slot.end_time
                );
                return (
                  <td key={day.value} className="timetable-grid-cell">
                    {cellEntries.length ? (
                      cellEntries.map((entry) => (
                        <div key={entry.id} className="timetable-grid-entry">
                          {renderCell(entry)}
                        </div>
                      ))
                    ) : slot.is_break ? (
                      <span className="timetable-grid-break-label">Break</span>
                    ) : (
                      <span className="timetable-grid-blank">-</span>
                    )}
                  </td>
                );
              })}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export const OFFLINE_DRAFTS_KEY = "schooldom.offline_exam_drafts";
export const OFFLINE_EXAM_CREATE_QUEUE_KEY = "schooldom.offline_exam_create_queue";
export const LOCAL_SENT_MESSAGES_KEY = "schooldom.local_sent_messages";

export function readOfflineDrafts() {
  if (typeof window === "undefined") {
    return {};
  }
  const raw = window.localStorage.getItem(OFFLINE_DRAFTS_KEY);
  if (!raw) {
    return {};
  }
  try {
    return JSON.parse(raw);
  } catch (error) {
    window.localStorage.removeItem(OFFLINE_DRAFTS_KEY);
    return {};
  }
}

export function writeOfflineDrafts(payload) {
  if (typeof window === "undefined") {
    return;
  }
  window.localStorage.setItem(OFFLINE_DRAFTS_KEY, JSON.stringify(payload));
  emitSchoolDomDataMutation({ source: "offline-exam-draft", action: "drafts-updated" });
}

export function readOfflineExamCreateQueue() {
  if (typeof window === "undefined") return [];
  try {
    return JSON.parse(window.localStorage.getItem(OFFLINE_EXAM_CREATE_QUEUE_KEY) || "[]");
  } catch {
    window.localStorage.removeItem(OFFLINE_EXAM_CREATE_QUEUE_KEY);
    return [];
  }
}

export function writeOfflineExamCreateQueue(payload) {
  if (typeof window === "undefined") return;
  window.localStorage.setItem(OFFLINE_EXAM_CREATE_QUEUE_KEY, JSON.stringify(payload));
  emitSchoolDomDataMutation({ source: "offline-exam-create", action: "queue-updated" });
}

export function queueOfflineExamCreate(payload) {
  const queue = readOfflineExamCreateQueue();
  queue.push({ id: `exam-draft-${Date.now()}`, payload, queued_at: new Date().toISOString() });
  writeOfflineExamCreateQueue(queue);
}

function localSentMessagesKey(scope = "") {
  const normalized = String(scope || "").trim();
  return normalized ? `${LOCAL_SENT_MESSAGES_KEY}.${normalized}` : LOCAL_SENT_MESSAGES_KEY;
}

function readLocalSentMessages(scope = "") {
  if (typeof window === "undefined") return [];
  try {
    return JSON.parse(window.localStorage.getItem(localSentMessagesKey(scope)) || "[]");
  } catch {
    window.localStorage.removeItem(localSentMessagesKey(scope));
    return [];
  }
}

function writeLocalSentMessages(messages, scope = "") {
  if (typeof window === "undefined") return;
  window.localStorage.setItem(localSentMessagesKey(scope), JSON.stringify(messages.slice(0, 200)));
}

function messageSubject(message = {}) {
  return message.subject || message.title || "";
}

function messageBody(message = {}) {
  return message.body || message.message || message.content || message.text || message.response_text || "";
}

function messageAttachments(message = {}) {
  return Array.isArray(message.attachments) ? message.attachments : [];
}

function attachmentLabel(file) {
  if (!file) return "";
  return file.name || file.filename || file.url || "Attachment";
}

function attachmentUrl(file) {
  return file?.url || file?.preview_url || file?.previewUrl || "";
}

function isImageAttachment(file) {
  const contentType = String(file?.content_type || file?.contentType || file?.type || "").toLowerCase();
  const label = attachmentLabel(file).toLowerCase();
  const url = attachmentUrl(file).toLowerCase().split("?")[0];
  return contentType.startsWith("image/") || /\.(png|jpe?g|gif|webp|bmp|svg)$/i.test(label) || /\.(png|jpe?g|gif|webp|bmp|svg)$/i.test(url);
}

function isAudioAttachment(file) {
  const contentType = String(file?.content_type || file?.contentType || file?.type || "").toLowerCase();
  const label = attachmentLabel(file).toLowerCase();
  const url = attachmentUrl(file).toLowerCase().split("?")[0];
  return contentType.startsWith("audio/") || /\.(webm|mp3|wav|m4a|ogg|opus|aac)$/i.test(label) || /\.(webm|mp3|wav|m4a|ogg|opus|aac)$/i.test(url);
}

function MessageAttachment({ attachment, index }) {
  const url = attachmentUrl(attachment);
  const label = attachmentLabel(attachment);
  const key = `${url || label}-${index}`;
  const [lightboxOpen, setLightboxOpen] = useState(false);

  if (url && isImageAttachment(attachment)) {
    return (
      <>
        <button
          type="button"
          className="message-image-attachment"
          onClick={() => setLightboxOpen(true)}
          aria-label={`Open ${label}`}
        >
          <img src={url} alt={label} />
          <span>{label}</span>
        </button>
        <Popup
          open={lightboxOpen}
          onClose={() => setLightboxOpen(false)}
          extraCardClassName="image-lightbox-card"
          labelledBy={`image-lightbox-title-${key}`}
        >
          <div className="image-lightbox-head">
            <span id={`image-lightbox-title-${key}`} className="image-lightbox-title">{label}</span>
            <button type="button" className="image-lightbox-close" onClick={() => setLightboxOpen(false)} aria-label="Close">
              <XIcon size={18} />
            </button>
          </div>
          <img className="image-lightbox-img" src={url} alt={label} />
          <div className="image-lightbox-actions">
            <a className="image-lightbox-download" href={url} download={label}>
              <Download size={14} /> Download
            </a>
          </div>
        </Popup>
      </>
    );
  }

  // Plays inline, right in the bubble, via the browser's native <audio>
  // control - not by navigating to the raw file (which handed the whole tab
  // over to the browser's own full-page media viewer instead of playing in
  // the chat).
  if (url && isAudioAttachment(attachment)) {
    return (
      <div key={key} className="message-audio-attachment">
        <audio controls preload="none" src={url}>
          <a href={url} download={label}>{label}</a>
        </audio>
        <span className="message-audio-label">{label}</span>
      </div>
    );
  }

  if (url) {
    return (
      <a key={key} href={url} target="_blank" rel="noreferrer">
        {label}
      </a>
    );
  }

  return <span key={key}>{label}</span>;
}

function LegacyMessageInboxPanel({
  title = "Inbox",
  messages = [],
  recipientOptions = [],
  onComposeSubmit,
  onMarkRead,
  onDelete,
}) {
  const [filter, setFilter] = useState("all");
  const [activeMessageId, setActiveMessageId] = useState("");
  const [composeForm, setComposeForm] = useState({ recipient: "", subject: "", body: "" });
  const [composeFeedback, setComposeFeedback] = useState("");
  const [composeError, setComposeError] = useState("");
  const [isComposing, setIsComposing] = useState(false);
  const [actionBusyId, setActionBusyId] = useState("");

  useEffect(() => {
    if (recipientOptions.length === 0) {
      setComposeForm((previous) => ({ ...previous, recipient: "" }));
      return;
    }
    setComposeForm((previous) => {
      if (recipientOptions.some((option) => option.value === previous.recipient)) {
        return previous;
      }
      return { ...previous, recipient: recipientOptions[0].value };
    });
  }, [recipientOptions]);

  useEffect(() => {
    if (messages.length === 0) {
      setActiveMessageId("");
      return;
    }
    if (!activeMessageId || !messages.some((item) => item.id === activeMessageId)) {
      setActiveMessageId(messages[0].id);
    }
  }, [messages, activeMessageId]);

  const filteredMessages = useMemo(() => {
    if (filter === "all") {
      return messages;
    }
    return messages.filter((item) => !item.is_read);
  }, [filter, messages]);

  const selectedRecipient = recipientOptions.find((option) => option.value === composeForm.recipient);

  const handleComposeSubmit = async (event) => {
    event.preventDefault();
    if (!onComposeSubmit) {
      return;
    }
    if (!composeForm.recipient) {
      setComposeError("Select a recipient before sending.");
      return;
    }
    if (!composeForm.body.trim()) {
      setComposeError("Add a message before sending.");
      return;
    }
    setComposeError("");
    setComposeFeedback("");
    setIsComposing(true);
    try {
      await onComposeSubmit(composeForm.recipient, composeForm.subject.trim(), composeForm.body.trim(), selectedRecipient);
      setComposeFeedback("Message sent.");
      setComposeForm((prev) => ({ ...prev, subject: "", body: "" }));
    } catch (submissionError) {
      setComposeError(submissionError.message || "Could not send message.");
    } finally {
      setIsComposing(false);
    }
  };

  const handleMarkRead = async (messageId) => {
    if (!onMarkRead) {
      return;
    }
    setActionBusyId(`read:${messageId}`);
    try {
      await onMarkRead(messageId);
    } finally {
      setActionBusyId("");
    }
  };

  const handleDelete = async (messageId) => {
    if (!onDelete) {
      return;
    }
    setActionBusyId(`delete:${messageId}`);
    try {
      await onDelete(messageId);
      if (activeMessageId === messageId) {
        setActiveMessageId("");
      }
    } finally {
      setActionBusyId("");
    }
  };

  return (
    <article className="app-panel inbox-panel">
      <h3>{title}</h3>
      <div className="segmented-control inbox-filter">
        <button type="button" className={filter === "all" ? "active" : ""} onClick={() => setFilter("all")}>
          All ({messages.length})
        </button>
        <button type="button" className={filter === "unread" ? "active" : ""} onClick={() => setFilter("unread")}>
          Unread ({messages.filter((item) => !item.is_read).length})
        </button>
      </div>
    {filteredMessages.length === 0 ? (
        <p className="panel-empty">No messages found.</p>
      ) : (
        <div className="message-stack">
          {filteredMessages.map((item) => (
            <div key={item.id} className={`message-item ${item.is_read ? "" : "unread"}`}>
              <div className="message-head">
                <p>{item.subject || item.body || "Message"}</p>
                <small>{formatDate(item.created_at)}</small>
              </div>
              <span className="message-meta">
                From: {item.from || item.from_name || "Unknown sender"} • {item.is_read ? "Read" : "Unread"}
              </span>
              {activeMessageId === item.id ? (
                <>
                  <p className="message-body">{item.body || "No content provided."}</p>
                  {messageAttachments(item).length ? (
                    <div className="message-attachment-list">
                      {messageAttachments(item).map((attachment, index) => (
                        <MessageAttachment key={`${attachmentUrl(attachment) || attachmentLabel(attachment)}-${index}`} attachment={attachment} index={index} />
                      ))}
                    </div>
                  ) : null}
                </>
              ) : null}
              <div className="table-actions-inline">
                <button
                  type="button"
                  className="table-action"
                  onClick={() => setActiveMessageId(activeMessageId === item.id ? "" : item.id)}
                >
                  {activeMessageId === item.id ? "Hide" : "View"}
                </button>
                {!item.is_read ? (
                  <button
                    type="button"
                    className="table-action"
                    disabled={actionBusyId === `read:${item.id}` || actionBusyId === `delete:${item.id}`}
                    onClick={() => handleMarkRead(item.id)}
                  >
                    {actionBusyId === `read:${item.id}` ? "Marking..." : "Mark read"}
                  </button>
                ) : null}
                <button
                  type="button"
                  className="table-action danger"
                  disabled={actionBusyId === `read:${item.id}` || actionBusyId === `delete:${item.id}`}
                  onClick={() => handleDelete(item.id)}
                >
                  {actionBusyId === `delete:${item.id}` ? "Deleting..." : "Delete"}
                </button>
              </div>
            </div>
          ))}
        </div>
      )}
      {onComposeSubmit ? (
        <form className="panel-form" onSubmit={handleComposeSubmit}>
          <div className="panel-form-grid">
            <label className="panel-field">
              Recipient
              <select
                value={composeForm.recipient}
                onChange={(event) => setComposeForm((prev) => ({ ...prev, recipient: event.target.value }))}
              >
                {recipientOptions.length === 0 ? (
                  <option value="">No recipients</option>
                ) : (
                  recipientOptions.map((recipient) => (
                    <option key={recipient.value} value={recipient.value}>
                      {recipient.label}
                    </option>
                  ))
                )}
              </select>
            </label>
            <label className="panel-field">
              Subject
              <input
                value={composeForm.subject}
                onChange={(event) => setComposeForm((prev) => ({ ...prev, subject: event.target.value }))}
                placeholder="Optional subject"
              />
            </label>
            <label className="panel-field full">
              Message
              <textarea
                value={composeForm.body}
                onChange={(event) => setComposeForm((prev) => ({ ...prev, body: event.target.value }))}
                placeholder="Write your message"
              />
            </label>
          </div>
          {composeError ? <p className="form-feedback error">{composeError}</p> : null}
          {composeFeedback ? <p className="form-feedback success">{composeFeedback}</p> : null}
          <div className="panel-form-actions">
            <button type="submit" disabled={recipientOptions.length === 0 || isComposing}>
              {isComposing ? "Sending..." : "Send message"}
            </button>
          </div>
        </form>
      ) : null}
    </article>
  );
}

const CHAT_EMOJIS = [
  "😀","😂","😍","🥰","😊","😎","😢","😅","🤔","😮","😴","🤩","🥳","😤","🤗",
  "👍","👎","👏","🙌","🤝","✌️","👋","💪","🙏","❤️","💙","💚","💛","🧡","💜",
  "🎉","🎊","🎁","🏆","⭐","🌟","💡","📚","📖","✅","❌","⚠️","🔥","💯","🚀",
  "😡","😭","😱","🤯","😬","🥺","😏","😇","🤭","😶","😪","🤤","😠","😈","👀",
];

// Mirrors backend's _MEET_LINK_RE (users/app_views.py) - the shape meet.new
// itself redirects to, so this only ever rejects a link before the server does.
export const MEET_LINK_PATTERN = /^https:\/\/meet\.google\.com\/[a-z]{3}-[a-z]{4}-[a-z]{3}$/i;

export function MeetingLinkField({ value, onChange, disabled = false }) {
  const trimmed = String(value || "").trim();
  const isInvalid = trimmed.length > 0 && !MEET_LINK_PATTERN.test(trimmed);
  return (
    <div className="meeting-link-field">
      <div className="meeting-link-field__row">
        <a className="table-action" href="https://meet.new" target="_blank" rel="noopener noreferrer">
          <Video size={14} aria-hidden="true" /> Start a Meeting
        </a>
        <input
          type="text"
          value={value || ""}
          disabled={disabled}
          onChange={(event) => onChange(event.target.value)}
          placeholder="Paste the meet.google.com link here"
          aria-invalid={isInvalid}
        />
      </div>
      <small className={isInvalid ? "field-note error" : "field-note"}>
        {isInvalid
          ? "That doesn't look like a Google Meet link (meet.google.com/xxx-xxxx-xxx)."
          : "Click \"Start a Meeting\", then paste the room link Google gives you to invite everyone."}
      </small>
    </div>
  );
}

// Language switcher icon used on every dashboard (student, teacher,
// admin/accountant, proprietor). Self-contained: owns its own open/close
// state and persists the choice itself via setLanguage() (see ./i18n), so
// every call site just drops in <LanguageSwitcher /> wherever that shell's
// other topbar/sidebar icon buttons live. className lets each shell match
// its own icon-button styling (e.g. "topbar-icon-btn" on the admin topbar,
// "ts-side-action" in the teacher sidebar); it always keeps the dedicated
// "lang-switcher-btn" class too so styles.css can target it on its own.
export function LanguageSwitcher({ className = "", menuAlign = "down" }) {
  const { i18n } = useTranslation();
  const [open, setOpen] = useState(false);
  const wrapRef = useRef(null);

  useEffect(() => {
    if (!open) return undefined;
    const handleOutside = (event) => {
      if (wrapRef.current && !wrapRef.current.contains(event.target)) {
        setOpen(false);
      }
    };
    document.addEventListener("mousedown", handleOutside);
    return () => document.removeEventListener("mousedown", handleOutside);
  }, [open]);

  const current = SUPPORTED_LANGUAGES.find((item) => item.code === i18n.language) || SUPPORTED_LANGUAGES[0];

  const handleSelect = (code) => {
    setLanguage(code);
    setOpen(false);
  };

  return (
    <div className="lang-switcher" ref={wrapRef}>
      <button
        type="button"
        className={`lang-switcher-btn ${className}`.trim()}
        onClick={() => setOpen((prev) => !prev)}
        aria-label="Change language"
        aria-haspopup="true"
        aria-expanded={open}
        title="Change language"
      >
        <Globe size={16} strokeWidth={1.8} aria-hidden="true" />
        <span className="lang-switcher-current">{current.code.toUpperCase()}</span>
      </button>
      {open ? (
        <div className={`lang-switcher-menu${menuAlign === "up" ? " align-up" : ""}`} role="menu">
          {SUPPORTED_LANGUAGES.map((item) => (
            <button
              key={item.code}
              type="button"
              role="menuitem"
              className={`lang-switcher-option${item.code === current.code ? " active" : ""}`}
              onClick={() => handleSelect(item.code)}
            >
              {item.nativeLabel}
            </button>
          ))}
        </div>
      ) : null}
    </div>
  );
}

export function OngoingMeetingsBanner({ meetings = [] }) {
  if (!meetings.length) return null;
  return (
    <section className="ongoing-meetings-banner">
      {meetings.map((meeting) => {
        const endsAt = meeting.expires_at ? new Date(meeting.expires_at) : null;
        return (
          <div key={meeting.id} className="ongoing-meeting-card">
            <span className="ongoing-meeting-pulse" aria-hidden="true" />
            <div className="ongoing-meeting-body">
              <strong>{meeting.title || "Meeting in progress"}</strong>
              {meeting.message ? <p>{meeting.message}</p> : null}
              {endsAt ? (
                <small>Ends by {endsAt.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}</small>
              ) : null}
            </div>
            <a
              className="ongoing-meeting-join-btn"
              href={meeting.meet_link}
              target="_blank"
              rel="noopener noreferrer"
            >
              <Video size={14} aria-hidden="true" /> Join Meeting
            </a>
          </div>
        );
      })}
    </section>
  );
}

// Admin/teacher-only "happening today" badge for SchoolActivityCalendar
// entries whose date (or date range) covers today - see
// _activities_today_for_user in users/app_views.py. Parents get a same-day
// SMS about these instead (send_activity_day_parent_reminders); this banner
// is the visual equivalent for staff who are already looking at a dashboard.
export function ActivitiesTodayBanner({ activities = [] }) {
  const { t } = useTranslation();
  if (!activities.length) return null;
  return (
    <section className="activities-today-banner">
      {activities.map((activity) => (
        <div key={activity.id} className="activity-today-card">
          <CalendarDays size={18} className="activity-today-icon" aria-hidden="true" />
          <div className="activity-today-body">
            <div className="activity-today-title-row">
              <strong>{activity.title}</strong>
              <span className="activity-today-chip">{t("Happening today")}</span>
            </div>
            {activity.description ? <p>{activity.description}</p> : null}
          </div>
        </div>
      ))}
    </section>
  );
}

// Flags students with no present/late attendance in INACTIVITY_WINDOW_DAYS
// (see users/app_views.py) so an admin can suspend an account that's stopped
// showing up without being formally withdrawn. Used both as a dismissible
// dashboard suggestion ("suggestion") and as a standing section on the
// Attendance page ("panel") - both share the same fetch/suspend logic so the
// list never drifts out of sync between the two surfaces.
export function InactiveStudentsPanel({ session, variant = "panel" }) {
  const [students, setStudents] = useState([]);
  const [windowDays, setWindowDays] = useState(14);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [busyId, setBusyId] = useState("");
  const [smsBusyId, setSmsBusyId] = useState("");
  const [smsFeedback, setSmsFeedback] = useState("");
  const [expanded, setExpanded] = useState(variant === "panel");
  const [dismissed, setDismissed] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const result = await requestJson(session, "GET", "/api/app/students/inactive/");
      setStudents(result?.students || []);
      if (result?.window_days) setWindowDays(result.window_days);
    } catch (err) {
      setError(err.message || "Could not load inactive students.");
    } finally {
      setLoading(false);
    }
  }, [session]);

  useEffect(() => {
    load();
  }, [load]);

  const handleSuspend = async (student) => {
    if (!window.confirm(`Suspend ${student.name}'s account? They won't be able to log in until reactivated.`)) {
      return;
    }
    setBusyId(student.id);
    setError("");
    try {
      await requestJson(session, "PATCH", `/api/app/students/${student.id}/`, { is_active: false });
      setStudents((prev) => prev.filter((item) => item.id !== student.id));
    } catch (err) {
      setError(err.message || "Could not suspend this student.");
    } finally {
      setBusyId("");
    }
  };

  const handleFollowUpSms = async (student) => {
    setSmsBusyId(student.id);
    setSmsFeedback("");
    try {
      const result = await requestJson(session, "POST", `/api/app/students/inactive/${student.id}/follow-up-sms/`);
      setSmsFeedback(result?.message || `Follow-up SMS sent to ${student.name}.`);
    } catch (err) {
      setSmsFeedback(err.message || "Could not send the follow-up SMS.");
    } finally {
      setSmsBusyId("");
    }
  };

  if (variant === "suggestion") {
    if (loading || error || dismissed || students.length === 0) return null;
    return (
      <section className="inactive-students-suggestion">
        <AlertTriangle size={16} aria-hidden="true" />
        <div className="inactive-students-suggestion-body">
          <strong>
            {students.length} student{students.length === 1 ? "" : "s"} haven&rsquo;t attended in {windowDays}+ days
          </strong>
          <p>Worth reviewing - they may need to be suspended or followed up on.</p>
        </div>
        <div className="inactive-students-suggestion-actions">
          <button type="button" onClick={() => setExpanded((prev) => !prev)}>
            {expanded ? "Hide" : "Review"}
          </button>
          <button type="button" className="inactive-students-dismiss" onClick={() => setDismissed(true)} aria-label="Dismiss">
            <XIcon size={14} />
          </button>
        </div>
        {expanded ? (
          <div className="inactive-students-suggestion-list">
            {smsFeedback ? <p className="field-note">{smsFeedback}</p> : null}
            {students.map((student) => (
              <InactiveStudentRow
                key={student.id}
                student={student}
                busy={busyId === student.id}
                onSuspend={handleSuspend}
                smsBusy={smsBusyId === student.id}
                onFollowUpSms={handleFollowUpSms}
              />
            ))}
          </div>
        ) : null}
      </section>
    );
  }

  return (
    <article className="app-panel inactive-students-panel">
      <div className="panel-head">
        <div className="ts-msgcompose__title">
          <span className="ts-msgcompose__icon" aria-hidden="true"><UserX size={18} /></span>
          <div>
            <h3>Inactive Students</h3>
            <small>Active accounts with no present/late attendance in the last {windowDays} days.</small>
          </div>
        </div>
      </div>
      {error ? <p className="form-feedback error">{error}</p> : null}
      {smsFeedback ? <p className="field-note">{smsFeedback}</p> : null}
      {loading ? (
        <p className="field-note">Loading…</p>
      ) : students.length === 0 ? (
        <p className="panel-empty">No students have been inactive for {windowDays}+ days.</p>
      ) : (
        <div className="inactive-students-list">
          {students.map((student) => (
            <InactiveStudentRow
              key={student.id}
              student={student}
              busy={busyId === student.id}
              onSuspend={handleSuspend}
              smsBusy={smsBusyId === student.id}
              onFollowUpSms={handleFollowUpSms}
            />
          ))}
        </div>
      )}
    </article>
  );
}

function InactiveStudentRow({ student, busy, onSuspend, smsBusy, onFollowUpSms }) {
  return (
    <div className="inactive-student-row">
      <div className="inactive-student-details">
        <p>{student.name}</p>
        <span>
          {student.student_id ? `${student.student_id} - ` : ""}
          {student.class_name}
          {" - "}
          {student.last_active_date
            ? `Last seen ${formatDate(student.last_active_date)}`
            : "Never recorded present"}
        </span>
      </div>
      <div className="table-actions-inline">
        <button type="button" className="table-action" onClick={() => onFollowUpSms(student)} disabled={smsBusy}>
          {smsBusy ? <Spinner size={12} /> : "Follow up (SMS)"}
        </button>
        <button type="button" className="table-action danger" onClick={() => onSuspend(student)} disabled={busy}>
          {busy ? <Spinner size={12} /> : "Suspend"}
        </button>
      </div>
    </div>
  );
}

export function MessageInboxPanel({
  title = "Messages",
  messages = [],
  recipientOptions = [],
  sessionScope = "",
  onComposeSubmit,
  onMarkRead,
  onDelete,
  onRefresh,
  refreshIntervalMs = MESSAGE_POLL_INTERVAL_MS,
  groups = [],
  onLoadGroupDetail,
  onSendGroupMessage,
  onMarkGroupRead,
  canManageGroups = false,
  classOptions = [],
  onCreateGroup,
  onUpdateGroup,
  onDeleteGroup,
  onAddGroupMembers,
  onRemoveGroupMember,
  onAddGroupClass,
  onSearchStaffOptions,
  canStartMeetings = false,
}) {
  const { t } = useTranslation();
  const [filter, setFilter] = useState("all");
  const [activeThreadKey, setActiveThreadKey] = useState("");
  const [composeForm, setComposeForm] = useState({ recipient: "", subject: "", body: "" });
  const [searchTerm, setSearchTerm] = useState("");
  const [composeFeedback, setComposeFeedback] = useState("");
  const [composeError, setComposeError] = useState("");
  const [isComposing, setIsComposing] = useState(false);
  const [actionBusyId, setActionBusyId] = useState("");
  const [showEmojiPicker, setShowEmojiPicker] = useState(false);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const localMessageScope = String(sessionScope || "default");
  const [localSentMessages, setLocalSentMessages] = useState(() => readLocalSentMessages(localMessageScope));
  const [composeAttachments, setComposeAttachments] = useState([]);
  const [composeMeetLink, setComposeMeetLink] = useState("");
  const [showComposeMeetField, setShowComposeMeetField] = useState(false);
  const attachmentInputRef = useRef(null);
  const emojiPickerRef = useRef(null);
  const textareaRef = useRef(null);
  const chatBodyRef = useRef(null);

  // ── Groups (view + chat) ──────────────────────────────────────────
  const [chatMode, setChatMode] = useState("contact"); // "contact" | "group"
  const [activeGroupId, setActiveGroupId] = useState("");
  const [groupDetail, setGroupDetail] = useState(null);
  const [loadingGroupDetail, setLoadingGroupDetail] = useState(false);
  const [groupComposeBody, setGroupComposeBody] = useState("");
  const [groupComposeAttachments, setGroupComposeAttachments] = useState([]);
  const [groupComposeMeetLink, setGroupComposeMeetLink] = useState("");
  const [showGroupMeetField, setShowGroupMeetField] = useState(false);
  const [groupSending, setGroupSending] = useState(false);
  const [groupComposeError, setGroupComposeError] = useState("");
  const groupAttachmentInputRef = useRef(null);
  const groupChatBodyRef = useRef(null);

  // ── Groups management (admin only) ────────────────────────────────
  const [showGroupsManagement, setShowGroupsManagement] = useState(false);
  const [groupModalMode, setGroupModalMode] = useState(null); // null | "create" | <group object>
  const [openGroupMenuId, setOpenGroupMenuId] = useState("");
  const [groupActionError, setGroupActionError] = useState("");

  // ── Voice notes ────────────────────────────────────────────────────
  const [isRecordingVoice, setIsRecordingVoice] = useState(false);
  const [voiceRecordError, setVoiceRecordError] = useState("");
  const mediaRecorderRef = useRef(null);
  const recordedChunksRef = useRef([]);

  const loadGroupDetail = useCallback(async (groupId) => {
    if (!groupId || !onLoadGroupDetail) {
      setGroupDetail(null);
      return;
    }
    setLoadingGroupDetail(true);
    try {
      const detail = await onLoadGroupDetail(groupId);
      setGroupDetail(detail);
    } catch (err) {
      setGroupComposeError(err.message || t("Could not load group."));
    } finally {
      setLoadingGroupDetail(false);
    }
  }, [onLoadGroupDetail, t]);

  useEffect(() => {
    if (chatMode === "group" && activeGroupId) loadGroupDetail(activeGroupId);
  }, [chatMode, activeGroupId, loadGroupDetail]);

  useEffect(() => {
    if (chatMode !== "group" || !activeGroupId || !refreshIntervalMs) return undefined;
    const pollId = window.setInterval(() => {
      if (document.visibilityState === "visible") loadGroupDetail(activeGroupId);
    }, refreshIntervalMs);
    return () => window.clearInterval(pollId);
  }, [chatMode, activeGroupId, refreshIntervalMs, loadGroupDetail]);

  useEffect(() => {
    if (groupChatBodyRef.current) groupChatBodyRef.current.scrollTop = groupChatBodyRef.current.scrollHeight;
  }, [groupDetail?.messages?.length]);

  const activeGroup = groups.find((group) => group.id === activeGroupId) || null;
  const totalGroupUnread = groups.reduce((sum, group) => sum + (group.unread || 0), 0);

  const filteredGroups = useMemo(() => {
    const query = searchTerm.trim().toLowerCase();
    return groups.filter((group) => {
      const matchesFilter = filter !== "unread" || group.unread > 0;
      const haystack = `${group.name} ${group.class_label || ""} ${group.description || ""} ${group.last_message?.body || ""}`.toLowerCase();
      return matchesFilter && (!query || haystack.includes(query));
    });
  }, [groups, searchTerm, filter]);

  const openGroup = (groupId) => {
    setChatMode("group");
    setActiveGroupId(groupId);
    setSidebarOpen(false);
    onMarkGroupRead?.(groupId).catch(() => {});
  };

  const handleGroupAttachmentChange = (event) => {
    const files = Array.from(event.target.files || []);
    setGroupComposeAttachments((previous) => [...previous, ...files].slice(0, 5));
    setGroupComposeError("");
  };

  const handleGroupComposeSubmit = async (event) => {
    event.preventDefault();
    if (!onSendGroupMessage || !activeGroupId) return;
    const meetLink = groupComposeMeetLink.trim();
    if (!groupComposeBody.trim() && groupComposeAttachments.length === 0 && !meetLink) {
      setGroupComposeError(t("Add a message, attachment, or meeting link before sending."));
      return;
    }
    if (meetLink && !MEET_LINK_PATTERN.test(meetLink)) {
      setGroupComposeError(t("That doesn't look like a Google Meet link (meet.google.com/xxx-xxxx-xxx)."));
      return;
    }
    setGroupComposeError("");
    setGroupSending(true);
    try {
      await onSendGroupMessage(activeGroupId, {
        body: groupComposeBody.trim(),
        attachments: groupComposeAttachments,
        meet_link: meetLink,
      });
      setGroupComposeBody("");
      setGroupComposeAttachments([]);
      setGroupComposeMeetLink("");
      setShowGroupMeetField(false);
      if (groupAttachmentInputRef.current) groupAttachmentInputRef.current.value = "";
      await loadGroupDetail(activeGroupId);
    } catch (err) {
      setGroupComposeError(err.message || t("Could not send message."));
    } finally {
      setGroupSending(false);
    }
  };

  const handleToggleVoiceRecording = async () => {
    setVoiceRecordError("");
    if (isRecordingVoice) {
      mediaRecorderRef.current?.stop();
      return;
    }
    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === "undefined") {
      setVoiceRecordError(t("Voice recording is not supported on this device/browser."));
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const recorder = new MediaRecorder(stream);
      recordedChunksRef.current = [];
      recorder.ondataavailable = (event) => {
        if (event.data.size > 0) recordedChunksRef.current.push(event.data);
      };
      recorder.onstop = () => {
        stream.getTracks().forEach((track) => track.stop());
        const blob = new Blob(recordedChunksRef.current, { type: "audio/webm" });
        const file = new File([blob], `voice-note-${Date.now()}.webm`, { type: "audio/webm" });
        setGroupComposeAttachments((previous) => [...previous, file].slice(0, 5));
        setIsRecordingVoice(false);
      };
      recorder.start();
      mediaRecorderRef.current = recorder;
      setIsRecordingVoice(true);
    } catch (err) {
      setVoiceRecordError(t("Microphone access was denied or is unavailable."));
    }
  };

  const handleToggleGroupActive = async (group) => {
    if (!onUpdateGroup) return;
    setGroupActionError("");
    setOpenGroupMenuId("");
    try {
      await onUpdateGroup(group.id, { is_active: !group.is_active });
    } catch (err) {
      setGroupActionError(err.message || t("Could not update group."));
    }
  };

  const handleDeleteGroup = async (group) => {
    if (!onDeleteGroup) return;
    setOpenGroupMenuId("");
    if (typeof window !== "undefined" && !window.confirm(t("Delete \"{{name}}\"? This cannot be undone.", { name: group.name }))) return;
    setGroupActionError("");
    try {
      await onDeleteGroup(group.id);
      if (activeGroupId === group.id) {
        setActiveGroupId("");
        setGroupDetail(null);
      }
    } catch (err) {
      setGroupActionError(err.message || t("Could not delete group."));
    }
  };

  useEffect(() => {
    const handler = (e) => {
      if (emojiPickerRef.current && !emojiPickerRef.current.contains(e.target)) {
        setShowEmojiPicker(false);
      }
    };
    document.addEventListener("mousedown", handler);
    return () => document.removeEventListener("mousedown", handler);
  }, []);

  const insertEmoji = (emoji) => {
    const el = textareaRef.current;
    if (!el) { setComposeForm((p) => ({ ...p, body: p.body + emoji })); return; }
    const start = el.selectionStart;
    const end = el.selectionEnd;
    const newBody = composeForm.body.slice(0, start) + emoji + composeForm.body.slice(end);
    setComposeForm((p) => ({ ...p, body: newBody }));
    setTimeout(() => { el.focus(); el.setSelectionRange(start + emoji.length, start + emoji.length); }, 0);
    setShowEmojiPicker(false);
  };

  useEffect(() => {
    setLocalSentMessages(readLocalSentMessages(localMessageScope));
  }, [localMessageScope]);

  useEffect(() => {
    if (!onRefresh || !refreshIntervalMs) return undefined;
    const pollId = window.setInterval(() => {
      if (document.visibilityState === "visible") {
        Promise.resolve(onRefresh()).catch(() => {});
      }
    }, refreshIntervalMs);
    return () => window.clearInterval(pollId);
  }, [onRefresh, refreshIntervalMs]);

  useEffect(() => {
    if (recipientOptions.length === 0) {
      setComposeForm((previous) => ({ ...previous, recipient: "" }));
      return;
    }
    setComposeForm((previous) => {
      if (recipientOptions.some((option) => option.value === previous.recipient)) return previous;
      return { ...previous, recipient: recipientOptions[0].value };
    });
  }, [recipientOptions]);

  useEffect(() => {
    if (!activeThreadKey && recipientOptions[0]?.value) {
      setActiveThreadKey(`contact:${recipientOptions[0].value}`);
    }
  }, [activeThreadKey, recipientOptions]);

  const conversationThreads = useMemo(() => {
    const threadMap = new Map();
    const allowedContactEmails = new Set(recipientOptions.map((contact) => String(contact.value || "").toLowerCase()).filter(Boolean));
    const upsertThread = (key, seed = {}) => {
      if (!threadMap.has(key)) {
        threadMap.set(key, {
          key,
          name: seed.name || t("Conversation"),
          email: seed.email || "",
          role: seed.role || t("Contact"),
          messages: [],
          unread: 0,
          latestAt: "",
          preview: "",
          contactOnly: Boolean(seed.contactOnly),
        });
      }
      return threadMap.get(key);
    };

    recipientOptions.forEach((contact) => {
      upsertThread(`contact:${contact.value}`, {
        name: contact.name || String(contact.label || contact.value).split(" - ")[0],
        email: contact.value,
        role: contact.role || String(contact.label || "Contact").split(" - ").slice(1).join(" - ") || "Contact",
        contactOnly: true,
      });
    });

    [
      ...messages,
      ...localSentMessages.filter((message) => {
        const email = String(message.to_email || message.from_email || message.sender_email || "").toLowerCase();
        return !email || allowedContactEmails.has(email);
      }),
    ].forEach((message) => {
      const isOutgoing = message.direction === "outgoing";
      const email = isOutgoing ? message.to_email || "" : message.from_email || message.sender_email || "";
      const key = email ? `contact:${email}` : `sender:${message.from || message.from_name || message.id}`;
      const thread = upsertThread(key, {
        name: isOutgoing ? message.to_name || email || t("Recipient") : message.from || message.from_name || email || t("Unknown sender"),
        email,
        role: message.from_role || t("Contact"),
      });
      thread.contactOnly = false;
      thread.messages.push(message);
      thread.unread += isOutgoing || message.is_read ? 0 : 1;
      const createdAt = message.created_at || message.sent_at || "";
      if (!thread.latestAt || new Date(createdAt || 0) > new Date(thread.latestAt || 0)) {
        thread.latestAt = createdAt;
        thread.preview = messageSubject(message) || messageBody(message) || (messageAttachments(message).length ? t("Attachment") : "");
      }
    });

    return Array.from(threadMap.values())
      .map((thread) => ({
        ...thread,
        messages: thread.messages.sort((a, b) => new Date(a.created_at || a.sent_at || 0) - new Date(b.created_at || b.sent_at || 0)),
      }))
      .sort((a, b) => new Date(b.latestAt || 0) - new Date(a.latestAt || 0));
  }, [localSentMessages, messages, recipientOptions, t]);

  useEffect(() => {
    if (conversationThreads.length === 0) {
      setActiveThreadKey("");
      return;
    }
    if (!activeThreadKey || !conversationThreads.some((item) => item.key === activeThreadKey)) {
      setActiveThreadKey(conversationThreads[0].key);
    }
  }, [activeThreadKey, conversationThreads]);

  const filteredThreads = useMemo(() => {
    const query = searchTerm.trim().toLowerCase();
    return conversationThreads.filter((thread) => {
      const matchesFilter = filter === "all" || thread.unread > 0;
      const haystack = `${thread.name} ${thread.email} ${thread.role} ${thread.preview} ${thread.messages.map((item) => `${messageSubject(item)} ${messageBody(item)}`).join(" ")}`.toLowerCase();
      return matchesFilter && (!query || haystack.includes(query));
    });
  }, [conversationThreads, filter, searchTerm]);

  const activeThread = conversationThreads.find((item) => item.key === activeThreadKey) || filteredThreads[0] || null;

  useEffect(() => {
    if (chatBodyRef.current) {
      chatBodyRef.current.scrollTop = chatBodyRef.current.scrollHeight;
    }
  }, [activeThread?.messages?.length, activeThreadKey]);

  const selectedRecipient = recipientOptions.find((option) => option.value === composeForm.recipient);
  const composerRecipientOptions = useMemo(() => {
    if (!activeThread?.email || recipientOptions.some((option) => option.value === activeThread.email)) {
      return recipientOptions;
    }
    return [
      { value: activeThread.email, label: `${activeThread.name} - ${activeThread.role || t("Contact")}` },
      ...recipientOptions,
    ];
  }, [activeThread, recipientOptions, t]);
  const composerRecipient = composerRecipientOptions.find((option) => option.value === composeForm.recipient);

  const handleComposeSubmit = async (event) => {
    event.preventDefault();
    if (!onComposeSubmit) return;
    if (!composeForm.recipient) {
      setComposeError(t("Select a recipient before sending."));
      return;
    }
    if (!composeForm.body.trim() && composeAttachments.length === 0 && !composeMeetLink.trim()) {
      setComposeError(t("Add a message or attachment before sending."));
      return;
    }
    const trimmedMeetLink = composeMeetLink.trim();
    if (trimmedMeetLink && !MEET_LINK_PATTERN.test(trimmedMeetLink)) {
      setComposeError(t("That doesn't look like a Google Meet link (meet.google.com/xxx-xxxx-xxx)."));
      return;
    }
    setComposeError("");
    setComposeFeedback("");
    setIsComposing(true);
    try {
      await onComposeSubmit(composeForm.recipient, composeForm.subject.trim(), composeForm.body.trim(), selectedRecipient, composeAttachments, trimmedMeetLink);
      const sentMessage = {
        id: `local-sent-${Date.now()}`,
        direction: "outgoing",
        local: true,
        local_scope: localMessageScope,
        to_email: composeForm.recipient,
        to_name: selectedRecipient?.label || composerRecipient?.label || composeForm.recipient,
        from: t("You"),
        subject: composeForm.subject.trim(),
        body: composeForm.body.trim(),
        attachments: composeAttachments.map((file) => ({
          name: file.name,
          size: file.size,
          content_type: file.type,
          preview_url: file.type?.startsWith("image/") ? URL.createObjectURL(file) : "",
        })),
        created_at: new Date().toISOString(),
        is_read: true,
      };
      setLocalSentMessages((previous) => {
        const next = [sentMessage, ...previous].slice(0, 200);
        writeLocalSentMessages(next, localMessageScope);
        return next;
      });
      setComposeFeedback(trimmedMeetLink ? t("Meeting invite sent.") : t("Message sent."));
      setComposeForm((prev) => ({ ...prev, subject: "", body: "" }));
      setComposeAttachments([]);
      setComposeMeetLink("");
      setShowComposeMeetField(false);
      if (attachmentInputRef.current) {
        attachmentInputRef.current.value = "";
      }
      await onRefresh?.();
    } catch (submissionError) {
      setComposeError(submissionError.message || t("Could not send message."));
    } finally {
      setIsComposing(false);
    }
  };

  const handleAttachmentChange = (event) => {
    const files = Array.from(event.target.files || []);
    setComposeAttachments(files.slice(0, 5));
    setComposeError("");
  };

  const handleMarkRead = async (messageId) => {
    if (!onMarkRead) return;
    setActionBusyId(`read:${messageId}`);
    try {
      await onMarkRead(messageId);
      await onRefresh?.();
    } finally {
      setActionBusyId("");
    }
  };

  const handleDelete = async (messageId) => {
    if (!onDelete) return;
    if (String(messageId).startsWith("local-sent-")) {
      setLocalSentMessages((previous) => {
        const next = previous.filter((item) => item.id !== messageId);
        writeLocalSentMessages(next, localMessageScope);
        return next;
      });
      return;
    }
    setActionBusyId(`delete:${messageId}`);
    try {
      await onDelete(messageId);
      await onRefresh?.();
    } finally {
      setActionBusyId("");
    }
  };

  const openThread = (thread) => {
    setChatMode("contact");
    setActiveThreadKey(thread.key);
    if (thread.email) {
      setComposeForm((prev) => ({ ...prev, recipient: thread.email }));
    }
  };

  const markThreadRead = async () => {
    if (!activeThread) return;
    const unreadMessages = activeThread.messages.filter((item) => !item.is_read);
    for (const message of unreadMessages) {
      await handleMarkRead(message.id);
    }
  };

  const totalUnread = messages.filter((item) => !item.is_read).length;

  return (
    <article className="chat-shell">
      {/* Mobile sidebar overlay */}
      {sidebarOpen && <div className="chat-sidebar-overlay" onClick={() => setSidebarOpen(false)} />}

      {/* ── Left sidebar ─────────────────────────────────── */}
      <aside className={`chat-sidebar${sidebarOpen ? " open" : ""}`}>
        <div className="chat-sidebar-head">
          <div className="chat-sidebar-title">
            <span className="chat-sidebar-icon">💬</span>
            <h3>{title}</h3>
            {totalUnread > 0 && <span className="chat-unread-badge">{totalUnread}</span>}
          </div>
          <button type="button" className="chat-sidebar-close-btn" onClick={() => setSidebarOpen(false)} aria-label={t("Close conversations")}><XIcon size={18} /></button>
        </div>

        <div className="chat-search-wrap">
          <Search size={14} className="chat-search-icon" />
          <input className="chat-search-input" value={searchTerm} onChange={(e) => setSearchTerm(e.target.value)} placeholder={t("Search conversations…")} aria-label={t("Search conversations")} />
        </div>

        <div className="chat-filter-tabs">
          <button type="button" className={filter === "all" ? "active" : ""} onClick={() => setFilter("all")}>{t("All")}</button>
          <button type="button" className={filter === "unread" ? "active" : ""} onClick={() => setFilter("unread")}>{t("Unread")} {totalUnread > 0 && <b>{totalUnread}</b>}</button>
          <button type="button" className={filter === "groups" ? "active" : ""} onClick={() => setFilter("groups")}>{t("Groups")} {totalGroupUnread > 0 && <b>{totalGroupUnread}</b>}</button>
        </div>

        {canManageGroups ? (
          <div className="chat-groups-manage">
            <button
              type="button"
              className={`chat-groups-manage-toggle${showGroupsManagement ? " open" : ""}`}
              onClick={() => setShowGroupsManagement((previous) => !previous)}
            >
              <span>{t("Manage Groups")}</span>
              <ChevronDown size={16} className="chat-groups-manage-chevron" />
            </button>
            <div className={`chat-groups-manage-panel${showGroupsManagement ? " open" : ""}`}>
              <button type="button" className="chat-groups-new-btn" onClick={() => setGroupModalMode("create")}>+ {t("New Group")}</button>
              {groupActionError ? <p className="form-feedback error compact">{groupActionError}</p> : null}
              <div className="chat-groups-manage-list">
                {groups.length === 0 ? (
                  <p className="chat-empty-hint">{t("No groups yet. Create one to get started.")}</p>
                ) : (
                  groups.map((group) => (
                    <div key={group.id} className="chat-groups-manage-row">
                      <button type="button" className="chat-groups-manage-row-main" onClick={() => openGroup(group.id)}>
                        <span className={`chat-groups-status-dot${group.is_active ? " active" : ""}`} />
                        <span className="chat-groups-manage-row-text">
                          <span className="chat-groups-manage-row-name">{group.name}</span>
                          <small>{group.class_label || t("Custom group")} · {group.member_count} member{group.member_count === 1 ? "" : "s"}</small>
                        </span>
                      </button>
                      <div className="chat-groups-manage-row-actions">
                        <button type="button" onClick={() => setOpenGroupMenuId((current) => (current === group.id ? "" : group.id))} aria-label={t("Group actions")}>
                          <MoreVertical size={16} />
                        </button>
                        {openGroupMenuId === group.id ? (
                          <div className="chat-groups-menu">
                            <button type="button" onClick={() => { setGroupModalMode(group); setOpenGroupMenuId(""); }}>{t("Edit")}</button>
                            <button type="button" onClick={() => handleToggleGroupActive(group)}>{group.is_active ? t("Archive") : t("Activate")}</button>
                            <button type="button" className="danger" onClick={() => handleDeleteGroup(group)}>{t("Delete")}</button>
                          </div>
                        ) : null}
                      </div>
                    </div>
                  ))
                )}
              </div>
            </div>
          </div>
        ) : null}

        <div className="chat-thread-list">
          {filter === "groups" ? (
            filteredGroups.length === 0 ? (
              <p className="chat-empty-hint">{t("No groups yet.")}</p>
            ) : (
              filteredGroups.map((group) => (
                <button
                  key={group.id}
                  type="button"
                  className={`chat-thread-item${chatMode === "group" && activeGroupId === group.id ? " active" : ""}${group.unread ? " unread" : ""}`}
                  onClick={() => openGroup(group.id)}
                >
                  <span className="chat-thread-avatar group-avatar" data-letter={group.name.slice(0, 1).toUpperCase()}>{group.name.slice(0, 1).toUpperCase()}</span>
                  <span className="chat-thread-body">
                    <span className="chat-thread-name">{group.name}</span>
                    <span className="chat-thread-preview">
                      {group.last_message ? (group.last_message.body || t("Attachment")) : `${group.member_count} member${group.member_count === 1 ? "" : "s"}`}
                    </span>
                  </span>
                  <span className="chat-thread-meta">
                    {group.last_message ? <span className="chat-thread-time">{formatDate(group.last_message.created_at)}</span> : null}
                    <small className="chat-thread-member-count">{group.member_count} members</small>
                    {group.unread > 0 ? <span className="chat-thread-badge">{group.unread}</span> : null}
                  </span>
                </button>
              ))
            )
          ) : filteredThreads.length === 0 ? (
            <p className="chat-empty-hint">{t("No conversations found.")}</p>
          ) : (
            filteredThreads.map((thread) => (
              <button
                key={thread.key}
                type="button"
                className={`chat-thread-item${chatMode === "contact" && activeThread?.key === thread.key ? " active" : ""}${thread.unread ? " unread" : ""}`}
                onClick={() => { openThread(thread); setSidebarOpen(false); }}
              >
                <span className="chat-thread-avatar" data-letter={thread.name.slice(0, 1).toUpperCase()}>{thread.name.slice(0, 1).toUpperCase()}</span>
                <span className="chat-thread-body">
                  <span className="chat-thread-name">{thread.name}</span>
                  <span className="chat-thread-preview">{thread.preview || thread.role || t("Start a conversation")}</span>
                </span>
                <span className="chat-thread-meta">
                  {thread.latestAt && <span className="chat-thread-time">{formatDate(thread.latestAt)}</span>}
                  {thread.unread > 0 && <span className="chat-thread-badge">{thread.unread}</span>}
                </span>
              </button>
            ))
          )}
        </div>
      </aside>

      {/* ── Right chat panel ─────────────────────────────── */}
      <section className="chat-panel">
        {/* Header */}
        <header className="chat-panel-head">
          <button type="button" className="chat-mobile-menu-btn" onClick={() => setSidebarOpen(true)} aria-label={t("Show conversations")}>
            <span /><span /><span />
          </button>
          {chatMode === "group" && activeGroup ? (
            <div className="chat-head-contact">
              <span className="chat-head-avatar group-avatar" data-letter={activeGroup.name.slice(0,1).toUpperCase()}>{activeGroup.name.slice(0,1).toUpperCase()}</span>
              <div>
                <strong>{activeGroup.name}</strong>
                <small>{activeGroup.member_count} member{activeGroup.member_count === 1 ? "" : "s"}{activeGroup.class_label ? ` · ${activeGroup.class_label}` : ""}</small>
              </div>
            </div>
          ) : chatMode === "contact" && activeThread ? (
            <div className="chat-head-contact">
              <span className="chat-head-avatar" data-letter={activeThread.name.slice(0,1).toUpperCase()}>{activeThread.name.slice(0,1).toUpperCase()}</span>
              <div>
                <strong>{activeThread.name}</strong>
                <small>{activeThread.role}{activeThread.email ? ` · ${activeThread.email}` : ""}</small>
              </div>
            </div>
          ) : (
            <div className="chat-head-contact"><strong>{t("New conversation")}</strong></div>
          )}
          <div className="chat-head-actions">
            {chatMode === "contact" && activeThread?.unread > 0 && (
              <button type="button" className="chat-icon-btn" onClick={markThreadRead} title={t("Mark all read")}>
                <CheckCheck size={18} />
              </button>
            )}
          </div>
        </header>

        {/* Message body */}
        {chatMode === "group" ? (
        <div className="chat-body" ref={groupChatBodyRef}>
          {loadingGroupDetail && !groupDetail ? (
            <div className="chat-empty-state"><span className="chat-empty-icon">💬</span><p>{t("Loading messages…")}</p></div>
          ) : (groupDetail?.messages || []).length ? (
            groupDetail.messages.map((message) => (
              <div key={message.id} className={`chat-bubble-wrap${message.outgoing ? " out" : " in"}`}>
                {!message.outgoing && (
                  <span className="chat-bubble-avatar" data-letter={(message.sender_name || "?").slice(0,1).toUpperCase()}>
                    {(message.sender_name || "?").slice(0,1).toUpperCase()}
                  </span>
                )}
                <div className={`chat-bubble${message.outgoing ? " out" : " in"}${message.is_announcement ? " announcement" : ""}`}>
                  {message.is_announcement ? <span className="chat-bubble-announcement-tag"><Megaphone size={12} /> {t("Announcement")}</span> : null}
                  {!message.outgoing && <p className="chat-bubble-subject">{message.sender_name}</p>}
                  {message.body && <p className="chat-bubble-text">{message.body}</p>}
                  {(message.attachments || []).length > 0 && (
                    <div className="chat-bubble-attachments">
                      {message.attachments.map((att, idx) => (
                        <MessageAttachment key={`${attachmentUrl(att) || attachmentLabel(att)}-${idx}`} attachment={att} index={idx} />
                      ))}
                    </div>
                  )}
                  <div className="chat-bubble-foot">
                    <span className="chat-bubble-time">{formatDate(message.created_at)}</span>
                  </div>
                </div>
              </div>
            ))
          ) : (
            <div className="chat-empty-state">
              <span className="chat-empty-icon">💬</span>
              <p>{activeGroup ? t("No messages yet — say hello!") : t("Select a group to view the conversation.")}</p>
            </div>
          )}
        </div>
        ) : (
        <div className="chat-body" ref={chatBodyRef}>
          {activeThread?.messages.length ? (
            <>
              {activeThread.messages.map((message) => {
                const isOut = message.direction === "outgoing";
                const attachments = messageAttachments(message);
                return (
                  <div key={message.id} className={`chat-bubble-wrap${isOut ? " out" : " in"}`}>
                    {!isOut && (
                      <span className="chat-bubble-avatar" data-letter={(message.from || activeThread.name).slice(0,1).toUpperCase()}>
                        {(message.from || activeThread.name).slice(0,1).toUpperCase()}
                      </span>
                    )}
                    <div className={`chat-bubble${isOut ? " out" : " in"}`}>
                      {messageSubject(message) && <p className="chat-bubble-subject">{messageSubject(message)}</p>}
                      {messageBody(message) && <p className="chat-bubble-text">{messageBody(message)}</p>}
                      {attachments.length > 0 && (
                        <div className="chat-bubble-attachments">
                          {attachments.map((att, idx) => (
                            <MessageAttachment key={`${attachmentUrl(att) || attachmentLabel(att)}-${idx}`} attachment={att} index={idx} />
                          ))}
                        </div>
                      )}
                      <div className="chat-bubble-foot">
                        <span className="chat-bubble-time">{formatDate(message.created_at)}</span>
                        <span className="chat-bubble-status">
                          {isOut ? (message.is_read ? <CheckCheck size={13} /> : <Check size={13} />) : null}
                        </span>
                        <span className="chat-bubble-btns">
                          {!isOut && !message.is_read && (
                            <button type="button" disabled={actionBusyId === `read:${message.id}`} onClick={() => handleMarkRead(message.id)} title={t("Mark read")}>
                              <Check size={12} />
                            </button>
                          )}
                          <button type="button" disabled={actionBusyId === `delete:${message.id}`} onClick={() => handleDelete(message.id)} title={t("Delete")}>
                            <Trash2 size={12} />
                          </button>
                        </span>
                      </div>
                    </div>
                  </div>
                );
              })}
            </>
          ) : (
            <div className="chat-empty-state">
              <span className="chat-empty-icon">💬</span>
              <p>{activeThread ? t("No messages yet — say hello!") : t("Select a conversation to get started.")}</p>
            </div>
          )}
        </div>
        )}

        {/* Composer */}
        {chatMode === "group" ? (
          onSendGroupMessage && activeGroupId ? (
            <form className="chat-composer" onSubmit={handleGroupComposeSubmit}>
              {groupComposeAttachments.length > 0 && (
                <div className="chat-attachment-preview">
                  {groupComposeAttachments.map((file, idx) => (
                    <span key={`${file.name}-${file.size}-${idx}`} className="chat-attachment-chip">
                      <Paperclip size={11} />
                      {file.name}
                      <button type="button" onClick={() => setGroupComposeAttachments((p) => p.filter((f) => f !== file))}><XIcon size={10}/></button>
                    </span>
                  ))}
                </div>
              )}
              {(groupComposeError || voiceRecordError) && (
                <div className="chat-composer-feedback error">{groupComposeError || voiceRecordError}</div>
              )}
              {canStartMeetings ? (
                showGroupMeetField || groupComposeMeetLink ? (
                  <MeetingLinkField value={groupComposeMeetLink} onChange={setGroupComposeMeetLink} disabled={groupSending} />
                ) : (
                  <button type="button" className="meeting-link-toggle-btn" onClick={() => setShowGroupMeetField(true)}>
                    <Video size={14} aria-hidden="true" /> {t("Start a meeting")}
                  </button>
                )
              ) : null}
              <div className="chat-composer-row">
                <textarea
                  className="chat-composer-input"
                  value={groupComposeBody}
                  onChange={(e) => setGroupComposeBody(e.target.value)}
                  onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); handleGroupComposeSubmit(e); } }}
                  placeholder={t("Message {{name}}…", { name: activeGroup?.name || t("group") })}
                  aria-label={t("Write a group message")}
                  rows={1}
                />
                <label className="chat-composer-icon-btn" title={t("Attach file")} aria-label={t("Attach file")}>
                  <Paperclip size={20} />
                  <input ref={groupAttachmentInputRef} type="file" multiple onChange={handleGroupAttachmentChange} style={{display:"none"}} />
                </label>
                <button
                  type="button"
                  className={`chat-composer-icon-btn${isRecordingVoice ? " recording" : ""}`}
                  onClick={handleToggleVoiceRecording}
                  title={isRecordingVoice ? t("Stop recording") : t("Record voice note")}
                  aria-label={t("Record voice note")}
                >
                  <Mic size={20} />
                </button>
                <button type="submit" className="chat-send-btn" disabled={groupSending} aria-label={t("Send")} title={t("Send (Enter)")}>
                  {groupSending ? <span className="chat-send-spinner" /> : <Send size={18} />}
                </button>
              </div>
            </form>
          ) : null
        ) : onComposeSubmit ? (
          <form className="chat-composer" onSubmit={handleComposeSubmit}>
            {composeAttachments.length > 0 && (
              <div className="chat-attachment-preview">
                {composeAttachments.map((file) => (
                  <span key={`${file.name}-${file.size}`} className="chat-attachment-chip">
                    <Paperclip size={11} />
                    {file.name}
                    <button type="button" onClick={() => setComposeAttachments((p) => p.filter((f) => f !== file))}><XIcon size={10}/></button>
                  </span>
                ))}
              </div>
            )}
            {(composeError || composeFeedback) && (
              <div className={`chat-composer-feedback${composeError ? " error" : " success"}`}>
                {composeError || composeFeedback}
              </div>
            )}
            {canStartMeetings ? (
              showComposeMeetField || composeMeetLink ? (
                <MeetingLinkField value={composeMeetLink} onChange={setComposeMeetLink} disabled={isComposing} />
              ) : (
                <button type="button" className="meeting-link-toggle-btn" onClick={() => setShowComposeMeetField(true)}>
                  <Video size={14} aria-hidden="true" /> {t("Start a meeting")}
                </button>
              )
            ) : null}
            <div className="chat-composer-row">
              {/* Emoji button */}
              <div className="chat-emoji-wrap" ref={emojiPickerRef}>
                <button
                  type="button"
                  className="chat-composer-icon-btn"
                  onClick={() => setShowEmojiPicker((p) => !p)}
                  aria-label={t("Insert emoji")}
                  title={t("Emoji")}
                >
                  <Smile size={20} />
                </button>
                {showEmojiPicker && (
                  <div className="chat-emoji-picker">
                    {CHAT_EMOJIS.map((emoji) => (
                      <button key={emoji} type="button" className="chat-emoji-btn" onClick={() => insertEmoji(emoji)}>
                        {emoji}
                      </button>
                    ))}
                  </div>
                )}
              </div>

              {/* Text input */}
              <textarea
                ref={textareaRef}
                className="chat-composer-input"
                value={composeForm.body}
                onChange={(e) => setComposeForm((p) => ({ ...p, body: e.target.value }))}
                onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); handleComposeSubmit(e); } }}
                placeholder={composerRecipient ? t("Message {{name}}…", { name: composerRecipient.label.split(" - ")[0] }) : t("Write a message…")}
                aria-label={t("Write a message")}
                rows={1}
              />

              {/* Paperclip / attach */}
              <label className="chat-composer-icon-btn" title={t("Attach file")} aria-label={t("Attach file")}>
                <Paperclip size={20} />
                <input ref={attachmentInputRef} type="file" multiple onChange={handleAttachmentChange} style={{display:"none"}} />
              </label>

              {/* Send */}
              <button
                type="submit"
                className="chat-send-btn"
                disabled={composerRecipientOptions.length === 0 || isComposing}
                aria-label={t("Send")}
                title={t("Send (Enter)")}
              >
                {isComposing ? <span className="chat-send-spinner" /> : <Send size={18} />}
              </button>
            </div>
          </form>
        ) : null}
      </section>

      {groupModalMode ? (
        <GroupFormModal
          group={groupModalMode === "create" ? null : groupModalMode}
          classOptions={classOptions}
          onSearchStaffOptions={onSearchStaffOptions}
          onCreateGroup={onCreateGroup}
          onUpdateGroup={onUpdateGroup}
          onAddGroupMembers={onAddGroupMembers}
          onRemoveGroupMember={onRemoveGroupMember}
          onAddGroupClass={onAddGroupClass}
          onClose={() => setGroupModalMode(null)}
        />
      ) : null}
    </article>
  );
}

function GroupFormModal({
  group,
  classOptions = [],
  onSearchStaffOptions,
  onCreateGroup,
  onUpdateGroup,
  onAddGroupMembers,
  onRemoveGroupMember,
  onAddGroupClass,
  onClose,
}) {
  const isEdit = Boolean(group?.id);
  const [name, setName] = useState(group?.name || "");
  const [description, setDescription] = useState(group?.description || "");
  const [classId, setClassId] = useState(group?.school_class || "");
  const [members, setMembers] = useState(group?.members || []);
  const [searchTerm, setSearchTerm] = useState("");
  const [searchResults, setSearchResults] = useState([]);
  const [searching, setSearching] = useState(false);
  const [selectedNewIds, setSelectedNewIds] = useState([]);
  const [saving, setSaving] = useState(false);
  const [busyAction, setBusyAction] = useState("");
  const [error, setError] = useState("");

  const memberUserIds = useMemo(() => new Set(members.map((m) => m.id)), [members]);

  const runSearch = useCallback(async () => {
    if (!onSearchStaffOptions) return;
    setSearching(true);
    try {
      const results = await onSearchStaffOptions({ q: searchTerm });
      setSearchResults(results || []);
    } catch (err) {
      setError(err.message || "Could not search staff.");
    } finally {
      setSearching(false);
    }
  }, [onSearchStaffOptions, searchTerm]);

  useEffect(() => {
    runSearch();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [searchTerm]);

  const toggleSelectNew = (userId) => {
    setSelectedNewIds((previous) =>
      previous.includes(userId) ? previous.filter((id) => id !== userId) : [...previous, userId]
    );
  };

  const handleClassChange = (value) => {
    setClassId(value);
    if (!isEdit && !name.trim() && value) {
      const picked = classOptions.find((item) => String(item.id) === String(value));
      if (picked) setName(picked.label);
    }
  };

  const handleSave = async (event) => {
    event.preventDefault();
    if (!name.trim() && !classId) {
      setError("Give this group a name, or pick a class to name it automatically.");
      return;
    }
    setError("");
    setSaving(true);
    try {
      if (isEdit) {
        await onUpdateGroup?.(group.id, { name: name.trim(), description, school_class_id: classId || null });
        if (selectedNewIds.length) {
          await onAddGroupMembers?.(group.id, selectedNewIds);
        }
        onClose();
      } else {
        await onCreateGroup?.({ name: name.trim(), description, school_class_id: classId || null, staff_user_ids: selectedNewIds });
        onClose();
      }
    } catch (err) {
      setError(err.message || "Could not save group.");
    } finally {
      setSaving(false);
    }
  };

  const handleAddSelected = async () => {
    if (!isEdit || !selectedNewIds.length) return;
    setBusyAction("add-selected");
    setError("");
    try {
      const result = await onAddGroupMembers?.(group.id, selectedNewIds);
      if (result?.group?.members) setMembers(result.group.members);
      setSelectedNewIds([]);
    } catch (err) {
      setError(err.message || "Could not add staff.");
    } finally {
      setBusyAction("");
    }
  };

  const handleAddClass = async () => {
    if (!isEdit || !classId) return;
    setBusyAction("add-class");
    setError("");
    try {
      const result = await onAddGroupClass?.(group.id, classId);
      if (result?.group?.members) setMembers(result.group.members);
    } catch (err) {
      setError(err.message || "Could not add the class.");
    } finally {
      setBusyAction("");
    }
  };

  const handleRemoveMember = async (userId) => {
    if (!isEdit) return;
    setBusyAction(`remove-${userId}`);
    setError("");
    try {
      const result = await onRemoveGroupMember?.(group.id, userId);
      if (result?.group?.members) setMembers(result.group.members);
    } catch (err) {
      setError(err.message || "Could not remove member.");
    } finally {
      setBusyAction("");
    }
  };

  return (
    <div className="chat-groups-modal-backdrop" role="presentation" onClick={onClose}>
      <article className="chat-groups-modal" role="dialog" aria-modal="true" onClick={(event) => event.stopPropagation()}>
        <header className="chat-groups-modal-head">
          <h3>{isEdit ? "Edit Group" : "Create New Group"}</h3>
          <button type="button" className="chat-sidebar-close-btn" onClick={onClose} aria-label="Close"><XIcon size={16} /></button>
        </header>

        <form className="chat-groups-modal-body" onSubmit={handleSave}>
          <label className="panel-field">
            Select Class
            <select value={classId} onChange={(e) => handleClassChange(e.target.value)}>
              <option value="">Custom group (no class)</option>
              {classOptions.map((item) => (
                <option key={item.id} value={item.id}>{item.label}</option>
              ))}
            </select>
          </label>
          {!isEdit && classId ? (
            <p className="panel-sub">Every student in this class is added to the group automatically.</p>
          ) : null}
          <label className="panel-field">
            Group Name
            <input
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder={classId ? "Defaults to the class name" : "e.g. Science Stars"}
              required={!classId}
            />
          </label>
          <label className="panel-field">
            Group Description
            <textarea value={description} onChange={(e) => setDescription(e.target.value)} rows={2} placeholder="Optional description" />
          </label>
          {isEdit && classId ? (
            <button type="button" className="btn-secondary" onClick={handleAddClass} disabled={busyAction === "add-class"}>
              {busyAction === "add-class" ? "Adding class…" : "+ Add entire class to this group"}
            </button>
          ) : null}

          {isEdit && members.length > 0 ? (
            <div className="chat-groups-modal-members">
              <p className="panel-sub">Current members ({members.length})</p>
              <div className="chat-groups-member-chip-list">
                {members.map((member) => (
                  <span key={member.id} className="chat-groups-member-chip">
                    {member.name}
                    <button type="button" onClick={() => handleRemoveMember(member.id)} disabled={busyAction === `remove-${member.id}`} aria-label={`Remove ${member.name}`}>
                      <XIcon size={11} />
                    </button>
                  </span>
                ))}
              </div>
            </div>
          ) : null}

          <label className="panel-field">
            Search Staff
            <input value={searchTerm} onChange={(e) => setSearchTerm(e.target.value)} placeholder="Search by name, role, or department" />
          </label>
          <div className="chat-groups-student-picker">
            {searching ? (
              <p className="panel-empty compact">Searching…</p>
            ) : searchResults.length === 0 ? (
              <p className="panel-empty compact">No staff found.</p>
            ) : (
              searchResults
                .filter((staff) => !memberUserIds.has(staff.user_id))
                .map((staff) => (
                  <label key={staff.user_id} className="chat-groups-student-option">
                    <input
                      type="checkbox"
                      checked={selectedNewIds.includes(staff.user_id)}
                      onChange={() => toggleSelectNew(staff.user_id)}
                    />
                    <span>{staff.name}</span>
                    <small>{staff.role}{staff.department ? ` · ${staff.department}` : ""}</small>
                  </label>
                ))
            )}
          </div>
          {isEdit ? (
            <button type="button" className="btn-secondary" onClick={handleAddSelected} disabled={!selectedNewIds.length || busyAction === "add-selected"}>
              {busyAction === "add-selected" ? "Adding…" : `Add Selected Staff${selectedNewIds.length ? ` (${selectedNewIds.length})` : ""}`}
            </button>
          ) : null}

          {error ? <p className="form-feedback error">{error}</p> : null}

          <div className="chat-groups-modal-actions">
            <button type="button" className="btn-secondary" onClick={onClose}>Cancel</button>
            <button type="submit" disabled={saving}>{saving ? "Saving…" : "Save Group"}</button>
          </div>
        </form>
      </article>
    </div>
  );
}

function notificationTimestampParts(value) {
  if (!value) {
    return { date: "-", time: "" };
  }
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) {
    return { date: String(value), time: "" };
  }
  return {
    date: date.toLocaleDateString([], { year: "numeric", month: "short", day: "numeric" }),
    time: date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
  };
}

function mapGlobalNotificationItem(item, type = "message") {
  if (type === "announcement") {
    return {
      id: `announcement-${item.id}`,
      sourceId: item.id,
      source: "announcement",
      user: "SchoolDom",
      role: "Announcement",
      module: "Announcements",
      category: "System",
      action: item.title || "New school announcement.",
      status: "Published",
      priority: item.priority || "Normal",
      tone: item.priority === "urgent" || item.priority === "high" ? "warning" : "info",
      createdAt: item.published_at,
      isRead: true,
    };
  }

  if (type === "notification") {
    const tone = item.type === "security" || item.type === "error" ? "danger" : item.type === "warning" ? "warning" : "info";
    return {
      id: `notification-${item.id}`,
      sourceId: item.id,
      source: "notification",
      user: "SchoolDom",
      role: "System",
      module: item.type || "Notifications",
      category: "System",
      action: item.message || item.title || "New platform notification.",
      status: item.is_read ? "Read" : "Unread",
      priority: tone === "danger" ? "High" : "Normal",
      tone,
      createdAt: item.created_at,
      isRead: Boolean(item.is_read),
    };
  }

  return {
    id: `message-${item.id}`,
    sourceId: item.id,
    source: "message",
    user: item.from || item.from_name || "SchoolDom",
    role: item.from_role || "Sender",
    module: "Inbox",
    category: "Messages",
    action: item.body || item.message || item.subject || "New message received.",
    status: item.is_read ? "Read" : "Unread",
    priority: item.is_read ? "Normal" : "High",
    tone: item.is_read ? "info" : "success",
    createdAt: item.created_at || item.sent_at,
    isRead: Boolean(item.is_read),
  };
}

function mergeNotificationRows(primary = [], secondary = []) {
  const seen = new Set();
  return [...primary, ...secondary].filter((item) => {
    const key = item?.id || item?.sourceId || JSON.stringify(item);
    if (seen.has(key)) {
      return false;
    }
    seen.add(key);
    return true;
  });
}

export function GlobalNotificationBell({ session, onNavigate }) {
  const [summary, setSummary] = useState({ total: 0, unread: 0 });
  const [latestUnread, setLatestUnread] = useState(null);
  const [toast, setToast] = useState("");
  const [open, setOpen] = useState(false);
  const [snapshot, setSnapshot] = useState({ notifications: [], inbox: [], announcements: [] });
  const [searchTerm, setSearchTerm] = useState("");
  const [readIds, setReadIds] = useState(() => new Set());
  const [busyId, setBusyId] = useState("");
  const [pushPermission, setPushPermission] = useState(() =>
    typeof window !== "undefined" && "Notification" in window ? window.Notification.permission : "unsupported"
  );
  const [pushBusy, setPushBusy] = useState(false);
  const [mobileBellEnabled, setMobileBellEnabled] = useState(false);
  const [mobileBellPosition, setMobileBellPosition] = useState(() => {
    try {
      if (typeof window === "undefined") return null;
      const saved = window.localStorage.getItem("schooldom.mobileNotificationBellPosition");
      return saved ? JSON.parse(saved) : null;
    } catch {
      return null;
    }
  });
  const latestUnreadIdRef = useRef("");
  const initializedRef = useRef(false);
  const dragRef = useRef({ active: false, moved: false, offsetX: 0, offsetY: 0 });

  const loadInbox = useCallback(async () => {
    try {
      const [messagesResult, dashboardResult] = await Promise.allSettled([
        requestJson(session, "GET", "/api/app/messages/"),
        fetchDashboardSnapshot(session),
      ]);
      const data = messagesResult.status === "fulfilled" ? messagesResult.value : {};
      const dashboardData = dashboardResult.status === "fulfilled" ? dashboardResult.value : {};
      const messages = mergeNotificationRows(data.inbox || data.messages || [], dashboardData?.inbox || dashboardData?.messages || []);
      const notifications = mergeNotificationRows(data.notifications || [], dashboardData?.notifications || []);
      const announcements = mergeNotificationRows(data.announcements || [], dashboardData?.announcements || []);
      const unreadMessages = messages.filter((item) => !item.is_read);
      const unreadNotifications = notifications.filter((item) => !item.is_read);
      const nextLatest =
        [...unreadMessages, ...unreadNotifications]
          .sort((a, b) => new Date(b.created_at || b.sent_at || 0) - new Date(a.created_at || a.sent_at || 0))[0] || null;
      setSnapshot({ notifications, inbox: messages, announcements });
      setSummary({
        total: messages.length + notifications.length + announcements.length,
        unread:
          Number(data.summary?.unread_inbox ?? dashboardData?.metrics?.unread_inbox ?? unreadMessages.length) +
          Number(data.summary?.unread_notifications ?? dashboardData?.metrics?.unread_notifications ?? unreadNotifications.length),
      });
      setLatestUnread(nextLatest);

      if (!initializedRef.current) {
        latestUnreadIdRef.current = nextLatest?.id || "";
        initializedRef.current = true;
        return;
      }

      if (nextLatest?.id && nextLatest.id !== latestUnreadIdRef.current) {
        latestUnreadIdRef.current = nextLatest.id;
        setToast(`${nextLatest.from || nextLatest.title || "New notification"}${nextLatest.body || nextLatest.message ? `: ${nextLatest.body || nextLatest.message}` : ""}`);
      }
    } catch {
      // Keep the bell quiet if polling fails temporarily.
    }
  }, [session]);

  useEffect(() => {
    initializedRef.current = false;
    latestUnreadIdRef.current = "";
    loadInbox();
    const pollId = window.setInterval(() => {
      if (document.visibilityState === "visible") {
        loadInbox();
      }
    }, MESSAGE_POLL_INTERVAL_MS);
    return () => window.clearInterval(pollId);
  }, [loadInbox]);

  useEffect(() => {
    if (!toast) return undefined;
    const timeoutId = window.setTimeout(() => setToast(""), 5000);
    return () => window.clearTimeout(timeoutId);
  }, [toast]);

  useEffect(() => {
    const updateMobileState = () => setMobileBellEnabled(isMobileViewport());
    updateMobileState();
    window.addEventListener("resize", updateMobileState);
    return () => window.removeEventListener("resize", updateMobileState);
  }, []);

  useEffect(() => {
    if (!mobileBellPosition) return;
    try {
      window.localStorage.setItem("schooldom.mobileNotificationBellPosition", JSON.stringify(mobileBellPosition));
    } catch {
      // Ignore storage failures; dragging should still work for the current page.
    }
  }, [mobileBellPosition]);

  const notificationItems = useMemo(() => {
    const items = [
      ...(snapshot.notifications || []).map((item) => mapGlobalNotificationItem(item, "notification")),
      ...(snapshot.inbox || []).map((item) => mapGlobalNotificationItem(item, "message")),
      ...(snapshot.announcements || []).map((item) => mapGlobalNotificationItem(item, "announcement")),
    ];
    return items
      .map((item) => ({ ...item, isRead: readIds.has(item.id) || item.isRead }))
      .sort((a, b) => new Date(b.createdAt || 0) - new Date(a.createdAt || 0));
  }, [snapshot, readIds]);

  const filteredItems = useMemo(() => {
    const query = searchTerm.trim().toLowerCase();
    if (!query) {
      return notificationItems;
    }
    return notificationItems.filter((item) =>
      `${item.user} ${item.role} ${item.module} ${item.action} ${item.status} ${item.priority}`.toLowerCase().includes(query)
    );
  }, [notificationItems, searchTerm]);

  const unreadCount = notificationItems.filter((item) => !item.isRead).length;

  const isMobileViewport = () => typeof window !== "undefined" && window.matchMedia("(max-width: 720px)").matches;

  const clampMobileBellPosition = useCallback((x, y) => {
    const buttonSize = 44;
    const padding = 8;
    const maxX = Math.max(padding, window.innerWidth - buttonSize - padding);
    const maxY = Math.max(padding, window.innerHeight - buttonSize - padding);
    return {
      x: Math.min(Math.max(padding, x), maxX),
      y: Math.min(Math.max(padding, y), maxY),
    };
  }, []);

  const beginMobileBellDrag = (event) => {
    if (!isMobileViewport()) return;
    const rect = event.currentTarget.getBoundingClientRect();
    dragRef.current = {
      active: true,
      moved: false,
      offsetX: event.clientX - rect.left,
      offsetY: event.clientY - rect.top,
    };
    event.currentTarget.setPointerCapture?.(event.pointerId);
  };

  const moveMobileBell = (event) => {
    if (!dragRef.current.active || !isMobileViewport()) return;
    const next = clampMobileBellPosition(event.clientX - dragRef.current.offsetX, event.clientY - dragRef.current.offsetY);
    const previous = mobileBellPosition || {};
    if (Math.abs((previous.x ?? next.x) - next.x) > 2 || Math.abs((previous.y ?? next.y) - next.y) > 2) {
      dragRef.current.moved = true;
    }
    setMobileBellPosition(next);
  };

  const endMobileBellDrag = (event) => {
    if (!dragRef.current.active) return;
    event.currentTarget.releasePointerCapture?.(event.pointerId);
    window.setTimeout(() => {
      dragRef.current = { active: false, moved: false, offsetX: 0, offsetY: 0 };
    }, 0);
  };

  const handleBellClick = () => {
    if (dragRef.current.moved) return;
    setOpen(true);
  };

  const markRead = async (item) => {
    setBusyId(item.id);
    setReadIds((prev) => {
      const next = new Set(prev);
      next.add(item.id);
      return next;
    });
    try {
      if (item.source === "message" && item.sourceId && !item.isRead) {
        await requestJson(session, "POST", `/api/app/messages/${item.sourceId}/read/`);
        await loadInbox();
      }
      if (item.source === "notification" && item.sourceId && !item.isRead) {
        await requestJson(session, "POST", `/api/app/notifications/${item.sourceId}/read/`);
        await loadInbox();
      }
    } finally {
      setBusyId("");
    }
  };

  const markAllRead = async () => {
    const unreadItems = notificationItems.filter((item) => !item.isRead);
    if (!unreadItems.length) return;
    setBusyId("__all__");
    try {
      const unreadMessages = unreadItems.filter((item) => item.source === "message" && item.sourceId);
      const unreadNotifications = unreadItems.filter((item) => item.source === "notification" && item.sourceId);
      await Promise.all(
        [
          ...unreadMessages.map((item) => requestJson(session, "POST", `/api/app/messages/${item.sourceId}/read/`).catch(() => null)),
          ...unreadNotifications.map((item) => requestJson(session, "POST", `/api/app/notifications/${item.sourceId}/read/`).catch(() => null)),
        ]
      );
      setReadIds((prev) => {
        const next = new Set(prev);
        unreadItems.forEach((item) => next.add(item.id));
        return next;
      });
      setSummary((prev) => ({ ...prev, unread: 0 }));
      if (unreadMessages.length || unreadNotifications.length) {
        await loadInbox();
      }
    } finally {
      setBusyId("");
    }
  };

  const handleEnableNotifications = async () => {
    if (pushBusy) return;
    setPushBusy(true);
    try {
      const permission = await window.schoolDomPWA?.requestNotifications?.();
      if (permission) setPushPermission(permission);
    } finally {
      setPushBusy(false);
    }
  };

  return (
    <div
      className={`global-notification-shell ${mobileBellEnabled && mobileBellPosition ? "has-mobile-position" : ""}`}
      style={mobileBellEnabled && mobileBellPosition ? { top: `${mobileBellPosition.y}px`, left: `${mobileBellPosition.x}px`, right: "auto" } : undefined}
    >
      {toast ? (
        <button type="button" className="notification-toast" onClick={() => setOpen(true)}>
          <strong>New message</strong>
          <span>{toast}</span>
        </button>
      ) : null}
      <button
        type="button"
        className={`notification-button global-notification-button ${unreadCount > 0 ? "has-unread" : ""}`}
        onClick={handleBellClick}
        onPointerDown={beginMobileBellDrag}
        onPointerMove={moveMobileBell}
        onPointerUp={endMobileBellDrag}
        onPointerCancel={endMobileBellDrag}
        title={latestUnread ? `${latestUnread.from || "New notification"}${latestUnread.subject ? `: ${latestUnread.subject}` : ""}` : "Notifications"}
        aria-label={unreadCount > 0 ? `${unreadCount} unread notifications` : "Notifications"}
      >
        <BellIcon className="inline-icon" />
        <span>Notifications</span>
        {unreadCount > 0 ? <strong className="notification-badge">{unreadCount > 99 ? "99+" : unreadCount}</strong> : null}
      </button>
      {open ? (
        <div className="notification-drawer-overlay" role="presentation" onClick={() => setOpen(false)}>
          <aside className="notification-drawer" role="dialog" aria-modal="true" aria-label="Notifications" onClick={(event) => event.stopPropagation()}>
            <section className="screen-grid admin-notification-center notification-popup-center">
              <header className="notification-center-hero">
                <div>
                  <p className="topbar-kicker">Live updates</p>
                  <h2>Notifications</h2>
                  <p>Inbox messages, announcements, and system updates.</p>
                </div>
                <button type="button" className="notification-close-button" onClick={() => setOpen(false)}>Close</button>
              </header>
              <div className="notification-layout">
                <section className="app-panel notification-feed-panel">
                  <div className="notification-toolbar">
                    <div className="notification-search">
                      <FilterIcon className="inline-icon" />
                      <input value={searchTerm} onChange={(event) => setSearchTerm(event.target.value)} placeholder="Search notifications..." />
                    </div>
                    <button type="button" className="table-action notification-mark-all" disabled={unreadCount === 0 || busyId === "__all__"} onClick={markAllRead}>
                      {busyId === "__all__" ? "Clearing..." : "Mark all as read"}
                    </button>
                    {pushPermission === "granted" ? (
                      <span className="table-action ghost" aria-live="polite">Notifications on</span>
                    ) : pushPermission === "denied" ? (
                      <span className="table-action ghost" title="Notifications are blocked in your browser settings">
                        Notifications blocked
                      </span>
                    ) : pushPermission === "unsupported" ? null : (
                      <button type="button" className="table-action" disabled={pushBusy} onClick={handleEnableNotifications}>
                        {pushBusy ? "Enabling..." : "Enable browser notifications"}
                      </button>
                    )}
                  </div>
                  <div className="notification-card-list">
                    {filteredItems.length === 0 ? (
                      <p className="panel-empty">No notifications match this view.</p>
                    ) : (
                      filteredItems.map((item) => {
                        const time = notificationTimestampParts(item.createdAt);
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
                              {item.isRead ? "Read" : busyId === item.id ? "Saving..." : "Mark read"}
                            </button>
                          </article>
                        );
                      })
                    )}
                  </div>
                </section>
              </div>
            </section>
          </aside>
        </div>
      ) : null}
    </div>
  );
}

export function GlobalHomeButton({ session, currentPath, onNavigate }) {
  const homePath = session ? "/dashboard" : "/";
  const isHome = normalizePath(currentPath) === homePath;

  return (
    <button
      type="button"
      className={`global-home-button ${isHome ? "is-home" : ""}`}
      onClick={() => onNavigate?.(homePath)}
      aria-label={isHome ? "Home" : "Go to home"}
      title={isHome ? "Home" : "Go to home"}
    >
      <DashboardIcon name="home" className="inline-icon" />
    </button>
  );
}

export function StudentOfflineExamPage({ exams = [], onSubmitOffline, onClose }) {
  const [drafts, setDrafts] = useState(() => readOfflineDrafts());
  const [status, setStatus] = useState({});

  const handleDraftChange = (examId, value) => {
    setDrafts((prev) => {
      const next = {
        ...prev,
        [examId]: { answer: value, savedAt: new Date().toISOString() },
      };
      writeOfflineDrafts(next);
      return next;
    });
  };

  const handleSubmit = async (exam) => {
    const answer = drafts[exam.id]?.answer || "";
    if (!answer.trim()) {
      setStatus((prev) => ({ ...prev, [exam.id]: { type: "error", message: "Add an answer before submitting." } }));
      return;
    }
    setStatus((prev) => ({ ...prev, [exam.id]: { type: "pending" } }));
    try {
      await onSubmitOffline(exam.id, { answer, submitted_at: new Date().toISOString() });
      setStatus((prev) => ({ ...prev, [exam.id]: { type: "success", message: "Submitted offline." } }));
    } catch (submissionError) {
      setStatus((prev) => ({
        ...prev,
        [exam.id]: { type: "error", message: submissionError.message || "Could not submit." },
      }));
    }
  };

  if (exams.length === 0) {
  return (
    <article className="app-panel">
        <h3>Offline exams</h3>
        <p className="panel-empty">No offline exams assigned.</p>
        <div className="panel-form-actions">
          <button type="button" onClick={onClose}>
            Return to dashboard
          </button>
        </div>
      </article>
    );
  }

  return (
    <article className="app-panel offline-page">
      <header className="offline-header">
        <div>
          <h3>Offline assessments</h3>
          <p>Answer the prompts below and submit when you regain connectivity.</p>
        </div>
        <button type="button" onClick={onClose}>
          Back to dashboard
        </button>
      </header>
      {exams.map((exam) => (
            <div key={exam.id} className="offline-exam-card">
          <div className="offline-exam-head">
            <div>
              <p className="offline-exam-title">{exam.title || "Unnamed assessment"}</p>
              <small>
                {exam.class_name || "Class not assigned"} • Due {exam.due_date || exam.start_date || "TBD"}
              </small>
            </div>
            <span className="offline-status">
              {status[exam.id]?.type === "success"
                ? "Submitted offline"
                : status[exam.id]?.type === "pending"
                  ? "Submitting…"
                  : "Draft"}
            </span>
          </div>
          <p className="field-note">{exam.instructions || exam.description || "No instructions provided."}</p>
          <textarea
            className="offline-textarea"
            value={drafts[exam.id]?.answer || ""}
            onChange={(event) => handleDraftChange(exam.id, event.target.value)}
            placeholder="Draft your answer here..."
          />
          <div className="panel-form-actions">
            <button
              type="button"
              onClick={() => handleSubmit(exam)}
              disabled={status[exam.id]?.type === "pending"}
            >
              Submit offline
            </button>
            <span className="field-note">
              Last saved {drafts[exam.id]?.savedAt ? formatDate(drafts[exam.id].savedAt) : "not saved yet"}
            </span>
          </div>
          {status[exam.id]?.message ? (
            <p className={`form-feedback ${status[exam.id].type === "error" ? "error" : "success"}`}>
              {status[exam.id].message}
            </p>
          ) : null}
        </div>
      ))}
    </article>
  );
}

/**
 * PhoneCountryInput — phone field with a country-code prefix picker.
 *
 * Props:
 *   countries  – array of { code, name, flag, dial_code } from /api/app/countries/
 *   value      – controlled full phone string (e.g. "+2348012345678")
 *   onChange   – called with the new full phone string
 *   defaultCountryCode – ISO alpha-2 to pre-select when value is empty (e.g. "NG")
 *   disabled, placeholder, className
 */
export function PhoneCountryInput({
  countries = [],
  value = "",
  onChange,
  defaultCountryCode = "NG",
  disabled = false,
  placeholder = "Phone number",
  className = "",
}) {
  const inferCountry = useCallback(
    (raw) => {
      if (!raw) return defaultCountryCode || "NG";
      const sorted = [...countries].sort((a, b) => b.dial_code.length - a.dial_code.length);
      for (const c of sorted) {
        if (c.dial_code && raw.startsWith(c.dial_code)) return c.code;
      }
      return defaultCountryCode || "NG";
    },
    [countries, defaultCountryCode]
  );

  const stripDialCode = useCallback(
    (raw, code) => {
      const country = countries.find((c) => c.code === code);
      const dial = country?.dial_code || "";
      if (dial && raw.startsWith(dial)) return raw.slice(dial.length).replace(/^\s+/, "");
      return raw.replace(/^\+\d{1,4}\s?/, "");
    },
    [countries]
  );

  const [selectedCode, setSelectedCode] = useState(() => inferCountry(value));
  const [localNumber, setLocalNumber] = useState(() => stripDialCode(value, inferCountry(value)));

  useEffect(() => {
    const code = inferCountry(value);
    setSelectedCode(code);
    setLocalNumber(stripDialCode(value, code));
  }, [value, inferCountry, stripDialCode]);

  const selectedCountry = countries.find((c) => c.code === selectedCode);
  const dialCode = selectedCountry?.dial_code || "";

  const handleCountryChange = (event) => {
    const code = event.target.value;
    setSelectedCode(code);
    const country = countries.find((c) => c.code === code);
    const dial = country?.dial_code || "";
    onChange?.(dial ? `${dial}${localNumber}` : localNumber);
  };

  const handleNumberChange = (event) => {
    const digits = event.target.value.replace(/[^\d\s\-().]/g, "");
    setLocalNumber(digits);
    onChange?.(dialCode ? `${dialCode}${digits}` : digits);
  };

  return (
    <div className={`phone-country-input${className ? ` ${className}` : ""}`}>
      <select
        value={selectedCode}
        onChange={handleCountryChange}
        disabled={disabled}
        aria-label="Country code"
        className="phone-country-select"
      >
        {countries.map((c) => (
          <option key={c.code} value={c.code}>
            {c.dial_code}
          </option>
        ))}
      </select>
      <input
        type="tel"
        value={localNumber}
        onChange={handleNumberChange}
        placeholder={placeholder}
        disabled={disabled}
        className="phone-number-field"
      />
    </div>
  );
}

// ---- AI Secretary: student lookup card + inline mini-editor ---------------
// Shared by AiAssistantScreen.jsx and AiChatWidget.jsx - both POST to the
// same /api/secretary/chat/ endpoint and already duplicate their own
// route/confirmAction rendering, so this is written once here rather than a
// third time. See ai_secretary/agent.py's _respond_with_student_matches for
// what shapes student_choices/student_card in the first place.

export function StudentCandidateList({ candidates = [], onPick, disabled = false }) {
  // Self-contained dismiss - closing this just means "never mind, I don't
  // want to pick one", nothing a parent needs to know about or persist.
  const [dismissed, setDismissed] = useState(false);
  if (!candidates.length || dismissed) return null;
  return (
    <div className="student-candidate-list">
      <div className="student-candidate-list-head">
        <span>Which one did you mean?</span>
        <button
          type="button"
          className="student-candidate-list-close"
          onClick={() => setDismissed(true)}
          disabled={disabled}
          aria-label="Close"
          title="Close"
        >
          <XIcon size={13} />
        </button>
      </div>
      {candidates.map((candidate) => (
        <button
          key={candidate.student_id}
          type="button"
          className="student-candidate-row"
          onClick={() => onPick?.(candidate)}
          disabled={disabled}
        >
          <span className="student-candidate-avatar">{userInitials({ full_name: candidate.name })}</span>
          <span className="student-candidate-info">
            <strong>{candidate.name}</strong>
            <small>
              {candidate.class_name || "Not assigned"}
              {candidate.admission_number ? ` · ${candidate.admission_number}` : ""}
            </small>
          </span>
        </button>
      ))}
    </div>
  );
}

// Deliberately limited to "basics + class" - name, contact, guardian, DOB,
// address, and class reassignment. Password reset, active/inactive status,
// admission date, and medical/elective fields stay on the full Students
// page: either sensitive or carrying side effects (e.g. admission-date/class
// changes can affect fee generation) that deserve the full admin form, not a
// quick chat editor - an explicit scope decision, not an oversight.
function buildStudentEditForm(student) {
  return {
    first_name: student.first_name || "",
    middle_name: student.middle_name || "",
    last_name: student.last_name || "",
    email: student.raw_email || "",
    phone: student.raw_phone || "",
    gender: student.gender || "",
    date_of_birth: student.date_of_birth || "",
    home_address: student.home_address || "",
    guardian_name: student.guardian_name || "",
    guardian_phone: student.guardian_phone || "",
    guardian_relation: student.guardian_relation || "",
    class_id: student.class_id || "",
  };
}

export function StudentCardMessage({ student, session, onSaved }) {
  const [editing, setEditing] = useState(false);
  const [form, setForm] = useState(() => buildStudentEditForm(student));
  const [classOptions, setClassOptions] = useState(null); // null = not loaded yet
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [savedNote, setSavedNote] = useState("");
  const [dismissed, setDismissed] = useState(false);

  const set = (field) => (value) => setForm((prev) => ({ ...prev, [field]: value }));

  if (dismissed) return null;

  async function openEditor() {
    setEditing(true);
    setError("");
    if (classOptions !== null) return;
    try {
      const result = await requestJson(session, "GET", "/api/app/classes/");
      setClassOptions(result?.classes || []);
    } catch {
      setClassOptions([]); // Class reassignment just won't offer options - everything else still works.
    }
  }

  async function handleSave(event) {
    event.preventDefault();
    setSaving(true);
    setError("");
    try {
      const original = buildStudentEditForm(student);
      // Only send what actually changed - a blank class_id must never be
      // sent as "unassign this student", since every field here starts
      // prefilled rather than blank-by-default.
      const changed = {};
      for (const key of Object.keys(form)) {
        if (form[key] !== original[key]) changed[key] = form[key];
      }
      if (Object.keys(changed).length === 0) {
        setEditing(false);
        setSaving(false);
        return;
      }
      await requestJson(session, "PATCH", `/api/app/students/${student.student_id}/`, changed);
      setSavedNote(`Updated ${Object.keys(changed).join(", ").replace(/_/g, " ")}.`);
      setEditing(false);
      onSaved?.();
    } catch (err) {
      setError(err.message || "Could not save those changes.");
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="student-card">
      <div className="student-card-head">
        <span className="student-card-avatar">{userInitials({ full_name: student.name })}</span>
        <div className="student-card-identity">
          <strong>{student.name}</strong>
          <small>
            {student.class || "Not assigned"}
            {student.admission_number ? ` · ${student.admission_number}` : ""}
          </small>
        </div>
        <button
          type="button"
          className="student-card-close"
          onClick={() => setDismissed(true)}
          disabled={saving}
          aria-label="Close"
          title="Close"
        >
          <XIcon size={13} />
        </button>
      </div>
      <dl className="student-card-details">
        <div><dt>Guardian</dt><dd>{student.guardian_name || "-"}{student.guardian_phone ? ` (${student.guardian_phone})` : ""}</dd></div>
        <div><dt>Email</dt><dd>{student.raw_email || "-"}</dd></div>
        <div><dt>Phone</dt><dd>{student.raw_phone || "-"}</dd></div>
      </dl>

      {savedNote && !editing ? <p className="student-card-saved-note">{savedNote}</p> : null}

      {!editing ? (
        <button type="button" className="table-action" onClick={openEditor}>Edit</button>
      ) : (
        <form className="student-card-editor" onSubmit={handleSave}>
          <div className="panel-form-grid">
            <label className="panel-field">First Name<input value={form.first_name} onChange={(e) => set("first_name")(e.target.value)} required /></label>
            <label className="panel-field">Middle Name<input value={form.middle_name} onChange={(e) => set("middle_name")(e.target.value)} /></label>
            <label className="panel-field">Surname<input value={form.last_name} onChange={(e) => set("last_name")(e.target.value)} required /></label>
            <label className="panel-field">Email<input type="email" value={form.email} onChange={(e) => set("email")(e.target.value)} required /></label>
            <label className="panel-field">Phone<input type="tel" value={form.phone} onChange={(e) => set("phone")(e.target.value)} /></label>
            <label className="panel-field">
              Gender
              <select value={form.gender} onChange={(e) => set("gender")(e.target.value)}>
                <option value="">Select gender</option>
                <option value="M">Male</option>
                <option value="F">Female</option>
                <option value="O">Other</option>
                <option value="N">Prefer not to say</option>
              </select>
            </label>
            <label className="panel-field">Date of Birth<DateOfBirthInput value={form.date_of_birth} onChange={set("date_of_birth")} /></label>
            <label className="panel-field full">Home Address<input value={form.home_address} onChange={(e) => set("home_address")(e.target.value)} /></label>
            <label className="panel-field">Guardian Name<input value={form.guardian_name} onChange={(e) => set("guardian_name")(e.target.value)} /></label>
            <label className="panel-field">Guardian Phone<input type="tel" value={form.guardian_phone} onChange={(e) => set("guardian_phone")(e.target.value)} /></label>
            <label className="panel-field">Guardian Relation<input value={form.guardian_relation} onChange={(e) => set("guardian_relation")(e.target.value)} placeholder="e.g. Father, Mother" /></label>
            <label className="panel-field">
              Class
              <select value={form.class_id} onChange={(e) => set("class_id")(e.target.value)} disabled={classOptions === null}>
                <option value="">{classOptions === null ? "Loading..." : "Unassigned"}</option>
                {(classOptions || []).map((item) => (
                  <option key={item.id} value={item.id}>{item.label}</option>
                ))}
              </select>
            </label>
          </div>
          {error ? <p className="form-feedback error">{error}</p> : null}
          <div className="panel-form-actions">
            <button type="button" className="ts-btn ts-btn--ghost" onClick={() => { setEditing(false); setError(""); setForm(buildStudentEditForm(student)); }} disabled={saving}>Cancel</button>
            <button type="submit" className="ts-btn ts-btn--primary" disabled={saving}>{saving ? <><Spinner size={12} /> Saving...</> : "Save"}</button>
          </div>
        </form>
      )}
    </div>
  );
}
