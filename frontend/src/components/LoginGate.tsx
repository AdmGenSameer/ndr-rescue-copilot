import { useState, type FormEvent } from "react";
import { KeyRound, Lock, ShieldAlert } from "lucide-react";
import { ApiError, opsLogin } from "../lib/api";

interface LoginGateProps {
  onSuccess: () => void;
  title?: string;
  subtitle?: string;
  onCancel?: () => void;
}

export function LoginGate({
  onSuccess,
  title = "Ops Console Authentication",
  subtitle = "Enter the configured OPS_API_TOKEN to unlock the Operations Console, Brand Config, and Eval Report.",
  onCancel,
}: LoginGateProps) {
  const [token, setToken] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    const cleaned = token.trim();
    if (!cleaned) {
      setError("Please enter your Ops API token.");
      return;
    }
    setSubmitting(true);
    setError(null);
    try {
      await opsLogin(cleaned);
      setToken("");
      onSuccess();
    } catch (err) {
      if (err instanceof ApiError) {
        setError(err.detail || "Invalid Ops API token.");
      } else {
        setError("Unable to reach authentication service.");
      }
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="flex min-h-[420px] items-center justify-center p-6">
      <div className="w-full max-w-md rounded-xl border border-[#E9ECEF] bg-white p-6 shadow-sm">
        <div className="mb-5 flex items-center gap-3">
          <div className="flex h-10 w-10 items-center justify-center rounded-lg bg-slate-900 text-white">
            <Lock className="h-5 w-5" />
          </div>
          <div>
            <h2 className="text-base font-semibold text-slate-900">{title}</h2>
            <p className="text-xs text-slate-500">HttpOnly Cookie Session (`ops_session`)</p>
          </div>
        </div>

        <p className="mb-4 text-sm leading-relaxed text-slate-600">{subtitle}</p>

        <form onSubmit={handleSubmit} className="space-y-4">
          <div>
            <label
              htmlFor="ops-token-input"
              className="mb-1.5 block text-xs font-medium uppercase tracking-wide text-slate-600"
            >
              Ops API Token
            </label>
            <div className="relative">
              <KeyRound className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-400" />
              <input
                id="ops-token-input"
                type="password"
                autoFocus
                autoComplete="current-password"
                value={token}
                onChange={(e) => setToken(e.target.value)}
                placeholder="Paste OPS_API_TOKEN"
                className="w-full rounded-lg border border-slate-200 bg-slate-50 py-2.5 pl-9 pr-3 text-sm text-slate-900 placeholder:text-slate-400 focus:border-slate-900 focus:bg-white focus:outline-none"
              />
            </div>
          </div>

          {error && (
            <div className="flex items-start gap-2 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700">
              <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0" />
              <span>{error}</span>
            </div>
          )}

          <div className="flex items-center justify-end gap-2 pt-1">
            {onCancel && (
              <button
                type="button"
                onClick={onCancel}
                className="rounded-lg border border-slate-200 px-3.5 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50"
              >
                Cancel
              </button>
            )}
            <button
              type="submit"
              disabled={submitting}
              className="inline-flex items-center justify-center rounded-lg bg-slate-900 px-4 py-2 text-sm font-medium text-white transition hover:bg-slate-800 disabled:cursor-not-allowed disabled:opacity-60"
            >
              {submitting ? "Signing in…" : "Unlock Ops Console"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
