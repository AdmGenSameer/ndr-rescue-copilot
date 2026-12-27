import { useState, type ReactNode } from "react";
import {
  BarChart3,
  Inbox,
  LogOut,
  MessageSquare,
  SlidersHorizontal,
} from "lucide-react";
import {
  BrowserRouter,
  NavLink,
  Navigate,
  Route,
  Routes,
} from "react-router-dom";
import { BrandMark } from "./components/BrandMark";
import { opsLogout } from "./lib/api";
import { BrandConfigPage } from "./pages/BrandConfig";
import { CustomerChat } from "./pages/CustomerChat";
import { EvalReportPage } from "./pages/EvalReport";
import { OpsConsole } from "./pages/OpsConsole";

function OpsShell({
  children,
  authenticated,
  onSignedOut,
  fullBleed = false,
}: {
  children: ReactNode;
  authenticated: boolean;
  onSignedOut: () => void;
  fullBleed?: boolean;
}) {
  const [signingOut, setSigningOut] = useState(false);

  const handleLogout = async () => {
    setSigningOut(true);
    try {
      await opsLogout();
      onSignedOut();
      window.location.reload();
    } finally {
      setSigningOut(false);
    }
  };

  const navLinkClass = ({ isActive }: { isActive: boolean }) =>
    `flex flex-col items-center gap-1 rounded-md py-1.5 text-xs whitespace-nowrap font-medium lg:flex-row lg:gap-2.5 lg:px-2.5 lg:py-2 lg:text-sm ${
      isActive
        ? "bg-[#EEF6F6] text-[#0F6E6E]"
        : "text-[#5A6577] hover:bg-[#ECEEF0] hover:text-[#14181F]"
    }`;

  return (
    <div className="min-h-dvh bg-white text-[#14181F] lg:grid lg:grid-cols-[216px_minmax(0,1fr)]">
      <aside className="flex flex-col border-b border-[#E5E7EB] bg-[#F6F7F8] px-3 py-2 lg:sticky lg:top-0 lg:h-dvh lg:border-b-0 lg:border-r lg:py-4">
        <div className="flex items-center justify-between gap-2 px-1.5">
          <div className="flex items-center gap-2.5">
            <BrandMark className="size-7" />
            <div className="leading-tight">
              <div className="text-sm font-semibold text-[#14181F]">Dellivery</div>
              <div className="text-xs text-[#5A6577]">NDR rescue</div>
            </div>
          </div>

          {authenticated && (
            <button
              type="button"
              aria-label="Sign out"
              disabled={signingOut}
              onClick={() => void handleLogout()}
              className="inline-flex items-center gap-1 rounded-md border border-[#E5E7EB] bg-white px-2 py-1 text-xs font-medium text-[#5A6577] hover:text-[#14181F] disabled:opacity-50 lg:hidden"
            >
              <LogOut className="size-3.5" />
              <span>Sign out</span>
            </button>
          )}
        </div>

        <nav
          aria-label="Primary navigation"
          className="mt-2 grid grid-cols-4 gap-1 lg:mt-6 lg:flex lg:flex-1 lg:flex-col"
        >
          <NavLink to="/" end className={navLinkClass}>
            <Inbox className="size-4 shrink-0" />
            <span>Operations</span>
          </NavLink>
          <NavLink to="/brands" className={navLinkClass}>
            <SlidersHorizontal className="size-4 shrink-0" />
            <span>Brand rules</span>
          </NavLink>
          <NavLink to="/eval" className={navLinkClass}>
            <BarChart3 className="size-4 shrink-0" />
            <span>Evaluation</span>
          </NavLink>
          <NavLink to="/chat" className={navLinkClass}>
            <MessageSquare className="size-4 shrink-0" />
            <span>Customer chat</span>
          </NavLink>
        </nav>

        <div className="mt-4 hidden border-t border-[#E5E7EB] pt-3 lg:block">
          <div className="px-2.5 text-xs leading-relaxed text-[#5A6577]">
            Chat text is masked before AI sees it. Call audio goes to Google.
          </div>

          {authenticated && (
            <button
              type="button"
              disabled={signingOut}
              onClick={() => void handleLogout()}
              className="mt-2.5 flex w-full items-center gap-2 rounded-md px-2.5 py-1.5 text-xs font-medium text-[#5A6577] hover:bg-[#ECEEF0] hover:text-[#14181F] disabled:opacity-50"
            >
              <LogOut className="size-3.5" />
              <span>{signingOut ? "Signing out…" : "Sign out"}</span>
            </button>
          )}
        </div>
      </aside>

      <main className={fullBleed ? "min-w-0 lg:h-dvh lg:overflow-hidden" : "min-w-0 px-5 py-6 sm:px-8"}>
        {fullBleed ? children : <div className="mx-auto max-w-[1280px]">{children}</div>}
      </main>
    </div>
  );
}

export function App() {
  const [opsAuthenticated, setOpsAuthenticated] = useState(false);

  return (
    <BrowserRouter>
      <Routes>
        <Route path="/chat" element={<CustomerChat />} />
        <Route path="/chat/:conversationId" element={<CustomerChat />} />

        <Route
          path="/"
          element={
            <OpsShell
              authenticated={opsAuthenticated}
              onSignedOut={() => setOpsAuthenticated(false)}
              fullBleed
            >
              <OpsConsole onAuthChanged={setOpsAuthenticated} />
            </OpsShell>
          }
        />
        <Route
          path="/brands"
          element={
            <OpsShell
              authenticated={opsAuthenticated}
              onSignedOut={() => setOpsAuthenticated(false)}
            >
              <BrandConfigPage onAuthChanged={setOpsAuthenticated} />
            </OpsShell>
          }
        />
        <Route
          path="/eval"
          element={
            <OpsShell
              authenticated={opsAuthenticated}
              onSignedOut={() => setOpsAuthenticated(false)}
            >
              <EvalReportPage onAuthChanged={setOpsAuthenticated} />
            </OpsShell>
          }
        />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </BrowserRouter>
  );
}

export default App;
