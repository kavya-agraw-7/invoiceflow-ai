import type {
  AuditTrailResponse,
  DashboardStats,
  HealthResponse,
  InvoiceDetail,
  InvoiceSummary,
  ProcessingRunSummary,
  PurchaseOrder,
  PurchaseOrderDetail,
  ReviewPayload,
  ReviewResponse,
  RunDetail,
  SampleInvoice,
  SimulatePolicyResponse,
  Vendor,
} from "./types.ts";

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, init);
  if (!res.ok) {
    let detail = `Request failed (${res.status})`;
    try {
      const body = (await res.json()) as { detail?: string };
      if (body?.detail) detail = body.detail;
    } catch {
      // Keep status-based fallback message.
    }
    throw new Error(detail);
  }
  return (await res.json()) as T;
}

export const api = {
  getHealth: () => request<HealthResponse>("/api/health"),

  getDashboardStats: (signal?: AbortSignal) =>
    request<DashboardStats>("/api/dashboard/stats", { signal }),

  listInvoices: (params?: { decision?: string; search?: string }, signal?: AbortSignal) => {
    const qs = new URLSearchParams();
    if (params?.decision && params.decision !== "ALL") qs.set("decision", params.decision);
    if (params?.search?.trim()) qs.set("search", params.search.trim());
    const query = qs.toString() ? `?${qs.toString()}` : "";
    return request<{ invoices: InvoiceSummary[] }>(`/api/invoices${query}`, { signal });
  },

  getInvoiceDetail: (id: number) => request<InvoiceDetail>(`/api/invoices/${id}`),

  deleteInvoice: (id: number) =>
    request<{ status: string; invoice_id: number }>(`/api/invoices/${id}`, {
      method: "DELETE",
    }),

  uploadInvoice: (file: File) => {
    const form = new FormData();
    form.append("file", file);
    return request<InvoiceSummary>("/api/invoices/upload", {
      method: "POST",
      body: form,
    });
  },

  listSamples: () => request<{ samples: SampleInvoice[] }>("/api/samples"),

  samplePdfUrl: (filename: string) =>
    `/api/samples/${encodeURIComponent(filename)}/pdf`,

  selectSample: (filename: string) =>
    request<InvoiceSummary>("/api/invoices/select-sample", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ filename }),
    }),

  startProcessing: (invoiceId: number) =>
    request<{
      run_id: number;
      invoice_id: number;
      status: string;
      test_mode: boolean;
      stream_url: string;
    }>(`/api/invoices/${invoiceId}/process`, { method: "POST" }),

  reviewInvoice: (invoiceId: number, payload: ReviewPayload) =>
    request<ReviewResponse>(`/api/invoices/${invoiceId}/review`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),

  simulatePolicy: (
    invoiceId: number,
    payload: { approve_max_pct: number; hold_max_pct: number }
  ) =>
    request<SimulatePolicyResponse>(`/api/invoices/${invoiceId}/simulate-policy`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),

  listRuns: () => request<{ runs: ProcessingRunSummary[] }>("/api/runs?limit=50"),

  getRunDetail: (runId: number) => request<RunDetail>(`/api/runs/${runId}`),

  listVendors: () => request<{ vendors: Vendor[] }>("/api/vendors"),

  listPurchaseOrders: () =>
    request<{ purchase_orders: PurchaseOrder[] }>("/api/purchase-orders"),

  getPurchaseOrderDetail: (poId: number) =>
    request<PurchaseOrderDetail>(`/api/purchase-orders/${poId}`),

  getAuditTrail: (
    params?: { decision?: string; limit?: number },
    signal?: AbortSignal
  ) => {
    const qs = new URLSearchParams();
    if (params?.decision && params.decision !== "ALL") qs.set("decision", params.decision);
    if (params?.limit) qs.set("limit", String(params.limit));
    const query = qs.toString() ? `?${qs.toString()}` : "";
    return request<AuditTrailResponse>(`/api/audit-trail${query}`, { signal });
  },

  exportAuditCsvUrl: (decision?: string) => {
    if (decision && decision !== "ALL") {
      return `/api/audit-trail/export.csv?decision=${encodeURIComponent(decision)}`;
    }
    return "/api/audit-trail/export.csv";
  },

  resetDemoData: () =>
    request<{
      status: string;
      vendors_created: number;
      purchase_orders_created: number;
    }>("/api/admin/reset-demo", { method: "POST" }),

  invoicePdfUrl: (invoiceId: number) => `/api/invoices/${invoiceId}/pdf`,
};

export function formatMoney(amount: number | null | undefined, currency = "USD"): string {
  if (amount === null || amount === undefined) return "—";
  try {
    return new Intl.NumberFormat("en-US", {
      style: "currency",
      currency: currency || "USD",
      maximumFractionDigits: 2,
    }).format(amount);
  } catch {
    return `${currency} ${amount.toFixed(2)}`;
  }
}

export function formatTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  // The backend stores UTC without an offset; mark it so the browser converts to local time.
  const utc = /(Z|[+-]\d{2}:?\d{2})$/.test(iso) ? iso : `${iso}Z`;
  return new Date(utc).toLocaleString();
}