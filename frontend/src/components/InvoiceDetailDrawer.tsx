import { type FormEvent, useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertCircle,
  Check,
  ChevronDown,
  ChevronRight,
  Copy,
  ExternalLink,
  Mail,
  Play,
  SlidersHorizontal,
  UserCheck,
  X,
} from "lucide-react";
import { api, formatMoney, formatTime } from "../api.ts";
import type {
  ExtractedField,
  InvoiceDetail,
  PurchaseOrder,
  SimulatePolicyResponse,
  ValidationFinding,
} from "../types.ts";
import { StatusBadge } from "./StatusBadge.tsx";

interface Props {
  invoiceId: number | null;
  onClose: () => void;
  onOpenRun?: (runId: number) => void;
  onUpdated?: () => void;
  defaultApproveMaxPct?: number;
  defaultHoldMaxPct?: number;
}

interface FieldRow {
  label: string;
  field: ExtractedField<string | number>;
  isMoney?: boolean;
}

export function InvoiceDetailDrawer({
  invoiceId,
  onClose,
  onOpenRun,
  onUpdated,
  defaultApproveMaxPct = 2,
  defaultHoldMaxPct = 10,
}: Props) {
  const [detail, setDetail] = useState<InvoiceDetail | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const [expandedRuns, setExpandedRuns] = useState<Record<number, boolean>>({});

  // HITL manual review state
  const [availablePOs, setAvailablePOs] = useState<PurchaseOrder[]>([]);
  const [reviewerName, setReviewerName] = useState("");
  const [reviewAction, setReviewAction] = useState<"APPROVE" | "REJECT">("APPROVE");
  const [reviewReason, setReviewReason] = useState("");
  const [selectedPoId, setSelectedPoId] = useState<string>("");
  const [allowNonPo, setAllowNonPo] = useState(false);
  const [submittingReview, setSubmittingReview] = useState(false);
  const [reviewError, setReviewError] = useState<string | null>(null);
  const [reviewSuccess, setReviewSuccess] = useState<string | null>(null);

  // Tolerance policy simulator state
  const [approveMaxPct, setApproveMaxPct] = useState(defaultApproveMaxPct);
  const [holdMaxPct, setHoldMaxPct] = useState(defaultHoldMaxPct);
  const [simulating, setSimulating] = useState(false);
  const [simResult, setSimResult] = useState<SimulatePolicyResponse | null>(null);
  const [simError, setSimError] = useState<string | null>(null);

  const loadDetail = useCallback(async (id: number) => {
    setLoading(true);
    setError(null);
    try {
      const data = await api.getInvoiceDetail(id);
      setDetail(data);
      const latestRunId = data.runs[0]?.id;
      if (latestRunId !== undefined) {
        setExpandedRuns({ [latestRunId]: true });
      }
      if (data.decision === "HOLD") {
        api
          .listPurchaseOrders()
          .then((res) =>
            setAvailablePOs(res.purchase_orders.filter((po) => po.status !== "CANCELLED"))
          )
          .catch(() => setAvailablePOs([]));
      } else {
        setAvailablePOs([]);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load invoice audit details.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (invoiceId === null) {
      setDetail(null);
      setError(null);
      return;
    }
    setReviewerName("");
    setReviewAction("APPROVE");
    setReviewReason("");
    setSelectedPoId("");
    setAllowNonPo(false);
    setReviewError(null);
    setReviewSuccess(null);
    setApproveMaxPct(defaultApproveMaxPct);
    setHoldMaxPct(defaultHoldMaxPct);
    setSimResult(null);
    setSimError(null);
    setCopied(false);
    setExpandedRuns({});
    void loadDetail(invoiceId);
  }, [invoiceId, defaultApproveMaxPct, defaultHoldMaxPct, loadDetail]);

  useEffect(() => {
    if (invoiceId === null) return;
    function onKeyDown(e: KeyboardEvent) {
      if (e.key === "Escape") onClose();
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [invoiceId, onClose]);

  const findingsByRun = useMemo(() => {
    if (!detail) return [];
    const grouped = new Map<number, ValidationFinding[]>();
    for (const f of detail.findings) {
      const list = grouped.get(f.run_id) ?? [];
      list.push(f);
      grouped.set(f.run_id, list);
    }

    const seen = new Set<number>();
    const sections: Array<{
      runId: number;
      decision: string | null;
      status: string | null;
      startedAt: string | null;
      findings: ValidationFinding[];
    }> = [];

    for (const r of detail.runs) {
      seen.add(r.id);
      sections.push({
        runId: r.id,
        decision: r.decision,
        status: r.status,
        startedAt: r.started_at,
        findings: grouped.get(r.id) ?? [],
      });
    }

    for (const [runId, list] of Array.from(grouped.entries()).sort((a, b) => b[0] - a[0])) {
      if (!seen.has(runId)) {
        sections.push({
          runId,
          decision: null,
          status: null,
          startedAt: null,
          findings: list,
        });
      }
    }

    return sections;
  }, [detail]);

  if (invoiceId === null) return null;

  const ext = detail?.extracted_json ?? null;
  const currency = detail?.currency || ext?.currency?.value || "USD";
  const fieldRows: FieldRow[] = ext
    ? [
        { label: "Invoice Number", field: ext.invoice_number },
        { label: "Invoice Date", field: ext.invoice_date },
        { label: "Vendor Name", field: ext.vendor_name },
        { label: "Vendor Tax ID", field: ext.vendor_tax_id },
        { label: "PO Number", field: ext.purchase_order_number },
        { label: "Currency", field: ext.currency },
        { label: "Subtotal", field: ext.subtotal, isMoney: true },
        { label: "Tax Amount", field: ext.tax_amount, isMoney: true },
        { label: "Tax Rate (%)", field: ext.tax_rate },
        { label: "Total Amount", field: ext.total_amount, isMoney: true },
      ]
    : [];

  const ledgerInfo =
    detail?.decision_evidence &&
    typeof detail.decision_evidence.ledger === "object" &&
    detail.decision_evidence.ledger !== null
      ? (detail.decision_evidence.ledger as Record<string, unknown>)
      : null;

  const needsPoSelection =
    detail?.decision === "HOLD" && reviewAction === "APPROVE" && detail.po_id === null;
  const hasInvalidAmountForApprove =
    detail?.decision === "HOLD" &&
    reviewAction === "APPROVE" &&
    (detail.total_amount === null || detail.total_amount <= 0);
  const selectedPoObj = selectedPoId
    ? availablePOs.find((po) => String(po.id) === selectedPoId) ?? null
    : null;
  const hasCurrencyMismatch = Boolean(
    selectedPoObj &&
      detail?.currency &&
      selectedPoObj.currency.toUpperCase() !== detail.currency.toUpperCase()
  );

  async function handleCopyDraft() {
    const draft = detail?.notification_draft;
    if (!draft) return;
    const text = `To: ${draft.to.join(", ")}\nSubject: ${draft.subject}\n\n${draft.body}`;
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      setCopied(false);
    }
  }

  async function handleSubmitReview(e: FormEvent) {
    e.preventDefault();
    if (!detail || submittingReview) return;
    setReviewError(null);
    setReviewSuccess(null);

    if (reviewerName.trim().length < 2) {
      setReviewError("Enter reviewer name (at least 2 characters).");
      return;
    }
    if (reviewReason.trim().length < 5) {
      setReviewError("Provide a short review justification (at least 5 characters).");
      return;
    }
    if (needsPoSelection && !selectedPoId && !allowNonPo) {
      setReviewError("Select a Purchase Order or check 'Approve as Non-PO Exception'.");
      return;
    }

    setSubmittingReview(true);
    try {
      const res = await api.reviewInvoice(detail.id, {
        reviewer_name: reviewerName.trim(),
        action: reviewAction,
        reason: reviewReason.trim(),
        po_id:
          reviewAction === "APPROVE" && needsPoSelection && selectedPoId
            ? Number(selectedPoId)
            : undefined,
        allow_non_po:
          reviewAction === "APPROVE" && needsPoSelection && !selectedPoId
            ? allowNonPo
            : false,
      });
      const ledgerStatus =
        typeof res.ledger?.ledger_status === "string" ? res.ledger.ledger_status : "UPDATED";
      setReviewSuccess(
        `Saved manual override: ${res.previous_decision} → ${res.decision} (${ledgerStatus}).`
      );
      setReviewReason("");
      setSelectedPoId("");
      setAllowNonPo(false);
      await loadDetail(detail.id);
      onUpdated?.();
    } catch (err) {
      setReviewError(err instanceof Error ? err.message : "Failed to submit manual review.");
    } finally {
      setSubmittingReview(false);
    }
  }

  async function handleSimulate() {
    if (!detail || simulating) return;
    setSimulating(true);
    setSimError(null);
    try {
      const res = await api.simulatePolicy(detail.id, {
        approve_max_pct: approveMaxPct,
        hold_max_pct: holdMaxPct,
      });
      setSimResult(res);
    } catch (err) {
      setSimError(err instanceof Error ? err.message : "Policy simulation failed.");
    } finally {
      setSimulating(false);
    }
  }

  return (
    <div
      className="fixed inset-0 z-50 flex justify-end bg-slate-900/35"
      onClick={onClose}
    >
      <div
        className="flex h-full w-full max-w-3xl flex-col bg-white shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <div className="flex items-start justify-between gap-4 border-b border-slate-200 px-6 py-4">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="truncate text-base font-semibold text-slate-900">
                {detail?.extracted_invoice_number ||
                  detail?.original_filename ||
                  `Invoice #${invoiceId}`}
              </h2>
              {detail && <StatusBadge value={detail.decision} />}
              {detail?.is_synthetic && (
                <span className="rounded-full bg-slate-100 px-2 py-0.5 text-[10px] font-medium text-slate-500">
                  Synthetic
                </span>
              )}
            </div>
            {detail && (
              <p className="mt-1 truncate text-xs text-slate-500">
                {detail.original_filename} · {detail.extracted_vendor_name || "Vendor unknown"} ·{" "}
                {formatMoney(detail.total_amount, currency)}
              </p>
            )}
          </div>

          <div className="flex shrink-0 items-center gap-2">
            {detail?.latest_run_id && onOpenRun && (
              <button
                type="button"
                onClick={() => {
                  onClose();
                  onOpenRun(detail.latest_run_id!);
                }}
                className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
              >
                <Play className="h-3.5 w-3.5" />
                Run #{detail.latest_run_id}
              </button>
            )}
            <a
              href={api.invoicePdfUrl(invoiceId)}
              target="_blank"
              rel="noreferrer"
              className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
            >
              PDF <ExternalLink className="h-3.5 w-3.5" />
            </a>
            <button
              type="button"
              onClick={onClose}
              aria-label="Close invoice audit drawer"
              className="rounded-lg p-1.5 text-slate-400 hover:bg-slate-100 hover:text-slate-800"
            >
              <X className="h-5 w-5" />
            </button>
          </div>
        </div>

        {/* Body */}
        <div className="flex-1 space-y-6 overflow-y-auto px-6 py-5">
          {loading && !detail && (
            <p className="text-sm text-slate-500">Loading invoice audit record...</p>
          )}
          {error && (
            <div className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">
              {error}
            </div>
          )}

          {detail && (
            <>
              {/* Decision Summary */}
              <section className="rounded-xl border border-slate-200 bg-slate-50 p-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-500">
                    Current Decision Summary
                  </h3>
                  {typeof ledgerInfo?.ledger_status === "string" && (
                    <StatusBadge value={ledgerInfo.ledger_status} />
                  )}
                </div>
                <p className="mt-2 text-sm text-slate-800">
                  {detail.decision_reason || "Not processed yet."}
                </p>
                {detail.suggested_next_action && (
                  <p className="mt-1.5 text-xs text-slate-600">
                    <span className="font-semibold text-slate-700">Suggested Next Action:</span>{" "}
                    {detail.suggested_next_action}
                  </p>
                )}
                <div className="mt-3 flex flex-wrap gap-x-4 gap-y-1 border-t border-slate-200/80 pt-2.5 text-[11px] text-slate-500">
                  <span>
                    Size: {Math.max(1, Math.round(detail.file_size_bytes / 1024))} KB
                  </span>
                  <span className="font-mono">
                    SHA-256: {detail.file_hash.slice(0, 16)}…
                  </span>
                  <span>Updated: {formatTime(detail.updated_at)}</span>
                </div>
              </section>

              {/* HITL Manual Review Form */}
              {detail.decision === "HOLD" && (
                <section className="rounded-xl border border-amber-200 bg-amber-50/50 p-4">
                  <div className="flex items-center gap-2">
                    <UserCheck className="h-4 w-4 text-amber-700" />
                    <h3 className="text-sm font-semibold text-slate-900">
                      Human-in-the-Loop Manual Review
                    </h3>
                  </div>
                  <p className="mt-1 text-xs text-slate-600">
                    Original processing run snapshots remain frozen; this override is logged separately.
                  </p>

                  {reviewError && (
                    <div className="mt-3 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700">
                      {reviewError}
                    </div>
                  )}

                  <form onSubmit={(e) => void handleSubmitReview(e)} className="mt-4 space-y-3">
                    <div className="grid gap-3 sm:grid-cols-2">
                      <div>
                        <label className="mb-1 block text-xs font-medium text-slate-700">
                          Reviewer Name
                        </label>
                        <input
                          type="text"
                          value={reviewerName}
                          onChange={(e) => setReviewerName(e.target.value)}
                          placeholder="e.g. Kavya Agrawal"
                          className="w-full rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm focus:border-slate-900 focus:outline-none"
                        />
                      </div>
                      <div>
                        <label className="mb-1 block text-xs font-medium text-slate-700">
                          Override Decision
                        </label>
                        <div className="grid grid-cols-2 gap-2">
                          <button
                            type="button"
                            onClick={() => setReviewAction("APPROVE")}
                            className={`rounded-lg border px-3 py-1.5 text-xs font-semibold transition ${
                              reviewAction === "APPROVE"
                                ? "border-emerald-600 bg-emerald-600 text-white"
                                : "border-slate-300 bg-white text-slate-700 hover:bg-slate-50"
                            }`}
                          >
                            APPROVE
                          </button>
                          <button
                            type="button"
                            onClick={() => setReviewAction("REJECT")}
                            className={`rounded-lg border px-3 py-1.5 text-xs font-semibold transition ${
                              reviewAction === "REJECT"
                                ? "border-rose-600 bg-rose-600 text-white"
                                : "border-slate-300 bg-white text-slate-700 hover:bg-slate-50"
                            }`}
                          >
                            REJECT
                          </button>
                        </div>
                      </div>
                    </div>

                    {reviewAction === "APPROVE" && (
                      <div className="space-y-2 rounded-lg border border-slate-200 bg-white p-3">
                        {detail.po_id !== null ? (
                          <p className="text-xs text-slate-700">
                            Linked PO:{" "}
                            <span className="font-mono font-semibold text-slate-900">
                              {detail.extracted_po_number || `PO #${detail.po_id}`}
                            </span>{" "}
                            — approving commits{" "}
                            <span className="font-semibold">
                              {formatMoney(detail.total_amount, currency)}
                            </span>{" "}
                            against its balance.
                          </p>
                        ) : (
                          <>
                            <label className="block text-xs font-medium text-slate-700">
                              Assign Purchase Order (required unless Non-PO exception)
                            </label>
                            <select
                              value={selectedPoId}
                              onChange={(e) => {
                                setSelectedPoId(e.target.value);
                                if (e.target.value) setAllowNonPo(false);
                              }}
                              className="w-full rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs focus:border-slate-900 focus:outline-none"
                            >
                              <option value="">Select an active PO...</option>
                              {availablePOs
                                .filter((po) => !detail.vendor_id || po.vendor_id === detail.vendor_id)
                                .map((po) => (
                                <option key={po.id} value={po.id}>
                                  {po.po_number} — {po.vendor_name} ({po.status} · Rem{" "}
                                  {formatMoney(po.remaining_balance, po.currency)})
                                </option>
                              ))}
                            </select>
                            {hasCurrencyMismatch && selectedPoObj && (
                              <p className="flex items-center gap-1 text-[11px] font-medium text-amber-800">
                                <AlertCircle className="h-3.5 w-3.5" />
                                Currency mismatch: invoice is {detail.currency}, PO is{" "}
                                {selectedPoObj.currency}. Confirm FX handling before approving.
                              </p>
                            )}
                            <label className="flex items-center gap-2 text-xs text-slate-700">
                              <input
                                type="checkbox"
                                checked={allowNonPo}
                                disabled={Boolean(selectedPoId)}
                                onChange={(e) => setAllowNonPo(e.target.checked)}
                                className="h-3.5 w-3.5 rounded border-slate-300"
                              />
                              Approve as Non-PO Exception (no PO budget deduction)
                            </label>
                          </>
                        )}
                        {hasInvalidAmountForApprove && (
                          <p className="flex items-center gap-1 text-xs font-medium text-rose-700">
                            <AlertCircle className="h-3.5 w-3.5" />
                            Cannot approve an invoice with a missing or non-positive total amount.
                          </p>
                        )}
                      </div>
                    )}

                    <div>
                      <label className="mb-1 block text-xs font-medium text-slate-700">
                        Audit Reason
                      </label>
                      <textarea
                        rows={2}
                        value={reviewReason}
                        onChange={(e) => setReviewReason(e.target.value)}
                        placeholder="Document why this HOLD invoice is being overridden..."
                        className="w-full rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm focus:border-slate-900 focus:outline-none"
                      />
                    </div>

                    <button
                      type="submit"
                      disabled={submittingReview || hasInvalidAmountForApprove}
                      className="rounded-lg bg-slate-900 px-4 py-2 text-xs font-semibold text-white hover:bg-slate-800 disabled:cursor-not-allowed disabled:bg-slate-300"
                    >
                      {submittingReview ? "Submitting..." : `Submit Manual ${reviewAction}`}
                    </button>
                  </form>
                </section>
              )}

              {reviewSuccess && (
                <div className="rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-2.5 text-xs font-medium text-emerald-800">
                  {reviewSuccess}
                </div>
              )}

              {/* Manual Review History */}
              {detail.review_actions.length > 0 && (
                <section>
                  <h3 className="mb-2 text-sm font-semibold text-slate-900">
                    Manual Review History ({detail.review_actions.length})
                  </h3>
                  <div className="space-y-2">
                    {detail.review_actions.map((ra) => (
                      <div
                        key={ra.id}
                        className="rounded-lg border border-indigo-200 bg-indigo-50/40 px-3 py-2.5 text-xs"
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="font-semibold text-slate-900">{ra.reviewer_name}</span>
                            <StatusBadge value={ra.previous_decision} />
                            <span className="text-slate-400">→</span>
                            <StatusBadge value={ra.action} />
                            {ra.ledger_status && <StatusBadge value={ra.ledger_status} />}
                          </div>
                          <span className="text-slate-500">{formatTime(ra.created_at)}</span>
                        </div>
                        <p className="mt-1.5 text-slate-700">{ra.reason}</p>
                      </div>
                    ))}
                  </div>
                </section>
              )}

              {/* Tolerance Policy Simulator */}
              {detail.runs.length > 0 && (
                <section className="rounded-xl border border-slate-200 bg-white p-4">
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <SlidersHorizontal className="h-4 w-4 text-slate-600" />
                      <h3 className="text-sm font-semibold text-slate-900">
                        Tolerance Policy Simulator
                      </h3>
                    </div>
                    <span className="text-[11px] text-slate-400">Dry-run · no DB changes</span>
                  </div>

                  <div className="mt-4 grid gap-4 sm:grid-cols-2">
                    <div>
                      <div className="flex justify-between text-xs">
                        <span className="font-medium text-slate-700">Auto-Approve Max %</span>
                        <span className="font-mono font-semibold text-slate-900">
                          {approveMaxPct}%
                        </span>
                      </div>
                      <input
                        type="range"
                        min={0}
                        max={50}
                        step={0.5}
                        value={approveMaxPct}
                        onChange={(e) => {
                          const next = Number(e.target.value);
                          setApproveMaxPct(next);
                          if (next > holdMaxPct) setHoldMaxPct(Math.min(100, Math.ceil(next)));
                        }}
                        className="mt-1.5 w-full accent-slate-900"
                      />
                    </div>
                    <div>
                      <div className="flex justify-between text-xs">
                        <span className="font-medium text-slate-700">Hold Max %</span>
                        <span className="font-mono font-semibold text-slate-900">
                          {holdMaxPct}%
                        </span>
                      </div>
                      <input
                        type="range"
                        min={0}
                        max={100}
                        step={1}
                        value={holdMaxPct}
                        onChange={(e) => {
                          const next = Number(e.target.value);
                          setHoldMaxPct(next);
                          if (next < approveMaxPct) setApproveMaxPct(next);
                        }}
                        className="mt-1.5 w-full accent-slate-900"
                      />
                    </div>
                  </div>

                  <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
                    <span className="text-[11px] text-slate-500">
                      Hold cap is 100%; larger variances remain REJECT.
                    </span>
                    <button
                      type="button"
                      disabled={simulating}
                      onClick={() => void handleSimulate()}
                      className="rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-semibold text-slate-800 hover:bg-slate-50 disabled:opacity-50"
                    >
                      {simulating ? "Simulating..." : "Run Dry-Run Simulation"}
                    </button>
                  </div>

                  {simError && <p className="mt-2 text-xs text-rose-700">{simError}</p>}

                  {simResult && (
                    <div className="mt-3 space-y-2 rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="text-slate-600">Current:</span>
                        <StatusBadge value={simResult.current_decision} />
                        <span className="text-slate-600">Latest Run:</span>
                        <StatusBadge value={simResult.latest_run_decision} />
                        <span className="text-slate-600">Simulated:</span>
                        <StatusBadge value={simResult.simulated_decision} />
                      </div>
                      <p className="text-slate-700">{simResult.reason}</p>
                      {simResult.changed_rules.length > 0 ? (
                        <div className="space-y-1">
                          {simResult.changed_rules.map((ch) => (
                            <div
                              key={ch.rule_code}
                              className="flex flex-wrap items-center gap-2 font-mono text-[11px]"
                            >
                              <span className="font-semibold text-slate-800">{ch.rule_code}</span>
                              <StatusBadge value={ch.from} />
                              <span className="text-slate-400">→</span>
                              <StatusBadge value={ch.to} />
                            </div>
                          ))}
                        </div>
                      ) : (
                        <p className="text-[11px] text-slate-500">
                          No variance rule severities changed under these thresholds.
                        </p>
                      )}
                    </div>
                  )}
                </section>
              )}

              {/* Extracted Fields & Evidence */}
              <section>
                <h3 className="mb-2 text-sm font-semibold text-slate-900">
                  Extracted Fields & Evidence
                </h3>
                {fieldRows.length === 0 ? (
                  <p className="text-xs text-slate-500">
                    Extraction has not completed for this invoice yet.
                  </p>
                ) : (
                  <div className="overflow-x-auto rounded-xl border border-slate-200">
                    <table className="w-full text-left text-xs">
                      <thead>
                        <tr className="border-b border-slate-200 bg-slate-50 text-slate-500">
                          <th className="px-3 py-2 font-medium">Field</th>
                          <th className="px-3 py-2 font-medium">Value</th>
                          <th className="px-3 py-2 font-medium">Confidence</th>
                          <th className="px-3 py-2 font-medium">Evidence</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-slate-100">
                        {fieldRows.map(({ label, field, isMoney }) => (
                          <tr key={label}>
                            <td className="px-3 py-2 font-medium text-slate-700">{label}</td>
                            <td className="px-3 py-2 font-mono text-slate-900">
                              {field.value === null
                                ? "null"
                                : isMoney && typeof field.value === "number"
                                  ? formatMoney(field.value, currency)
                                  : String(field.value)}
                              {field.needs_review && (
                                <span className="ml-1.5 rounded bg-amber-100 px-1.5 py-0.5 font-sans text-[10px] font-medium text-amber-800">
                                  Review
                                </span>
                              )}
                            </td>
                            <td className="px-3 py-2">
                              <StatusBadge value={field.confidence} />
                            </td>
                            <td className="px-3 py-2 text-slate-500">
                              {field.evidence || "—"}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}

                {ext && ext.extraction_notes.length > 0 && (
                  <div className="mt-3 rounded-lg border border-amber-200 bg-amber-50/70 px-3 py-2 text-xs text-amber-900">
                    <div className="font-semibold">Extraction Notes</div>
                    <ul className="mt-1 list-disc space-y-0.5 pl-4">
                      {ext.extraction_notes.map((note, idx) => (
                        <li key={idx}>{note}</li>
                      ))}
                    </ul>
                  </div>
                )}
              </section>

              {/* Extracted Line Items */}
              {ext && ext.line_items.length > 0 && (
                <section>
                  <h3 className="mb-2 text-sm font-semibold text-slate-900">
                    Extracted Line Items ({ext.line_items.length})
                  </h3>
                  <div className="overflow-x-auto rounded-xl border border-slate-200">
                    <table className="w-full text-left text-xs">
                      <thead>
                        <tr className="border-b border-slate-200 bg-slate-50 text-slate-500">
                          <th className="px-3 py-2 font-medium">Description</th>
                          <th className="px-3 py-2 text-right font-medium">Qty</th>
                          <th className="px-3 py-2 text-right font-medium">Unit Price</th>
                          <th className="px-3 py-2 text-right font-medium">Line Total</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-slate-100">
                        {ext.line_items.map((item, idx) => (
                          <tr key={idx}>
                            <td className="px-3 py-2 text-slate-800">{item.description || "—"}</td>
                            <td className="px-3 py-2 text-right font-mono text-slate-700">
                              {item.quantity ?? "—"}
                            </td>
                            <td className="px-3 py-2 text-right font-mono text-slate-700">
                              {formatMoney(item.unit_price, currency)}
                            </td>
                            <td className="px-3 py-2 text-right font-mono font-medium text-slate-900">
                              {formatMoney(item.line_total, currency)}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </section>
              )}

              {/* Validation Findings Grouped by Run */}
              <section>
                <h3 className="mb-2 text-sm font-semibold text-slate-900">
                  Validation Findings by Run ({detail.findings.length})
                </h3>
                {findingsByRun.length === 0 ? (
                  <p className="text-xs text-slate-500">No findings recorded yet.</p>
                ) : (
                  <div className="space-y-2.5">
                    {findingsByRun.map((group) => {
                      const isOpen = Boolean(expandedRuns[group.runId]);
                      return (
                        <div
                          key={group.runId}
                          className="overflow-hidden rounded-xl border border-slate-200 bg-white"
                        >
                          <button
                            type="button"
                            onClick={() =>
                              setExpandedRuns((prev) => ({
                                ...prev,
                                [group.runId]: !prev[group.runId],
                              }))
                            }
                            className="flex w-full items-center justify-between gap-2 bg-slate-50 px-3.5 py-2.5 text-left text-xs hover:bg-slate-100"
                          >
                            <div className="flex flex-wrap items-center gap-2">
                              {isOpen ? (
                                <ChevronDown className="h-4 w-4 text-slate-500" />
                              ) : (
                                <ChevronRight className="h-4 w-4 text-slate-500" />
                              )}
                              <span className="font-semibold text-slate-900">
                                Run #{group.runId}
                              </span>
                              {group.status && <StatusBadge value={group.status} />}
                              {group.decision && <StatusBadge value={group.decision} />}
                            </div>
                            <span className="text-slate-500">
                              {group.findings.length} finding(s)
                              {group.startedAt ? ` · ${formatTime(group.startedAt)}` : ""}
                            </span>
                          </button>

                          {isOpen && (
                            <div className="space-y-2 p-3">
                              {group.findings.length === 0 ? (
                                <p className="text-xs text-slate-500">No findings in this run.</p>
                              ) : (
                                group.findings.map((f) => (
                                  <div
                                    key={f.id}
                                    className="rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-xs"
                                  >
                                    <div className="flex items-start gap-2">
                                      <StatusBadge value={f.severity} />
                                      <div className="min-w-0 flex-1">
                                        <div className="font-mono text-[11px] font-semibold text-slate-900">
                                          {f.rule_code}
                                          <span className="ml-1.5 font-sans font-normal text-slate-500">
                                            · {f.rule_name}
                                          </span>
                                        </div>
                                        <p className="mt-0.5 text-slate-700">{f.message}</p>
                                        {f.suggested_action && (
                                          <p className="mt-1 text-[11px] text-slate-500">
                                            Action: {f.suggested_action}
                                          </p>
                                        )}
                                        {f.evidence_json &&
                                          Object.keys(f.evidence_json).length > 0 && (
                                            <details className="mt-1.5">
                                              <summary className="cursor-pointer text-[11px] font-medium text-slate-500 hover:text-slate-800">
                                                Evidence JSON
                                              </summary>
                                              <pre className="mt-1 overflow-x-auto rounded border border-slate-200 bg-white p-2 text-[10px] text-slate-700">
                                                {JSON.stringify(f.evidence_json, null, 2)}
                                              </pre>
                                            </details>
                                          )}
                                      </div>
                                    </div>
                                  </div>
                                ))
                              )}
                            </div>
                          )}
                        </div>
                      );
                    })}
                  </div>
                )}
              </section>

              {/* Notification Draft */}
              {detail.notification_draft && (
                <section className="rounded-xl border border-slate-200 bg-white p-4">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <Mail className="h-4 w-4 text-slate-600" />
                      <h3 className="text-sm font-semibold text-slate-900">
                        Notification Draft
                      </h3>
                      <span className="rounded-full bg-slate-100 px-2 py-0.5 text-[10px] font-medium text-slate-600">
                        {detail.notification_draft.template_type}
                      </span>
                      <span className="rounded-full bg-amber-50 px-2 py-0.5 text-[10px] font-medium text-amber-800">
                        Draft only · not sent
                      </span>
                    </div>
                    <button
                      type="button"
                      onClick={() => void handleCopyDraft()}
                      className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50"
                    >
                      {copied ? (
                        <>
                          <Check className="h-3.5 w-3.5 text-emerald-600" /> Copied
                        </>
                      ) : (
                        <>
                          <Copy className="h-3.5 w-3.5" /> Copy Draft
                        </>
                      )}
                    </button>
                  </div>

                  <div className="mt-3 space-y-1.5 rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs">
                    <div>
                      <span className="font-semibold text-slate-600">To:</span>{" "}
                      <span className="text-slate-900">
                        {detail.notification_draft.to.join(", ") || "—"}
                      </span>
                    </div>
                    <div>
                      <span className="font-semibold text-slate-600">Subject:</span>{" "}
                      <span className="font-medium text-slate-900">
                        {detail.notification_draft.subject}
                      </span>
                    </div>
                    <pre className="mt-2 whitespace-pre-wrap border-t border-slate-200 pt-2 font-sans text-xs leading-relaxed text-slate-800">
                      {detail.notification_draft.body}
                    </pre>
                  </div>
                </section>
              )}

              {/* Raw Decision Evidence */}
              {detail.decision_evidence && (
                <details className="rounded-xl border border-slate-200 bg-white px-4 py-3">
                  <summary className="cursor-pointer text-xs font-semibold text-slate-700">
                    Decision Evidence & Ledger Snapshot (JSON)
                  </summary>
                  <pre className="mt-2 overflow-x-auto rounded-lg bg-slate-950 p-3 text-[11px] text-slate-100">
                    {JSON.stringify(detail.decision_evidence, null, 2)}
                  </pre>
                </details>
              )}
            </>
          )}
        </div>
      </div>
    </div>
  );
}