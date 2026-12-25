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
  title = "Sign in to operations",
  subtitle = "Enter the configured ops API token to access the queue, brand rules, and evaluation report.",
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
    <div className="flex min-h-[420px] items-center justify-center p-6">
      <div className="w-full max-w-sm rounded-lg border border-[#E5E7EB] bg-white p-6">
        <div className="mb-4 flex items-center gap-3">
          <div className="flex size-9 items-center justify-center rounded-md bg-[#EEF6F6] text-[#0F6E6E]">
            <Lock className="size-4" />
          </div>
          <div>
            <h2 className="text-base font-semibold text-[#14181F] text-balance">{title}</h2>
            <p className="text-xs text-[#5A6577]">HttpOnly cookie session</p>
          </div>
        </div>

        <p className="mb-5 text-sm leading-relaxed text-[#5A6577] text-pretty">
          {subtitle}
        </p>

        <form onSubmit={handleSubmit} className="space-y-4">
          <div>
            <label
              htmlFor="ops-token-input"
              className="mb-1.5 block text-xs font-medium text-[#14181F]"
            >
              Ops API token
            </label>
            <div className="relative">
              <KeyRound className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-[#7C8798]" />
              <input
                id="ops-token-input"
                type="password"
                autoFocus
                autoComplete="current-password"
                value={token}
                onChange={(e) => setToken(e.target.value)}
                placeholder="Paste OPS_API_TOKEN"
                className="w-full rounded-md border border-[#E5E7EB] bg-[#F6F7F8] py-2 pl-9 pr-3 text-sm text-[#14181F] placeholder:text-[#7C8798] focus:border-[#0F6E6E] focus:bg-white focus:outline-none"
              />
            </div>
          </div>

          {error && (
            <div className="flex items-start gap-2 rounded-md border border-[#FECACA] bg-[#FEF2F2] px-3 py-2 text-xs text-[#B91C1C]">
              <ShieldAlert className="mt-0.5 size-4 shrink-0" />
              <span>{error}</span>
            </div>
          )}

          <div className="flex items-center justify-end gap-2 pt-1">
            {onCancel && (
              <button
                type="button"
                onClick={onCancel}
                className="rounded-md border border-[#E5E7EB] px-3 py-2 text-sm font-medium text-[#5A6577] hover:bg-[#F6F7F8] hover:text-[#14181F]"
              >
                Cancel
              </button>
            )}
            <button
              type="submit"
              disabled={submitting}
              className="inline-flex items-center justify-center rounded-md bg-[#0F6E6E] px-4 py-2 text-sm font-medium text-white transition-colors hover:bg-[#0B5656] disabled:cursor-not-allowed disabled:opacity-60"
            >
              {submitting ? "Signing in…" : "Sign in"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
