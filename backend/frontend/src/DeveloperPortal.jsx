import { useCallback, useEffect, useRef, useState } from "react";
import { API_BASE_URL, DEV_PORTAL_SESSION_KEY } from "./appConstants";
import { copyToClipboard, formatApiError } from "./AppShared";

// Entirely separate from the main app's JWT session (schooldom.session) -
// a DeveloperAccount isn't a users.User, and the two must never collide in
// the same browser (e.g. a school admin signed into the regular dashboard
// who also opens /developer). Deliberately does not use AppShared's
// requestJson/postJson: those are wired to the main session (Authorization:
// Bearer session.access, forceSignOutExpired on 401) and a 401 here must
// never sign the main app out.

function readDevSession() {
  try {
    return JSON.parse(window.localStorage.getItem(DEV_PORTAL_SESSION_KEY) || "null");
  } catch {
    window.localStorage.removeItem(DEV_PORTAL_SESSION_KEY);
    return null;
  }
}

function writeDevSession(devSession) {
  if (!devSession) {
    window.localStorage.removeItem(DEV_PORTAL_SESSION_KEY);
    return;
  }
  window.localStorage.setItem(DEV_PORTAL_SESSION_KEY, JSON.stringify(devSession));
}

async function devRequest(method, endpoint, body, token) {
  const headers = {};
  if (token) headers.Authorization = `Bearer ${token}`;
  if (body !== undefined && body !== null) headers["Content-Type"] = "application/json";

  let response;
  try {
    response = await fetch(`${API_BASE_URL}/api/dev-portal${endpoint}`, {
      method,
      headers,
      body: body !== undefined && body !== null ? JSON.stringify(body) : undefined,
    });
  } catch {
    throw new Error("Network error. Please check your connection.");
  }

  const data = await response.json().catch(() => null);
  if (!response.ok) {
    throw new Error(formatApiError(data, `Request failed (${response.status}).`));
  }
  return data ?? {};
}

function Spinner({ size = 14 }) {
  return (
    <span
      className="inline-block animate-spin rounded-full border-2 border-current border-t-transparent align-middle"
      style={{ width: size, height: size }}
      aria-hidden="true"
    />
  );
}

function DevCard({ children, className = "" }) {
  return <div className={`bg-white rounded-xl border border-slate-200 shadow-sm p-6 ${className}`}>{children}</div>;
}

function DevShell({ title, subtitle, onNavigate, children }) {
  return (
    <div className="min-h-screen bg-slate-50 flex items-center justify-center px-4 py-12">
      <div className="w-full max-w-md">
        <div className="text-center mb-8">
          <div className="text-2xl font-bold text-slate-900">SchoolGate Developer Portal</div>
          {title ? <h1 className="text-xl font-semibold text-slate-900 mt-4">{title}</h1> : null}
          {subtitle ? <p className="text-sm text-slate-500 mt-1">{subtitle}</p> : null}
        </div>
        {children}
        {onNavigate ? (
          <p className="text-center mt-6">
            <button
              type="button"
              className="text-xs text-slate-400 hover:text-slate-600 hover:underline"
              onClick={() => onNavigate("/developer/docs")}
            >
              Read the API documentation
            </button>
          </p>
        ) : null}
      </div>
    </div>
  );
}

function FieldInput({ label, className = "", ...props }) {
  return (
    <label className={`block text-sm font-medium text-slate-700 mb-4 ${className}`}>
      {label}
      <input
        {...props}
        className="mt-1 block w-full rounded-lg border border-slate-300 px-3 py-2 text-sm text-slate-900 focus:outline-none focus:ring-2 focus:ring-blue-500 focus:border-blue-500"
      />
    </label>
  );
}

function PrimaryButton({ children, loading, className = "", disabled, ...props }) {
  return (
    <button
      {...props}
      disabled={loading || disabled}
      className={`inline-flex items-center justify-center gap-2 rounded-lg bg-blue-600 text-white text-sm font-semibold px-5 py-2.5 hover:bg-blue-700 transition-colors disabled:opacity-60 disabled:cursor-not-allowed ${className}`}
    >
      {loading ? <Spinner size={14} /> : null}
      {children}
    </button>
  );
}

function CopyableSecret({ value, note }) {
  const [copied, setCopied] = useState(false);
  return (
    <div>
      {note ? <p className="text-sm text-amber-800 font-semibold mb-2">{note}</p> : null}
      <div className="flex items-center gap-2">
        <code className="flex-1 block bg-white rounded-lg px-3 py-2 text-xs text-slate-800 break-all border border-amber-200">
          {value}
        </code>
        <button
          type="button"
          onClick={async () => {
            await copyToClipboard(value);
            setCopied(true);
            window.setTimeout(() => setCopied(false), 2000);
          }}
          className="shrink-0 rounded-lg border border-amber-300 bg-white px-3 py-2 text-xs font-semibold text-amber-800 hover:bg-amber-100"
        >
          {copied ? "Copied" : "Copy"}
        </button>
      </div>
    </div>
  );
}

function DevSignUp({ onNavigate, onAuthenticated }) {
  const [form, setForm] = useState({ school_name: "", email: "", password: "", contact_name: "" });
  const [error, setError] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [issuedKey, setIssuedKey] = useState(null);

  const update = (field) => (event) => setForm((prev) => ({ ...prev, [field]: event.target.value }));

  const handleSubmit = async (event) => {
    event.preventDefault();
    setError("");
    setSubmitting(true);
    try {
      const data = await devRequest("POST", "/signup/", form);
      writeDevSession({ session_token: data.session_token, account: data.account });
      setIssuedKey(data.api_key);
    } catch (err) {
      setError(err.message || "Could not create your developer account.");
    } finally {
      setSubmitting(false);
    }
  };

  if (issuedKey) {
    return (
      <DevShell title="Your account is ready" subtitle="Here is your first API key." onNavigate={onNavigate}>
        <DevCard>
          <CopyableSecret
            value={issuedKey.token}
            note="Copy this key now — for your security, we will never show the full value again."
          />
          <PrimaryButton type="button" className="w-full mt-6" onClick={() => onAuthenticated()}>
            Continue to dashboard
          </PrimaryButton>
        </DevCard>
      </DevShell>
    );
  }

  return (
    <DevShell
      title="Create your developer account"
      subtitle="One account per school — manage your SchoolGate device integration."
      onNavigate={onNavigate}
    >
      <DevCard>
        <form onSubmit={handleSubmit}>
          <FieldInput label="School name" required value={form.school_name} onChange={update("school_name")} />
          <FieldInput label="Email" type="email" required value={form.email} onChange={update("email")} />
          <FieldInput
            label="Password"
            type="password"
            required
            minLength={8}
            value={form.password}
            onChange={update("password")}
          />
          <FieldInput label="Contact name (optional)" value={form.contact_name} onChange={update("contact_name")} />
          {error ? <p className="text-sm text-red-600 mb-4">{error}</p> : null}
          <PrimaryButton type="submit" loading={submitting} className="w-full">
            {submitting ? "Creating account..." : "Create account"}
          </PrimaryButton>
        </form>
        <p className="text-sm text-slate-500 text-center mt-6">
          Already have an account?{" "}
          <button
            type="button"
            className="text-blue-600 font-semibold hover:underline"
            onClick={() => onNavigate("/developer/signin")}
          >
            Sign in
          </button>
        </p>
      </DevCard>
    </DevShell>
  );
}

function DevSignIn({ onNavigate, onAuthenticated }) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [submitting, setSubmitting] = useState(false);

  const handleSubmit = async (event) => {
    event.preventDefault();
    setError("");
    setSubmitting(true);
    try {
      const data = await devRequest("POST", "/signin/", { email, password });
      writeDevSession({ session_token: data.session_token, account: data.account });
      onAuthenticated();
    } catch (err) {
      setError(err.message || "Incorrect email or password.");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <DevShell title="Sign in" subtitle="Access your SchoolGate developer dashboard." onNavigate={onNavigate}>
      <DevCard>
        <form onSubmit={handleSubmit}>
          <FieldInput label="Email" type="email" required value={email} onChange={(e) => setEmail(e.target.value)} />
          <FieldInput
            label="Password"
            type="password"
            required
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
          {error ? <p className="text-sm text-red-600 mb-4">{error}</p> : null}
          <PrimaryButton type="submit" loading={submitting} className="w-full">
            {submitting ? "Signing in..." : "Sign in"}
          </PrimaryButton>
        </form>
        <div className="flex items-center justify-between text-sm mt-6">
          <button
            type="button"
            className="text-blue-600 font-semibold hover:underline"
            onClick={() => onNavigate("/developer")}
          >
            Create an account
          </button>
          <button
            type="button"
            className="text-slate-500 hover:underline"
            onClick={() => onNavigate("/developer/forgot-password")}
          >
            Forgot password?
          </button>
        </div>
      </DevCard>
    </DevShell>
  );
}

function DevForgotPassword({ onNavigate }) {
  const [step, setStep] = useState("request");
  const [email, setEmail] = useState("");
  const [challenge, setChallenge] = useState("");
  const [code, setCode] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [error, setError] = useState("");
  const [submitting, setSubmitting] = useState(false);

  const handleRequest = async (event) => {
    event.preventDefault();
    setError("");
    setSubmitting(true);
    try {
      const data = await devRequest("POST", "/password-reset/request/", { email });
      setChallenge(data.challenge || "");
      setStep("confirm");
    } catch (err) {
      setError(err.message || "Could not send a reset code.");
    } finally {
      setSubmitting(false);
    }
  };

  const handleConfirm = async (event) => {
    event.preventDefault();
    setError("");
    if (newPassword !== confirmPassword) {
      setError("Passwords do not match.");
      return;
    }
    setSubmitting(true);
    try {
      await devRequest("POST", "/password-reset/confirm/", {
        email,
        challenge,
        code,
        new_password: newPassword,
      });
      onNavigate("/developer/signin");
    } catch (err) {
      setError(err.message || "Could not reset your password.");
    } finally {
      setSubmitting(false);
    }
  };

  if (step === "confirm") {
    return (
      <DevShell title="Enter the code we sent you" subtitle={`Check ${email} for a 6-digit code.`} onNavigate={onNavigate}>
        <DevCard>
          <form onSubmit={handleConfirm}>
            <FieldInput label="6-digit code" required value={code} onChange={(e) => setCode(e.target.value)} />
            <FieldInput
              label="New password"
              type="password"
              required
              minLength={8}
              value={newPassword}
              onChange={(e) => setNewPassword(e.target.value)}
            />
            <FieldInput
              label="Confirm new password"
              type="password"
              required
              minLength={8}
              value={confirmPassword}
              onChange={(e) => setConfirmPassword(e.target.value)}
            />
            {error ? <p className="text-sm text-red-600 mb-4">{error}</p> : null}
            <PrimaryButton type="submit" loading={submitting} className="w-full">
              {submitting ? "Resetting..." : "Reset password"}
            </PrimaryButton>
          </form>
        </DevCard>
      </DevShell>
    );
  }

  return (
    <DevShell title="Forgot your password?" subtitle="We'll email you a 6-digit code." onNavigate={onNavigate}>
      <DevCard>
        <form onSubmit={handleRequest}>
          <FieldInput label="Email" type="email" required value={email} onChange={(e) => setEmail(e.target.value)} />
          {error ? <p className="text-sm text-red-600 mb-4">{error}</p> : null}
          <PrimaryButton type="submit" loading={submitting} className="w-full">
            {submitting ? "Sending..." : "Send reset code"}
          </PrimaryButton>
        </form>
        <p className="text-sm text-slate-500 text-center mt-6">
          <button
            type="button"
            className="text-blue-600 font-semibold hover:underline"
            onClick={() => onNavigate("/developer/signin")}
          >
            Back to sign in
          </button>
        </p>
      </DevCard>
    </DevShell>
  );
}

function DevSidebarLayout({ account, active, onNavigate, onLogout, onOpenDocs, children }) {
  const navItems = [
    { key: "overview", label: "Dashboard" },
    { key: "api-keys", label: "API Keys" },
    { key: "sms-wallet", label: "SMS Wallet" },
    { key: "docs", label: "API Docs", onClick: onOpenDocs },
  ];
  return (
    <div className="min-h-screen bg-slate-50 flex">
      <aside className="w-60 bg-white border-r border-slate-200 flex flex-col">
        <div className="px-5 py-5 border-b border-slate-200">
          <div className="text-sm font-bold text-slate-900">SchoolGate Developer</div>
          <div className="text-xs text-slate-500 mt-1 truncate">{account?.school_name}</div>
        </div>
        <nav className="flex-1 px-3 py-4 space-y-1">
          {navItems.map((item) => (
            <button
              key={item.key}
              type="button"
              onClick={item.onClick || (() => onNavigate(item.key))}
              className={`w-full text-left px-3 py-2 rounded-lg text-sm font-medium transition-colors ${
                active === item.key ? "bg-blue-50 text-blue-700" : "text-slate-600 hover:bg-slate-50"
              }`}
            >
              {item.label}
            </button>
          ))}
        </nav>
        <div className="px-3 py-4 border-t border-slate-200">
          <button
            type="button"
            onClick={onLogout}
            className="w-full text-left px-3 py-2 rounded-lg text-sm font-medium text-slate-600 hover:bg-slate-50"
          >
            Log out
          </button>
        </div>
      </aside>
      <main className="flex-1 px-6 py-8 md:px-10">{children}</main>
    </div>
  );
}

function DevOverviewPanel({ wallet, loading, error, onNavigate, onOpenDocs }) {
  return (
    <div className="flex flex-col min-h-[70vh]">
      <h1 className="text-2xl font-bold text-slate-900 mb-6">Dashboard</h1>
      <div className="flex-1 flex flex-col items-center justify-center text-center px-4">
        <DevCard className="w-full max-w-sm py-12">
          <div className="text-sm font-semibold uppercase tracking-wide text-slate-500 mb-3">SMS Wallet Balance</div>
          <div className="text-5xl font-bold text-slate-900">
            {loading ? <Spinner size={28} /> : wallet ? wallet.balance : "—"}
          </div>
          {error ? <p className="text-sm text-red-600 mt-3">{error}</p> : null}
        </DevCard>

        <h2 className="text-sm font-semibold text-slate-700 mt-10 mb-4">Quick actions</h2>
        <div className="flex flex-wrap justify-center gap-4">
          <button
            type="button"
            onClick={() => onNavigate("sms-wallet")}
            className="rounded-xl border border-slate-300 bg-white px-6 py-3.5 text-base font-semibold text-slate-700 hover:bg-slate-50 hover:border-slate-400 transition-colors"
          >
            Recharge SMS wallet
          </button>
          <button
            type="button"
            onClick={() => onNavigate("api-keys")}
            className="rounded-xl border border-slate-300 bg-white px-6 py-3.5 text-base font-semibold text-slate-700 hover:bg-slate-50 hover:border-slate-400 transition-colors"
          >
            Manage API keys
          </button>
          <button
            type="button"
            onClick={onOpenDocs}
            className="rounded-xl border border-slate-300 bg-white px-6 py-3.5 text-base font-semibold text-slate-700 hover:bg-slate-50 hover:border-slate-400 transition-colors"
          >
            View API docs
          </button>
        </div>
      </div>
    </div>
  );
}

function DevApiKeysPanel({ token }) {
  const [keys, setKeys] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [label, setLabel] = useState("");
  const [creating, setCreating] = useState(false);
  const [newKey, setNewKey] = useState(null);
  const [confirmRevokeId, setConfirmRevokeId] = useState(null);
  const [revoking, setRevoking] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const data = await devRequest("GET", "/api-keys/", null, token);
      setKeys(data.api_keys || []);
    } catch (err) {
      setError(err.message || "Could not load your API keys.");
    } finally {
      setLoading(false);
    }
  }, [token]);

  useEffect(() => {
    load();
  }, [load]);

  const handleCreate = async (event) => {
    event.preventDefault();
    setCreating(true);
    setError("");
    try {
      const data = await devRequest("POST", "/api-keys/", { label }, token);
      setNewKey(data.api_key);
      setLabel("");
      await load();
    } catch (err) {
      setError(err.message || "Could not create a new API key.");
    } finally {
      setCreating(false);
    }
  };

  const handleRevoke = async (keyId) => {
    setRevoking(true);
    try {
      await devRequest("POST", `/api-keys/${keyId}/revoke/`, {}, token);
      setConfirmRevokeId(null);
      await load();
    } catch (err) {
      setError(err.message || "Could not revoke that API key.");
    } finally {
      setRevoking(false);
    }
  };

  return (
    <div>
      <h1 className="text-2xl font-bold text-slate-900 mb-6">API Keys</h1>

      {newKey ? (
        <DevCard className="mb-6 border-amber-200 bg-amber-50">
          <CopyableSecret
            value={newKey.token}
            note="Copy this key now — you won't be able to see the full value again."
          />
          <button type="button" className="text-xs text-amber-700 underline mt-3" onClick={() => setNewKey(null)}>
            Done
          </button>
        </DevCard>
      ) : null}

      <DevCard className="mb-6">
        <form onSubmit={handleCreate} className="flex flex-col sm:flex-row sm:items-end gap-3">
          <FieldInput
            label="New key label (optional)"
            value={label}
            onChange={(e) => setLabel(e.target.value)}
            placeholder="e.g. Production"
            className="flex-1 mb-0"
          />
          <PrimaryButton type="submit" loading={creating}>
            {creating ? "Creating..." : "Create API key"}
          </PrimaryButton>
        </form>
      </DevCard>

      {error ? <p className="text-sm text-red-600 mb-4">{error}</p> : null}

      <DevCard>
        {loading ? (
          <p className="text-sm text-slate-500 flex items-center gap-2">
            <Spinner size={14} /> Loading your API keys...
          </p>
        ) : !keys?.length ? (
          <p className="text-sm text-slate-500">No API keys yet.</p>
        ) : (
          <table className="w-full text-sm">
            <thead>
              <tr className="text-left text-xs uppercase tracking-wide text-slate-500 border-b border-slate-200">
                <th className="py-2 pr-4">Label</th>
                <th className="py-2 pr-4">Key</th>
                <th className="py-2 pr-4">Created</th>
                <th className="py-2 pr-4">Status</th>
                <th className="py-2" />
              </tr>
            </thead>
            <tbody>
              {keys.map((key) => (
                <tr key={key.id} className="border-b border-slate-100 last:border-0">
                  <td className="py-3 pr-4 text-slate-900">{key.label || "—"}</td>
                  <td className="py-3 pr-4 font-mono text-xs text-slate-500">
                    {key.is_active ? `${key.token.slice(0, 8)}••••••••` : "revoked"}
                  </td>
                  <td className="py-3 pr-4 text-slate-500">
                    {key.created_at ? new Date(key.created_at).toLocaleDateString() : "—"}
                  </td>
                  <td className="py-3 pr-4">
                    <span
                      className={`inline-flex rounded-full px-2 py-0.5 text-xs font-semibold ${
                        key.is_active ? "bg-green-50 text-green-700" : "bg-slate-100 text-slate-500"
                      }`}
                    >
                      {key.is_active ? "Active" : "Revoked"}
                    </span>
                  </td>
                  <td className="py-3 text-right">
                    {key.is_active ? (
                      confirmRevokeId === key.id ? (
                        <span className="inline-flex items-center gap-2">
                          <button
                            type="button"
                            disabled={revoking}
                            onClick={() => handleRevoke(key.id)}
                            className="text-xs font-semibold text-red-600 hover:underline"
                          >
                            {revoking ? "Revoking..." : "Confirm revoke"}
                          </button>
                          <button
                            type="button"
                            onClick={() => setConfirmRevokeId(null)}
                            className="text-xs text-slate-500 hover:underline"
                          >
                            Cancel
                          </button>
                        </span>
                      ) : (
                        <button
                          type="button"
                          onClick={() => setConfirmRevokeId(key.id)}
                          className="text-xs font-semibold text-red-600 hover:underline"
                        >
                          Revoke
                        </button>
                      )
                    ) : null}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </DevCard>
    </div>
  );
}

function DevSmsWalletPanel({ token, wallet, loading, error, onRefresh }) {
  const pricing = wallet?.unit_pricing || { block_size: 100, block_price: "1000.00", minimum_units: 100, currency: "NGN" };
  const blockSize = pricing.block_size || 100;
  const blockPrice = Number(pricing.block_price || 1000);
  const [units, setUnits] = useState(blockSize);
  const [paying, setPaying] = useState(false);
  const [feedback, setFeedback] = useState("");
  const [feedbackError, setFeedbackError] = useState("");
  const paidRef = useRef(false);

  useEffect(() => {
    if (window.PaystackPop || !wallet?.paystack_public_key) return;
    const existing = document.querySelector('script[src*="paystack.co"]');
    if (existing) return;
    const script = document.createElement("script");
    script.src = "https://js.paystack.co/v1/inline.js";
    document.head.appendChild(script);
  }, [wallet?.paystack_public_key]);

  const priceForUnits = (units / blockSize) * blockPrice;

  const adjustUnits = (delta) => setUnits((prev) => Math.max(blockSize, prev + delta));

  const handleRecharge = async () => {
    setFeedback("");
    setFeedbackError("");
    if (!window.PaystackPop) {
      await new Promise((resolve, reject) => {
        const existing = document.querySelector('script[src*="paystack.co"]');
        if (existing) {
          existing.addEventListener("load", resolve, { once: true });
          return;
        }
        const script = document.createElement("script");
        script.src = "https://js.paystack.co/v1/inline.js";
        script.onload = resolve;
        script.onerror = () => reject(new Error("Could not load the payment system. Check your internet connection."));
        document.head.appendChild(script);
      }).catch((err) => setFeedbackError(err.message));
    }
    if (!window.PaystackPop) {
      setFeedbackError((prev) => prev || "Payment system unavailable. Try again.");
      return;
    }
    if (!wallet?.paystack_public_key) {
      setFeedbackError("Payments are not configured for this server yet.");
      return;
    }
    setPaying(true);
    paidRef.current = false;
    try {
      const result = await devRequest("POST", "/sms-wallet/purchase/", { units }, token);
      const verifyPayment = (tx) => {
        paidRef.current = true;
        const ref = tx?.reference || result.reference;
        devRequest("POST", `/sms-wallet/verify/${ref}/`, {}, token)
          .then(() => {
            setFeedback("SMS credits added to your wallet.");
            onRefresh?.();
          })
          .catch((err) => setFeedbackError(err.message || "Payment verification failed. Contact support."));
      };
      const handler = window.PaystackPop.setup({
        key: wallet.paystack_public_key,
        email: "billing@schooldom.academy",
        amount: Math.round(Number(result.amount) * 100),
        ref: result.reference,
        // Paystack inline v1 fires `callback`; keep onSuccess for v2 compatibility.
        callback: verifyPayment,
        onSuccess: verifyPayment,
        onClose: () => {},
        onCancel: () => {},
      });
      handler.openIframe();
    } catch (err) {
      setFeedbackError(err.message || "Could not start the SMS wallet purchase.");
    } finally {
      setPaying(false);
    }
  };

  return (
    <div>
      <h1 className="text-2xl font-bold text-slate-900 mb-6">SMS Wallet</h1>

      <div className="grid grid-cols-1 sm:grid-cols-2 gap-4 mb-8">
        <DevCard>
          <div className="text-xs font-semibold uppercase tracking-wide text-slate-500 mb-2">Balance</div>
          <div className="text-3xl font-bold text-slate-900">
            {loading ? <Spinner size={20} /> : wallet ? wallet.balance : "—"}
          </div>
        </DevCard>
      </div>
      {error ? <p className="text-sm text-red-600 mb-4">{error}</p> : null}

      <DevCard>
        <h2 className="text-sm font-semibold text-slate-700 mb-4">Recharge SMS wallet</h2>
        <div className="flex items-center gap-3 mb-4">
          <button
            type="button"
            onClick={() => adjustUnits(-blockSize)}
            className="rounded-lg border border-slate-300 w-9 h-9 text-slate-600 hover:bg-slate-50"
          >
            -
          </button>
          <div className="text-lg font-semibold text-slate-900 w-24 text-center">{units}</div>
          <button
            type="button"
            onClick={() => adjustUnits(blockSize)}
            className="rounded-lg border border-slate-300 w-9 h-9 text-slate-600 hover:bg-slate-50"
          >
            +
          </button>
          <div className="text-sm text-slate-500">
            {pricing.currency} {priceForUnits.toLocaleString()}
          </div>
        </div>
        {feedbackError ? <p className="text-sm text-red-600 mb-4">{feedbackError}</p> : null}
        {feedback ? <p className="text-sm text-green-600 mb-4">{feedback}</p> : null}
        <PrimaryButton type="button" onClick={handleRecharge} loading={paying}>
          {paying ? "Processing..." : `Pay ${pricing.currency} ${priceForUnits.toLocaleString()}`}
        </PrimaryButton>
      </DevCard>
    </div>
  );
}

function DevDashboard({ devSession, onLogout, onAppNavigate }) {
  const [panel, setPanel] = useState("overview");
  const [wallet, setWallet] = useState(null);
  const [walletError, setWalletError] = useState("");
  const [walletLoading, setWalletLoading] = useState(true);

  const token = devSession?.session_token;
  const openDocs = useCallback(() => onAppNavigate("/developer/docs"), [onAppNavigate]);

  const loadWallet = useCallback(async () => {
    setWalletLoading(true);
    setWalletError("");
    try {
      const data = await devRequest("GET", "/sms-wallet/", null, token);
      setWallet(data);
    } catch (err) {
      setWalletError(err.message || "Could not load your SMS wallet.");
    } finally {
      setWalletLoading(false);
    }
  }, [token]);

  useEffect(() => {
    loadWallet();
  }, [loadWallet]);

  return (
    <DevSidebarLayout
      account={devSession?.account}
      active={panel}
      onNavigate={setPanel}
      onLogout={onLogout}
      onOpenDocs={openDocs}
    >
      {panel === "overview" ? (
        <DevOverviewPanel
          wallet={wallet}
          loading={walletLoading}
          error={walletError}
          onNavigate={setPanel}
          onOpenDocs={openDocs}
        />
      ) : null}
      {panel === "api-keys" ? <DevApiKeysPanel token={token} /> : null}
      {panel === "sms-wallet" ? (
        <DevSmsWalletPanel token={token} wallet={wallet} loading={walletLoading} error={walletError} onRefresh={loadWallet} />
      ) : null}
    </DevSidebarLayout>
  );
}

const DOC_BASE_URL = "https://schooldom.academy/api/dev-portal/partner";
const DOC_LANGS = ["cURL", "Python", "Java"];

function CodeTabs({ snippets }) {
  const [lang, setLang] = useState(DOC_LANGS[0]);
  return (
    <div className="rounded-xl overflow-hidden border border-slate-800 my-4">
      <div className="flex bg-slate-800">
        {DOC_LANGS.map((l) => (
          <button
            key={l}
            type="button"
            onClick={() => setLang(l)}
            className={`px-4 py-2 text-xs font-semibold transition-colors ${
              lang === l ? "bg-slate-900 text-white" : "text-slate-400 hover:text-slate-200"
            }`}
          >
            {l}
          </button>
        ))}
      </div>
      <pre className="bg-slate-900 text-slate-100 text-xs leading-relaxed p-4 overflow-x-auto">
        <code>{snippets[lang]}</code>
      </pre>
    </div>
  );
}

function DocSection({ id, title, children }) {
  return (
    <section id={id} className="scroll-mt-20">
      <h2 className="text-xl font-bold text-slate-900 mb-3">{title}</h2>
      <div className="text-sm text-slate-600 leading-relaxed space-y-3">{children}</div>
    </section>
  );
}

function EndpointBadge({ method, path }) {
  const color =
    method === "GET" ? "bg-green-50 text-green-700 border-green-200" : "bg-blue-50 text-blue-700 border-blue-200";
  return (
    <div className="flex items-center gap-2 font-mono text-xs">
      <span className={`px-2 py-1 rounded border font-semibold ${color}`}>{method}</span>
      <span className="text-slate-700">{path}</span>
    </div>
  );
}

const DOC_SECTIONS = [
  { id: "introduction", label: "Introduction" },
  { id: "authentication", label: "Authentication" },
  { id: "device", label: "How the device works" },
  { id: "api-reference", label: "API Reference", heading: true },
  { id: "register-device", label: "Register a device" },
  { id: "device-status", label: "Device status" },
  { id: "push-person", label: "Push a student or staff member" },
  { id: "remove-person", label: "Remove a person" },
  { id: "attendance", label: "Attendance feed" },
];

function scrollToDocSection(id) {
  document.getElementById(id)?.scrollIntoView({ behavior: "smooth", block: "start" });
}

function DevDocs({ onNavigate, hasSession }) {
  return (
    <div className="min-h-screen bg-white flex flex-col md:flex-row">
      <div className="md:hidden sticky top-0 z-10 bg-white border-b border-slate-200 overflow-x-auto whitespace-nowrap px-4 py-2 flex gap-2">
        {DOC_SECTIONS.filter((s) => !s.heading).map((s) => (
          <button
            key={s.id}
            type="button"
            onClick={() => scrollToDocSection(s.id)}
            className="shrink-0 text-xs font-medium text-slate-600 px-3 py-1.5 rounded-full bg-slate-100"
          >
            {s.label}
          </button>
        ))}
      </div>

      <aside className="hidden md:flex w-64 shrink-0 border-r border-slate-200 bg-slate-50 flex-col sticky top-0 h-screen">
        <div className="px-5 py-5 border-b border-slate-200">
          <div className="text-sm font-bold text-slate-900">SchoolGate API Docs</div>
        </div>
        <nav className="flex-1 px-3 py-4 space-y-1 overflow-y-auto">
          {DOC_SECTIONS.map((s) =>
            s.heading ? (
              <div key={s.id} className="px-3 pt-5 pb-1 text-xs font-semibold uppercase tracking-wide text-slate-400">
                {s.label}
              </div>
            ) : (
              <button
                key={s.id}
                type="button"
                onClick={() => scrollToDocSection(s.id)}
                className="w-full text-left px-3 py-2 rounded-lg text-sm font-medium text-slate-600 hover:bg-slate-100 hover:text-slate-900"
              >
                {s.label}
              </button>
            )
          )}
        </nav>
        <div className="px-3 py-4 border-t border-slate-200">
          {hasSession ? (
            <button
              type="button"
              onClick={() => onNavigate("/developer/dashboard")}
              className="w-full text-left px-3 py-2 rounded-lg text-sm font-semibold text-blue-600 hover:bg-blue-50"
            >
              Back to dashboard
            </button>
          ) : (
            <div className="space-y-1">
              <button
                type="button"
                onClick={() => onNavigate("/developer/signin")}
                className="w-full text-left px-3 py-2 rounded-lg text-sm font-medium text-slate-600 hover:bg-slate-100"
              >
                Sign in
              </button>
              <button
                type="button"
                onClick={() => onNavigate("/developer")}
                className="w-full text-left px-3 py-2 rounded-lg text-sm font-semibold text-blue-600 hover:bg-blue-50"
              >
                Create account
              </button>
            </div>
          )}
        </div>
      </aside>

      <main className="flex-1 overflow-y-auto">
        <div className="max-w-3xl mx-auto px-6 py-10 space-y-14">
          <DocSection id="introduction" title="Introduction">
            <p>
              The SchoolGate Developer API lets your own platform connect one school's SchoolGate attendance
              terminal to your own backend. With a single API key you can register the device, push your own
              students and staff onto it, and pull attendance events back into your platform — the school keeps
              using your platform for everything else; SchoolGate is just the attendance hardware underneath,
              the same way Paystack sits underneath a checkout page without replacing it.
            </p>
            <p>Every API key belongs to exactly one school. A key issued to one school can never see or touch another school's device, students, staff, or attendance records.</p>
          </DocSection>

          <DocSection id="authentication" title="Authentication">
            <p>Every endpoint below requires your API key as a bearer token:</p>
            <CodeTabs
              snippets={{
                cURL: `curl ${DOC_BASE_URL}/device/FK-0001/ \\\n  -H "Authorization: Bearer YOUR_API_KEY"`,
                Python: `import requests\n\nheaders = {"Authorization": "Bearer YOUR_API_KEY"}\nresponse = requests.get(\n    "${DOC_BASE_URL}/device/FK-0001/",\n    headers=headers,\n)\nprint(response.json())`,
                Java: `import java.net.URI;\nimport java.net.http.HttpClient;\nimport java.net.http.HttpRequest;\nimport java.net.http.HttpResponse;\n\nHttpClient client = HttpClient.newHttpClient();\nHttpRequest request = HttpRequest.newBuilder()\n    .uri(URI.create("${DOC_BASE_URL}/device/FK-0001/"))\n    .header("Authorization", "Bearer YOUR_API_KEY")\n    .GET()\n    .build();\n\nHttpResponse<String> response = client.send(request, HttpResponse.BodyHandlers.ofString());\nSystem.out.println(response.body());`,
              }}
            />
            <p>
              Find your key, create a new one, or revoke one from <strong>API Keys</strong> in your dashboard.
              A revoked key stops working on its next request — there's no grace period, so rotate a key by
              creating the new one first and only revoking the old one once your platform has switched over.
            </p>
          </DocSection>

          <DocSection id="device" title="How the device works">
            <p>
              A SchoolGate terminal is a small face-recognition box installed at a school's gate or entrance.
              The flow looks like this:
            </p>
            <ol className="list-decimal list-inside space-y-1">
              <li>You register the device once, using the device ID printed on the unit itself.</li>
              <li>
                You push each student or staff member you want recognized. SchoolDom creates (or reuses) their
                record and enrolls their face on every active device the school owns.
              </li>
              <li>
                When someone is recognized at the terminal, it's timestamped as a clock-in or clock-out and, if
                the school has SMS credit, a notification goes out to the student's guardian.
              </li>
              <li>Your platform polls the attendance feed to pull those events into your own system — there's no webhook to configure.</li>
            </ol>
          </DocSection>

          <DocSection id="api-reference" title="API Reference">
            <p>
              Base URL: <code className="bg-slate-100 px-1.5 py-0.5 rounded text-xs">{DOC_BASE_URL}</code>
            </p>
          </DocSection>

          <DocSection id="register-device" title="Register a device">
            <EndpointBadge method="POST" path="/devices/register/" />
            <p><code className="bg-slate-100 px-1 rounded">device_id</code> is required — it's printed on the terminal. <code className="bg-slate-100 px-1 rounded">label</code> is an optional name for your own reference (e.g. "Front Gate").</p>
            <CodeTabs
              snippets={{
                cURL: `curl -X POST ${DOC_BASE_URL}/devices/register/ \\\n  -H "Authorization: Bearer YOUR_API_KEY" \\\n  -H "Content-Type: application/json" \\\n  -d '{"device_id": "FK-0001", "label": "Front Gate"}'`,
                Python: `response = requests.post(\n    "${DOC_BASE_URL}/devices/register/",\n    headers=headers,\n    json={"device_id": "FK-0001", "label": "Front Gate"},\n)\nprint(response.json())`,
                Java: `String body = "{\\"device_id\\": \\"FK-0001\\", \\"label\\": \\"Front Gate\\"}";\nHttpRequest request = HttpRequest.newBuilder()\n    .uri(URI.create("${DOC_BASE_URL}/devices/register/"))\n    .header("Authorization", "Bearer YOUR_API_KEY")\n    .header("Content-Type", "application/json")\n    .POST(HttpRequest.BodyPublishers.ofString(body))\n    .build();\n\nHttpResponse<String> response = client.send(request, HttpResponse.BodyHandlers.ofString());`,
              }}
            />
            <p className="font-semibold text-slate-700">Response — 201 Created</p>
            <CodeTabs
              snippets={{
                cURL: `{\n  "success": true,\n  "device": {\n    "device_id": "FK-0001",\n    "label": "Front Gate",\n    "protocol": "fk",\n    "device_type": "terminal",\n    "firmware_version": null,\n    "is_active": true,\n    "is_online": false,\n    "last_seen_at": null\n  }\n}`,
                Python: `{\n  "success": True,\n  "device": {\n    "device_id": "FK-0001",\n    "label": "Front Gate",\n    "protocol": "fk",\n    "device_type": "terminal",\n    "firmware_version": None,\n    "is_active": True,\n    "is_online": False,\n    "last_seen_at": None\n  }\n}`,
                Java: `{\n  "success": true,\n  "device": {\n    "device_id": "FK-0001",\n    "label": "Front Gate",\n    "protocol": "fk",\n    "device_type": "terminal",\n    "firmware_version": null,\n    "is_active": true,\n    "is_online": false,\n    "last_seen_at": null\n  }\n}`,
              }}
            />
          </DocSection>

          <DocSection id="device-status" title="Device status">
            <EndpointBadge method="GET" path="/device/&lt;device_id&gt;/" />
            <p>Returns whether the device is online (reported in in the last 2 minutes) and the school it's assigned to.</p>
            <CodeTabs
              snippets={{
                cURL: `curl ${DOC_BASE_URL}/device/FK-0001/ \\\n  -H "Authorization: Bearer YOUR_API_KEY"`,
                Python: `response = requests.get(\n    "${DOC_BASE_URL}/device/FK-0001/",\n    headers=headers,\n)\nprint(response.json())`,
                Java: `HttpRequest request = HttpRequest.newBuilder()\n    .uri(URI.create("${DOC_BASE_URL}/device/FK-0001/"))\n    .header("Authorization", "Bearer YOUR_API_KEY")\n    .GET()\n    .build();\n\nHttpResponse<String> response = client.send(request, HttpResponse.BodyHandlers.ofString());`,
              }}
            />
            <p className="font-semibold text-slate-700">Response — 200 OK</p>
            <CodeTabs
              snippets={{
                cURL: `{\n  "success": true,\n  "device": {\n    "device_id": "FK-0001",\n    "label": "Front Gate",\n    "is_active": true,\n    "is_online": true,\n    "last_seen_at": "2026-12-14T07:50:03Z"\n  },\n  "school": { "id": "a1b2c3d4-...", "name": "Example International School" }\n}`,
                Python: `{\n  "success": True,\n  "device": {\n    "device_id": "FK-0001",\n    "label": "Front Gate",\n    "is_active": True,\n    "is_online": True,\n    "last_seen_at": "2026-12-14T07:50:03Z"\n  },\n  "school": { "id": "a1b2c3d4-...", "name": "Example International School" }\n}`,
                Java: `{\n  "success": true,\n  "device": {\n    "device_id": "FK-0001",\n    "label": "Front Gate",\n    "is_active": true,\n    "is_online": true,\n    "last_seen_at": "2026-12-14T07:50:03Z"\n  },\n  "school": { "id": "a1b2c3d4-...", "name": "Example International School" }\n}`,
              }}
            />
          </DocSection>

          <DocSection id="push-person" title="Push a student or staff member">
            <EndpointBadge method="POST" path="/people/" />
            <p>
              Creates (or updates) the person's record and enrolls them on every active device the school owns.
              This is the call you make whenever someone is added in your own platform — there's no separate
              "sync" step, each push takes effect immediately.
            </p>
            <table className="w-full text-xs border border-slate-200 rounded-lg overflow-hidden">
              <thead className="bg-slate-50">
                <tr className="text-left">
                  <th className="px-3 py-2 font-semibold text-slate-600">Field</th>
                  <th className="px-3 py-2 font-semibold text-slate-600">Required</th>
                  <th className="px-3 py-2 font-semibold text-slate-600">Notes</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                <tr><td className="px-3 py-2 font-mono">person_type</td><td className="px-3 py-2">yes</td><td className="px-3 py-2">"student" or "staff"</td></tr>
                <tr><td className="px-3 py-2 font-mono">email</td><td className="px-3 py-2">yes</td><td className="px-3 py-2">Used to find this person again, including for removal</td></tr>
                <tr><td className="px-3 py-2 font-mono">first_name / last_name</td><td className="px-3 py-2">no</td><td className="px-3 py-2">middle_name is also accepted</td></tr>
                <tr><td className="px-3 py-2 font-mono">guardian_name</td><td className="px-3 py-2">students only</td><td className="px-3 py-2">Ignored for staff</td></tr>
                <tr><td className="px-3 py-2 font-mono">guardian_phone</td><td className="px-3 py-2">students only</td><td className="px-3 py-2">Receives the attendance SMS; doubles as the staff member's own phone when person_type is "staff"</td></tr>
                <tr><td className="px-3 py-2 font-mono">class_name</td><td className="px-3 py-2">no</td><td className="px-3 py-2">Students only; created if it doesn't already exist</td></tr>
              </tbody>
            </table>
            <CodeTabs
              snippets={{
                cURL: `curl -X POST ${DOC_BASE_URL}/people/ \\\n  -H "Authorization: Bearer YOUR_API_KEY" \\\n  -H "Content-Type: application/json" \\\n  -d '{\n    "person_type": "student",\n    "email": "jane.doe@example-school.com",\n    "first_name": "Jane",\n    "last_name": "Doe",\n    "guardian_name": "Mr & Mrs Doe",\n    "guardian_phone": "+2348012345678",\n    "class_name": "Basic 5"\n  }'`,
                Python: `response = requests.post(\n    "${DOC_BASE_URL}/people/",\n    headers=headers,\n    json={\n        "person_type": "student",\n        "email": "jane.doe@example-school.com",\n        "first_name": "Jane",\n        "last_name": "Doe",\n        "guardian_name": "Mr & Mrs Doe",\n        "guardian_phone": "+2348012345678",\n        "class_name": "Basic 5",\n    },\n)\nprint(response.json())`,
                Java: `String body = "{" +\n    "\\"person_type\\": \\"student\\", " +\n    "\\"email\\": \\"jane.doe@example-school.com\\", " +\n    "\\"first_name\\": \\"Jane\\", " +\n    "\\"last_name\\": \\"Doe\\", " +\n    "\\"guardian_name\\": \\"Mr & Mrs Doe\\", " +\n    "\\"guardian_phone\\": \\"+2348012345678\\", " +\n    "\\"class_name\\": \\"Basic 5\\"" +\n    "}";\nHttpRequest request = HttpRequest.newBuilder()\n    .uri(URI.create("${DOC_BASE_URL}/people/"))\n    .header("Authorization", "Bearer YOUR_API_KEY")\n    .header("Content-Type", "application/json")\n    .POST(HttpRequest.BodyPublishers.ofString(body))\n    .build();\n\nHttpResponse<String> response = client.send(request, HttpResponse.BodyHandlers.ofString());`,
              }}
            />
            <p className="font-semibold text-slate-700">Response — 201 Created</p>
            <CodeTabs
              snippets={{
                cURL: `{\n  "success": true,\n  "email": "jane.doe@example-school.com",\n  "name": "Doe Jane",\n  "enrolled_on_devices": 1\n}`,
                Python: `{\n  "success": True,\n  "email": "jane.doe@example-school.com",\n  "name": "Doe Jane",\n  "enrolled_on_devices": 1\n}`,
                Java: `{\n  "success": true,\n  "email": "jane.doe@example-school.com",\n  "name": "Doe Jane",\n  "enrolled_on_devices": 1\n}`,
              }}
            />
          </DocSection>

          <DocSection id="remove-person" title="Remove a person">
            <EndpointBadge method="POST" path="/people/remove/" />
            <p>Unenrolls the person from every active device the school owns. Their SchoolDom record itself isn't deleted.</p>
            <CodeTabs
              snippets={{
                cURL: `curl -X POST ${DOC_BASE_URL}/people/remove/ \\\n  -H "Authorization: Bearer YOUR_API_KEY" \\\n  -H "Content-Type: application/json" \\\n  -d '{"email": "jane.doe@example-school.com"}'`,
                Python: `response = requests.post(\n    "${DOC_BASE_URL}/people/remove/",\n    headers=headers,\n    json={"email": "jane.doe@example-school.com"},\n)\nprint(response.json())`,
                Java: `String body = "{\\"email\\": \\"jane.doe@example-school.com\\"}";\nHttpRequest request = HttpRequest.newBuilder()\n    .uri(URI.create("${DOC_BASE_URL}/people/remove/"))\n    .header("Authorization", "Bearer YOUR_API_KEY")\n    .header("Content-Type", "application/json")\n    .POST(HttpRequest.BodyPublishers.ofString(body))\n    .build();\n\nHttpResponse<String> response = client.send(request, HttpResponse.BodyHandlers.ofString());`,
              }}
            />
            <p>Returns <code className="bg-slate-100 px-1 rounded">{`{"success": true}`}</code>, or a 404 with <code className="bg-slate-100 px-1 rounded">{`{"success": false, "message": "No such person on this school."}`}</code> if that email isn't found.</p>
          </DocSection>

          <DocSection id="attendance" title="Attendance feed">
            <EndpointBadge method="GET" path="/attendance/" />
            <p>Pull attendance events into your own platform by polling this endpoint. Defaults to the last 24 hours, oldest first, capped at 1000 rows per call.</p>
            <table className="w-full text-xs border border-slate-200 rounded-lg overflow-hidden">
              <thead className="bg-slate-50">
                <tr className="text-left">
                  <th className="px-3 py-2 font-semibold text-slate-600">Query param</th>
                  <th className="px-3 py-2 font-semibold text-slate-600">Notes</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                <tr><td className="px-3 py-2 font-mono">since_id</td><td className="px-3 py-2">Preferred for polling — only rows with id greater than this, no timezone ambiguity</td></tr>
                <tr><td className="px-3 py-2 font-mono">since / until</td><td className="px-3 py-2">ISO 8601 datetimes; used only if since_id is omitted</td></tr>
                <tr><td className="px-3 py-2 font-mono">include_rejected</td><td className="px-3 py-2">"true" to also get taps that weren't recorded as a clock event (too_early, too_soon, already_out, wallet_empty, rejected)</td></tr>
                <tr><td className="px-3 py-2 font-mono">device_id</td><td className="px-3 py-2">Limit to one device</td></tr>
              </tbody>
            </table>
            <CodeTabs
              snippets={{
                cURL: `curl "${DOC_BASE_URL}/attendance/?since_id=0" \\\n  -H "Authorization: Bearer YOUR_API_KEY"`,
                Python: `response = requests.get(\n    "${DOC_BASE_URL}/attendance/",\n    headers=headers,\n    params={"since_id": 0},\n)\nprint(response.json())`,
                Java: `HttpRequest request = HttpRequest.newBuilder()\n    .uri(URI.create("${DOC_BASE_URL}/attendance/?since_id=0"))\n    .header("Authorization", "Bearer YOUR_API_KEY")\n    .GET()\n    .build();\n\nHttpResponse<String> response = client.send(request, HttpResponse.BodyHandlers.ofString());`,
              }}
            />
            <p className="font-semibold text-slate-700">Response — 200 OK</p>
            <CodeTabs
              snippets={{
                cURL: `{\n  "success": true,\n  "attendance": [\n    {\n      "id": 4821,\n      "person_type": "student",\n      "name": "Doe Jane",\n      "action": "clock_in",\n      "outcome": "recorded",\n      "occurred_at": "2026-12-14T07:52:11Z",\n      "student_id": "STU-0012",\n      "admission_number": "AD-2024-0012"\n    }\n  ]\n}`,
                Python: `{\n  "success": True,\n  "attendance": [\n    {\n      "id": 4821,\n      "person_type": "student",\n      "name": "Doe Jane",\n      "action": "clock_in",\n      "outcome": "recorded",\n      "occurred_at": "2026-12-14T07:52:11Z",\n      "student_id": "STU-0012",\n      "admission_number": "AD-2024-0012"\n    }\n  ]\n}`,
                Java: `{\n  "success": true,\n  "attendance": [\n    {\n      "id": 4821,\n      "person_type": "student",\n      "name": "Doe Jane",\n      "action": "clock_in",\n      "outcome": "recorded",\n      "occurred_at": "2026-12-14T07:52:11Z",\n      "student_id": "STU-0012",\n      "admission_number": "AD-2024-0012"\n    }\n  ]\n}`,
              }}
            />
            <p><code className="bg-slate-100 px-1 rounded">action</code> is one of clock_in, clock_out, none. <code className="bg-slate-100 px-1 rounded">outcome</code> is recorded, or the reason it wasn't: too_early, too_soon, already_out, wallet_empty, rejected.</p>
          </DocSection>

          <p className="text-xs text-slate-400 pb-10">
            SMS wallet recharge isn't part of this API — it's done from your own dashboard's SMS Wallet page, since it's a payment the school's developer account authorizes directly.
          </p>
        </div>
      </main>
    </div>
  );
}

export default function DeveloperPortal({ currentPath, onNavigate }) {
  const [devSession, setDevSession] = useState(() => readDevSession());

  const handleAuthenticated = useCallback(() => {
    setDevSession(readDevSession());
    onNavigate("/developer/dashboard");
  }, [onNavigate]);

  const handleLogout = useCallback(() => {
    writeDevSession(null);
    setDevSession(null);
    onNavigate("/developer/signin");
  }, [onNavigate]);

  useEffect(() => {
    if (currentPath === "/developer/dashboard" && !devSession) {
      onNavigate("/developer/signin", { replace: true });
    }
  }, [currentPath, devSession, onNavigate]);

  if (currentPath === "/developer/signin") {
    return <DevSignIn onNavigate={onNavigate} onAuthenticated={handleAuthenticated} />;
  }
  if (currentPath === "/developer/forgot-password") {
    return <DevForgotPassword onNavigate={onNavigate} />;
  }
  if (currentPath === "/developer/dashboard") {
    if (!devSession) return null;
    return <DevDashboard devSession={devSession} onLogout={handleLogout} onAppNavigate={onNavigate} />;
  }
  if (currentPath === "/developer/docs") {
    return <DevDocs onNavigate={onNavigate} hasSession={!!devSession} />;
  }
  return <DevSignUp onNavigate={onNavigate} onAuthenticated={handleAuthenticated} />;
}
