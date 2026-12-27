import { useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router-dom";
import { ArrowLeft } from "lucide-react";
import { BrandMark } from "./BrandMark";
import { LoginGate } from "./LoginGate";
import {
  ApiError,
  UnauthorizedError,
  listConversations,
  spawnSandboxConversation,
} from "../lib/api";
import { LANGUAGE_LABELS, REASON_CODES, REASON_LABELS, formatLabel } from "../lib/format";

const DEMO_BRANDS = [
  "The Souled Store",
  "boAt",
  "Bombay Shaving Co",
  "Lenskart Lite",
  "Sugar Cosmetics",
  "Snitch",
  "Wakefit",
  "Bewakoof",
  "Plum",
  "Mamaearth",
];

interface ScenarioPreset {
  label: string;
  brandName: string;
  reasonCode: string;
  language: string;
  city: string;
  pincode: string;
  codAmount: string;
}

const SCENARIO_PRESETS: ScenarioPreset[] = [
  {
    label: "Customer was unreachable",
    brandName: "boAt",
    reasonCode: "CUSTOMER_NOT_REACHABLE",
    language: "hinglish",
    city: "Gurugram",
    pincode: "122001",
    codAmount: "1499.00",
  },
  {
    label: "Address couldn't be found",
    brandName: "Wakefit",
    reasonCode: "ADDRESS_ISSUE",
    language: "ta",
    city: "Chennai",
    pincode: "600001",
    codAmount: "2199.00",
  },
  {
    label: "Cash wasn't ready",
    brandName: "The Souled Store",
    reasonCode: "COD_NOT_READY",
    language: "en",
    city: "Bengaluru",
    pincode: "560001",
    codAmount: "999.00",
  },
  {
    label: "Customer wants a later day",
    brandName: "Mamaearth",
    reasonCode: "FUTURE_DELIVERY_REQUESTED",
    language: "hi",
    city: "Jaipur",
    pincode: "302001",
    codAmount: "749.00",
  },
];

const INPUT_CLASS =
  "h-11 w-full rounded-md border border-rule-strong bg-white px-3 text-base text-ink placeholder:text-ink-subtle focus:border-accent focus:outline-none sm:h-10 sm:text-sm";

const LABEL_CLASS = "mb-1.5 block text-[13px] font-medium text-ink";

export function ChatLauncher() {
  const navigate = useNavigate();

  const [brandName, setBrandName] = useState(SCENARIO_PRESETS[0].brandName);
  const [reasonCode, setReasonCode] = useState(SCENARIO_PRESETS[0].reasonCode);
  const [language, setLanguage] = useState(SCENARIO_PRESETS[0].language);
  const [city, setCity] = useState(SCENARIO_PRESETS[0].city);
  const [pincode, setPincode] = useState(SCENARIO_PRESETS[0].pincode);
  const [codAmount, setCodAmount] = useState(SCENARIO_PRESETS[0].codAmount);
  const [spawning, setSpawning] = useState(false);
  const [spawnError, setSpawnError] = useState<string | null>(null);
  const [spawnAuthNeeded, setSpawnAuthNeeded] = useState(false);
  const [existingUuid, setExistingUuid] = useState("");
  const [lookingUpExisting, setLookingUpExisting] = useState(false);
  const [existingError, setExistingError] = useState<string | null>(null);

  const applyPreset = (preset: ScenarioPreset) => {
    setBrandName(preset.brandName);
    setReasonCode(preset.reasonCode);
    setLanguage(preset.language);
    setCity(preset.city);
    setPincode(preset.pincode);
    setCodAmount(preset.codAmount);
    setSpawnError(null);
  };

  const handleSpawnDemo = async () => {
    setSpawning(true);
    setSpawnError(null);
    try {
      const created = await spawnSandboxConversation({
        brand_name: brandName,
        reason_code: reasonCode,
        language,
        city: city.trim() || undefined,
        pincode: pincode.trim() || undefined,
        cod_amount: codAmount.trim() || undefined,
      });
      setSpawnAuthNeeded(false);
      navigate(`/chat/${created.conversation_id}`);
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        setSpawnAuthNeeded(true);
      } else if (err instanceof ApiError) {
        setSpawnError(err.detail);
      } else {
        setSpawnError("Failed to start a sandbox NDR chat.");
      }
    } finally {
      setSpawning(false);
    }
  };

  const handleOpenExisting = async (e: FormEvent) => {
    e.preventDefault();
    const cleaned = existingUuid.trim();
    if (!cleaned || lookingUpExisting) return;
    setExistingError(null);

    const uuidRegex =
      /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
    const urlMatch = cleaned.match(
      /\/chat\/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/i,
    );
    if (urlMatch) {
      navigate(`/chat/${urlMatch[1]}`);
      return;
    }
    if (uuidRegex.test(cleaned)) {
      navigate(`/chat/${cleaned}`);
      return;
    }

    // Resolve AWBs via the authenticated Ops API so unauthenticated chat URLs remain unenumerable.
    setLookingUpExisting(true);
    try {
      const res = await listConversations({
        q: cleaned,
        include_eval: true,
        limit: 10,
      });
      const exact = res.items.find(
        (item) => item.awb.toLowerCase() === cleaned.toLowerCase(),
      );
      const match = exact ?? (res.items.length === 1 ? res.items[0] : undefined);
      if (!match) {
        setExistingError(
          `No conversation matched "${cleaned}". Check the AWB or paste the conversation UUID from Operations.`,
        );
        return;
      }
      navigate(`/chat/${match.id}`);
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        setExistingError(
          "Sign in to Operations to look up by AWB, or paste a full conversation UUID / chat link directly.",
        );
      } else if (err instanceof ApiError) {
        setExistingError(err.detail);
      } else {
        setExistingError("Unable to look up that conversation.");
      }
    } finally {
      setLookingUpExisting(false);
    }
  };

  return (
    <div className="min-h-dvh bg-white text-ink">
      <header className="border-b border-rule">
        <div className="mx-auto flex h-14 max-w-2xl items-center justify-between px-4 sm:px-6">
          <div className="flex items-center gap-2.5">
            <BrandMark className="size-7 text-accent" />
            <span className="text-[15px] font-semibold">Dellivery</span>
          </div>
          <Link
            to="/"
            className="inline-flex min-h-10 items-center gap-1.5 rounded-md px-2 text-sm font-medium text-accent hover:underline"
          >
            <ArrowLeft aria-hidden="true" className="size-4" />
            Operations
          </Link>
        </div>
      </header>

      <main className="mx-auto max-w-2xl px-4 py-8 sm:px-6 sm:py-10">
        <h1 className="text-2xl font-semibold text-balance">Try the customer chat</h1>
        <p className="mt-2 max-w-prose text-[15px] leading-relaxed text-ink-muted text-pretty">
          Create a failed cash-on-delivery order in the TMS sandbox, then answer the agent as
          its customer.
        </p>

        {spawnAuthNeeded ? (
          <LoginGate
            title="Sign in to create a test order"
            subtitle="Creating an order needs the ops token. Customer chat links open without it."
            onCancel={() => setSpawnAuthNeeded(false)}
            onSuccess={() => {
              setSpawnAuthNeeded(false);
              void handleSpawnDemo();
            }}
          />
        ) : (
          <section aria-labelledby="new-chat" className="mt-8">
            <h2 id="new-chat" className="text-base font-semibold">
              What went wrong with the delivery?
            </h2>

            <div className="mt-3 grid grid-cols-1 gap-2 sm:grid-cols-2">
              {SCENARIO_PRESETS.map((preset) => {
                const isSelected =
                  brandName === preset.brandName &&
                  reasonCode === preset.reasonCode &&
                  language === preset.language;
                return (
                  <button
                    key={preset.label}
                    type="button"
                    aria-pressed={isSelected}
                    onClick={() => applyPreset(preset)}
                    className={`rounded-lg border px-4 py-3 text-left ${
                      isSelected
                        ? "border-accent bg-accent-soft ring-1 ring-accent"
                        : "border-rule-strong hover:bg-rail"
                    }`}
                  >
                    <span className="block text-[15px] font-medium">{preset.label}</span>
                    <span className="mt-0.5 block text-[13px] text-ink-muted">
                      {preset.brandName}, in {LANGUAGE_LABELS[preset.language]}
                    </span>
                  </button>
                );
              })}
            </div>

            <details className="mt-3 rounded-lg border border-rule-strong">
              <summary className="cursor-pointer rounded-lg px-4 py-3 text-sm font-medium hover:bg-rail">
                Change the order details
              </summary>
              <div className="grid grid-cols-1 gap-4 border-t border-rule p-4 sm:grid-cols-3">
                <div>
                  <label htmlFor="demo-brand" className={LABEL_CLASS}>
                    Brand
                  </label>
                  <select
                    id="demo-brand"
                    value={brandName}
                    onChange={(e) => setBrandName(e.target.value)}
                    className={INPUT_CLASS}
                  >
                    {DEMO_BRANDS.map((b) => (
                      <option key={b} value={b}>
                        {b}
                      </option>
                    ))}
                  </select>
                </div>

                <div>
                  <label htmlFor="demo-reason" className={LABEL_CLASS}>
                    Delivery issue
                  </label>
                  <select
                    id="demo-reason"
                    value={reasonCode}
                    onChange={(e) => setReasonCode(e.target.value)}
                    className={INPUT_CLASS}
                  >
                    {REASON_CODES.map((rc) => (
                      <option key={rc} value={rc}>
                        {formatLabel(REASON_LABELS, rc)}
                      </option>
                    ))}
                  </select>
                </div>

                <div>
                  <label htmlFor="demo-lang" className={LABEL_CLASS}>
                    Customer language
                  </label>
                  <select
                    id="demo-lang"
                    value={language}
                    onChange={(e) => setLanguage(e.target.value)}
                    className={INPUT_CLASS}
                  >
                    {Object.entries(LANGUAGE_LABELS).map(([code, label]) => (
                      <option key={code} value={code}>
                        {label}
                      </option>
                    ))}
                  </select>
                </div>

                <div>
                  <label htmlFor="demo-city" className={LABEL_CLASS}>
                    City
                  </label>
                  <input
                    id="demo-city"
                    type="text"
                    value={city}
                    onChange={(e) => setCity(e.target.value)}
                    className={INPUT_CLASS}
                  />
                </div>

                <div>
                  <label htmlFor="demo-pincode" className={LABEL_CLASS}>
                    Pincode
                  </label>
                  <input
                    id="demo-pincode"
                    type="text"
                    inputMode="numeric"
                    value={pincode}
                    onChange={(e) => setPincode(e.target.value)}
                    className={`${INPUT_CLASS} tabular-nums`}
                  />
                </div>

                <div>
                  <label htmlFor="demo-cod" className={LABEL_CLASS}>
                    Cash to collect (₹)
                  </label>
                  <input
                    id="demo-cod"
                    type="text"
                    inputMode="decimal"
                    value={codAmount}
                    onChange={(e) => setCodAmount(e.target.value)}
                    className={`${INPUT_CLASS} tabular-nums`}
                  />
                </div>

                <p className="text-[13px] text-ink-muted sm:col-span-3">
                  The sandbox may give the order a different brand.
                </p>
              </div>
            </details>

            {spawnError && (
              <p
                role="alert"
                className="mt-4 rounded-md border border-bad-line bg-bad-soft px-3 py-2 text-sm text-bad-strong"
              >
                {spawnError}
              </p>
            )}

            <button
              type="button"
              disabled={spawning}
              onClick={() => void handleSpawnDemo()}
              className="mt-5 h-11 w-full rounded-md bg-accent px-5 text-[15px] font-medium text-white hover:bg-accent-hover disabled:opacity-60 sm:w-auto"
            >
              {spawning ? "Creating the order…" : "Start chat"}
            </button>
          </section>
        )}

        <form
          onSubmit={(e) => void handleOpenExisting(e)}
          className="mt-10 border-t border-rule pt-8"
        >
          <label htmlFor="existing-chat" className="block text-base font-semibold">
            Open an existing chat
          </label>
          <div className="mt-3 flex flex-col gap-2 sm:flex-row">
            <input
              id="existing-chat"
              type="text"
              value={existingUuid}
              onChange={(e) => {
                setExistingUuid(e.target.value);
                if (existingError) setExistingError(null);
              }}
              placeholder="Chat link, conversation ID or AWB"
              className={`${INPUT_CLASS} sm:flex-1`}
            />
            <button
              type="submit"
              disabled={!existingUuid.trim() || lookingUpExisting}
              className="h-11 shrink-0 rounded-md border border-rule-strong bg-white px-4 text-sm font-medium hover:bg-rail disabled:opacity-50 sm:h-10"
            >
              {lookingUpExisting ? "Opening…" : "Open chat"}
            </button>
          </div>
          {existingError && (
            <p role="alert" className="mt-2 text-sm text-bad">
              {existingError}
            </p>
          )}
        </form>
      </main>
    </div>
  );
}
