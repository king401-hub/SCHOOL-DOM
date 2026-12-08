import { useEffect, useRef, useState } from "react";
import { API_BASE_URL } from "./appConstants";
import {
  formatAiResetTime as formatResetTime,
  formatAiTimeRemaining as formatRemaining,
  getAiTimeGreeting as getTimeGreeting,
  refreshAccessToken,
  renderAiMarkdownLite as renderMarkdownLite,
  StudentCandidateList,
  StudentCardMessage,
} from "./AppShared";

const AI_NAME = "SchoolDom AI";
const HISTORY_KEY = "phoenix_ai_history";
const TASKS_KEY = "phoenix_ai_tasks";
const BRIEFING_SHOWN_KEY = "schooldom_briefing_shown";
const MAX_SAVED_CONVOS = 50;
const MAX_HISTORY_TURNS = 20;

const POS_KEY = "phoenix_ai_pos";

function loadPos() {
  try {
    const raw = localStorage.getItem(POS_KEY);
    if (raw) {
      const p = JSON.parse(raw);
      if (typeof p.right === "number" && typeof p.bottom === "number") return p;
    }
  } catch {}
  return { right: 16, bottom: 16 };
}

const QUICK_PROMPTS = [
  "What can you do?",
  "Help me understand a topic",
  "Write a report template",
  "Explain exam results to parents",
];

const ADMIN_ROLES = new Set([
  "school_admin", "principal", "accountant",
  "school_superadmin", "super_admin",
]);

// Admins get task-oriented prompts - the same SchoolDom AI can execute these
// directly (via /api/secretary/chat/) instead of just explaining them.
const ADMIN_QUICK_PROMPTS = [
  "Add a new student",
  "Mark attendance for a class",
  "Schedule an exam",
  "Send fee reminder to parents",
];

// ── localStorage helpers ──────────────────────────────────────────────────────

function loadHistory() {
  try {
    return JSON.parse(localStorage.getItem(HISTORY_KEY) || "[]");
  } catch {
    return [];
  }
}

function persistHistory(conversations) {
  localStorage.setItem(HISTORY_KEY, JSON.stringify(conversations.slice(0, MAX_SAVED_CONVOS)));
}

function loadTasks() {
  try {
    return JSON.parse(localStorage.getItem(TASKS_KEY) || "[]");
  } catch {
    return [];
  }
}

function persistTasks(tasks) {
  localStorage.setItem(TASKS_KEY, JSON.stringify(tasks));
}

function makeId() {
  return `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`;
}

// ── Streaming helper ──────────────────────────────────────────────────────────

function appendChunk(prev, chunk) {
  if (!prev.length) return prev;
  const next = prev.slice();
  const i = next.length - 1;
  next[i] = { ...next[i], content: next[i].content + chunk };
  return next;
}

// ── Component ─────────────────────────────────────────────────────────────────
//
// One continuous conversation for every role - admins used to see a separate
// "Schooldom Secretary" tab inside this same widget that they had to switch
// into manually to get task execution instead of chat. Now there is a single
// send action: for admins it calls /api/secretary/chat/ (tool-calling,
// non-streaming), for everyone else /api/ai/chat/ (plain chat, streaming).
// Both share one message list, one input, one history panel - the backend
// routing is invisible. The admin-only tool-execution boundary is unchanged
// server-side (ai_secretary/agent.py's role check); isAdmin here is only UX
// routing, never the security boundary.
export default function AiChatWidget({ session, onSignOut }) {
  const isAdmin = ADMIN_ROLES.has(session?.user?.role || "");

  const [open, setOpen] = useState(false);
  const [mode, setMode] = useState("chat"); // "chat" | "history" | "tasks"
  const [conversations, setConversations] = useState([]);
  const [currentId, setCurrentId] = useState(null);
  const [messages, setMessages] = useState([]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [busySeconds, setBusySeconds] = useState(0);
  const [error, setError] = useState(null);
  const [copied, setCopied] = useState(null);
  const [usage, setUsage] = useState(null); // backend-reported AI usage quota - never computed client-side
  const [tasks, setTasks] = useState([]);
  const [taskInput, setTaskInput] = useState("");
  const [taskFilter, setTaskFilter] = useState("all");
  const [pos, setPos] = useState(loadPos);
  const [isDragging, setIsDragging] = useState(false);
  const dragRef = useRef(null);
  const [attachedImage, setAttachedImage] = useState(null); // { dataUrl, name } | null
  const [recording, setRecording] = useState(false);
  const [transcribing, setTranscribing] = useState(false);

  const listRef = useRef(null);
  const textareaRef = useRef(null);
  const taskInputRef = useRef(null);
  const abortRef = useRef(null);
  const busyTimerRef = useRef(null);
  const fileInputRef = useRef(null);
  const mediaRecorderRef = useRef(null);
  const audioChunksRef = useRef([]);

  useEffect(() => {
    setConversations(loadHistory());
    refreshUsage();
    setCurrentId(makeId());
    setTasks(loadTasks());
  }, []);

  // ── AI usage quota (backend-controlled - this widget only displays it) ──────

  async function refreshUsage() {
    try {
      const headers = {};
      if (session?.access) headers.Authorization = `Bearer ${session.access}`;
      const endpoint = isAdmin ? "/api/secretary/status/" : "/api/ai/status/";
      const res = await fetch(`${API_BASE_URL}${endpoint}`, { headers });
      if (!res.ok) return;
      const data = await res.json();
      if (data?.usage) setUsage(data.usage);
    } catch {
      // A failed poll just leaves the last-known usage displayed - not worth surfacing as an error.
    }
  }

  useEffect(() => {
    if (!listRef.current) return;
    listRef.current.scrollTop = listRef.current.scrollHeight;
  }, [messages, open]);

  useEffect(() => {
    if (!open) return;
    if (mode === "chat") window.requestAnimationFrame(() => textareaRef.current?.focus());
    if (mode === "tasks") window.requestAnimationFrame(() => taskInputRef.current?.focus());
    maybeShowBriefing();
  }, [open, mode]);

  // ── Admin login briefing (deterministic, zero AI cost - see
  // ai_secretary.tools.get_daily_briefing) - shown once per browser session
  // the first time an admin opens the panel with no conversation yet. ───────

  async function maybeShowBriefing() {
    if (!isAdmin || messages.length > 0) return;
    try {
      if (sessionStorage.getItem(BRIEFING_SHOWN_KEY) === "1") return;
    } catch {}
    try {
      const headers = {};
      if (session?.access) headers.Authorization = `Bearer ${session.access}`;
      const res = await fetch(`${API_BASE_URL}/api/secretary/briefing/`, { headers });
      if (!res.ok) return;
      const data = await res.json();

      const sections = [];
      sections.push(
        data.yesterday_count > 0
          ? `💰 **Yesterday's collections**\n- ₦${data.yesterday_total.toLocaleString()} collected across ${data.yesterday_count} payment${data.yesterday_count !== 1 ? "s" : ""}`
          : "💰 **Yesterday's collections**\n- No payments received yesterday"
      );
      sections.push(
        data.defaulters.length > 0
          ? `⚠️ **Fee defaulters** (top ${data.defaulters.length})\n${data.defaulters.map((d) => `- ${d.name} — ₦${d.outstanding.toLocaleString()}`).join("\n")}\n- Total outstanding: ₦${data.total_outstanding.toLocaleString()}`
          : "✅ **Fee defaulters**\n- No outstanding fees right now"
      );
      const greetingName = session?.user?.first_name ? `, ${session.user.first_name}` : "";
      const content = `${getTimeGreeting()}${greetingName}! Here's your briefing:\n\n${sections.join("\n\n")}\n\nWant me to send a fee reminder, or dig into a specific class?`;

      setMessages([{ id: makeId(), role: "assistant", content }]);
      try { sessionStorage.setItem(BRIEFING_SHOWN_KEY, "1"); } catch {}
    } catch {
      // Silent - the normal welcome screen is a fine fallback if this fails.
    }
  }

  function handleInputChange(e) {
    setInput(e.target.value);
    const ta = textareaRef.current;
    if (ta) {
      ta.style.height = "auto";
      ta.style.height = Math.min(ta.scrollHeight, 100) + "px";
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

  function saveConversation(msgs, id) {
    if (!msgs.length) return;
    const title = msgs.find((m) => m.role === "user")?.content?.slice(0, 60) || "Chat";
    setConversations((prev) => {
      const updated = [
        { id, title, messages: msgs, createdAt: Date.now() },
        ...prev.filter((c) => c.id !== id),
      ];
      persistHistory(updated);
      return updated;
    });
  }

  function startNewChat() {
    setCurrentId(makeId());
    setMessages([]);
    setInput("");
    setError(null);
    setMode("chat");
    if (textareaRef.current) textareaRef.current.style.height = "auto";
  }

  function loadConversation(conv) {
    setCurrentId(conv.id);
    setMessages(conv.messages);
    setInput("");
    setError(null);
    setMode("chat");
  }

  function deleteConversation(id, e) {
    e.stopPropagation();
    setConversations((prev) => {
      const updated = prev.filter((c) => c.id !== id);
      persistHistory(updated);
      return updated;
    });
    if (id === currentId) startNewChat();
  }

  async function copyMessage(content, index) {
    try {
      await navigator.clipboard.writeText(content);
      setCopied(index);
      setTimeout(() => setCopied(null), 1500);
    } catch {}
  }

  // ── Task manager ──────────────────────────────────────────────────────────────

  function addTask() {
    const text = taskInput.trim();
    if (!text) return;
    const task = { id: makeId(), text, done: false, createdAt: Date.now() };
    setTasks((prev) => {
      const updated = [task, ...prev];
      persistTasks(updated);
      return updated;
    });
    setTaskInput("");
    taskInputRef.current?.focus();
  }

  function toggleTask(id) {
    setTasks((prev) => {
      const updated = prev.map((t) => (t.id === id ? { ...t, done: !t.done } : t));
      persistTasks(updated);
      return updated;
    });
  }

  function deleteTask(id) {
    setTasks((prev) => {
      const updated = prev.filter((t) => t.id !== id);
      persistTasks(updated);
      return updated;
    });
  }

  function clearDoneTasks() {
    setTasks((prev) => {
      const updated = prev.filter((t) => !t.done);
      persistTasks(updated);
      return updated;
    });
  }

  // ── Admin turn (tool-calling, non-streaming) ────────────────────────────────

  function buildHistoryForApi(msgs) {
    return msgs
      .filter((m) => m.role === "user" || m.role === "assistant")
      .slice(-MAX_HISTORY_TURNS * 2)
      .map(({ role, content }) => ({ role, content }));
  }

  async function sendAdminTurn(text, savedId, priorMessages, image, retried = false) {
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
        return sendAdminTurn(text, savedId, priorMessages, image, true);
      }

      if (res.status === 401) {
        // Still 401 after a refresh - see the matching comment in
        // AiAssistantScreen.jsx's sendTurn. No retry can ever succeed here,
        // so treat it as the admin's session being over rather than
        // leaving a raw backend error on screen.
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

      if (assistantMsg.route && typeof window !== "undefined") {
        const normalizedRoute = assistantMsg.route.startsWith("/") ? assistantMsg.route : `/${assistantMsg.route}`;
        try {
          window.dispatchEvent(new CustomEvent("schooldom:assistant-navigate", { detail: { route: normalizedRoute } }));
        } catch (err) {
          console.warn("Assistant navigation dispatch failed", err);
        }
      }

      setMessages((prev) => {
        const updated = [...prev.filter((m) => !m.thinking), assistantMsg];
        saveConversation(updated, savedId);
        return updated;
      });
    } catch (err) {
      if (err?.authExpired) {
        onSignOut?.();
        return;
      }
      setMessages((prev) => prev.filter((m) => !m.thinking));
      if (err?.name !== "AbortError") {
        setError(err.message || "Something went wrong.");
      }
    }
  }

  // ── SchoolDom AI turn (plain chat, streaming) ───────────────────────────────

  async function streamChat(history, retried = false) {
    const headers = { "Content-Type": "application/json" };
    if (session?.access) headers.Authorization = `Bearer ${session.access}`;

    let response;
    try {
      response = await fetch(`${API_BASE_URL}/api/ai/chat/`, {
        method: "POST",
        headers,
        signal: abortRef.current?.signal,
        body: JSON.stringify({
          messages: history.map(({ role, content, image }) =>
            image ? { role, content, images: [image] } : { role, content }
          ),
        }),
      });
    } catch (err) {
      if (err?.name === "AbortError") throw err;
      throw new Error("Network error. Check your connection.");
    }

    if (response.status === 401 && !retried) {
      await refreshAccessToken(session);
      return streamChat(history, true);
    }

    if (!response.ok) {
      const data = await response.json().catch(() => null);
      if (data?.usage) setUsage(data.usage);
      throw new Error(data?.detail || "SchoolDom AI could not respond.");
    }

    const reader = response.body?.getReader();
    if (!reader) {
      const text = await response.text();
      setMessages((prev) => appendChunk(prev, text));
      return;
    }

    const decoder = new TextDecoder();
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      const chunk = decoder.decode(value, { stream: true });
      if (chunk) setMessages((prev) => appendChunk(prev, chunk));
    }
  }

  // ── Unified send ─────────────────────────────────────────────────────────────

  async function handleSend(quickText) {
    const trimmed = (quickText ?? input).trim();
    const image = quickText ? null : attachedImage?.dataUrl || null;
    if ((!trimmed && !image) || busy) return;

    const priorMessages = messages;
    const userMsg = { id: makeId(), role: "user", content: trimmed, image };
    setInput("");
    setAttachedImage(null);
    if (textareaRef.current) textareaRef.current.style.height = "auto";
    setError(null);
    setBusy(true);
    abortRef.current = new AbortController();
    const savedId = currentId;

    if (isAdmin) {
      const thinkingMsg = { id: makeId(), role: "assistant", content: "", thinking: true };
      setMessages((prev) => [...prev, userMsg, thinkingMsg]);
      setBusySeconds(0);
      busyTimerRef.current = setInterval(() => setBusySeconds((s) => s + 1), 1000);
      try {
        await sendAdminTurn(trimmed, savedId, priorMessages, image);
      } finally {
        setBusy(false);
        setBusySeconds(0);
        clearInterval(busyTimerRef.current);
        abortRef.current = null;
        refreshUsage();
      }
      return;
    }

    const history = [...priorMessages, userMsg];
    setMessages([...history, { id: makeId(), role: "assistant", content: "" }]);
    try {
      await streamChat(history);
      setMessages((prev) => {
        saveConversation(prev, savedId);
        return prev;
      });
    } catch (err) {
      if (err?.name === "AbortError") {
        // User stopped the response — keep whatever was already written.
        setMessages((prev) => {
          const last = prev[prev.length - 1];
          const kept = last && last.role === "assistant" && !last.content ? prev.slice(0, -1) : prev;
          if (kept.length) saveConversation(kept, savedId);
          return kept;
        });
      } else {
        setMessages((prev) => prev.slice(0, -1));
        setError(err.message || "Something went wrong.");
      }
    } finally {
      setBusy(false);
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

  function handleTaskKeyDown(e) {
    if (e.key === "Enter") {
      e.preventDefault();
      addTask();
    }
  }

  // ── Drag-to-move ─────────────────────────────────────────────────────────────

  function handleTogglePointerDown(e) {
    if (e.button !== 0) return;
    e.preventDefault();
    e.currentTarget.setPointerCapture(e.pointerId);
    dragRef.current = {
      startX: e.clientX,
      startY: e.clientY,
      originRight: pos.right,
      originBottom: pos.bottom,
      moved: false,
    };
    setIsDragging(true);
  }

  function handleTogglePointerMove(e) {
    if (!dragRef.current) return;
    const dx = e.clientX - dragRef.current.startX;
    const dy = e.clientY - dragRef.current.startY;
    if (Math.abs(dx) > 4 || Math.abs(dy) > 4) dragRef.current.moved = true;
    if (dragRef.current.moved) {
      setPos({
        right: Math.max(0, Math.min(dragRef.current.originRight - dx, window.innerWidth - 70)),
        bottom: Math.max(0, Math.min(dragRef.current.originBottom - dy, window.innerHeight - 70)),
      });
    }
  }

  function handleTogglePointerUp() {
    if (!dragRef.current) return;
    const wasDragged = dragRef.current.moved;
    dragRef.current = null;
    setIsDragging(false);
    if (!wasDragged) {
      setOpen((v) => !v);
    } else {
      setPos((p) => {
        try { localStorage.setItem(POS_KEY, JSON.stringify(p)); } catch {}
        return p;
      });
    }
  }

  if (!session) return null;

  const remainingSeconds = usage?.remaining_seconds;
  const usageKnown = typeof remainingSeconds === "number";
  const userInitial = (session?.user?.first_name?.[0] || "U").toUpperCase();
  const canSend = (input.trim() || attachedImage) && !busy && (!usageKnown || remainingSeconds > 0);

  const activeTasks = tasks.filter((t) => !t.done);
  const doneTasks = tasks.filter((t) => t.done);
  const filteredTasks = tasks.filter((t) => {
    if (taskFilter === "active") return !t.done;
    if (taskFilter === "done") return t.done;
    return true;
  });

  const historyActive = mode === "history";

  // If the toggle button has been dragged too close to the top for the panel to fit
  // above it, open the panel downward instead so it stays fully on-screen. The button
  // itself always stays exactly where it was dragged - only the panel's anchor flips.
  const PANEL_HEIGHT_ESTIMATE = typeof window !== "undefined" ? Math.min(580, window.innerHeight - 112) : 580;
  const TOGGLE_SIZE = 54;
  const SHELL_GAP = 12;
  const spaceAbove = typeof window !== "undefined" ? window.innerHeight - pos.bottom - TOGGLE_SIZE : Infinity;
  const openBelow = open && spaceAbove < PANEL_HEIGHT_ESTIMATE + SHELL_GAP;

  return (
    <div className="ai-chat-shell" style={{ right: pos.right, bottom: pos.bottom }}>
      {open && (
        <div className={`ai-chat-panel${openBelow ? " ai-chat-panel--below" : ""}`} role="dialog" aria-label="SchoolDom AI">

          {/* Header */}
          <header className="ai-chat-header">
            <div className="ai-chat-header-left">
              <div className="ai-chat-logo">
                <img className="ai-header-logo-img" src="/phoenix-ai.png" alt="SchoolDom AI" />
              </div>
              <div>
                <strong>{AI_NAME}</strong>
                <span className="ai-chat-subtitle">
                  {usageKnown
                    ? remainingSeconds > 0
                      ? `${formatRemaining(remainingSeconds)} AI time left · resets ${formatResetTime(usage.cycle_resets_at)}`
                      : `No AI time left · resets ${formatResetTime(usage.cycle_resets_at)}`
                    : "Your personal assistant"}
                </span>
              </div>
            </div>
            <div className="ai-chat-header-actions">
              <button
                type="button"
                className={`ai-chat-icon-btn ${mode === "tasks" ? "active" : ""}`}
                onClick={() => setMode((m) => (m === "tasks" ? "chat" : "tasks"))}
                title="Task manager"
              >
                <svg width="15" height="15" fill="none" stroke="currentColor" strokeWidth="2" viewBox="0 0 24 24">
                  <path d="M9 11l3 3L22 4" />
                  <path d="M21 12v7a2 2 0 01-2 2H5a2 2 0 01-2-2V5a2 2 0 012-2h11" />
                </svg>
              </button>
              <button
                type="button"
                className={`ai-chat-icon-btn ${historyActive ? "active" : ""}`}
                onClick={() => setMode((m) => (m === "history" ? "chat" : "history"))}
                title="Chat history"
              >
                <svg width="15" height="15" fill="none" stroke="currentColor" strokeWidth="2" viewBox="0 0 24 24">
                  <circle cx="12" cy="12" r="10" />
                  <polyline points="12 6 12 12 16 14" />
                </svg>
              </button>
              <button
                type="button"
                className="ai-chat-icon-btn"
                onClick={startNewChat}
                title="New chat"
              >
                <svg width="15" height="15" fill="none" stroke="currentColor" strokeWidth="2.5" viewBox="0 0 24 24">
                  <line x1="12" y1="5" x2="12" y2="19" />
                  <line x1="5" y1="12" x2="19" y2="12" />
                </svg>
              </button>
              <button
                type="button"
                className="ai-chat-close"
                onClick={() => setOpen(false)}
                aria-label="Close"
              >
                <svg width="15" height="15" fill="none" stroke="currentColor" strokeWidth="2.5" viewBox="0 0 24 24">
                  <line x1="18" y1="6" x2="6" y2="18" />
                  <line x1="6" y1="6" x2="18" y2="18" />
                </svg>
              </button>
            </div>
          </header>

          {/* ── History panel ──────────────────────────────────────────────── */}
          {mode === "history" ? (
            <div className="ai-chat-history">
              <div className="ai-chat-history-head">
                <span>Recent chats</span>
                <span className="ai-chat-history-date">
                  {new Date().toLocaleDateString("en-US", { month: "short", day: "numeric" })}
                </span>
              </div>
              {conversations.length === 0 ? (
                <p className="ai-chat-history-empty">No previous chats yet.</p>
              ) : (
                <ul className="ai-chat-history-list">
                  {conversations.map((c) => (
                    <li
                      key={c.id}
                      className={`ai-chat-history-item ${c.id === currentId ? "active" : ""}`}
                      onClick={() => loadConversation(c)}
                    >
                      <div className="ai-chat-history-item-title">{c.title || "Chat"}</div>
                      <div className="ai-chat-history-item-meta">
                        {new Date(c.createdAt).toLocaleDateString("en-US", { month: "short", day: "numeric" })}
                        {" · "}{c.messages.length} msgs
                      </div>
                      <button
                        type="button"
                        className="ai-chat-history-delete"
                        onClick={(e) => deleteConversation(c.id, e)}
                        title="Delete"
                      >×</button>
                    </li>
                  ))}
                </ul>
              )}
            </div>

          /* ── Task Manager ─────────────────────────────────────────────── */
          ) : mode === "tasks" ? (
            <div className="ai-task-panel">
              <div className="ai-task-add-row">
                <input
                  ref={taskInputRef}
                  type="text"
                  className="ai-task-input"
                  placeholder="Add a new task…"
                  value={taskInput}
                  onChange={(e) => setTaskInput(e.target.value)}
                  onKeyDown={handleTaskKeyDown}
                />
                <button
                  type="button"
                  className="ai-task-add-btn"
                  onClick={addTask}
                  disabled={!taskInput.trim()}
                >
                  <svg width="16" height="16" fill="none" stroke="currentColor" strokeWidth="2.5" viewBox="0 0 24 24">
                    <line x1="12" y1="5" x2="12" y2="19" />
                    <line x1="5" y1="12" x2="19" y2="12" />
                  </svg>
                </button>
              </div>

              <div className="ai-task-filters">
                {[
                  { key: "all", label: `All (${tasks.length})` },
                  { key: "active", label: `Active (${activeTasks.length})` },
                  { key: "done", label: `Done (${doneTasks.length})` },
                ].map(({ key, label }) => (
                  <button
                    key={key}
                    type="button"
                    className={`ai-task-filter-btn ${taskFilter === key ? "active" : ""}`}
                    onClick={() => setTaskFilter(key)}
                  >
                    {label}
                  </button>
                ))}
                {doneTasks.length > 0 && (
                  <button type="button" className="ai-task-clear-btn" onClick={clearDoneTasks}>
                    Clear done
                  </button>
                )}
              </div>

              <div className="ai-task-list-wrap">
                {filteredTasks.length === 0 ? (
                  <div className="ai-task-empty">
                    {taskFilter === "done"
                      ? "No completed tasks yet."
                      : taskFilter === "active"
                      ? "All tasks done! 🎉"
                      : "No tasks yet. Add one above!"}
                  </div>
                ) : (
                  <ul className="ai-task-list">
                    {filteredTasks.map((task) => (
                      <li key={task.id} className={`ai-task-item ${task.done ? "done" : ""}`}>
                        <button
                          type="button"
                          className="ai-task-check"
                          onClick={() => toggleTask(task.id)}
                          title={task.done ? "Mark undone" : "Mark done"}
                        >
                          {task.done && (
                            <svg width="11" height="11" fill="none" stroke="currentColor" strokeWidth="3" viewBox="0 0 24 24">
                              <polyline points="20 6 9 17 4 12" />
                            </svg>
                          )}
                        </button>
                        <span className="ai-task-text">{task.text}</span>
                        <button
                          type="button"
                          className="ai-task-delete"
                          onClick={() => deleteTask(task.id)}
                          title="Delete task"
                        >×</button>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            </div>

          /* ── Chat ─────────────────────────────────────────────────────── */
          ) : (
            <>
              <div className="ai-chat-messages" ref={listRef}>
                {messages.length === 0 && (
                  <div className="ai-chat-welcome">
                    <div className="ai-chat-welcome-icon">AI</div>
                    <h3>{getTimeGreeting()}{session?.user?.first_name ? `, ${session.user.first_name}` : ""}! How can I help you?</h3>
                    <p>
                      {isAdmin
                        ? "Ask me anything, or ask me to do something — add a student, mark attendance, send a reminder."
                        : "Ask me anything about Schooldom or school management."}
                    </p>
                    <div className="ai-chat-quick-prompts">
                      {(isAdmin ? ADMIN_QUICK_PROMPTS : QUICK_PROMPTS).map((q) => (
                        <button
                          key={q}
                          type="button"
                          className="ai-chat-quick-btn"
                          onClick={() => handleSend(q)}
                        >
                          {q}
                        </button>
                      ))}
                    </div>
                  </div>
                )}

                {messages.map((msg, i) => (
                  <div key={msg.id ?? i} className={`ai-chat-message ai-chat-message-${msg.role}`}>
                    {msg.role === "assistant" && (
                      <div className="ai-chat-avatar ai-chat-avatar-ai">AI</div>
                    )}
                    <div className="sec-msg-wrap">
                      <div className="ai-chat-bubble">
                        {msg.role === "user" && msg.image && (
                          <img src={msg.image} alt="Attached" className="ai-chat-message-image" />
                        )}
                        {msg.thinking || (!msg.content && busy && i === messages.length - 1) ? (
                          <span className="ai-typing"><span /><span /><span /></span>
                        ) : msg.role === "assistant" ? (
                          renderMarkdownLite(msg.content)
                        ) : (
                          <span style={{ whiteSpace: "pre-wrap" }}>{msg.content}</span>
                        )}
                        {msg.role === "assistant" && msg.content && !msg.thinking && (
                          <button
                            type="button"
                            className="ai-chat-copy"
                            onClick={() => copyMessage(msg.content, i)}
                            title={copied === i ? "Copied!" : "Copy"}
                          >
                            {copied === i ? "✓" : "⧉"}
                          </button>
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
                      <div className="ai-chat-avatar ai-chat-avatar-user">{userInitial}</div>
                    )}
                  </div>
                ))}

                {error && <div className="ai-chat-error">{error}</div>}
              </div>

              <div className="ai-chat-input-area">
                {usageKnown && remainingSeconds <= 300 && (
                  <div className="ai-chat-limit-warn">
                    {remainingSeconds > 0
                      ? `${formatRemaining(remainingSeconds)} of AI time left this cycle`
                      : `No AI time left${usage?.cycle_resets_at ? ` — resets at ${formatResetTime(usage.cycle_resets_at)}` : ""}`}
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
                <div className="ai-chat-input-row">
                  <button
                    type="button"
                    className="ai-chat-icon-btn ai-chat-attach-btn"
                    onClick={handleAttachClick}
                    disabled={busy || (usageKnown && remainingSeconds <= 0)}
                    title="Attach an image"
                    aria-label="Attach an image"
                  >
                    <svg width="16" height="16" fill="none" stroke="currentColor" strokeWidth="2" viewBox="0 0 24 24">
                      <path d="M21.44 11.05l-9.19 9.19a6 6 0 01-8.49-8.49l9.19-9.19a4 4 0 015.66 5.66l-9.2 9.19a2 2 0 01-2.83-2.83l8.49-8.48" />
                    </svg>
                  </button>
                  <button
                    type="button"
                    className={`ai-chat-icon-btn ai-chat-mic-btn ${recording ? "is-recording" : ""}`}
                    onClick={toggleRecording}
                    disabled={(busy && !recording) || transcribing || (usageKnown && remainingSeconds <= 0)}
                    title={recording ? "Stop recording" : "Speak instead of typing"}
                    aria-label={recording ? "Stop recording" : "Speak instead of typing"}
                  >
                    <svg width="16" height="16" fill="none" stroke="currentColor" strokeWidth="2" viewBox="0 0 24 24">
                      <path d="M12 1a3 3 0 00-3 3v8a3 3 0 006 0V4a3 3 0 00-3-3z" />
                      <path d="M19 10v2a7 7 0 01-14 0v-2M12 19v4M8 23h8" />
                    </svg>
                  </button>
                  <textarea
                    ref={textareaRef}
                    value={input}
                    onChange={handleInputChange}
                    onKeyDown={handleKeyDown}
                    placeholder={isAdmin ? "Ask or tell SchoolDom AI what to do…" : "Ask SchoolDom AI anything…"}
                    rows={1}
                    disabled={busy || (usageKnown && remainingSeconds <= 0)}
                  />
                  {busy ? (
                    <button
                      type="button"
                      className="ai-chat-send ai-chat-stop"
                      onClick={stopResponse}
                      title="Stop response"
                      aria-label="Stop response"
                    >
                      <svg width="15" height="15" fill="currentColor" viewBox="0 0 24 24">
                        <rect x="6" y="6" width="12" height="12" rx="2.5" />
                      </svg>
                    </button>
                  ) : (
                    <button
                      type="button"
                      className="ai-chat-send"
                      onClick={() => handleSend()}
                      disabled={!canSend}
                      title="Send (Enter)"
                    >
                      <svg width="17" height="17" fill="none" stroke="currentColor" strokeWidth="2.2" viewBox="0 0 24 24">
                        <line x1="22" y1="2" x2="11" y2="13" />
                        <polygon points="22 2 15 22 11 13 2 9 22 2" />
                      </svg>
                    </button>
                  )}
                </div>
              </div>
            </>
          )}
        </div>
      )}

      {/* Floating toggle button — drag to reposition */}
      <button
        type="button"
        className={`ai-chat-toggle ${open ? "is-open" : ""} ${isDragging ? "is-dragging" : ""}`}
        onPointerDown={handleTogglePointerDown}
        onPointerMove={handleTogglePointerMove}
        onPointerUp={handleTogglePointerUp}
        onPointerCancel={() => { dragRef.current = null; setIsDragging(false); }}
        aria-label={open ? "Close SchoolDom AI" : "Open SchoolDom AI"}
        title="SchoolDom AI — drag to move"
      >
        {open ? (
          <svg width="20" height="20" fill="none" stroke="currentColor" strokeWidth="2.5" viewBox="0 0 24 24">
            <line x1="18" y1="6" x2="6" y2="18" />
            <line x1="6" y1="6" x2="18" y2="18" />
          </svg>
        ) : (
          <img className="ai-toggle-icon-img" src="/phoenix-ai.png" alt="SchoolDom AI" />
        )}
      </button>
    </div>
  );
}
