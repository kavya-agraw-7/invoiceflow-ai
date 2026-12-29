import { useCallback, useEffect, useState } from "react";
import { Activity, FileUp, LayoutDashboard, ReceiptText } from "lucide-react";
import { api } from "./api.ts";
import type { HealthResponse } from "./types.ts";
import { DashboardPage } from "./pages/DashboardPage.tsx";
import { LiveProcessingPage } from "./pages/LiveProcessingPage.tsx";
import { PurchaseOrdersPage } from "./pages/PurchaseOrdersPage.tsx";
import { UploadPage } from "./pages/UploadPage.tsx";

type View = "dashboard" | "upload" | "processing" | "pos";

const NAV_ITEMS: { id: View; label: string; icon: typeof LayoutDashboard }[] = [
  { id: "dashboard", label: "Dashboard", icon: LayoutDashboard },
  { id: "upload", label: "Upload Invoice", icon: FileUp },
  { id: "processing", label: "Live Processing", icon: Activity },
  { id: "pos", label: "Purchase Orders", icon: ReceiptText },
];

export default function App() {
  const [view, setView] = useState<View>("dashboard");
  const [activeRunId, setActiveRunId] = useState<number | null>(null);
  const [health, setHealth] = useState<HealthResponse | null>(null);

  const refreshHealth = useCallback(() => {
    api
      .getHealth()
      .then(setHealth)
      .catch(() => setHealth(null));
  }, []);

  useEffect(() => {
    refreshHealth();
    window.addEventListener("focus", refreshHealth);
    return () => window.removeEventListener("focus", refreshHealth);
  }, [refreshHealth]);

  function openRun(runId: number) {
    setActiveRunId(runId);
    setView("processing");
  }

  return (
    <div className="flex min-h-screen flex-col bg-slate-50">
      <header className="border-b border-slate-200 bg-white">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-3 px-4 py-3 sm:px-6">
          <div className="flex flex-wrap items-center gap-6">
            <span className="text-base font-bold tracking-tight text-slate-900">
              InvoiceFlow <span className="text-slate-500">AI</span>
            </span>
            <nav className="flex flex-wrap items-center gap-1">
              {NAV_ITEMS.map(({ id, label, icon: Icon }) => (
                <button
                  key={id}
                  onClick={() => setView(id)}
                  className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-sm font-medium transition ${
                    view === id
                      ? "bg-slate-900 text-white"
                      : "text-slate-600 hover:bg-slate-100 hover:text-slate-900"
                  }`}
                >
                  <Icon className="h-4 w-4" />
                  {label}
                </button>
              ))}
            </nav>
          </div>

          <div className="flex items-center gap-2 text-xs">
            {health ? (
              <span
                className={`rounded-full px-2.5 py-0.5 font-medium ${
                  health.test_mode
                    ? "bg-amber-100 text-amber-800"
                    : "bg-emerald-100 text-emerald-800"
                }`}
              >
                {health.test_mode ? "TEST_MODE (Offline)" : `Live: ${health.gemini_model}`}
              </span>
            ) : (
              <span className="rounded-full bg-rose-100 px-2.5 py-0.5 font-medium text-rose-700">
                Backend offline
              </span>
            )}
          </div>
        </div>
      </header>

      <main className="mx-auto w-full max-w-7xl flex-1 px-4 py-6 sm:px-6">
        {view === "dashboard" && (
          <DashboardPage
            onOpenRun={openRun}
            enableDemoReset={health?.enable_demo_reset ?? false}
          />
        )}
        {view === "upload" && <UploadPage onRunStarted={openRun} />}
        {view === "processing" && (
          <LiveProcessingPage activeRunId={activeRunId} onSelectRun={setActiveRunId} />
        )}
        {view === "pos" && <PurchaseOrdersPage />}
      </main>

      <footer className="border-t border-slate-200 bg-white px-4 py-3 text-center text-xs text-slate-400">
        Synthetic demo data · Email drafts are kept local
        {health ? ` · v${health.version}` : ""}
      </footer>
    </div>
  );
}