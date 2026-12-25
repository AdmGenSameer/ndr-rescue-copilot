import { useState, type ReactNode } from "react";
import {
  BarChart3,
  LayoutDashboard,
  LogOut,
  MessageCircle,
  ShieldCheck,
  Sliders,
} from "lucide-react";
import {
  BrowserRouter,
  NavLink,
  Navigate,
  Route,
  Routes,
} from "react-router-dom";
import { opsLogout } from "./lib/api";
import { BrandConfigPage } from "./pages/BrandConfig";
import { CustomerChat } from "./pages/CustomerChat";
import { EvalReportPage } from "./pages/EvalReport";
import { OpsConsole } from "./pages/OpsConsole";

function OpsShell({
  children,
  authenticated,
  onSignedOut,
}: {
  children: ReactNode;
  authenticated: boolean;
  onSignedOut: () => void;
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
    `flex items-center gap-2.5 rounded-lg px-3 py-2 text-sm font-medium transition ${
      isActive
        ? "bg-slate-900 text-white"
        : "text-slate-600 hover:bg-slate-100 hover:text-slate-900"
    }`;

  return (
    <div className="min-h-screen bg-[#F8F9FA] text-slate-900 lg:grid lg:grid-cols-[240px_1fr]">
      {/* Left Sidebar (dashboard-design pattern) */}
      <aside className="flex flex-col border-b border-[#E9ECEF] bg-white px-4 py-4 lg:sticky lg:top-0 lg:h-screen lg:border-b-0 lg:border-r">
        <div className="flex items-center justify-between lg:block">
          <div className="flex items-center gap-2.5">
            <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-slate-900 font-bold text-white">
              D
            </div>
            <div>
              <div className="text-sm font-bold tracking-tight text-slate-900">
                Dellivery NDR
              </div>
              <div className="text-[11px] font-medium text-slate-500">
                COD Rescue Pilot
              </div>
            </div>
          </div>
        </div>

        <nav
          aria-label="Primary navigation"
          className="mt-4 flex flex-wrap gap-1.5 lg:mt-6 lg:flex-1 lg:flex-col"
        >
          <NavLink to="/" end className={navLinkClass}>
            <LayoutDashboard className="h-4 w-4" />
            <span>Ops Console</span>
          </NavLink>
          <NavLink to="/brands" className={navLinkClass}>
            <Sliders className="h-4 w-4" />
            <span>Brand Config</span>
          </NavLink>
          <NavLink to="/eval" className={navLinkClass}>
            <BarChart3 className="h-4 w-4" />
            <span>Eval & Cost</span>
          </NavLink>
          <NavLink to="/chat" className={navLinkClass}>
            <MessageCircle className="h-4 w-4" />
            <span>WhatsApp Demo</span>
          </NavLink>
        </nav>

        <div className="mt-4 hidden space-y-3 border-t border-slate-100 pt-4 lg:block">
          <div className="flex items-center gap-2 rounded-lg bg-emerald-50 px-2.5 py-2 text-[11px] font-medium text-emerald-800">
            <ShieldCheck className="h-4 w-4 shrink-0 text-emerald-600" />
            <span>Option A Zero-PII Guard Active</span>
          </div>

          {authenticated && (
            <button
              type="button"
              disabled={signingOut}
              onClick={() => void handleLogout()}
              className="flex w-full items-center justify-center gap-2 rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-semibold text-slate-700 hover:bg-slate-50 disabled:opacity-50"
            >
              <LogOut className="h-3.5 w-3.5" />
              <span>{signingOut ? "Signing out…" : "Sign Out"}</span>
            </button>
          )}
        </div>
      </aside>

      {/* Main Content */}
      <div className="min-w-0">
        {authenticated && (
          <div className="flex items-center justify-end border-b border-[#E9ECEF] bg-white px-4 py-2 lg:hidden">
            <button
              type="button"
              disabled={signingOut}
              onClick={() => void handleLogout()}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 px-2.5 py-1 text-xs font-medium text-slate-700"
            >
              <LogOut className="h-3.5 w-3.5" />
              <span>Sign Out</span>
            </button>
          </div>
        )}
        <main className="mx-auto max-w-[1600px] p-4 sm:p-6">{children}</main>
      </div>
    </div>
  );
}

export function App() {
  const [opsAuthenticated, setOpsAuthenticated] = useState(false);

  return (
    <BrowserRouter>
      <Routes>
        {/* Customer WhatsApp chat is NEVER gated behind Ops login */}
        <Route path="/chat" element={<CustomerChat />} />
        <Route path="/chat/:conversationId" element={<CustomerChat />} />

        <Route
          path="/"
          element={
            <OpsShell
              authenticated={opsAuthenticated}
              onSignedOut={() => setOpsAuthenticated(false)}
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
