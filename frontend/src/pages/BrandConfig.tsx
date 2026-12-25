import { useCallback, useEffect, useState } from "react";
import { CheckCircle2, Save, Sliders } from "lucide-react";
import { LoginGate } from "../components/LoginGate";
import { ApiError, UnauthorizedError, listBrands, updateBrand } from "../lib/api";
import { LANGUAGE_LABELS } from "../lib/format";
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
        setLoadError(err instanceof Error ? err.message : "Failed to load brands.");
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
        [brandName]: { ok: false, text: "Select at least one allowed action." },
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
    <div className="space-y-5">
      <div>
        <div className="flex items-center gap-2">
          <Sliders className="h-5 w-5 text-slate-700" />
          <h1 className="text-lg font-bold tracking-tight text-slate-900">
            G2 Brand Policy Configuration
          </h1>
        </div>
        <p className="mt-1 text-xs text-slate-500">
          Configure per-brand tone, permitted NDR write-back actions, supported
          languages, and escalation contact. Changes apply immediately on the next
          turn.
        </p>
      </div>

      {loadError && (
        <div className="rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-xs text-rose-700">
          {loadError}
        </div>
      )}

      {loading ? (
        <div className="rounded-xl border border-[#E9ECEF] bg-white p-8 text-center text-sm text-slate-500">
          Loading brand configurations…
        </div>
      ) : (
        <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
          {brands.map((brand) => {
            const draft = drafts[brand.brand_name];
            const feedback = statusByBrand[brand.brand_name];
            if (!draft) return null;

            return (
              <div
                key={brand.id}
                className="rounded-xl border border-[#E9ECEF] bg-white p-5 shadow-2xs"
              >
                <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 pb-3">
                  <div>
                    <h2 className="text-sm font-bold text-slate-900">
                      {brand.brand_name}
                    </h2>
                    <p className="text-[11px] text-slate-400">
                      Updated{" "}
                      {brand.updated_at
                        ? new Date(brand.updated_at).toLocaleString()
                        : "—"}
                    </p>
                  </div>

                  <div className="flex items-center gap-2">
                    {feedback && (
                      <span
                        className={`inline-flex items-center gap-1 text-xs font-medium ${
                          feedback.ok ? "text-emerald-700" : "text-rose-600"
                        }`}
                      >
                        {feedback.ok && <CheckCircle2 className="h-3.5 w-3.5" />}
                        <span>{feedback.text}</span>
                      </span>
                    )}

                    <button
                      type="button"
                      disabled={savingBrand === brand.brand_name}
                      onClick={() => void handleSave(brand.brand_name)}
                      className="inline-flex items-center gap-1.5 rounded-lg bg-slate-900 px-3 py-1.5 text-xs font-semibold text-white hover:bg-slate-800 disabled:opacity-50"
                    >
                      <Save className="h-3.5 w-3.5" />
                      <span>
                        {savingBrand === brand.brand_name ? "Saving…" : "Save"}
                      </span>
                    </button>
                  </div>
                </div>

                <div className="mt-4 space-y-4">
                  <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                    <div>
                      <label className="mb-1 block text-xs font-medium text-slate-600">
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
                        className="w-full rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1.5 text-xs text-slate-900 focus:border-slate-900 focus:bg-white focus:outline-none"
                      />
                    </div>

                    <div>
                      <label className="mb-1 block text-xs font-medium text-slate-600">
                        Escalation Contact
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
                        className="w-full rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1.5 text-xs text-slate-900 focus:border-slate-900 focus:bg-white focus:outline-none"
                      />
                    </div>
                  </div>

                  <div>
                    <span className="mb-1.5 block text-xs font-medium text-slate-600">
                      Allowed Actions
                    </span>
                    <div className="flex flex-wrap gap-2">
                      {ALL_ACTIONS.map((action) => {
                        const checked = draft.allowed_actions.includes(action);
                        return (
                          <label
                            key={action}
                            className={`inline-flex cursor-pointer items-center gap-1.5 rounded-lg border px-2.5 py-1 text-xs font-medium transition ${
                              checked
                                ? "border-slate-900 bg-slate-900 text-white"
                                : "border-slate-200 bg-slate-50 text-slate-700 hover:bg-slate-100"
                            }`}
                          >
                            <input
                              type="checkbox"
                              checked={checked}
                              onChange={() => toggleAction(brand.brand_name, action)}
                              className="sr-only"
                            />
                            <span>{action}</span>
                          </label>
                        );
                      })}
                    </div>
                  </div>

                  <div>
                    <span className="mb-1.5 block text-xs font-medium text-slate-600">
                      Languages
                    </span>
                    <div className="flex flex-wrap gap-2">
                      {ALL_LANGUAGES.map((lang) => {
                        const checked = draft.languages.includes(lang);
                        return (
                          <label
                            key={lang}
                            className={`inline-flex cursor-pointer items-center gap-1.5 rounded-lg border px-2.5 py-1 text-xs font-medium transition ${
                              checked
                                ? "border-emerald-700 bg-emerald-50 text-emerald-800"
                                : "border-slate-200 bg-slate-50 text-slate-700 hover:bg-slate-100"
                            }`}
                          >
                            <input
                              type="checkbox"
                              checked={checked}
                              onChange={() => toggleLanguage(brand.brand_name, lang)}
                              className="sr-only"
                            />
                            <span>
                              {LANGUAGE_LABELS[lang] || lang} ({lang})
                            </span>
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
