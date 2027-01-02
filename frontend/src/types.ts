export type Decision = "PENDING" | "APPROVE" | "HOLD" | "REJECT" | "ERROR";
export type RunStatus = "PENDING" | "RUNNING" | "COMPLETED" | "FAILED";
export type StageName = "INGEST" | "EXTRACT" | "VALIDATE" | "MATCH" | "DECIDE" | "NOTIFY";
export type StageStatus = "PENDING" | "RUNNING" | "COMPLETED" | "FAILED";
export type Severity = "INFO" | "WARN" | "HOLD" | "REJECT";

export interface HealthResponse {
  status: string;
  app: string;
  version: string;
  test_mode: boolean;
  ai_provider: string;
  gemini_model: string;
  gemini_fallback_models: string[];
  gemini_api_configured: boolean;
  enable_demo_reset: boolean;
  tolerance_policy: {
    approve_max_pct: number;
    hold_max_pct: number;
  };
  database: {
    connected: boolean;
    vendors: number;
    purchase_orders: number;
  };
}

export interface NotificationDraft {
  template_type: string;
  status: string;
  auto_sent: boolean;
  to: string[];
  subject: string;
  body: string;
  generated_at: string;
}

export interface ExtractedField<T> {
  value: T | null;
  confidence: "HIGH" | "MEDIUM" | "LOW" | "MISSING";
  evidence: string | null;
  needs_review: boolean;
}

export interface ExtractedLineItem {
  description: string | null;
  quantity: number | null;
  unit_price: number | null;
  line_total: number | null;
}

export interface ExtractedInvoicePayload {
  invoice_number: ExtractedField<string>;
  invoice_date: ExtractedField<string>;
  vendor_name: ExtractedField<string>;
  vendor_tax_id: ExtractedField<string>;
  purchase_order_number: ExtractedField<string>;
  currency: ExtractedField<string>;
  line_items: ExtractedLineItem[];
  subtotal: ExtractedField<number>;
  tax_amount: ExtractedField<number>;
  tax_rate: ExtractedField<number>;
  total_amount: ExtractedField<number>;
  extraction_notes: string[];
}

export interface ValidationFinding {
  id: number;
  run_id: number;
  invoice_id: number;
  rule_code: string;
  rule_name: string;
  severity: Severity;
  passed: boolean;
  message: string;
  evidence_json: Record<string, unknown> | null;
  suggested_action: string | null;
  created_at: string | null;
}

export interface ProcessingEvent {
  id: number;
  run_id: number;
  stage: StageName;
  status: StageStatus;
  started_at: string | null;
  completed_at: string | null;
  output_json: Record<string, unknown> | null;
  error_message: string | null;
}

export interface ProcessingRunSummary {
  id: number;
  invoice_id: number;
  original_filename: string;
  invoice_number: string | null;
  vendor_name: string | null;
  decision: Decision;
  current_invoice_decision: Decision;
  status: RunStatus;
  current_stage: StageName | null;
  test_mode: boolean;
  started_at: string | null;
  completed_at: string | null;
  error_message: string | null;
}

export interface RunDetail extends ProcessingRunSummary {
  events: ProcessingEvent[];
  findings: ValidationFinding[];
  notification_draft: NotificationDraft | null;
  decision_reason: string | null;
  decision_evidence: Record<string, unknown> | null;
  suggested_next_action: string | null;
}

export interface ReviewActionRecord {
  id: number;
  reviewer_name: string;
  action: "APPROVE" | "REJECT";
  previous_decision: Decision;
  reason: string;
  ledger_status: string | null;
  created_at: string | null;
}

export interface AuditReviewAction extends ReviewActionRecord {
  invoice_id: number;
  invoice_number: string | null;
  original_filename: string;
}

export interface InvoiceSummary {
  id: number;
  original_filename: string;
  extracted_invoice_number: string | null;
  invoice_date: string | null;
  vendor_id: number | null;
  extracted_vendor_name: string | null;
  po_id: number | null;
  extracted_po_number: string | null;
  currency: string | null;
  total_amount: number | null;
  decision: Decision;
  decision_reason: string | null;
  suggested_next_action: string | null;
  is_synthetic: boolean;
  latest_run_id: number | null;
  created_at: string | null;
  updated_at: string | null;
}

export interface InvoiceDetail extends InvoiceSummary {
  file_hash: string;
  file_size_bytes: number;
  extracted_vendor_tax_id: string | null;
  subtotal: number | null;
  tax_amount: number | null;
  tax_rate: number | null;
  extracted_json: ExtractedInvoicePayload | null;
  decision_evidence: Record<string, unknown> | null;
  notification_draft: NotificationDraft | null;
  runs: Array<
    ProcessingRunSummary & {
      decision_reason: string | null;
      suggested_next_action: string | null;
      events: ProcessingEvent[];
    }
  >;
  findings: ValidationFinding[];
  review_actions: ReviewActionRecord[];
}

export interface DashboardStats {
  counts: {
    total: number;
    approved: number;
    held: number;
    rejected: number;
    errors: number;
    pending: number;
  };
  total_approved_amount: number;
  test_mode: boolean;
  gemini_model: string;
  enable_demo_reset: boolean;
  tolerance_policy: {
    approve_max_pct: number;
    hold_max_pct: number;
    note: string;
  };
  recent_runs: ProcessingRunSummary[];
}

export interface SampleInvoice {
  filename: string;
  size_bytes: number;
  label: string;
  is_synthetic: boolean;
}

export interface PurchaseOrder {
  id: number;
  po_number: string;
  vendor_id: number;
  vendor_name: string;
  description: string;
  currency: string;
  total_amount: number;
  invoiced_amount: number;
  remaining_balance: number;
  tax_rate: number | null;
  status: "OPEN" | "PARTIALLY_INVOICED" | "CLOSED" | "CANCELLED";
  is_synthetic: boolean;
  updated_at: string | null;
}

export interface Vendor {
  id: number;
  name: string;
  tax_id: string | null;
  aliases: string[];
  email: string | null;
  status: "ACTIVE" | "INACTIVE" | "SUSPENDED";
  payment_terms_days: number;
}

export interface LedgerEntry {
  id: number;
  po_id: number;
  invoice_id: number;
  invoice_number: string | null;
  run_id: number;
  amount: number;
  entry_type: "COMMIT" | "REVERSAL";
  created_at: string | null;
}

export interface PurchaseOrderDetail extends PurchaseOrder {
  vendor: {
    id: number;
    name: string;
    tax_id: string | null;
    email: string | null;
    status: string;
  };
  ledger_entries: LedgerEntry[];
  linked_invoices: InvoiceSummary[];
}

export interface AuditEntry extends ProcessingRunSummary {
  decision_reason: string | null;
  suggested_next_action: string | null;
  findings: ValidationFinding[];
}

export interface AuditTrailResponse {
  audit_entries: AuditEntry[];
  review_actions: AuditReviewAction[];
}

export interface ReviewPayload {
  reviewer_name: string;
  action: "APPROVE" | "REJECT";
  reason: string;
  po_id?: number | null;
  allow_non_po?: boolean;
}

export interface ReviewResponse {
  invoice_id: number;
  previous_decision: Decision;
  decision: Decision;
  po_id: number | null;
  ledger: Record<string, unknown>;
  review_id: number;
}

export interface SimulatePolicyResponse {
  invoice_id: number;
  current_decision: Decision;
  latest_run_decision: Decision;
  policy: {
    approve_max_pct: number;
    hold_max_pct: number;
  };
  simulated_decision: Decision;
  reason: string;
  changed_rules: Array<{
    rule_code: string;
    from: Severity;
    to: Severity;
  }>;
  note: string;
}