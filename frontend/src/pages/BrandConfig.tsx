import { useCallback, useEffect, useState } from "react";
import { Check, ChevronDown } from "lucide-react";
import { LoginGate } from "../components/LoginGate";
import { ApiError, UnauthorizedError, listBrands, updateBrand } from "../lib/api";
import { ACTION_LABELS, LANGUAGE_LABELS, formatLabel, formatTimestamp } from "../lib/format";
import type { AllowedAction, BrandConfig, LanguageCode } from "../lib/types";

const ALL_ACTIONS: AllowedAction[] = ["reattempt", "address_update", "prepaid", "rto"];
const ALL_LANGUAGES: LanguageCode[] = ["en", "hi", "hinglish", "ta"];

interface BrandDraft {
  tone: string;
  allowed_actions: AllowedAction[];
  languages: LanguageCode[];
  escalation_contact: string;
}

const toDraft = (brand: BrandConfig): BrandDraft => ({
  tone: brand.tone,
  allowed_actions: [...brand.allowed_actions],
  languages: [...brand.languages],
  escalation_contact: brand.escalation_contact || "",
});

const sameSet = (a: string[], b: string[]) =>
  a.length === b.length && a.every((item) => b.includes(item));

/** Alphabetical whatever the capitals, with the fallback for all other brands last. */
const byName = (a: BrandConfig, b: BrandConfig) =>
  Number(a.brand_name === "__default__") - Number(b.brand_name === "__default__") ||
  a.brand_name.localeCompare(b.brand_name, "en", { sensitivity: "base" });

function isChanged(brand: BrandConfig, draft: BrandDraft): boolean {
  return (
    draft.tone.trim() !== brand.tone ||
    draft.escalation_contact.trim() !== (brand.escalation_contact || "") ||
    !sameSet(draft.allowed_actions, brand.allowed_actions) ||
    !sameSet(draft.languages, brand.languages)
  );
}

/** "All" when nothing is held back, otherwise what is allowed, in a fixed order. */
function summarize(all: string[], chosen: string[], labels: Record<string, string>): string {
  if (all.every((item) => chosen.includes(item))) return "All";
  return all
    .filter((item) => chosen.includes(item))
    .map((item) => labels[item] ?? item)
    .join(", ");
}

const FIELD_CLASS =
  "h-11 w-full rounded-md border border-rule-strong bg-white px-3 text-base text-ink placeholder:text-ink-subtle focus:border-accent focus:outline-none sm:text-[15px]";
const ROW_GRID =
  "lg:grid-cols-[minmax(0,1.1fr)_minmax(0,1fr)_minmax(0,1.6fr)_minmax(0,1.1fr)_1.25rem]";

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
  const [openBrand, setOpenBrand] = useState<string | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);

  const fetchBrands = useCallback(async () => {
    setLoading(true);
    setLoadError(null);
    try {
      const data = await listBrands();
      setAuthRequired(false);
      onAuthChanged?.(true);
      setBrands([...data].sort(byName));
      const nextDrafts: Record<string, BrandDraft> = {};
      for (const b of data) {
        nextDrafts[b.brand_name] = toDraft(b);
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
      setDrafts((prev) => ({ ...prev, [brandName]: toDraft(updated) }));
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

  const setField = (brandName: string, patch: Partial<BrandDraft>) =>
    setDrafts((prev) => ({ ...prev, [brandName]: { ...prev[brandName], ...patch } }));

  const clearStatus = (brandName: string) =>
    setStatusByBrand((prev) => {
      const { [brandName]: _removed, ...rest } = prev;
      return rest;
    });

  return (
    <div>
      <h1 className="text-2xl font-semibold text-ink">Brand rules</h1>
      <p className="mt-1 max-w-prose text-[15px] text-ink-muted text-pretty">
        What the agent may offer for each brand, and how it speaks. A change applies from the
        customer's next message.
      </p>

      {loadError && (
        <p role="alert" className="mt-5 rounded-md bg-bad-soft px-4 py-3 text-sm text-bad">
          {loadError}
        </p>
      )}

      {loading ? (
        <div className="mt-6 space-y-2">
          {[0, 1, 2, 3].map((n) => (
            <div key={n} className="h-14 animate-pulse rounded-lg bg-rail" />
          ))}
        </div>
      ) : (
        <div className="mt-6">
          <div
            aria-hidden="true"
            className={`hidden gap-4 px-4 pb-2 text-[13px] text-ink-muted lg:grid ${ROW_GRID}`}
          >
            <span>Brand</span>
            <span>Tone</span>
            <span>Allowed actions</span>
            <span>Languages</span>
          </div>

          <ul className="space-y-1.5">
            {brands.map((brand) => {
              const name = brand.brand_name;
              const draft = drafts[name];
              if (!draft) return null;
              const open = openBrand === name;
              const changed = isChanged(brand, draft);
              const saving = savingBrand === name;
              const feedback = statusByBrand[name];
              const panelId = `brand-${brand.id}`;

              return (
                <li key={brand.id} className={`rounded-lg ${open ? "bg-accent-soft" : "bg-rail"}`}>
                  <button
                    type="button"
                    aria-expanded={open}
                    aria-controls={panelId}
                    onClick={() => setOpenBrand(open ? null : name)}
                    className={`grid w-full grid-cols-[minmax(0,1fr)_1.25rem] items-center gap-x-4 gap-y-0.5 rounded-lg px-4 py-3 text-left text-[15px] text-ink hover:bg-accent-soft ${ROW_GRID}`}
                  >
                    <span className="flex flex-wrap items-center gap-2 font-semibold">
                      {name === "__default__" ? "Any other brand" : name}
                      {changed && (
                        <span className="rounded bg-marigold px-1.5 pt-0.5 text-xs font-semibold text-marigold-ink">
                          Not saved
                        </span>
                      )}
                    </span>
                    <span className="col-start-1 text-sm text-ink-muted lg:col-start-auto lg:text-[15px]">
                      {formatLabel({}, brand.tone)}
                    </span>
                    <span className="col-start-1 text-sm text-ink-muted lg:col-start-auto lg:text-[15px]">
                      {summarize(ALL_ACTIONS, brand.allowed_actions, ACTION_LABELS)}
                      <span className="lg:hidden"> actions</span>
                    </span>
                    <span className="col-start-1 text-sm text-ink-muted lg:col-start-auto lg:text-[15px]">
                      {summarize(ALL_LANGUAGES, brand.languages, LANGUAGE_LABELS)}
                      <span className="lg:hidden"> languages</span>
                    </span>
                    <ChevronDown
                      aria-hidden="true"
                      className={`col-start-2 row-start-1 size-5 text-ink-muted transition-transform lg:col-start-auto lg:row-start-auto ${
                        open ? "rotate-180" : ""
                      }`}
                    />
                  </button>

                  {open && (
                    <form
                      id={panelId}
                      onSubmit={(e) => {
                        e.preventDefault();
                        void handleSave(name);
                      }}
                      className="px-4 pt-2 pb-5"
                    >
                      <div className="grid grid-cols-1 gap-x-8 gap-y-5 md:grid-cols-2">
                        <label className="block text-sm font-medium text-ink">
                          Tone
                          <input
                            type="text"
                            value={draft.tone}
                            onChange={(e) => setField(name, { tone: e.target.value })}
                            className={`mt-1.5 font-normal ${FIELD_CLASS}`}
                          />
                        </label>
                        <label className="block text-sm font-medium text-ink">
                          Contact for upset customers
                          <input
                            type="text"
                            value={draft.escalation_contact}
                            onChange={(e) => setField(name, { escalation_contact: e.target.value })}
                            placeholder="ndr-ops@brand.example"
                            className={`mt-1.5 font-normal ${FIELD_CLASS}`}
                          />
                        </label>
                        <fieldset>
                          <legend className="text-sm font-medium text-ink">Allowed actions</legend>
                          <div className="mt-1 grid grid-cols-2">
                            {ALL_ACTIONS.map((action) => (
                              <label
                                key={action}
                                className="flex min-h-10 cursor-pointer items-center gap-2.5 text-[15px] text-ink"
                              >
                                <input
                                  type="checkbox"
                                  checked={draft.allowed_actions.includes(action)}
                                  onChange={() => toggleAction(name, action)}
                                  className="size-[18px] accent-accent"
                                />
                                {ACTION_LABELS[action] || action}
                              </label>
                            ))}
                          </div>
                        </fieldset>
                        <fieldset>
                          <legend className="text-sm font-medium text-ink">Languages</legend>
                          <div className="mt-1 grid grid-cols-2">
                            {ALL_LANGUAGES.map((lang) => (
                              <label
                                key={lang}
                                className="flex min-h-10 cursor-pointer items-center gap-2.5 text-[15px] text-ink"
                              >
                                <input
                                  type="checkbox"
                                  checked={draft.languages.includes(lang)}
                                  onChange={() => toggleLanguage(name, lang)}
                                  className="size-[18px] accent-accent"
                                />
                                {LANGUAGE_LABELS[lang] || lang}
                              </label>
                            ))}
                          </div>
                        </fieldset>
                      </div>

                      <div className="mt-5 flex flex-wrap items-center gap-3">
                        <button
                          type="submit"
                          disabled={!changed || saving}
                          className="h-10 rounded-md bg-accent px-4 text-[15px] font-medium text-white hover:bg-accent-hover disabled:bg-rule disabled:text-ink-muted"
                        >
                          {saving ? "Saving…" : "Save changes"}
                        </button>
                        {changed && (
                          <button
                            type="button"
                            disabled={saving}
                            onClick={() => {
                              setField(name, toDraft(brand));
                              clearStatus(name);
                            }}
                            className="h-10 rounded-md px-3 text-[15px] font-medium text-accent hover:underline disabled:opacity-50"
                          >
                            Undo changes
                          </button>
                        )}
                        {feedback && !(feedback.ok && changed) ? (
                          <p
                            role={feedback.ok ? "status" : "alert"}
                            className={`inline-flex items-center gap-1.5 text-sm font-medium ${
                              feedback.ok ? "text-good" : "text-bad"
                            }`}
                          >
                            {feedback.ok && <Check aria-hidden="true" className="size-4" />}
                            {feedback.text}
                          </p>
                        ) : (
                          !changed && (
                            <p className="text-sm text-ink-muted tabular-nums">
                              Last changed {formatTimestamp(brand.updated_at)}
                            </p>
                          )
                        )}
                      </div>
                    </form>
                  )}
                </li>
              );
            })}
          </ul>
        </div>
      )}
    </div>
  );
}
