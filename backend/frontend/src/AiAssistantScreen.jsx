import { useEffect, useRef, useState } from "react";
import { AlertTriangle, ArrowUp, BarChart2, CalendarCheck, ChevronRight, DollarSign, FileCheck, Mic, Paperclip, RotateCcw, School, Sparkles, MessageSquare } from "lucide-react";
import { API_BASE_URL } from "./appConstants";
import {
  ActivitiesTodayBanner,
  DashboardIcon,
  formatAiResetTime,
  formatAiTimeRemaining,
  formatDate,
  getAiTimeGreeting,
  InactiveStudentsPanel,
  MetricCard,
  OngoingMeetingsBanner,
  refreshAccessToken,
  renderAiMarkdownLite,
  StudentCandidateList,
  StudentCardMessage,
  TermCountdownWidget,
} from "./AppShared";

const MAX_HISTORY_TURNS = 20;
const BRIEFING_SHOWN_KEY = "schooldom_briefing_shown";

// The conversation on this page survives leaving and coming back to the
// dashboard (it used to reset to nothing every time), scoped per admin so
// two people sharing a browser never see each other's chat. Only user/
// assistant turns are saved - never a still-in-flight "thinking" placeholder,
// which would otherwise reload as a spinner that never resolves.
const CHAT_STORAGE_PREFIX = "schooldom_dashboard_ai_chat";
const MAX_SAVED_MESSAGES = 60;

function loadSavedMessages(key) {
  if (!key) return [];
  try {
    const parsed = JSON.parse(localStorage.getItem(key) || "[]");
    return Array.isArray(parsed) ? parsed : [];
  } catch {
    return [];
  }
}

function saveMessages(key, msgs) {
  if (!key) return;
  try {
    const toSave = msgs.filter((m) => !m.thinking).slice(-MAX_SAVED_MESSAGES);
    if (toSave.length) {
      localStorage.setItem(key, JSON.stringify(toSave));
    } else {
      localStorage.removeItem(key);
    }
  } catch {
    // localStorage may be unavailable (private mode, full quota) - the chat
    // still works for this visit, it just won't be remembered next time.
  }
}

// A small curated accent set (teal/cyan/emerald - the brand family - plus
// the orange/indigo already used elsewhere in this app, e.g. AiChatWidget's
// user-avatar orange and the sidebar's indigo active state) so the six
// cards stay visually distinct without reaching for an unrelated palette.
const QUICK_ACTIONS = [
  { icon: CalendarCheck, tone: "teal", label: "Show me today's attendance summary" },
  { icon: DollarSign, tone: "cyan", label: "How many fees are outstanding?" },
  { icon: MessageSquare, tone: "indigo", label: "Create a message for parents" },
  { icon: BarChart2, tone: "emerald", label: "Generate a class performance report" },
  { icon: FileCheck, tone: "amber", label: "Help me set up an exam" },
  { icon: School, tone: "orange", label: "Tell me something about my school" },
];

function makeId() {
  return `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`;
}

function buildHistoryForApi(msgs) {
  return msgs
    .filter((m) => m.role === "user" || m.role === "assistant")
    .slice(-MAX_HISTORY_TURNS * 2)
    .map(({ role, content }) => ({ role, content }));
}

// Renders as the admin home page ("/dashboard" in App.jsx, admin-tier only
// - see App.jsx's isAdmin gate around AdminShell, so this never mounts for
// a non-admin role). Talks to the same /api/secretary/chat/ endpoint
// AiChatWidget's admin turn uses - a deliberately separate, simpler
// implementation (no streaming path, since only admin roles ever reach
// this screen) rather than a shared hook, to avoid touching the already-
// shipped floating widget for this page's sake.
export default function AiAssistantScreen({ session, data, loading, error: dashboardError, onRetry, onSignOut }) {
  const storageKey = `${CHAT_STORAGE_PREFIX}:${session?.user?.id || session?.user?.email || "user"}`;
  const [messages, setMessages] = useState(() => loadSavedMessages(storageKey));
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [busySeconds, setBusySeconds] = useState(0);
  const [error, setError] = useState(null);
  const [aiOffline, setAiOffline] = useState(false);
  const [usage, setUsage] = useState(null); // backend-reported AI usage quota - never computed client-side
  const [recentStudentsOpen, setRecentStudentsOpen] = useState(false);
  const [recentStudentWindow, setRecentStudentWindow] = useState("7d");
  const [attachedImage, setAttachedImage] = useState(null); // { dataUrl, name } | null
  const [recording, setRecording] = useState(false);
  const [transcribing, setTranscribing] = useState(false);
  const scrollRef = useRef(null);
  const textareaRef = useRef(null);
  const abortRef = useRef(null);
  const busyTimerRef = useRef(null);
  const fileInputRef = useRef(null);
  const mediaRecorderRef = useRef(null);
  const audioChunksRef = useRef([]);

  useEffect(() => {
    saveMessages(storageKey, messages);
  }, [storageKey, messages]);

  // A quiet, best-effort check - if the assistant's language model is down,
  // say so up front instead of only finding out once a typed message fails.
  // A network hiccup on this call stays silent rather than falsely claiming
  // the assistant is offline. Also carries the AI usage quota, polled again
  // after every turn so the displayed balance stays current.
  async function refreshUsage() {
    try {
      const headers = {};
      if (session?.access) headers.Authorization = `Bearer ${session.access}`;
      const res = await fetch(`${API_BASE_URL}/api/secretary/status/`, { headers });
      if (!res.ok) return;
      const result = await res.json();
      setAiOffline(result.online === false);
      if (result?.usage) setUsage(result.usage);
    } catch {
      // Silent - stale data just stays displayed until the next successful poll.
    }
  }

  useEffect(() => {
    refreshUsage();
    maybeShowBriefing();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [session?.access]);

  // ── Admin login briefing (deterministic, zero AI cost) - shown once per
  // browser session the first time this page (or the floating widget) loads
  // with no conversation yet; shares BRIEFING_SHOWN_KEY with AiChatWidget so
  // it only ever appears once, on whichever surface the admin opens first. ──

  async function maybeShowBriefing() {
    if (messages.length > 0) return;
    try {
      if (sessionStorage.getItem(BRIEFING_SHOWN_KEY) === "1") return;
    } catch {}
    try {
      const headers = {};
      if (session?.access) headers.Authorization = `Bearer ${session.access}`;
      const res = await fetch(`${API_BASE_URL}/api/secretary/briefing/`, { headers });
      if (!res.ok) return;
      const briefing = await res.json();

      const sections = [];
      sections.push(
        briefing.yesterday_count > 0
          ? `💰 **Yesterday's collections**\n- ₦${briefing.yesterday_total.toLocaleString()} collected across ${briefing.yesterday_count} payment${briefing.yesterday_count !== 1 ? "s" : ""}`
          : "💰 **Yesterday's collections**\n- No payments received yesterday"
      );
      sections.push(
        briefing.defaulters.length > 0
          ? `⚠️ **Fee defaulters** (top ${briefing.defaulters.length})\n${briefing.defaulters.map((d) => `- ${d.name} — ₦${d.outstanding.toLocaleString()}`).join("\n")}\n- Total outstanding: ₦${briefing.total_outstanding.toLocaleString()}`
          : "✅ **Fee defaulters**\n- No outstanding fees right now"
      );
      const greetingName = session?.user?.first_name ? `, ${session.user.first_name}` : "";
      const content = `${getAiTimeGreeting()}${greetingName}! Here's your briefing:\n\n${sections.join("\n\n")}\n\nWant me to send a fee reminder, or dig into a specific class?`;

      const briefingMsg = { id: makeId(), role: "assistant", content };
      setMessages([briefingMsg]);
      saveMessages(storageKey, [briefingMsg]);
      try { sessionStorage.setItem(BRIEFING_SHOWN_KEY, "1"); } catch {}
    } catch {
      // Silent - the normal hero screen is a fine fallback if this fails.
    }
  }

  function startNewChat() {
    setMessages([]);
    setInput("");
    setError(null);
    if (textareaRef.current) textareaRef.current.style.height = "auto";
  }

  const firstName = session?.user?.first_name || "there";
  const userInitial = (session?.user?.first_name?.[0] || "U").toUpperCase();

  // Same /api/app/dashboard/ payload the old metrics dashboard read -
  // ported over on request, so the numbers are the exact fields already
  // proven correct there rather than a new computation.
  const metrics = data?.metrics || {};
  const recentStudents = data?.recent_students || [];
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

  useEffect(() => {
    if (!scrollRef.current) return;
    scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
  }, [messages]);

  useEffect(() => () => clearInterval(busyTimerRef.current), []);

  // Leaving the dashboard (any route change) unmounts this screen - React
  // just drops every setMessages call that resolves afterwards, so a reply
  // that finishes while the admin is elsewhere used to vanish silently: the
  // conversation just sat there looking finished, with no reply and no
  // "thinking" indicator, because nothing was left mounted to show either.
  // The fetch itself isn't cancelled by unmounting (no abort-on-unmount here)
  // - it keeps running - so this saves the outcome straight to storage from
  // plain values (priorMessages/userMsg, captured before any of this could
  // happen), never relying on React state or the effect that mirrors it,
  // neither of which run once unmounted. Reopening the dashboard then loads
  // the finished conversation instead of the one that looked abandoned.
  async function sendTurn(text, priorMessages, userMsg, image, retried = false) {
    const headers = { "Content-Type": "application/json" };
    if (session?.access) headers.Authorization = `Bearer ${session.access}`;

    try {
      const res = await fetch(`${API_BASE_URL}/api/secretary/chat/`, {
        method: "POST",
        headers,
        signal: abortRef.current?.signal,
        body: JSON.stringify({
          message: text,
          history: buildHistoryForApi(priorMessages),
          images: image ? [image] : undefined,
        }),
      });

      if (res.status === 401 && !retried) {
        await refreshAccessToken(session);
        return sendTurn(text, priorMessages, userMsg, image, true);
      }

      if (res.status === 401) {
        // Still 401 after a refresh - the server rejected the refreshed
        // token too, or the refresh token itself is now too old (same as
        // any JWT session eventually goes stale). No amount of retrying
        // this exact request will ever succeed, so this is treated as the
        // admin's whole session being over - same as the main dashboard's
        // own fetch failure already is (see DashboardHome's loadDashboard
        // in App.jsx) - rather than leaving a raw backend error ("Given
        // token not valid for any token type") on screen with a Retry
        // button that can only ever fail the same way again.
        const error = new Error("Your session has timed out. Please log in again.");
        error.authExpired = true;
        throw error;
      }

      if (!res.ok) {
        const data = await res.json().catch(() => null);
        if (data?.usage) setUsage(data.usage);
        throw new Error(data?.detail || "SchoolDom AI could not respond.");
      }

      const data = await res.json();
      const assistantMsg = {
        id: makeId(),
        role: "assistant",
        content: data.reply || "Done ✅",
        route: data.route || null,
        confirmAction: data.confirm_action || null,
        studentCard: data.student_card || null,
        studentChoices: data.student_choices || null,
      };
      // A real provider/infra failure (network, timeout, OpenRouter) still
      // comes back as an ordinary 200 with an apologetic `reply` - res.ok is
      // true, so none of the catch-block handling below ever sees it.
      // data.failed (set by views.py off run_agent's provider_failure flag)
      // is what marks the admin's own message retryable in that case too -
      // the apology text stays visible, but so does Not sent / Retry.
      const sentUserMsg = data.failed ? { ...userMsg, failed: true } : userMsg;

      if (assistantMsg.route && typeof window !== "undefined") {
        const normalizedRoute = assistantMsg.route.startsWith("/") ? assistantMsg.route : `/${assistantMsg.route}`;
        try {
          window.dispatchEvent(new CustomEvent("schooldom:assistant-navigate", { detail: { route: normalizedRoute } }));
        } catch (err) {
          console.warn("Assistant navigation dispatch failed", err);
        }
      }

      saveMessages(storageKey, [...priorMessages, sentUserMsg, assistantMsg]);
      setMessages((prev) => [
        ...prev.filter((m) => !m.thinking).map((m) => (m.id === userMsg.id ? sentUserMsg : m)),
        assistantMsg,
      ]);
    } catch (err) {
      if (err?.authExpired) {
        // refreshAccessToken (see AppShared.jsx) throws this same shape when
        // there is no refresh token to use, or the refresh call itself was
        // rejected - identical "session is just over" conclusion as the
        // explicit 401-after-retry case above, so both land here.
        onSignOut?.();
        return;
      }
      const aborted = err?.name === "AbortError";
      // Marked failed either way (network/server error, or the admin hit
      // Stop) - in both cases the message genuinely never made it, so the
      // retry button (rendered off msg.failed below) should offer to resend
      // it regardless of which happened.
      const failedUserMsg = { ...userMsg, failed: true };
      if (!aborted) {
        // Still worth keeping the admin's own message even though the reply
        // failed - matches what staying on the page and seeing the error
        // already left behind.
        saveMessages(storageKey, [...priorMessages, failedUserMsg]);
      }
      setMessages((prev) =>
        prev.filter((m) => !m.thinking).map((m) => (m.id === userMsg.id ? failedUserMsg : m))
      );
      if (!aborted) {
        setError(err.message || "Something went wrong.");
      }
    }
  }

  async function handleSend(quickText) {
    const trimmed = (quickText ?? input).trim();
    const image = quickText ? null : attachedImage?.dataUrl || null;
    if ((!trimmed && !image) || busy) return;

    const priorMessages = messages;
    const userMsg = { id: makeId(), role: "user", content: trimmed, image };
    const thinkingMsg = { id: makeId(), role: "assistant", content: "", thinking: true };

    setInput("");
    setAttachedImage(null);
    if (textareaRef.current) textareaRef.current.style.height = "auto";
    setError(null);
    setMessages((prev) => [...prev, userMsg, thinkingMsg]);
    setBusy(true);
    setBusySeconds(0);
    abortRef.current = new AbortController();
    busyTimerRef.current = setInterval(() => setBusySeconds((s) => s + 1), 1000);

    try {
      await sendTurn(trimmed, priorMessages, userMsg, image);
    } finally {
      setBusy(false);
      setBusySeconds(0);
      clearInterval(busyTimerRef.current);
      abortRef.current = null;
      refreshUsage();
    }
  }

  // Resends a message still marked msg.failed - either it never got a reply
  // at all (a network/server error, or the admin hit Stop), or it got an
  // apology reply from a real provider failure (data.failed in sendTurn's
  // success path above). Rebuilds history from everything before it in the
  // transcript, same as handleSend's own priorMessages, rather than the
  // full current list - a later message sent in the meantime must not get
  // replayed as if it were already answered. Whatever already followed this
  // message up to the next real user turn - nothing, or that apology - is
  // dropped too, since it's about to be superseded by a fresh attempt.
  async function retryMessage(msg) {
    if (busy) return;
    const index = messages.findIndex((m) => m.id === msg.id);
    if (index === -1) return;

    const priorMessages = messages.slice(0, index);
    const userMsg = { ...msg, failed: false };
    const thinkingMsg = { id: makeId(), role: "assistant", content: "", thinking: true };

    let afterIndex = index + 1;
    while (afterIndex < messages.length && messages[afterIndex].role !== "user") {
      afterIndex += 1;
    }
    const afterMessages = messages.slice(afterIndex);

    setError(null);
    setMessages([...priorMessages, userMsg, thinkingMsg, ...afterMessages]);
    setBusy(true);
    setBusySeconds(0);
    abortRef.current = new AbortController();
    busyTimerRef.current = setInterval(() => setBusySeconds((s) => s + 1), 1000);

    try {
      await sendTurn(userMsg.content, priorMessages, userMsg, userMsg.image);
    } finally {
      setBusy(false);
      setBusySeconds(0);
      clearInterval(busyTimerRef.current);
      abortRef.current = null;
      refreshUsage();
    }
  }

  function stopResponse() {
    abortRef.current?.abort();
  }

  function handleKeyDown(e) {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      handleSend();
    }
  }

  function handleInputChange(e) {
    setInput(e.target.value);
    const ta = textareaRef.current;
    if (ta) {
      ta.style.height = "auto";
      ta.style.height = Math.min(ta.scrollHeight, 140) + "px";
    }
  }

  // ── Image attachment ────────────────────────────────────────────────────────

  function handleAttachClick() {
    fileInputRef.current?.click();
  }

  function handleFileChange(e) {
    const file = e.target.files?.[0];
    e.target.value = ""; // allow re-selecting the same file again later
    if (!file) return;
    if (!file.type.startsWith("image/")) {
      setError("Please attach an image file.");
      return;
    }
    if (file.size > 6_000_000) {
      setError("That image is too large (max 6MB).");
      return;
    }
    const reader = new FileReader();
    reader.onload = () => setAttachedImage({ dataUrl: reader.result, name: file.name });
    reader.readAsDataURL(file);
  }

  function removeAttachedImage() {
    setAttachedImage(null);
  }

  // ── Voice input (speech-to-text only - no spoken replies) ──────────────────

  async function toggleRecording() {
    if (recording) {
      mediaRecorderRef.current?.stop();
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const mimeType = typeof MediaRecorder.isTypeSupported === "function" && MediaRecorder.isTypeSupported("audio/webm")
        ? "audio/webm" : "";
      const recorder = mimeType ? new MediaRecorder(stream, { mimeType }) : new MediaRecorder(stream);
      audioChunksRef.current = [];
      recorder.ondataavailable = (e) => {
        if (e.data && e.data.size > 0) audioChunksRef.current.push(e.data);
      };
      recorder.onstop = () => {
        stream.getTracks().forEach((t) => t.stop());
        const blob = new Blob(audioChunksRef.current, { type: recorder.mimeType || "audio/webm" });
        transcribeRecording(blob);
      };
      recorder.start();
      mediaRecorderRef.current = recorder;
      setRecording(true);
      setError(null);
    } catch {
      setError("Couldn't access the microphone — check your browser permissions.");
    }
  }

  async function transcribeRecording(blob) {
    setRecording(false);
    setTranscribing(true);
    try {
      const dataUrl = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(reader.result);
        reader.onerror = reject;
        reader.readAsDataURL(blob);
      });
      const format = (blob.type.split("/")[1] || "webm").split(";")[0];
      const headers = { "Content-Type": "application/json" };
      if (session?.access) headers.Authorization = `Bearer ${session.access}`;
      const res = await fetch(`${API_BASE_URL}/api/ai/transcribe/`, {
        method: "POST",
        headers,
        body: JSON.stringify({ audio: dataUrl, format }),
      });
      const data = await res.json().catch(() => null);
      if (!res.ok) {
        setError(data?.detail || "Could not transcribe that recording.");
        return;
      }
      if (data?.text) {
        setInput((prev) => (prev.trim() ? `${prev.trim()} ${data.text}` : data.text));
        window.requestAnimationFrame(() => textareaRef.current?.focus());
      }
    } catch {
      setError("Network error while transcribing.");
    } finally {
      setTranscribing(false);
    }
  }

  const hasMessages = messages.length > 0;
  const remainingSeconds = usage?.remaining_seconds;
  const usageKnown = typeof remainingSeconds === "number";

  return (
    <section className="ai-assistant-page">
      <header className="ai-chat-header ai-assistant-header">
        <div className="ai-chat-header-left">
          <div className="ai-chat-logo">
            <img className="ai-header-logo-img" src="/phoenix-ai.png" alt="SchoolDom AI" />
          </div>
          <div>
            <strong>SchoolDom AI</strong>
            <span className="ai-chat-subtitle">
              {usageKnown
                ? remainingSeconds > 0
                  ? `${formatAiTimeRemaining(remainingSeconds)} AI time left · resets ${formatAiResetTime(usage.cycle_resets_at)}`
                  : `No AI time left · resets ${formatAiResetTime(usage.cycle_resets_at)}`
                : "Your personal assistant"}
            </span>
          </div>
        </div>
      </header>
      <div className="ai-assistant-scroll" ref={scrollRef}>
        <div className="ai-assistant-stats">
          <OngoingMeetingsBanner meetings={data?.ongoing_meetings || []} />
          <ActivitiesTodayBanner activities={data?.activities_today || []} />
          <InactiveStudentsPanel session={session} variant="suggestion" />
          <TermCountdownWidget session={session} />
          {loading && !data ? (
            <div className="metric-grid">
              {[0, 1, 2, 3, 4].map((i) => (
                <div key={i} className="skeleton-card skeleton-metric" aria-hidden="true">
                  <div className="skeleton-line skeleton-line-short" />
                  <div className="skeleton-line skeleton-line-value" />
                </div>
              ))}
            </div>
          ) : dashboardError ? (
            <div className="ai-chat-error">
              {dashboardError}{" "}
              {onRetry ? (
                <button type="button" className="table-action" onClick={onRetry}>Retry</button>
              ) : null}
            </div>
          ) : data ? (
            <div className="metric-grid">
              <MetricCard
                label="Total Students"
                value={metrics.active_students ?? 0}
                trend={`${metrics.new_students_7d ?? 0} new in last 7 days`}
                icon="overview"
                tone="emerald"
              />
              <MetricCard
                label="Total Classes"
                value={metrics.classes ?? 0}
                trend={`${metrics.upcoming_exams ?? 0} upcoming exams`}
                icon="planning"
                tone="teal"
              />
              <MetricCard
                label="Pending Submissions"
                value={metrics.pending_submissions ?? 0}
                trend="Exam attempts awaiting submission"
                icon="exam"
                tone="amber"
              />
              <MetricCard
                label="Unread Notices"
                value={metrics.unread_notifications ?? 0}
                trend="Notifications still unread"
                icon="message"
                tone="indigo"
              />
              <button
                type="button"
                className="metric-card tone-emerald dashboard-click-card"
                onClick={() => setRecentStudentsOpen(true)}
              >
                <div className="metric-card-head">
                  <span className="metric-icon metric-icon-emerald">
                    <DashboardIcon name="overview" className="inline-icon" />
                  </span>
                  <p className="metric-label">Recently Registered Students</p>
                </div>
                <p className="metric-value">{recentStudentsCount}</p>
                <p className="metric-trend">Click to filter by registration date</p>
              </button>
            </div>
          ) : null}
        </div>

        {aiOffline ? (
          <div className="ai-assistant-offline-banner">
            <AlertTriangle size={15} strokeWidth={2} />
            <span>SchoolDom AI isn&rsquo;t responding right now. You can still try - a reply may just take longer, or fail, until it&rsquo;s back.</span>
          </div>
        ) : null}

        {!hasMessages ? (
          <div className="ai-assistant-hero">
            <div className="ai-assistant-hero-icon">
              <img src="/phoenix-ai.png" alt="SchoolDom AI" />
            </div>
            <h1>
              {getAiTimeGreeting()}, {firstName}. I&rsquo;m your <span className="ai-assistant-brand-text">SchoolDom AI</span>
            </h1>
            <p>
              Ask me anything about your school, students, classes, reports, or get help with tasks.
              I&rsquo;m here to make your work easier.
            </p>

            <div className="ai-assistant-quick-grid">
              {QUICK_ACTIONS.map(({ icon: Icon, tone, label }) => (
                <button
                  key={label}
                  type="button"
                  className={`ai-assistant-quick-card tone-${tone}`}
                  onClick={() => handleSend(label)}
                >
                  <span className="ai-assistant-quick-icon">
                    <Icon size={18} strokeWidth={1.8} />
                  </span>
                  <span className="ai-assistant-quick-label">{label}</span>
                  <ChevronRight size={16} className="ai-assistant-quick-chevron" />
                </button>
              ))}
            </div>
          </div>
        ) : (
          <div className="ai-assistant-messages">
            <div className="ai-assistant-messages-head">
              <button type="button" className="ai-assistant-newchat-btn" onClick={startNewChat}>
                <RotateCcw size={13} strokeWidth={2} /> New chat
              </button>
            </div>
            {messages.map((msg, i) => (
              <div key={msg.id ?? i} className={`ai-assistant-message ai-assistant-message-${msg.role}`}>
                {msg.role === "assistant" && (
                  <div className="ai-assistant-avatar ai-assistant-avatar-ai">
                    <img src="/phoenix-ai.png" alt="" />
                  </div>
                )}
                <div className="sec-msg-wrap">
                  <div className="ai-assistant-bubble">
                    {msg.role === "user" && msg.image && (
                      <img src={msg.image} alt="Attached" className="ai-chat-message-image" />
                    )}
                    {msg.thinking ? (
                      <span className="ai-typing"><span /><span /><span /></span>
                    ) : msg.role === "assistant" ? (
                      renderAiMarkdownLite(msg.content)
                    ) : (
                      <span style={{ whiteSpace: "pre-wrap" }}>{msg.content}</span>
                    )}
                  </div>
                  {msg.confirmAction && i === messages.length - 1 && !busy && (
                    <div className="sec-confirm-actions">
                      <button
                        type="button"
                        className="sec-confirm-accept"
                        onClick={() => handleSend(msg.confirmAction.accept_message)}
                      >
                        Accept
                      </button>
                      <button
                        type="button"
                        className="sec-confirm-decline"
                        onClick={() => handleSend(msg.confirmAction.decline_message)}
                      >
                        Decline
                      </button>
                    </div>
                  )}
                  {msg.studentChoices && i === messages.length - 1 && !busy && (
                    <StudentCandidateList
                      candidates={msg.studentChoices}
                      onPick={(candidate) => handleSend(`Show me ${candidate.name}'s record (${candidate.student_id}).`)}
                    />
                  )}
                  {msg.studentCard && (
                    <StudentCardMessage student={msg.studentCard} session={session} />
                  )}
                  {msg.role === "user" && msg.failed && (
                    <div className="ai-message-retry">
                      <AlertTriangle size={13} strokeWidth={2} />
                      <span>Not sent</span>
                      <button
                        type="button"
                        className="ai-message-retry-btn"
                        onClick={() => retryMessage(msg)}
                        disabled={busy}
                      >
                        <RotateCcw size={12} strokeWidth={2} /> Retry
                      </button>
                    </div>
                  )}
                  {msg.thinking && (
                    <span className="sec-thinking-label">
                      {busySeconds < 5
                        ? "Thinking…"
                        : busySeconds < 20
                        ? `Working on it… (${busySeconds}s)`
                        : `Almost there… (${busySeconds}s)`}
                    </span>
                  )}
                </div>
                {msg.role === "user" && (
                  <div className="ai-assistant-avatar ai-assistant-avatar-user">{userInitial}</div>
                )}
              </div>
            ))}
            {error && <div className="ai-chat-error">{error}</div>}
          </div>
        )}
      </div>

      <div className="ai-assistant-input-area">
        {usageKnown && remainingSeconds <= 300 && (
          <div className="ai-chat-limit-warn">
            {remainingSeconds > 0
              ? `${formatAiTimeRemaining(remainingSeconds)} of AI time left this cycle`
              : `No AI time left${usage?.cycle_resets_at ? ` — resets at ${formatAiResetTime(usage.cycle_resets_at)}` : ""}`}
          </div>
        )}
        {attachedImage && (
          <div className="ai-chat-attachment-preview">
            <img src={attachedImage.dataUrl} alt={attachedImage.name} />
            <span className="ai-chat-attachment-name">{attachedImage.name}</span>
            <button type="button" className="ai-chat-attachment-remove" onClick={removeAttachedImage} aria-label="Remove image">×</button>
          </div>
        )}
        {recording && (
          <div className="ai-chat-recording-indicator">
            <span className="ai-chat-recording-dot" /> Recording… tap the mic to stop
          </div>
        )}
        {transcribing && (
          <div className="ai-chat-recording-indicator ai-chat-transcribing">Transcribing…</div>
        )}
        <input
          ref={fileInputRef}
          type="file"
          accept="image/*"
          style={{ display: "none" }}
          onChange={handleFileChange}
        />
        <div className="ai-assistant-input-row">
          <Sparkles size={16} className="ai-assistant-input-icon" />
          <textarea
            ref={textareaRef}
            value={input}
            onChange={handleInputChange}
            onKeyDown={handleKeyDown}
            placeholder="Ask anything…"
            rows={1}
            disabled={busy || (usageKnown && remainingSeconds <= 0)}
          />
          <button
            type="button"
            className="ai-assistant-input-btn"
            title="Attach an image"
            onClick={handleAttachClick}
            disabled={busy || (usageKnown && remainingSeconds <= 0)}
          >
            <Paperclip size={16} />
          </button>
          <button
            type="button"
            className={`ai-assistant-input-btn ${recording ? "is-recording" : ""}`}
            title={recording ? "Stop recording" : "Speak instead of typing"}
            onClick={toggleRecording}
            disabled={(busy && !recording) || transcribing || (usageKnown && remainingSeconds <= 0)}
          >
            <Mic size={16} />
          </button>
          {busy ? (
            <button type="button" className="ai-assistant-send is-stop" onClick={stopResponse} title="Stop response" aria-label="Stop response">
              <svg width="15" height="15" fill="currentColor" viewBox="0 0 24 24">
                <rect x="6" y="6" width="12" height="12" rx="2.5" />
              </svg>
            </button>
          ) : (
            <button
              type="button"
              className="ai-assistant-send"
              onClick={() => handleSend()}
              disabled={(!input.trim() && !attachedImage) || (usageKnown && remainingSeconds <= 0)}
              title="Send"
              aria-label="Send"
            >
              <ArrowUp size={17} />
            </button>
          )}
        </div>
      </div>

      <p className="ai-assistant-footer">
        <Sparkles size={12} /> Powered by SchoolDom AI &middot; Always here to help
      </p>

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
    </section>
  );
}
