import { useCallback, useEffect, useState } from "react";
import { Check, Save } from "lucide-react";
import { LoginGate } from "../components/LoginGate";
import { ApiError, UnauthorizedError, listBrands, updateBrand } from "../lib/api";
import { ACTION_LABELS, LANGUAGE_LABELS } from "../lib/format";
import type { AllowedAction, BrandConfig, LanguageCode } from "../lib/types";

const ALL_ACTIONS: AllowedAction[] = ["reattempt", "address_update", "prepaid", "rto"];
const ALL_LANGUAGES: LanguageCode[] = ["en", "hi", "hinglish", "ta"];

interface BrandDraft {
  tone: string;
  allowed_actions: AllowedAction[];
  languages: LanguageCode[];
  escalation_contact: string;
}

interface BrandConfigPageProps {
  onAuthChanged?: (authenticated: boolean) => void;
}

export function BrandConfigPage({ onAuthChanged }: BrandConfigPageProps) {
  const [authRequired, setAuthRequired] = useState(false);
  const [brands, setBrands] = useState<BrandConfig[]>([]);
  const [drafts, setDrafts] = useState<Record<string, BrandDraft>>({});
  const [loading, setLoading] = useState(true);
  const [savingBrand, setSavingBrand] = useState<string | null>(null);
  const [statusByBrand, setStatusByBrand] = useState<
    Record<string, { ok: boolean; text: string }>
  >({});
  const [loadError, setLoadError] = useState<string | null>(null);

  const fetchBrands = useCallback(async () => {
    setLoading(true);
    setLoadError(null);
    try {
      const data = await listBrands();
      setAuthRequired(false);
      onAuthChanged?.(true);
      setBrands(data);
      const nextDrafts: Record<string, BrandDraft> = {};
      for (const b of data) {
        nextDrafts[b.brand_name] = {
          tone: b.tone,
          allowed_actions: [...b.allowed_actions],
          languages: [...b.languages],
          escalation_contact: b.escalation_contact || "",
        };
      }
      setDrafts(nextDrafts);
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        setAuthRequired(true);
        onAuthChanged?.(false);
      } else {
        setLoadError(err instanceof Error ? err.message : "Failed to load brand rules.");
      }
    } finally {
      setLoading(false);
    }
  }, [onAuthChanged]);

  useEffect(() => {
    void fetchBrands();
  }, [fetchBrands]);

  const toggleAction = (brandName: string, action: AllowedAction) => {
    setDrafts((prev) => {
      const curr = prev[brandName];
      if (!curr) return prev;
      const exists = curr.allowed_actions.includes(action);
      const nextActions = exists
        ? curr.allowed_actions.filter((a) => a !== action)
        : [...curr.allowed_actions, action];
      return {
        ...prev,
        [brandName]: { ...curr, allowed_actions: nextActions },
      };
    });
  };

  const toggleLanguage = (brandName: string, lang: LanguageCode) => {
    setDrafts((prev) => {
      const curr = prev[brandName];
      if (!curr) return prev;
      const exists = curr.languages.includes(lang);
      const nextLangs = exists
        ? curr.languages.filter((l) => l !== lang)
        : [...curr.languages, lang];
      return {
        ...prev,
        [brandName]: { ...curr, languages: nextLangs },
      };
    });
  };

  const handleSave = async (brandName: string) => {
    const draft = drafts[brandName];
    if (!draft) return;

    if (!draft.tone.trim()) {
      setStatusByBrand((prev) => ({
        ...prev,
        [brandName]: { ok: false, text: "Tone cannot be empty." },
      }));
      return;
    }
    if (draft.allowed_actions.length === 0) {
      setStatusByBrand((prev) => ({
        ...prev,
        [brandName]: { ok: false, text: "Select at least one action." },
      }));
      return;
    }
    if (draft.languages.length === 0) {
      setStatusByBrand((prev) => ({
        ...prev,
        [brandName]: { ok: false, text: "Select at least one language." },
      }));
      return;
    }

    setSavingBrand(brandName);
    setStatusByBrand((prev) => {
      const copy = { ...prev };
      delete copy[brandName];
      return copy;
    });

    try {
      const updated = await updateBrand(brandName, {
        tone: draft.tone.trim(),
        allowed_actions: draft.allowed_actions,
        languages: draft.languages,
        escalation_contact: draft.escalation_contact.trim() || null,
      });
      setBrands((prev) =>
        prev.map((b) => (b.brand_name === updated.brand_name ? updated : b)),
      );
      setStatusByBrand((prev) => ({
        ...prev,
        [brandName]: { ok: true, text: "Saved" },
      }));
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        setAuthRequired(true);
        onAuthChanged?.(false);
      } else if (err instanceof ApiError) {
        setStatusByBrand((prev) => ({
          ...prev,
          [brandName]: { ok: false, text: err.detail },
        }));
      } else {
        setStatusByBrand((prev) => ({
          ...prev,
          [brandName]: { ok: false, text: "Save failed." },
        }));
      }
    } finally {
      setSavingBrand(null);
    }
  };

  if (authRequired) {
    return (
      <LoginGate
        onSuccess={() => {
          setAuthRequired(false);
          onAuthChanged?.(true);
          void fetchBrands();
        }}
      />
    );
  }

  return (
    <div className="space-y-6">
      <header className="border-b border-[#E5E7EB] pb-4">
        <h1 className="text-lg font-semibold text-[#14181F] text-balance">
          Brand rules
        </h1>
        <p className="mt-1 text-sm text-[#5A6577] text-pretty">
          Set tone, permitted delivery actions, languages, and escalation contact for
          each brand. Changes apply on the next customer turn.
        </p>
      </header>

      {loadError && (
        <div className="rounded-md border border-[#FECACA] bg-[#FEF2F2] px-4 py-3 text-xs text-[#B91C1C]">
          {loadError}
        </div>
      )}

      {loading ? (
        <div className="space-y-3 py-4">
          {[0, 1, 2].map((n) => (
            <div key={n} className="h-24 animate-pulse rounded-md bg-[#F6F7F8]" />
          ))}
        </div>
      ) : (
        <div className="divide-y divide-[#E5E7EB] border-y border-[#E5E7EB]">
          {brands.map((brand) => {
            const draft = drafts[brand.brand_name];
            const feedback = statusByBrand[brand.brand_name];
            if (!draft) return null;

            return (
              <div key={brand.id} className="py-5">
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <div>
                    <h2 className="text-sm font-semibold text-[#14181F]">
                      {brand.brand_name === "__default__"
                        ? "Default fallback"
                        : brand.brand_name}
                    </h2>
                    <p className="text-xs text-[#7C8798] tabular-nums">
                      Updated{" "}
                      {brand.updated_at
                        ? new Date(brand.updated_at).toLocaleString()
                        : "—"}
                    </p>
                  </div>

                  <div className="flex items-center gap-3">
                    {feedback && (
                      <span
                        className={`inline-flex items-center gap-1 text-xs font-medium ${
                          feedback.ok ? "text-[#15803D]" : "text-[#B91C1C]"
                        }`}
                      >
                        {feedback.ok && <Check className="size-3.5" />}
                        <span>{feedback.text}</span>
                      </span>
                    )}

                    <button
                      type="button"
                      disabled={savingBrand === brand.brand_name}
                      onClick={() => void handleSave(brand.brand_name)}
                      className="inline-flex h-8 items-center gap-1.5 rounded-md bg-[#0F6E6E] px-3 text-xs font-medium text-white hover:bg-[#0B5656] disabled:opacity-50"
                    >
                      <Save className="size-3.5" />
                      <span>
                        {savingBrand === brand.brand_name ? "Saving…" : "Save changes"}
                      </span>
                    </button>
                  </div>
                </div>

                <div className="mt-4 grid grid-cols-1 gap-4 lg:grid-cols-12">
                  <div className="lg:col-span-3">
                    <label className="mb-1 block text-xs font-medium text-[#5A6577]">
                      Tone
                    </label>
                    <input
                      type="text"
                      value={draft.tone}
                      onChange={(e) =>
                        setDrafts((prev) => ({
                          ...prev,
                          [brand.brand_name]: {
                            ...draft,
                            tone: e.target.value,
                          },
                        }))
                      }
                      className="w-full rounded-md border border-[#E5E7EB] bg-[#F6F7F8] px-2.5 py-1.5 text-xs text-[#14181F] focus:border-[#0F6E6E] focus:bg-white focus:outline-none"
                    />
                  </div>

                  <div className="lg:col-span-3">
                    <label className="mb-1 block text-xs font-medium text-[#5A6577]">
                      Escalation contact
                    </label>
                    <input
                      type="text"
                      value={draft.escalation_contact}
                      onChange={(e) =>
                        setDrafts((prev) => ({
                          ...prev,
                          [brand.brand_name]: {
                            ...draft,
                            escalation_contact: e.target.value,
                          },
                        }))
                      }
                      placeholder="ndr-ops@brand.example"
                      className="w-full rounded-md border border-[#E5E7EB] bg-[#F6F7F8] px-2.5 py-1.5 text-xs text-[#14181F] focus:border-[#0F6E6E] focus:bg-white focus:outline-none"
                    />
                  </div>

                  <div className="lg:col-span-3">
                    <span className="mb-1.5 block text-xs font-medium text-[#5A6577]">
                      Allowed actions
                    </span>
                    <div className="flex flex-wrap gap-1.5">
                      {ALL_ACTIONS.map((action) => {
                        const checked = draft.allowed_actions.includes(action);
                        return (
                          <label
                            key={action}
                            className={`inline-flex cursor-pointer items-center rounded-md border px-2 py-1 text-xs font-medium transition-colors ${
                              checked
                                ? "border-[#0F6E6E] bg-[#EEF6F6] text-[#0F6E6E]"
                                : "border-[#E5E7EB] bg-white text-[#5A6577] hover:bg-[#F6F7F8]"
                            }`}
                          >
                            <input
                              type="checkbox"
                              checked={checked}
                              onChange={() => toggleAction(brand.brand_name, action)}
                              className="sr-only"
                            />
                            <span>{ACTION_LABELS[action] || action}</span>
                          </label>
                        );
                      })}
                    </div>
                  </div>

                  <div className="lg:col-span-3">
                    <span className="mb-1.5 block text-xs font-medium text-[#5A6577]">
                      Languages
                    </span>
                    <div className="flex flex-wrap gap-1.5">
                      {ALL_LANGUAGES.map((lang) => {
                        const checked = draft.languages.includes(lang);
                        return (
                          <label
                            key={lang}
                            className={`inline-flex cursor-pointer items-center rounded-md border px-2 py-1 text-xs font-medium transition-colors ${
                              checked
                                ? "border-[#0F6E6E] bg-[#EEF6F6] text-[#0F6E6E]"
                                : "border-[#E5E7EB] bg-white text-[#5A6577] hover:bg-[#F6F7F8]"
                            }`}
                          >
                            <input
                              type="checkbox"
                              checked={checked}
                              onChange={() => toggleLanguage(brand.brand_name, lang)}
                              className="sr-only"
                            />
                            <span>{LANGUAGE_LABELS[lang] || lang}</span>
                          </label>
                        );
                      })}
                    </div>
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
