import { useCallback, useEffect, useState } from "react";
import { RefreshCw, X } from "lucide-react";
import { api, formatMoney, formatTime } from "../api.ts";
import type { PurchaseOrder, PurchaseOrderDetail, Vendor } from "../types.ts";
import { StatusBadge } from "../components/StatusBadge.tsx";

export function PurchaseOrdersPage() {
  const [orders, setOrders] = useState<PurchaseOrder[]>([]);
  const [vendors, setVendors] = useState<Vendor[]>([]);
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [selected, setSelected] = useState<PurchaseOrderDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [detailLoading, setDetailLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadOrders = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [res, vendorRes] = await Promise.all([api.listPurchaseOrders(), api.listVendors()]);
      setOrders(res.purchase_orders);
      setVendors(vendorRes.vendors);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load purchase orders.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadOrders();
  }, [loadOrders]);

  useEffect(() => {
    if (selectedId === null) return;
    function onKeyDown(e: KeyboardEvent) {
      if (e.key === "Escape") {
        setSelectedId(null);
        setSelected(null);
      }
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [selectedId]);

  async function inspectPO(poId: number) {
    setSelectedId(poId);
    setSelected(null);
    setDetailLoading(true);
    setError(null);
    try {
      const detail = await api.getPurchaseOrderDetail(poId);
      setSelected(detail);
    } catch (err) {
      setSelectedId(null);
      setError(err instanceof Error ? err.message : "Failed to load PO details.");
    } finally {
      setDetailLoading(false);
    }
  }

  function closeDrawer() {
    setSelectedId(null);
    setSelected(null);
  }

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold text-slate-900">Purchase Orders & Vendors</h1>
          <p className="text-sm text-slate-500">
            Track cumulative invoiced totals, remaining balances, and ledger commits.
          </p>
        </div>
        <button
          onClick={() => void loadOrders()}
          className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm font-medium text-slate-700 hover:bg-slate-50"
        >
          <RefreshCw className={`h-4 w-4 ${loading ? "animate-spin" : ""}`} />
          Refresh
        </button>
      </div>

      {error && (
        <div className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">
          {error}
        </div>
      )}

      <div className="rounded-xl border border-slate-200 bg-white">
        <div className="overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead>
              <tr className="border-b border-slate-200 bg-slate-50 text-xs text-slate-500">
                <th className="px-5 py-2.5 font-medium">PO Number</th>
                <th className="px-4 py-2.5 font-medium">Vendor</th>
                <th className="px-4 py-2.5 font-medium">Total Amount</th>
                <th className="px-4 py-2.5 font-medium">Previously Invoiced</th>
                <th className="px-4 py-2.5 font-medium">Remaining Balance</th>
                <th className="px-4 py-2.5 font-medium">Status</th>
                <th className="px-5 py-2.5 text-right font-medium">Inspect</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {orders.length === 0 ? (
                <tr>
                  <td colSpan={7} className="px-5 py-8 text-center text-slate-500">
                    {loading ? "Loading purchase orders..." : "No purchase orders found."}
                  </td>
                </tr>
              ) : (
                orders.map((po) => {
                  const pctUsed =
                    po.total_amount > 0
                      ? Math.round((po.invoiced_amount / po.total_amount) * 100)
                      : 0;
                  const barWidth = Math.min(100, Math.max(0, pctUsed));
                  const barTone =
                    pctUsed >= 100
                      ? "bg-rose-500"
                      : pctUsed >= 80
                        ? "bg-amber-500"
                        : "bg-slate-700";
                  const overBudget = po.remaining_balance < 0;

                  return (
                    <tr key={po.id} className="hover:bg-slate-50">
                      <td className="px-5 py-3 font-mono text-xs font-semibold text-slate-900">
                        {po.po_number}
                      </td>
                      <td className="px-4 py-3 text-slate-700">
                        <div>{po.vendor_name}</div>
                        <div className="text-xs text-slate-400">{po.description}</div>
                      </td>
                      <td className="px-4 py-3 font-medium text-slate-900">
                        {formatMoney(po.total_amount, po.currency)}
                        <div className="text-xs font-normal text-slate-400">
                          {po.tax_rate === null ? "Tax: not fixed" : `Tax: ${po.tax_rate}%`}
                        </div>
                      </td>
                      <td className="px-4 py-3 text-slate-700">
                        <div className="flex items-center justify-between gap-2 text-xs">
                          <span className="font-medium text-slate-800">
                            {formatMoney(po.invoiced_amount, po.currency)}
                          </span>
                          <span className="text-slate-400">{pctUsed}%</span>
                        </div>
                        <div className="mt-1 h-1.5 w-28 overflow-hidden rounded-full bg-slate-200">
                          <div className={`h-full ${barTone}`} style={{ width: `${barWidth}%` }} />
                        </div>
                      </td>
                      <td
                        className={`px-4 py-3 font-semibold ${
                          overBudget ? "text-rose-700" : "text-slate-900"
                        }`}
                      >
                        <div>{formatMoney(po.remaining_balance, po.currency)}</div>
                        {overBudget && (
                          <div className="text-[11px] font-medium text-rose-600">Over budget</div>
                        )}
                      </td>
                      <td className="px-4 py-3">
                        <StatusBadge value={po.status} />
                      </td>
                      <td className="px-5 py-3 text-right">
                        <button
                          onClick={() => void inspectPO(po.id)}
                          className="rounded-md border border-slate-200 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-100"
                        >
                          Details
                        </button>
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </div>

      <section className="rounded-xl border border-slate-200 bg-white">
        <h2 className="border-b border-slate-200 px-5 py-3.5 text-sm font-semibold text-slate-900">
          Approved Vendor Master
        </h2>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead>
              <tr className="border-b border-slate-200 bg-slate-50 text-xs text-slate-500">
                <th className="px-5 py-2.5 font-medium">Vendor</th>
                <th className="px-4 py-2.5 font-medium">Also known as</th>
                <th className="px-4 py-2.5 font-medium">Tax ID</th>
                <th className="px-4 py-2.5 font-medium">Terms</th>
                <th className="px-5 py-2.5 font-medium">Status</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {vendors.map((v) => (
                <tr key={v.id}>
                  <td className="px-5 py-3 font-medium text-slate-900">{v.name}</td>
                  <td className="px-4 py-3 text-xs text-slate-500">{v.aliases.join(", ") || "—"}</td>
                  <td className="px-4 py-3 font-mono text-xs text-slate-700">{v.tax_id ?? "—"}</td>
                  <td className="px-4 py-3 text-slate-700">Net {v.payment_terms_days}</td>
                  <td className="px-5 py-3">
                    <StatusBadge value={v.status} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      {selectedId !== null && (
        <div
          className="fixed inset-0 z-50 flex justify-end bg-slate-900/30"
          onClick={closeDrawer}
        >
          <div
            className="flex h-full w-full max-w-2xl flex-col bg-white shadow-xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-start justify-between gap-3 border-b border-slate-200 px-6 py-4">
              <div>
                <div className="flex items-center gap-2">
                  <h2 className="font-mono text-base font-semibold text-slate-900">
                    {selected?.po_number ?? `PO #${selectedId}`}
                  </h2>
                  {selected && <StatusBadge value={selected.status} />}
                </div>
                {selected && (
                  <>
                    <p className="mt-1 text-sm text-slate-600">{selected.description}</p>
                    <p className="mt-0.5 text-xs text-slate-500">
                      {selected.vendor.name} · Tax ID: {selected.vendor.tax_id ?? "—"} ·{" "}
                      {selected.vendor.email ?? "—"}
                    </p>
                  </>
                )}
              </div>
              <button
                onClick={closeDrawer}
                className="rounded-lg p-1.5 text-slate-400 hover:bg-slate-100 hover:text-slate-800"
                aria-label="Close PO detail drawer"
              >
                <X className="h-5 w-5" />
              </button>
            </div>

            <div className="flex-1 space-y-6 overflow-y-auto px-6 py-5">
              {detailLoading && (
                <p className="text-sm text-slate-500">Loading purchase order details...</p>
              )}

              {selected && (
                <>
                  <div className="grid grid-cols-3 gap-3 rounded-lg border border-slate-200 bg-slate-50 p-4 text-center">
                    <div>
                      <div className="text-[11px] font-medium text-slate-500">PO Total</div>
                      <div className="mt-0.5 text-sm font-semibold text-slate-900">
                        {formatMoney(selected.total_amount, selected.currency)}
                      </div>
                    </div>
                    <div>
                      <div className="text-[11px] font-medium text-slate-500">Invoiced</div>
                      <div className="mt-0.5 text-sm font-semibold text-slate-900">
                        {formatMoney(selected.invoiced_amount, selected.currency)}
                      </div>
                    </div>
                    <div>
                      <div className="text-[11px] font-medium text-slate-500">Remaining</div>
                      <div
                        className={`mt-0.5 text-sm font-semibold ${
                          selected.remaining_balance < 0 ? "text-rose-700" : "text-emerald-700"
                        }`}
                      >
                        {formatMoney(selected.remaining_balance, selected.currency)}
                      </div>
                    </div>
                  </div>

                  <section>
                    <h3 className="mb-2 text-sm font-semibold text-slate-900">
                      Ledger Commits ({selected.ledger_entries.length})
                    </h3>
                    {selected.ledger_entries.length === 0 ? (
                      <p className="text-xs text-slate-500">
                        No invoices committed against this PO yet.
                      </p>
                    ) : (
                      <div className="space-y-2">
                        {selected.ledger_entries.map((entry) => (
                          <div
                            key={entry.id}
                            className="flex items-center justify-between rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-xs"
                          >
                            <div>
                              <span className="font-medium text-slate-900">
                                {entry.invoice_number || `Invoice #${entry.invoice_id}`}
                              </span>
                              <div className="text-slate-500">
                                {entry.entry_type} · Run #{entry.run_id} ·{" "}
                                {formatTime(entry.created_at)}
                              </div>
                            </div>
                            <span className="font-semibold text-slate-900">
                              {formatMoney(entry.amount, selected.currency)}
                            </span>
                          </div>
                        ))}
                      </div>
                    )}
                  </section>

                  <section>
                    <h3 className="mb-2 text-sm font-semibold text-slate-900">
                      Linked Invoices ({selected.linked_invoices.length})
                    </h3>
                    {selected.linked_invoices.length === 0 ? (
                      <p className="text-xs text-slate-500">No invoices linked to this PO.</p>
                    ) : (
                      <div className="space-y-2">
                        {selected.linked_invoices.map((inv) => (
                          <div
                            key={inv.id}
                            className="flex items-center justify-between rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-xs"
                          >
                            <div>
                              <span className="font-medium text-slate-900">
                                {inv.extracted_invoice_number || inv.original_filename}
                              </span>
                              <div className="text-slate-500">{inv.invoice_date ?? "—"}</div>
                            </div>
                            <div className="flex items-center gap-2">
                              <span className="font-medium text-slate-900">
                                {formatMoney(inv.total_amount, inv.currency ?? selected.currency)}
                              </span>
                              <StatusBadge value={inv.decision} />
                            </div>
                          </div>
                        ))}
                      </div>
                    )}
                  </section>
                </>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}