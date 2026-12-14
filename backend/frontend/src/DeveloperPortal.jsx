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

function DevShell({ title, subtitle, children }) {
  return (
    <div className="min-h-screen bg-slate-50 flex items-center justify-center px-4 py-12">
      <div className="w-full max-w-md">
        <div className="text-center mb-8">
          <div className="text-2xl font-bold text-slate-900">SchoolGate Developer Portal</div>
          {title ? <h1 className="text-xl font-semibold text-slate-900 mt-4">{title}</h1> : null}
          {subtitle ? <p className="text-sm text-slate-500 mt-1">{subtitle}</p> : null}
        </div>
        {children}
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
      <DevShell title="Your account is ready" subtitle="Here is your first API key.">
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
    <DevShell title="Sign in" subtitle="Access your SchoolGate developer dashboard.">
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
      <DevShell title="Enter the code we sent you" subtitle={`Check ${email} for a 6-digit code.`}>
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
    <DevShell title="Forgot your password?" subtitle="We'll email you a 6-digit code.">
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

function DevSidebarLayout({ account, active, onNavigate, onLogout, children }) {
  const navItems = [
    { key: "overview", label: "Dashboard" },
    { key: "api-keys", label: "API Keys" },
    { key: "sms-wallet", label: "SMS Wallet" },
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
              onClick={() => onNavigate(item.key)}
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

function DevOverviewPanel({ wallet, loading, error, onNavigate }) {
  return (
    <div>
      <h1 className="text-2xl font-bold text-slate-900 mb-6">Dashboard</h1>
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-4 mb-8">
        <DevCard>
          <div className="text-xs font-semibold uppercase tracking-wide text-slate-500 mb-2">SMS Wallet Balance</div>
          <div className="text-3xl font-bold text-slate-900">
            {loading ? <Spinner size={20} /> : wallet ? wallet.balance : "—"}
          </div>
          {error ? <p className="text-sm text-red-600 mt-2">{error}</p> : null}
        </DevCard>
      </div>
      <h2 className="text-sm font-semibold text-slate-700 mb-3">Quick actions</h2>
      <div className="flex flex-wrap gap-3">
        <button
          type="button"
          onClick={() => onNavigate("sms-wallet")}
          className="rounded-lg border border-slate-300 bg-white px-4 py-2.5 text-sm font-semibold text-slate-700 hover:bg-slate-50"
        >
          Recharge SMS wallet
        </button>
        <button
          type="button"
          onClick={() => onNavigate("api-keys")}
          className="rounded-lg border border-slate-300 bg-white px-4 py-2.5 text-sm font-semibold text-slate-700 hover:bg-slate-50"
        >
          Manage API keys
        </button>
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

function DevDashboard({ devSession, onLogout }) {
  const [panel, setPanel] = useState("overview");
  const [wallet, setWallet] = useState(null);
  const [walletError, setWalletError] = useState("");
  const [walletLoading, setWalletLoading] = useState(true);

  const token = devSession?.session_token;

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
    <DevSidebarLayout account={devSession?.account} active={panel} onNavigate={setPanel} onLogout={onLogout}>
      {panel === "overview" ? (
        <DevOverviewPanel wallet={wallet} loading={walletLoading} error={walletError} onNavigate={setPanel} />
      ) : null}
      {panel === "api-keys" ? <DevApiKeysPanel token={token} /> : null}
      {panel === "sms-wallet" ? (
        <DevSmsWalletPanel token={token} wallet={wallet} loading={walletLoading} error={walletError} onRefresh={loadWallet} />
      ) : null}
    </DevSidebarLayout>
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
    return <DevDashboard devSession={devSession} onLogout={handleLogout} />;
  }
  return <DevSignUp onNavigate={onNavigate} onAuthenticated={handleAuthenticated} />;
}
