import { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertCircle,
  Check,
  CheckCircle2,
  Clock,
  Copy,
  Loader2,
  Mail,
  Radio,
  RefreshCw,
  SkipForward,
  WifiOff,
} from "lucide-react";
import { api, formatMoney, formatTime } from "../api.ts";
import type {
  ExtractedInvoicePayload,
  NotificationDraft,
  ProcessingEvent,
  ProcessingRunSummary,
  RunDetail,
  StageName,
  StageStatus,
  ValidationFinding,
} from "../types.ts";
import { StatusBadge } from "../components/StatusBadge.tsx";

interface Props {
  activeRunId: number | null;
  onSelectRun: (runId: number | null) => void;
}

type StreamState =
  | "idle"
  | "connecting"
  | "live"
  | "stream_complete"
  | "completed"
  | "failed"
  | "disconnected";

const STAGE_META: Array<{ stage: StageName; label: string }> = [
  { stage: "INGEST", label: "1. Ingest" },
  { stage: "EXTRACT", label: "2. Extract" },
  { stage: "VALIDATE", label: "3. Validate" },
  { stage: "MATCH", label: "4. Match" },
  { stage: "DECIDE", label: "5. Decide" },
  { stage: "NOTIFY", label: "6. Notify" },
];

function asRecord(val: unknown): Record<string, unknown> | null {
  return typeof val === "object" && val !== null && !Array.isArray(val)
    ? (val as Record<string, unknown>)
    : null;
}

function formatDuration(startIso: string | null, endIso: string | null): string | null {
  if (!startIso || !endIso) return null;
  const ms = Math.max(0, new Date(endIso).getTime() - new Date(startIso).getTime());
  if (!Number.isFinite(ms)) return null;
  return ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(2)} s`;
}

function partitionFindings(findings: ValidationFinding[]) {
  const validateFindings: ValidationFinding[] = [];
  const matchFindings: ValidationFinding[] = [];
  const decideFindings: ValidationFinding[] = [];

  for (const f of findings) {
    if (f.rule_code.startsWith("PO_")) {
      matchFindings.push(f);
    } else if (f.rule_code.startsWith("LEDGER_")) {
      decideFindings.push(f);
    } else {
      validateFindings.push(f);
    }
  }
  return { validateFindings, matchFindings, decideFindings };
}

function renderStageIcon(status: StageStatus | "SKIPPED") {
  if (status === "COMPLETED") return <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-600" />;
  if (status === "RUNNING")
    return <Loader2 className="h-4 w-4 shrink-0 animate-spin text-sky-600" />;
  if (status === "FAILED") return <AlertCircle className="h-4 w-4 shrink-0 text-rose-600" />;
  if (status === "SKIPPED") return <SkipForward className="h-4 w-4 shrink-0 text-slate-400" />;
  return <Clock className="h-4 w-4 shrink-0 text-slate-400" />;
}

export function LiveProcessingPage({ activeRunId, onSelectRun }: Props) {
  const [runs, setRuns] = useState<ProcessingRunSummary[]>([]);
  const [selectedRunId, setSelectedRunId] = useState<number | null>(activeRunId);
  const [runDetail, setRunDetail] = useState<RunDetail | null>(null);
  const [streamState, setStreamState] = useState<StreamState>("idle");
  const [error, setError] = useState<string | null>(null);
  const [copiedDraft, setCopiedDraft] = useState(false);
  const [reconnectNonce, setReconnectNonce] = useState(0);

  const [retrying, setRetrying] = useState(false);

  async function handleRetry(invoiceId: number) {
    setRetrying(true);
    setError(null);
    try {
      const run = await api.startProcessing(invoiceId);
      setSelectedRunId(run.run_id);
      onSelectRun(run.run_id);
      void refreshRuns();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Retry failed.");
    } finally {
      setRetrying(false);
    }
  }

  // Sync external navigation into local selection
  useEffect(() => {
    if (activeRunId !== null) {
      setSelectedRunId(activeRunId);
    }
  }, [activeRunId]);

  const refreshRuns = useCallback(async () => {
    try {
      const res = await api.listRuns();
      setRuns(res.runs);
      setSelectedRunId((prev) => {
        if (prev !== null) return prev;
        return activeRunId ?? res.runs[0]?.id ?? null;
      });
    } catch {
      // Errors on active run fetch are surfaced below.
    }
  }, [activeRunId]);

  useEffect(() => {
    void refreshRuns();
  }, [refreshRuns, activeRunId]);

  // Load selected run and open SSE stream only if still active (PENDING / RUNNING)
  useEffect(() => {
    if (selectedRunId === null) {
      setRunDetail(null);
      setStreamState("idle");
      return;
    }

    let cancelled = false;
    let source: EventSource | null = null;

    setError(null);
    setCopiedDraft(false);
    setStreamState("connecting");

    const openStream = () => {
      source = new EventSource(`/api/runs/${selectedRunId}/stream`);

      source.onopen = () => {
        if (!cancelled) setStreamState("live");
      };

      source.addEventListener("stage_update", (ev: MessageEvent<string>) => {
        if (cancelled) return;
        try {
          const updatedEvent = JSON.parse(ev.data) as ProcessingEvent;
          setRunDetail((prev) => {
            if (!prev || prev.id !== selectedRunId) return prev;
            const others = prev.events.filter((e) => e.stage !== updatedEvent.stage);
            const merged = [...others, updatedEvent].sort((a, b) => a.id - b.id);
            const nextStatus =
              prev.status === "PENDING" && updatedEvent.status === "RUNNING"
                ? "RUNNING"
                : prev.status;
            return {
              ...prev,
              status: nextStatus,
              current_stage:
                updatedEvent.status === "RUNNING" ? updatedEvent.stage : prev.current_stage,
              events: merged,
            };
          });
        } catch {
          // Ignore malformed frame.
        }
      });

      source.addEventListener("findings_update", (ev: MessageEvent<string>) => {
        if (cancelled) return;
        try {
          const payload = JSON.parse(ev.data) as { findings: ValidationFinding[] };
          setRunDetail((prev) => {
            if (!prev || prev.id !== selectedRunId) return prev;
            return { ...prev, findings: payload.findings };
          });
        } catch {
          // Ignore malformed frame.
        }
      });

      source.addEventListener("run_complete", (ev: MessageEvent<string>) => {
        if (cancelled) return;
        try {
          const done = JSON.parse(ev.data) as ProcessingRunSummary & {
            findings: ValidationFinding[];
            decision_reason: string | null;
            suggested_next_action: string | null;
            notification_draft: NotificationDraft | null;
          };
          setRunDetail((prev) => {
            if (!prev || prev.id !== selectedRunId) return prev;
            return {
              ...prev,
              ...done,
              events: prev.events,
              findings: done.findings ?? prev.findings,
              notification_draft: done.notification_draft ?? prev.notification_draft,
              decision_reason: done.decision_reason ?? prev.decision_reason,
              suggested_next_action: done.suggested_next_action ?? prev.suggested_next_action,
            };
          });
          setStreamState(done.status === "FAILED" ? "failed" : "stream_complete");
          void refreshRuns();
        } catch {
          setStreamState("disconnected");
        } finally {
          source?.close();
          source = null;
        }
      });

      source.addEventListener("error", (ev: Event) => {
        if (cancelled) return;
        const msgEvent = ev as MessageEvent<string>;
        if (typeof msgEvent.data === "string" && msgEvent.data) {
          try {
            const payload = JSON.parse(msgEvent.data) as { message?: string };
            if (payload.message) setError(payload.message);
          } catch {
            // Fall through to generic disconnect state.
          }
        }
        setStreamState("disconnected");
        source?.close();
        source = null;
      });
    };

    void api
      .getRunDetail(selectedRunId)
      .then((detail) => {
        if (cancelled) return;
        setRunDetail(detail);

        if (detail.status === "COMPLETED") {
          setStreamState("completed");
        } else if (detail.status === "FAILED") {
          setStreamState("failed");
        } else {
          openStream();
        }
      })
      .catch((err) => {
        if (cancelled) return;
        setError(err instanceof Error ? err.message : "Failed to load processing run.");
        setStreamState("disconnected");
      });

    return () => {
      cancelled = true;
      source?.close();
    };
  }, [selectedRunId, reconnectNonce, refreshRuns]);

  const eventByStage = useMemo(() => {
    const map = new Map<StageName, ProcessingEvent>();
    for (const ev of runDetail?.events ?? []) {
      map.set(ev.stage, ev);
    }
    return map;
  }, [runDetail?.events]);

  const { validateFindings, matchFindings, decideFindings } = useMemo(
    () => partitionFindings(runDetail?.findings ?? []),
    [runDetail?.findings]
  );

  const stage6Draft = useMemo<NotificationDraft | null>(() => {
    if (runDetail?.notification_draft) return runDetail.notification_draft;
    const out = asRecord(eventByStage.get("NOTIFY")?.output_json);
    if (out && typeof out.subject === "string" && typeof out.body === "string") {
      return out as unknown as NotificationDraft;
    }
    return null;
  }, [runDetail?.notification_draft, eventByStage]);

  async function handleCopyDraft(draft: NotificationDraft) {
    const text = `To: ${draft.to.join(", ")}\nSubject: ${draft.subject}\n\n${draft.body}`;
    try {
      await navigator.clipboard.writeText(text);
      setCopiedDraft(true);
      window.setTimeout(() => setCopiedDraft(false), 2000);
    } catch {
      setCopiedDraft(false);
    }
  }

  function renderStreamBadge() {
    if (streamState === "live") {
      return (
        <span className="inline-flex items-center gap-1.5 rounded-full border border-sky-200 bg-sky-50 px-2.5 py-1 text-xs font-medium text-sky-700">
          <Radio className="h-3.5 w-3.5 animate-pulse" />
          Live Stream
        </span>
      );
    }
    if (streamState === "connecting") {
      return (
        <span className="inline-flex items-center gap-1.5 rounded-full border border-slate-200 bg-white px-2.5 py-1 text-xs font-medium text-slate-600">
          <Loader2 className="h-3.5 w-3.5 animate-spin" />
          Connecting...
        </span>
      );
    }
    if (streamState === "stream_complete") {
      return (
        <span className="inline-flex items-center gap-1.5 rounded-full border border-emerald-200 bg-emerald-50 px-2.5 py-1 text-xs font-medium text-emerald-700">
          <CheckCircle2 className="h-3.5 w-3.5" />
          Stream Complete
        </span>
      );
    }
    if (streamState === "completed") {
      return (
        <span className="inline-flex items-center gap-1.5 rounded-full border border-slate-200 bg-white px-2.5 py-1 text-xs font-medium text-slate-700">
          Completed
        </span>
      );
    }
    if (streamState === "failed") {
      return (
        <span className="inline-flex items-center gap-1.5 rounded-full border border-rose-200 bg-rose-50 px-2.5 py-1 text-xs font-medium text-rose-700">
          Failed
        </span>
      );
    }
    if (streamState === "disconnected") {
      return (
        <div className="inline-flex items-center gap-2">
          <span className="inline-flex items-center gap-1.5 rounded-full border border-amber-200 bg-amber-50 px-2.5 py-1 text-xs font-medium text-amber-800">
            <WifiOff className="h-3.5 w-3.5" />
            Disconnected
          </span>
          <button
            type="button"
            onClick={() => setReconnectNonce((n) => n + 1)}
            className="inline-flex items-center gap-1 rounded-lg border border-slate-300 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50"
          >
            <RefreshCw className="h-3 w-3" />
            Reconnect
          </button>
        </div>
      );
    }
    return null;
  }

  function renderFindingsList(items: ValidationFinding[]) {
    if (items.length === 0) return null;
    return (
      <div className="mt-3 space-y-2">
        {items.map((f) => (
          <div
            key={f.id}
            className="flex items-start gap-2.5 rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-xs"
          >
            <StatusBadge value={f.severity} />
            <div className="min-w-0 flex-1">
              <span className="font-mono text-[11px] font-semibold text-slate-900">
                {f.rule_code}:
              </span>{" "}
              <span className="text-slate-700">{f.message}</span>
            </div>
          </div>
        ))}
      </div>
    );
  }

  function renderExtractSummary(outputJson: Record<string, unknown> | null) {
    if (!outputJson) return null;
    const provider = typeof outputJson.provider === "string" ? outputJson.provider : null;
    const model = typeof outputJson.model === "string" ? outputJson.model : null;
    const extracted = asRecord(outputJson.extracted) as ExtractedInvoicePayload | null;
    if (!extracted) return null;

    const currency = extracted.currency?.value || "USD";
    const summaryCards: Array<{ label: string; value: string; confidence?: string }> = [
      {
        label: "Invoice #",
        value: extracted.invoice_number?.value ?? "null",
        confidence: extracted.invoice_number?.confidence,
      },
      {
        label: "Vendor",
        value: extracted.vendor_name?.value ?? "null",
        confidence: extracted.vendor_name?.confidence,
      },
      {
        label: "PO #",
        value: extracted.purchase_order_number?.value ?? "null",
        confidence: extracted.purchase_order_number?.confidence,
      },
      {
        label: "Date",
        value: extracted.invoice_date?.value ?? "null",
        confidence: extracted.invoice_date?.confidence,
      },
      {
        label: "Total",
        value:
          extracted.total_amount?.value !== null && extracted.total_amount?.value !== undefined
            ? formatMoney(extracted.total_amount.value, currency)
            : "null",
        confidence: extracted.total_amount?.confidence,
      },
      {
        label: "Currency",
        value: extracted.currency?.value ?? "null",
        confidence: extracted.currency?.confidence,
      },
    ];

    return (
      <div className="mt-3 space-y-2.5">
        <div className="flex flex-wrap items-center gap-2 text-[11px] text-slate-500">
          {provider && (
            <span className="rounded bg-slate-100 px-2 py-0.5 font-mono text-slate-700">
              {provider}
            </span>
          )}
          {model && (
            <span className="rounded bg-slate-100 px-2 py-0.5 font-mono text-slate-700">
              {model}
            </span>
          )}
          <span>{extracted.line_items?.length ?? 0} line item(s)</span>
          {outputJson.cache_hit === true && (
            <span
              className="rounded-full border border-indigo-200 bg-indigo-50 px-2 py-0.5 font-semibold text-indigo-700"
              title="This exact file was read before, so the stored extraction was reused. Rules still ran fresh."
            >
              Cache hit
            </span>
          )}
        </div>

        <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
          {summaryCards.map((card) => (
            <div
              key={card.label}
              className="rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-xs"
            >
              <div className="flex items-center justify-between gap-2">
                <span className="text-[11px] font-medium text-slate-500">{card.label}</span>
                {card.confidence && <StatusBadge value={card.confidence} />}
              </div>
              <div className="mt-1 truncate font-mono text-xs font-semibold text-slate-900">
                {card.value}
              </div>
            </div>
          ))}
        </div>

        {extracted.extraction_notes && extracted.extraction_notes.length > 0 && (
          <div className="rounded-lg border border-amber-200 bg-amber-50/70 px-3 py-2 text-[11px] text-amber-900">
            <span className="font-semibold">Notes:</span>{" "}
            {extracted.extraction_notes.join(" · ")}
          </div>
        )}
      </div>
    );
  }

  return (
    <div className="space-y-6">
      {/* Header & Run Switcher */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold text-slate-900">Live Processing</h1>
          <p className="text-sm text-slate-500">
            Real-time 6-stage pipeline powered by Server-Sent Events from SQLite.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2.5">
          {renderStreamBadge()}
          <select
            value={selectedRunId ?? ""}
            onChange={(e) => {
              const next = e.target.value ? Number(e.target.value) : null;
              setSelectedRunId(next);
              onSelectRun(next);
            }}
            aria-label="Select processing run"
            className="max-w-xs rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 focus:border-slate-900 focus:outline-none"
          >
            {runs.length === 0 ? (
              <option value="">No processing runs yet</option>
            ) : (
              runs.map((r) => (
                <option key={r.id} value={r.id}>
                  Run #{r.id} — {r.original_filename} ({r.status})
                </option>
              ))
            )}
          </select>
        </div>
      </div>

      {error && (
        <div className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">
          {error}
        </div>
      )}

      {!runDetail ? (
        <div className="rounded-xl border border-slate-200 bg-white px-6 py-12 text-center text-sm text-slate-500">
          {selectedRunId
            ? "Loading processing run..."
            : "Upload or select a sample invoice to watch the 6-stage pipeline execute live."}
        </div>
      ) : (
        <>
          {/* Run Summary Card */}
          <section className="rounded-xl border border-slate-200 bg-white px-5 py-4">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div>
                <div className="text-sm font-semibold text-slate-900">
                  Run #{runDetail.id} · {runDetail.invoice_number || runDetail.original_filename}
                </div>
                <div className="mt-0.5 text-xs text-slate-500">
                  Started {formatTime(runDetail.started_at)} ·{" "}
                  {runDetail.test_mode ? "TEST_MODE fixture" : "Live Gemini extraction"}
                  {runDetail.completed_at
                    ? ` · Duration ${formatDuration(runDetail.started_at, runDetail.completed_at) ?? "—"}`
                    : ""}
                </div>
              </div>

              <div className="flex items-center gap-2">
                <StatusBadge value={runDetail.status} />
                <StatusBadge value={runDetail.decision} />
              </div>
            </div>

            {runDetail.error_message && (
              <div className="mt-3 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700">
                {runDetail.error_message}
              </div>
            )}
            {runDetail.status === "FAILED" && (
              <button
                type="button"
                disabled={retrying}
                onClick={() => void handleRetry(runDetail.invoice_id)}
                className="mt-3 inline-flex items-center gap-1.5 rounded-lg bg-slate-900 px-3 py-1.5 text-xs font-semibold text-white hover:bg-slate-800 disabled:bg-slate-300"
              >
                <RefreshCw className="h-3.5 w-3.5" />
                {retrying ? "Retrying..." : "Retry this invoice"}
              </button>
            )}
          </section>

          {/* 6-Stage Timeline beside the source document */}
          <div className="grid items-start gap-4 lg:grid-cols-5">
          <div className="space-y-3 lg:col-span-3">
            {STAGE_META.map(({ stage, label }) => {
              const ev = eventByStage.get(stage);
              const rawStatus: StageStatus = ev?.status ?? "PENDING";
              const effectiveStatus: StageStatus | "SKIPPED" =
                runDetail.status === "FAILED" && rawStatus === "PENDING" ? "SKIPPED" : rawStatus;
              const duration = ev ? formatDuration(ev.started_at, ev.completed_at) : null;
              const decideOut = stage === "DECIDE" ? asRecord(ev?.output_json) : null;
              const ledgerOut = decideOut ? asRecord(decideOut.ledger) : null;

              return (
                <section
                  key={stage}
                  className={`rounded-xl border bg-white px-5 py-4 ${
                    effectiveStatus === "SKIPPED"
                      ? "border-slate-200/80 opacity-75"
                      : "border-slate-200"
                  }`}
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      {renderStageIcon(effectiveStatus)}
                      <span className="text-sm font-semibold text-slate-900">{label}</span>
                      <StatusBadge value={effectiveStatus} />
                    </div>

                    <div className="text-xs text-slate-500">
                      {ev?.started_at ? `Start: ${formatTime(ev.started_at)}` : ""}
                      {ev?.completed_at ? ` · Done: ${formatTime(ev.completed_at)}` : ""}
                      {duration ? ` (${duration})` : ""}
                      {effectiveStatus === "SKIPPED" ? "Skipped after earlier failure" : ""}
                    </div>
                  </div>

                  {ev?.error_message && (
                    <div className="mt-2.5 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700">
                      {ev.error_message}
                    </div>
                  )}

                  {/* Stage 2 Extracted Fields Summary */}
                  {stage === "EXTRACT" && renderExtractSummary(ev?.output_json ?? null)}

                  {/* Stage 3 Live Validate Findings */}
                  {stage === "VALIDATE" && renderFindingsList(validateFindings)}

                  {/* Stage 4 Live Match Findings */}
                  {stage === "MATCH" && renderFindingsList(matchFindings)}

                  {/* Stage 5 Decision & Ledger */}
                  {stage === "DECIDE" && (decideOut || runDetail.decision_reason) && (
                    <div className="mt-3 space-y-2 rounded-lg border border-slate-200 bg-slate-50 px-3.5 py-2.5 text-xs">
                      <div className="flex flex-wrap items-center gap-2">
                        <StatusBadge
                          value={
                            typeof decideOut?.decision === "string"
                              ? decideOut.decision
                              : runDetail.decision
                          }
                        />
                        {typeof ledgerOut?.ledger_status === "string" && (
                          <StatusBadge value={ledgerOut.ledger_status} />
                        )}
                      </div>
                      <p className="text-slate-700">
                        {typeof decideOut?.reason === "string"
                          ? decideOut.reason
                          : runDetail.decision_reason}
                      </p>
                      {typeof runDetail.suggested_next_action === "string" && (
                        <p className="text-[11px] text-slate-500">
                          Next action: {runDetail.suggested_next_action}
                        </p>
                      )}
                      {renderFindingsList(decideFindings)}
                    </div>
                  )}

                  {/* Stage 6 Email Draft Preview */}
                  {stage === "NOTIFY" && stage6Draft && (
                    <div className="mt-3 rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex items-center gap-2">
                          <Mail className="h-3.5 w-3.5 text-slate-600" />
                          <span className="font-semibold text-slate-900">
                            {stage6Draft.template_type}
                          </span>
                          <span className="rounded-full bg-amber-100 px-2 py-0.5 text-[10px] font-medium text-amber-800">
                            Draft only · not sent
                          </span>
                        </div>
                        <button
                          type="button"
                          onClick={() => void handleCopyDraft(stage6Draft)}
                          className="inline-flex items-center gap-1 rounded border border-slate-200 bg-white px-2 py-0.5 text-[11px] font-medium text-slate-700 hover:bg-slate-100"
                        >
                          {copiedDraft ? (
                            <>
                              <Check className="h-3 w-3 text-emerald-600" /> Copied
                            </>
                          ) : (
                            <>
                              <Copy className="h-3 w-3" /> Copy Draft
                            </>
                          )}
                        </button>
                      </div>
                      <div className="mt-2 text-slate-700">
                        <span className="font-semibold">To:</span>{" "}
                        {stage6Draft.to.join(", ") || "—"}
                      </div>
                      <div className="mt-0.5 text-slate-700">
                        <span className="font-semibold">Subject:</span> {stage6Draft.subject}
                      </div>
                      <pre className="mt-2 whitespace-pre-wrap border-t border-slate-200 pt-2 font-sans text-xs leading-relaxed text-slate-800">
                        {stage6Draft.body}
                      </pre>
                    </div>
                  )}

                  {/* Raw Stage JSON */}
                  {ev?.output_json && (
                    <details className="mt-3">
                      <summary className="cursor-pointer text-xs font-medium text-slate-500 hover:text-slate-800">
                        Stage output JSON
                      </summary>
                      <pre className="mt-2 overflow-x-auto rounded-lg bg-slate-950 p-3 text-[11px] text-slate-100">
                        {JSON.stringify(ev.output_json, null, 2)}
                      </pre>
                    </details>
                  )}
                </section>
              );
            })}
          </div>

          <aside className="overflow-hidden rounded-xl border border-slate-200 bg-white lg:sticky lg:top-4 lg:col-span-2">
            <div className="truncate border-b border-slate-200 px-4 py-2.5 text-sm font-semibold text-slate-900">
              Source PDF · {runDetail.original_filename}
            </div>
            <iframe
              key={runDetail.invoice_id}
              src={api.invoicePdfUrl(runDetail.invoice_id)}
              title="Invoice being processed"
              className="h-[640px] w-full bg-slate-100"
            />
          </aside>
          </div>
        </>
      )}
    </div>
  );
}