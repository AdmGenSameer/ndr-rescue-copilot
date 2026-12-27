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
        <p className="mt-1.5 mb-6 text-[15px] leading-relaxed text-[#5A6577] text-pretty">
          {subtitle}
        </p>

        <form onSubmit={handleSubmit} className="space-y-4">
          <div>
            <label
              htmlFor="ops-token-input"
              className="mb-1.5 block text-[13px] font-medium text-[#14181F]"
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
                className="w-full rounded-md border border-rule-strong bg-white h-11 px-3 text-base sm:text-sm text-[#14181F] placeholder:text-[#5F6B7C] focus:border-[#0F6E6E] focus:bg-white focus:outline-none"
              />
            </div>
          </div>

          {error && (
            <div className="flex items-start gap-2 rounded-md border border-[#FECACA] bg-[#FEF2F2] px-3 py-2 text-xs text-[#B91C1C]">
              <ShieldAlert className="mt-0.5 size-4 shrink-0" />
              <span>{error}</span>
            </div>
          )}

          <div className="flex flex-row-reverse gap-2 pt-1">
            {onCancel && (
              <button
                type="button"
                onClick={onCancel}
                className="h-11 rounded-md border border-rule-strong px-4 text-sm font-medium text-[#5A6577] hover:bg-[#F6F7F8] hover:text-[#14181F]"
              >
                Cancel
              </button>
            )}
            <button
              type="submit"
              disabled={submitting}
              className="inline-flex h-11 flex-1 items-center justify-center rounded-md bg-[#0F6E6E] px-4 text-sm font-medium text-white transition-colors hover:bg-[#0B5656] disabled:cursor-not-allowed disabled:opacity-60"
            >
              {submitting ? "Signing in…" : "Sign in"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
