import { useState, type FormEvent } from "react";
import { ShieldAlert } from "lucide-react";
import { ApiError, opsLogin } from "../lib/api";

interface LoginGateProps {
  onSuccess: () => void;
  title?: string;
  subtitle?: string;
  onCancel?: () => void;
}

export function LoginGate({
  onSuccess,
  title = "Sign in to operations",
  subtitle = "Use the ops token to open the queue, brand rules and evaluation report.",
  onCancel,
}: LoginGateProps) {
  const [token, setToken] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    const cleaned = token.trim();
    if (!cleaned) {
      setError("Enter your ops API token to continue.");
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
        setError(err.detail || "Invalid ops API token.");
      } else {
        setError("Unable to reach authentication service.");
      }
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="flex justify-center px-0 py-8 sm:px-6 sm:pt-[14vh]">
      <div className="w-full max-w-sm">
        <h2 className="text-xl font-semibold text-ink text-balance">{title}</h2>
        <p className="mt-1.5 mb-6 text-[15px] leading-relaxed text-ink-muted text-pretty">
          {subtitle}
        </p>

        <form onSubmit={handleSubmit} className="space-y-4">
          <div>
            <label
              htmlFor="ops-token-input"
              className="mb-1.5 block text-[13px] font-medium text-ink"
            >
              Ops API token
            </label>
            <div>
              <input
                id="ops-token-input"
                type="password"
                autoFocus
                autoComplete="current-password"
                value={token}
                onChange={(e) => setToken(e.target.value)}
                placeholder="Paste OPS_API_TOKEN"
                className="w-full rounded-md border border-rule-strong bg-white h-11 px-3 text-base sm:text-sm text-ink placeholder:text-ink-muted focus:border-accent focus:bg-white focus:outline-none"
              />
            </div>
          </div>

          {error && (
            <div className="flex items-start gap-2 rounded-md border border-bad-line bg-bad-soft px-3 py-2 text-xs text-bad">
              <ShieldAlert className="mt-0.5 size-4 shrink-0" />
              <span>{error}</span>
            </div>
          )}

          <div className="flex flex-row-reverse gap-2 pt-1">
            {onCancel && (
              <button
                type="button"
                onClick={onCancel}
                className="h-11 rounded-md border border-rule-strong px-4 text-sm font-medium text-ink-muted hover:bg-rail hover:text-ink"
              >
                Cancel
              </button>
            )}
            <button
              type="submit"
              disabled={submitting}
              className="inline-flex h-11 flex-1 items-center justify-center rounded-md bg-accent px-4 text-sm font-medium text-white transition-colors hover:bg-accent-hover disabled:cursor-not-allowed disabled:opacity-60"
            >
              {submitting ? "Signing in…" : "Sign in"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
