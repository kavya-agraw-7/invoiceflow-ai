interface Props {
  value: string;
}

const STYLES: Record<string, string> = {
  // Decisions & review actions
  APPROVE: "bg-emerald-50 text-emerald-700 border-emerald-200",
  HOLD: "bg-amber-50 text-amber-800 border-amber-200",
  REJECT: "bg-rose-50 text-rose-700 border-rose-200",
  ERROR: "bg-rose-100 text-rose-800 border-rose-300",
  PENDING: "bg-slate-100 text-slate-600 border-slate-200",

  // Run & stage states
  RUNNING: "bg-sky-50 text-sky-700 border-sky-200",
  COMPLETED: "bg-emerald-50 text-emerald-700 border-emerald-200",
  FAILED: "bg-rose-50 text-rose-700 border-rose-200",
  SKIPPED: "bg-slate-100 text-slate-500 border-slate-200",
  OVERRIDE: "bg-indigo-50 text-indigo-700 border-indigo-200",

  // Rule severities
  INFO: "bg-slate-100 text-slate-700 border-slate-200",
  WARN: "bg-amber-50 text-amber-700 border-amber-200",

  // Vendor statuses
  ACTIVE: "bg-emerald-50 text-emerald-700 border-emerald-200",
  INACTIVE: "bg-slate-100 text-slate-600 border-slate-200",
  SUSPENDED: "bg-rose-50 text-rose-700 border-rose-200",

  // Purchase Order statuses
  OPEN: "bg-emerald-50 text-emerald-700 border-emerald-200",
  PARTIALLY_INVOICED: "bg-sky-50 text-sky-700 border-sky-200",
  CLOSED: "bg-slate-100 text-slate-700 border-slate-300",
  CANCELLED: "bg-rose-50 text-rose-700 border-rose-200",

  // Extraction confidence
  HIGH: "bg-emerald-50 text-emerald-700 border-emerald-200",
  MEDIUM: "bg-amber-50 text-amber-700 border-amber-200",
  LOW: "bg-orange-50 text-orange-700 border-orange-200",
  MISSING: "bg-rose-50 text-rose-700 border-rose-200",

  // Ledger states
  COMMITTED: "bg-emerald-50 text-emerald-700 border-emerald-200",
  NON_PO_EXCEPTION: "bg-indigo-50 text-indigo-700 border-indigo-200",
  ALREADY_COMMITTED_IDEMPOTENT: "bg-sky-50 text-sky-700 border-sky-200",
  ALREADY_COMMITTED_CONCURRENT: "bg-sky-50 text-sky-700 border-sky-200",
  NOT_APPLICABLE: "bg-slate-100 text-slate-600 border-slate-200",
  ABORTED_INSUFFICIENT_BALANCE: "bg-rose-50 text-rose-700 border-rose-200",
  ABORTED_PO_CANCELLED: "bg-rose-50 text-rose-700 border-rose-200",
  ABORTED_NON_POSITIVE_AMOUNT: "bg-rose-50 text-rose-700 border-rose-200",
  ABORTED_AMOUNT_DRIFT: "bg-amber-50 text-amber-800 border-amber-200",
  ABORTED_PO_DRIFT: "bg-amber-50 text-amber-800 border-amber-200",
};

export function StatusBadge({ value }: Props) {
  const key = (value || "").toUpperCase();
  const classes = STYLES[key] ?? "bg-slate-100 text-slate-700 border-slate-200";
  const label = key.replace(/_/g, " ");

  return (
    <span
      className={`inline-flex shrink-0 items-center whitespace-nowrap rounded-full border px-2 py-0.5 text-[11px] font-semibold tracking-wide ${classes}`}
    >
      {label}
    </span>
  );
}