import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  Download,
  RefreshCw,
  RotateCcw,
  Search,
  Trash2,
  X,
} from "lucide-react";
import { api, formatMoney, formatTime } from "../api.ts";
import type {
  AuditEntry,
  AuditReviewAction,
  DashboardStats,
  InvoiceSummary,
} from "../types.ts";
import { InvoiceDetailDrawer } from "../components/InvoiceDetailDrawer.tsx";
import { StatusBadge } from "../components/StatusBadge.tsx";

interface Props {
  onOpenRun: (runId: number) => void;
  enableDemoReset?: boolean;
}

type AuditTimelineItem =
  | { kind: "run"; key: string; timestamp: string | null; entry: AuditEntry }
  | { kind: "review"; key: string; timestamp: string | null; review: AuditReviewAction };

const DECISION_OPTIONS = ["ALL", "APPROVE", "HOLD", "REJECT", "PENDING", "ERROR"] as const;

function isAbortError(err: unknown): boolean {
  return err instanceof DOMException && err.name === "AbortError";
}

function toTimestampMs(iso: string | null | undefined): number {
  if (!iso) return 0;
  const parsed = new Date(iso).getTime();
  return Number.isFinite(parsed) ? parsed : 0;
}

export function DashboardPage({ onOpenRun, enableDemoReset = false }: Props) {
  const [stats, setStats] = useState<DashboardStats | null>(null);
  const [invoices, setInvoices] = useState<InvoiceSummary[]>([]);
  const [auditEntries, setAuditEntries] = useState<AuditEntry[]>([]);
  const [reviewActions, setReviewActions] = useState<AuditReviewAction[]>([]);

  const [decisionFilter, setDecisionFilter] = useState<string>("ALL");
  const [searchInput, setSearchInput] = useState("");
  const [debouncedSearch, setDebouncedSearch] = useState("");

  const [loadingOverview, setLoadingOverview] = useState(true);
  const [loadingInvoices, setLoadingInvoices] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const [inspectInvoiceId, setInspectInvoiceId] = useState<number | null>(null);
  const [confirmDeleteId, setConfirmDeleteId] = useState<number | null>(null);
  const [deletingId, setDeletingId] = useState<number | null>(null);

  const [showResetModal, setShowResetModal] = useState(false);
  const [resetting, setResetting] = useState(false);
  const [resetError, setResetError] = useState<string | null>(null);

  const drawerMutatedRef = useRef(false);

  // Debounce search input so typing doesn't spam /api/invoices
  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedSearch(searchInput.trim());
    }, 250);
    return () => window.clearTimeout(timer);
  }, [searchInput]);

  // Close reset confirmation dialog on Escape
  useEffect(() => {
    if (!showResetModal) return;
    function onKeyDown(e: KeyboardEvent) {
      if (e.key === "Escape" && !resetting) {
        setShowResetModal(false);
        setResetError(null);
      }
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [showResetModal, resetting]);

  const loadOverview = useCallback(
    async (decision: string, signal?: AbortSignal) => {
      setLoadingOverview(true);
      try {
        const [statsData, auditData] = await Promise.all([
          api.getDashboardStats(signal),
          api.getAuditTrail({ decision, limit: 50 }, signal),
        ]);
        if (signal?.aborted) return;
        setStats(statsData);
        setAuditEntries(auditData.audit_entries);
        setReviewActions(auditData.review_actions);
        setError(null);
      } catch (err) {
        if (isAbortError(err)) return;
        setError(err instanceof Error ? err.message : "Failed to load dashboard overview.");
      } finally {
        if (!signal?.aborted) setLoadingOverview(false);
      }
    },
    []
  );

  const loadInvoices = useCallback(
    async (decision: string, search: string, signal?: AbortSignal) => {
      setLoadingInvoices(true);
      try {
        const res = await api.listInvoices({ decision, search }, signal);
        if (signal?.aborted) return;
        setInvoices(res.invoices);
        setError(null);
      } catch (err) {
        if (isAbortError(err)) return;
        setError(err instanceof Error ? err.message : "Failed to load invoices.");
      } finally {
        if (!signal?.aborted) setLoadingInvoices(false);
      }
    },
    []
  );

  // Fetch stats + audit trail whenever decision filter changes
  useEffect(() => {
    const controller = new AbortController();
    void loadOverview(decisionFilter, controller.signal);
    return () => controller.abort();
  }, [decisionFilter, loadOverview]);

  // Fetch invoice table whenever decision filter or debounced search changes
  useEffect(() => {
    const controller = new AbortController();
    void loadInvoices(decisionFilter, debouncedSearch, controller.signal);
    return () => controller.abort();
  }, [decisionFilter, debouncedSearch, loadInvoices]);

  const refreshAll = useCallback(async () => {
    setNotice(null);
    await Promise.all([
      loadOverview(decisionFilter),
      loadInvoices(decisionFilter, debouncedSearch),
    ]);
  }, [decisionFilter, debouncedSearch, loadOverview, loadInvoices]);

  const timeline = useMemo<AuditTimelineItem[]>(() => {
    const items: AuditTimelineItem[] = [
      ...auditEntries.map((entry) => ({
        kind: "run" as const,
        key: `run-${entry.id}`,
        timestamp: entry.started_at,
        entry,
      })),
      ...reviewActions.map((review) => ({
        kind: "review" as const,
        key: `review-${review.id}`,
        timestamp: review.created_at,
        review,
      })),
    ];
    return items.sort((a, b) => toTimestampMs(b.timestamp) - toTimestampMs(a.timestamp));
  }, [auditEntries, reviewActions]);

  async function handleDeleteInvoice(inv: InvoiceSummary) {
    setDeletingId(inv.id);
    setError(null);
    setNotice(null);
    try {
      await api.deleteInvoice(inv.id);
      setConfirmDeleteId(null);
      setNotice(`Deleted invoice #${inv.id} (${inv.original_filename}).`);
      await Promise.all([
        loadOverview(decisionFilter),
        loadInvoices(decisionFilter, debouncedSearch),
      ]);
    } catch (err) {
      setConfirmDeleteId(null);
      setError(err instanceof Error ? err.message : "Failed to delete invoice.");
    } finally {
      setDeletingId(null);
    }
  }

  async function handleConfirmReset() {
    setResetting(true);
    setResetError(null);
    try {
      const res = await api.resetDemoData();
      setShowResetModal(false);
      setConfirmDeleteId(null);
      setInspectInvoiceId(null);
      setSearchInput("");
      setDebouncedSearch("");
      setDecisionFilter("ALL");
      setNotice(
        `Demo reset complete (${res.vendors_created} vendors, ${res.purchase_orders_created} POs seeded).`
      );
      await Promise.all([loadOverview("ALL"), loadInvoices("ALL", "")]);
    } catch (err) {
      setResetError(err instanceof Error ? err.message : "Failed to reset demo data.");
    } finally {
      setResetting(false);
    }
  }

  const counts = stats?.counts ?? {
    total: 0,
    approved: 0,
    held: 0,
    rejected: 0,
    errors: 0,
    pending: 0,
  };
  const canReset = enableDemoReset || Boolean(stats?.enable_demo_reset);
  const approveMaxPct = stats?.tolerance_policy.approve_max_pct ?? 2;
  const holdMaxPct = stats?.tolerance_policy.hold_max_pct ?? 10;
  const isRefreshing = loadingOverview || loadingInvoices;

  return (
    <div className="space-y-6">
      {/* Page Header & Controls */}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold text-slate-900">Dashboard</h1>
          <p className="text-sm text-slate-500">
            Policy (demo assumption): ≤{approveMaxPct}% approve · up to {holdMaxPct}% hold · above
            rejects
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <a
            href={api.exportAuditCsvUrl(decisionFilter)}
            download="invoiceflow_audit_trail.csv"
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm font-medium text-slate-700 hover:bg-slate-50"
          >
            <Download className="h-4 w-4" />
            Export CSV
          </a>

          {canReset && (
            <button
              type="button"
              onClick={() => {
                setResetError(null);
                setShowResetModal(true);
              }}
              className="inline-flex items-center gap-1.5 rounded-lg border border-rose-200 bg-white px-3 py-1.5 text-sm font-medium text-rose-700 hover:bg-rose-50"
            >
              <RotateCcw className="h-4 w-4" />
              Reset Demo
            </button>
          )}

          <button
            type="button"
            onClick={() => void refreshAll()}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm font-medium text-slate-700 hover:bg-slate-50"
          >
            <RefreshCw className={`h-4 w-4 ${isRefreshing ? "animate-spin" : ""}`} />
            Refresh
          </button>
        </div>
      </div>

      {error && (
        <div className="flex items-center justify-between gap-3 rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">
          <span>{error}</span>
          <button
            type="button"
            onClick={() => setError(null)}
            className="rounded p-0.5 text-rose-500 hover:bg-rose-100 hover:text-rose-800"
            aria-label="Dismiss error"
          >
            <X className="h-4 w-4" />
          </button>
        </div>
      )}

      {notice && (
        <div className="flex items-center justify-between gap-3 rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-2.5 text-sm text-emerald-800">
          <span>{notice}</span>
          <button
            type="button"
            onClick={() => setNotice(null)}
            className="rounded p-0.5 text-emerald-600 hover:bg-emerald-100 hover:text-emerald-900"
            aria-label="Dismiss notice"
          >
            <X className="h-4 w-4" />
          </button>
        </div>
      )}

      {/* KPI Cards */}
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <div className="rounded-xl border border-slate-200 bg-white p-5">
          <div className="text-xs font-medium text-slate-500">Total Invoices</div>
          <div className="mt-1 text-2xl font-bold text-slate-900">{counts.total}</div>
          <div className="mt-1 text-xs text-slate-500">
            {counts.pending} pending · {counts.errors} error{counts.errors === 1 ? "" : "s"}
          </div>
        </div>

        <div className="rounded-xl border border-slate-200 bg-white p-5">
          <div className="text-xs font-medium text-slate-500">Approved</div>
          <div className="mt-1 text-2xl font-bold text-emerald-700">{counts.approved}</div>
          <div className="mt-1 text-xs font-medium text-slate-500">
            {formatMoney(stats?.total_approved_amount ?? 0, "USD")} total approved
          </div>
        </div>

        <div className="rounded-xl border border-slate-200 bg-white p-5">
          <div className="text-xs font-medium text-slate-500">Held for Review</div>
          <div className="mt-1 text-2xl font-bold text-amber-700">{counts.held}</div>
          <div className="mt-1 text-xs text-slate-500">
            {counts.held > 0 ? "Open Audit to review or override" : "No pending overrides"}
          </div>
        </div>

        <div className="rounded-xl border border-slate-200 bg-white p-5">
          <div className="text-xs font-medium text-slate-500">Rejected</div>
          <div className="mt-1 text-2xl font-bold text-rose-700">{counts.rejected}</div>
          <div className="mt-1 text-xs text-slate-500">Blocked by validation rules</div>
        </div>
      </div>

      {/* Invoice History Table */}
      <section className="rounded-xl border border-slate-200 bg-white">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-200 px-5 py-3.5">
          <h2 className="text-sm font-semibold text-slate-900">Invoice History</h2>

          <div className="flex flex-wrap items-center gap-2">
            <div className="relative">
              <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-400" />
              <input
                type="text"
                value={searchInput}
                onChange={(e) => setSearchInput(e.target.value)}
                placeholder="Search invoice, vendor, PO..."
                className="w-56 rounded-lg border border-slate-300 bg-white py-1.5 pl-8 pr-7 text-xs text-slate-900 placeholder:text-slate-400 focus:border-slate-900 focus:outline-none sm:w-64"
              />
              {searchInput && (
                <button
                  type="button"
                  onClick={() => {
                    setSearchInput("");
                    setDebouncedSearch("");
                  }}
                  aria-label="Clear search"
                  className="absolute right-2 top-1/2 -translate-y-1/2 rounded p-0.5 text-slate-400 hover:bg-slate-100 hover:text-slate-700"
                >
                  <X className="h-3 w-3" />
                </button>
              )}
            </div>

            <select
              value={decisionFilter}
              onChange={(e) => setDecisionFilter(e.target.value)}
              aria-label="Filter by decision"
              className="rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 focus:border-slate-900 focus:outline-none"
            >
              {DECISION_OPTIONS.map((opt) => (
                <option key={opt} value={opt}>
                  {opt === "ALL" ? "All decisions" : opt}
                </option>
              ))}
            </select>
          </div>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead>
              <tr className="border-b border-slate-200 bg-slate-50 text-xs text-slate-500">
                <th className="px-5 py-2.5 font-medium">Invoice</th>
                <th className="px-4 py-2.5 font-medium">Vendor</th>
                <th className="px-4 py-2.5 font-medium">PO</th>
                <th className="px-4 py-2.5 font-medium">Amount</th>
                <th className="px-4 py-2.5 font-medium">Decision</th>
                <th className="px-4 py-2.5 font-medium">Updated</th>
                <th className="px-5 py-2.5 text-right font-medium">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {invoices.length === 0 ? (
                <tr>
                  <td colSpan={7} className="px-5 py-10 text-center text-sm text-slate-500">
                    {loadingInvoices
                      ? "Loading invoices..."
                      : "No invoices match the current filter."}
                  </td>
                </tr>
              ) : (
                invoices.map((inv) => {
                  const canDelete = inv.decision === "PENDING" || inv.decision === "ERROR";
                  const isConfirming = confirmDeleteId === inv.id;
                  const isDeleting = deletingId === inv.id;

                  return (
                    <tr key={inv.id} className="hover:bg-slate-50">
                      <td className="px-5 py-3">
                        <div className="font-medium text-slate-900">
                          {inv.extracted_invoice_number || inv.original_filename}
                        </div>
                        <div className="text-xs text-slate-400">
                          {inv.original_filename}
                          {inv.is_synthetic ? " · Synthetic" : ""}
                        </div>
                      </td>
                      <td className="px-4 py-3 text-slate-700">
                        {inv.extracted_vendor_name || "—"}
                      </td>
                      <td className="px-4 py-3 font-mono text-xs text-slate-700">
                        {inv.extracted_po_number || "—"}
                      </td>
                      <td className="px-4 py-3 font-medium text-slate-900">
                        {inv.total_amount !== null
                          ? formatMoney(inv.total_amount, inv.currency || "USD")
                          : "—"}
                      </td>
                      <td className="px-4 py-3">
                        <StatusBadge value={inv.decision} />
                      </td>
                      <td
                        className="px-4 py-3 text-xs text-slate-500"
                        title={formatTime(inv.updated_at || inv.created_at)}
                      >
                        {inv.decision === "PENDING" ? (
                          <span className="italic text-slate-400">Not processed</span>
                        ) : (
                          formatTime(inv.updated_at || inv.created_at)
                        )}
                      </td>
                      <td className="px-5 py-3 text-right">
                        <div className="inline-flex items-center justify-end gap-1.5">
                          {isConfirming ? (
                            <>
                              <button
                                type="button"
                                disabled={isDeleting}
                                onClick={() => void handleDeleteInvoice(inv)}
                                className="rounded-md bg-rose-600 px-2 py-1 text-xs font-semibold text-white hover:bg-rose-700 disabled:opacity-50"
                              >
                                {isDeleting ? "..." : "Delete"}
                              </button>
                              <button
                                type="button"
                                disabled={isDeleting}
                                onClick={() => setConfirmDeleteId(null)}
                                className="rounded-md border border-slate-200 bg-white px-2 py-1 text-xs font-medium text-slate-600 hover:bg-slate-50"
                              >
                                Cancel
                              </button>
                            </>
                          ) : (
                            <>
                              <button
                                type="button"
                                onClick={() => {
                                  drawerMutatedRef.current = false;
                                  setInspectInvoiceId(inv.id);
                                }}
                                className="rounded-md border border-slate-200 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-100"
                              >
                                Audit
                              </button>
                              {canDelete && (
                                <button
                                  type="button"
                                  onClick={() => setConfirmDeleteId(inv.id)}
                                  title={`Delete invoice #${inv.id}`}
                                  aria-label={`Delete invoice ${inv.id}`}
                                  className="rounded-md border border-slate-200 bg-white p-1 text-slate-400 hover:border-rose-200 hover:bg-rose-50 hover:text-rose-600"
                                >
                                  <Trash2 className="h-3.5 w-3.5" />
                                </button>
                              )}
                            </>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </section>

      {/* Bottom Panels — Equal Height, No Clipping */}
      <div className="grid items-stretch gap-6 lg:grid-cols-2">
        {/* Recent Processing Runs */}
        <section className="flex flex-col rounded-xl border border-slate-200 bg-white p-5">
          <div className="mb-3 flex items-center justify-between gap-2">
            <h2 className="text-sm font-semibold text-slate-900">Recent Processing Runs</h2>
            <span className="text-xs text-slate-400">
              {stats?.recent_runs.length ?? 0} latest
            </span>
          </div>

          {!stats || stats.recent_runs.length === 0 ? (
            <div className="flex flex-1 items-center justify-center py-8 text-xs text-slate-500">
              No runs recorded yet.
            </div>
          ) : (
            <div className="max-h-[420px] flex-1 space-y-2 overflow-y-auto pb-1 pr-1">
              {stats.recent_runs.map((run) => {
                const overridden =
                  run.current_invoice_decision &&
                  run.current_invoice_decision !== run.decision &&
                  run.decision !== "PENDING";

                return (
                  <button
                    key={run.id}
                    type="button"
                    onClick={() => onOpenRun(run.id)}
                    className="flex w-full items-start justify-between gap-3 rounded-lg border border-slate-200 bg-slate-50 px-3.5 py-2.5 text-left transition hover:border-slate-300 hover:bg-slate-100/70"
                  >
                    <div className="min-w-0">
                      <div className="truncate text-xs font-semibold text-slate-900">
                        Run #{run.id} · {run.invoice_number || run.original_filename}
                      </div>
                      <div className="mt-0.5 text-[11px] text-slate-500">
                        {formatTime(run.started_at)} · {run.test_mode ? "TEST_MODE" : "Live"}
                        {overridden ? ` · Invoice now ${run.current_invoice_decision}` : ""}
                      </div>
                    </div>
                    <div className="flex shrink-0 items-center gap-1.5">
                      <StatusBadge value={run.status} />
                      <StatusBadge value={run.decision} />
                    </div>
                  </button>
                );
              })}
            </div>
          )}
        </section>

        {/* Audit Trail (Immutable Runs + Manual Overrides) */}
        <section className="flex flex-col rounded-xl border border-slate-200 bg-white p-5">
          <div className="mb-3 flex items-center justify-between gap-2">
            <h2 className="text-sm font-semibold text-slate-900">Audit Trail</h2>
            <span className="text-xs text-slate-400">
              {auditEntries.length} run{auditEntries.length === 1 ? "" : "s"} ·{" "}
              {reviewActions.length} override{reviewActions.length === 1 ? "" : "s"}
            </span>
          </div>

          {timeline.length === 0 ? (
            <div className="flex flex-1 items-center justify-center py-8 text-xs text-slate-500">
              No audit entries yet.
            </div>
          ) : (
            <div className="max-h-[420px] flex-1 space-y-2 overflow-y-auto pb-1 pr-1">
              {timeline.map((item) => {
                if (item.kind === "review") {
                  const ra = item.review;
                  return (
                    <button
                      key={item.key}
                      type="button"
                      onClick={() => {
                        drawerMutatedRef.current = false;
                        setInspectInvoiceId(ra.invoice_id);
                      }}
                      className="w-full rounded-lg border border-indigo-200 bg-indigo-50/40 px-3.5 py-2.5 text-left transition hover:border-indigo-300 hover:bg-indigo-50/80"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="truncate text-xs font-semibold text-slate-900">
                          {ra.invoice_number || ra.original_filename || `Invoice #${ra.invoice_id}`}
                        </span>
                        <div className="flex items-center gap-1.5">
                          <StatusBadge value="OVERRIDE" />
                          <StatusBadge value={ra.action} />
                        </div>
                      </div>
                      <p className="mt-1 text-xs leading-relaxed text-slate-700">{ra.reason}</p>
                      <div className="mt-1 text-[11px] text-slate-500">
                        {ra.reviewer_name} · {ra.previous_decision} → {ra.action} ·{" "}
                        {formatTime(ra.created_at)}
                      </div>
                    </button>
                  );
                }

                const entry = item.entry;
                const overridden =
                  entry.current_invoice_decision &&
                  entry.current_invoice_decision !== entry.decision &&
                  entry.decision !== "PENDING";

                return (
                  <button
                    key={item.key}
                    type="button"
                    onClick={() => {
                      drawerMutatedRef.current = false;
                      setInspectInvoiceId(entry.invoice_id);
                    }}
                    className="w-full rounded-lg border border-slate-200 bg-slate-50 px-3.5 py-2.5 text-left transition hover:border-slate-300 hover:bg-slate-100/70"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="truncate text-xs font-semibold text-slate-900">
                        {entry.invoice_number || entry.original_filename}
                      </span>
                      <div className="flex items-center gap-1.5">
                        <StatusBadge value={entry.decision} />
                        {overridden && (
                          <span className="rounded-full bg-indigo-50 px-2 py-0.5 text-[10px] font-medium text-indigo-700">
                            Now {entry.current_invoice_decision}
                          </span>
                        )}
                      </div>
                    </div>
                    <p className="mt-1 text-xs leading-relaxed text-slate-600">
                      {entry.decision_reason || entry.error_message || "Processing recorded."}
                    </p>
                    <div className="mt-1 text-[11px] text-slate-400">
                      Run #{entry.id} · {entry.findings.length} finding(s) ·{" "}
                      {formatTime(entry.started_at)}
                    </div>
                  </button>
                );
              })}
            </div>
          )}
        </section>
      </div>

      {/* Invoice Audit Slide-Over Drawer */}
      <InvoiceDetailDrawer
        invoiceId={inspectInvoiceId}
        defaultApproveMaxPct={approveMaxPct}
        defaultHoldMaxPct={holdMaxPct}
        onOpenRun={onOpenRun}
        onUpdated={() => {
          drawerMutatedRef.current = true;
        }}
        onClose={() => {
          setInspectInvoiceId(null);
          if (drawerMutatedRef.current) {
            drawerMutatedRef.current = false;
            void refreshAll();
          }
        }}
      />

      {/* Reset Demo Confirmation Modal */}
      {showResetModal && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/40 px-4"
          onClick={() => {
            if (!resetting) {
              setShowResetModal(false);
              setResetError(null);
            }
          }}
        >
          <div
            className="w-full max-w-md rounded-xl border border-slate-200 bg-white p-6 shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-start gap-3">
              <div className="rounded-lg bg-rose-50 p-2 text-rose-600">
                <AlertTriangle className="h-5 w-5" />
              </div>
              <div>
                <h3 className="text-base font-semibold text-slate-900">Reset Demo Data?</h3>
                <p className="mt-1 text-sm text-slate-600">
                  This deletes all uploaded invoices, processing runs, findings, manual reviews,
                  and ledger commits, then restores the default synthetic vendors and purchase
                  orders.
                </p>
              </div>
            </div>

            {resetError && (
              <div className="mt-4 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700">
                {resetError}
              </div>
            )}

            <div className="mt-5 flex justify-end gap-2">
              <button
                type="button"
                disabled={resetting}
                onClick={() => {
                  setShowResetModal(false);
                  setResetError(null);
                }}
                className="rounded-lg border border-slate-300 bg-white px-3.5 py-1.5 text-sm font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
              >
                Cancel
              </button>
              <button
                type="button"
                disabled={resetting}
                onClick={() => void handleConfirmReset()}
                className="rounded-lg bg-rose-600 px-3.5 py-1.5 text-sm font-semibold text-white hover:bg-rose-700 disabled:opacity-50"
              >
                {resetting ? "Resetting..." : "Yes, Reset Demo"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}