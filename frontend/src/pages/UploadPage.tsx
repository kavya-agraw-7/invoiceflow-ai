import { type DragEvent, useEffect, useRef, useState } from "react";
import { ExternalLink, FileText, Play, Upload, X } from "lucide-react";
import { api } from "../api.ts";
import type { InvoiceSummary, SampleInvoice } from "../types.ts";

interface Props {
  onRunStarted: (runId: number) => void;
}

const MAX_BYTES = 20 * 1024 * 1024;

export function UploadPage({ onRunStarted }: Props) {
  const inputRef = useRef<HTMLInputElement | null>(null);
  const [samples, setSamples] = useState<SampleInvoice[]>([]);
  const [dragging, setDragging] = useState(false);

  const [selectedSample, setSelectedSample] = useState<string | null>(null);
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [stagedInvoice, setStagedInvoice] = useState<InvoiceSummary | null>(null);
  const [previewUrl, setPreviewUrl] = useState<string | null>(null);

  const [starting, setStarting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api
      .listSamples()
      .then((res) => setSamples(res.samples))
      .catch(() => setSamples([]));
  }, []);

  useEffect(() => {
    return () => {
      if (previewUrl?.startsWith("blob:")) {
        URL.revokeObjectURL(previewUrl);
      }
    };
  }, [previewUrl]);

  function discardStagedIfAny() {
    if (stagedInvoice) {
      void api.deleteInvoice(stagedInvoice.id).catch(() => {});
      setStagedInvoice(null);
    }
  }

  function clearSelection() {
    discardStagedIfAny();
    setSelectedSample(null);
    setSelectedFile(null);
    setPreviewUrl(null);
    setError(null);
  }

  function handleFile(file: File) {
    if (starting) return;
    setError(null);

    if (!file.name.toLowerCase().endsWith(".pdf")) {
      clearSelection();
      setError("Only .pdf invoice files are accepted.");
      return;
    }
    if (file.size === 0) {
      clearSelection();
      setError("The selected PDF is empty.");
      return;
    }
    if (file.size > MAX_BYTES) {
      clearSelection();
      setError("File exceeds the 20 MB upload limit.");
      return;
    }

    discardStagedIfAny();
    setSelectedSample(null);
    setSelectedFile(file);
    setPreviewUrl(URL.createObjectURL(file));
  }

  function handleSelectSample(filename: string) {
    if (starting) return;
    setError(null);
    if (selectedSample !== filename) discardStagedIfAny();
    setSelectedFile(null);
    setSelectedSample(filename);
    setPreviewUrl(api.samplePdfUrl(filename));
  }

  async function handleStart() {
    if (starting || (!stagedInvoice && !selectedSample && !selectedFile)) return;
    setError(null);
    setStarting(true);

    try {
      let target = stagedInvoice;

      if (!target) {
        if (selectedSample) {
          target = await api.selectSample(selectedSample);
          setStagedInvoice(target);
        } else if (selectedFile) {
          try {
            target = await api.uploadInvoice(selectedFile);
            setStagedInvoice(target);
          } catch (uploadErr) {
            setSelectedFile(null);
            setPreviewUrl(null);
            throw uploadErr;
          }
        }
      }

      if (!target) return;
      const run = await api.startProcessing(target.id);
      onRunStarted(run.run_id);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to start processing.");
      setStarting(false);
    }
  }

  function onDrop(e: DragEvent<HTMLDivElement>) {
    e.preventDefault();
    setDragging(false);
    const file = e.dataTransfer.files?.[0];
    if (file) handleFile(file);
  }

  const activeName =
    stagedInvoice?.original_filename ?? selectedFile?.name ?? selectedSample ?? null;
  const canStart = Boolean(stagedInvoice || selectedSample || selectedFile);

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-xl font-semibold text-slate-900">Upload Invoice</h1>
        <p className="text-sm text-slate-500">
          Preview any PDF or synthetic sample before starting—records are created only when you click Start.
        </p>
      </div>

      {error && (
        <div className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">
          {error}
        </div>
      )}

      <div className="grid gap-6 lg:grid-cols-5">
        <div className="space-y-5 lg:col-span-2">
          <div
            onDragOver={(e) => {
              e.preventDefault();
              setDragging(true);
            }}
            onDragLeave={() => setDragging(false)}
            onDrop={onDrop}
            onClick={() => {
              if (!starting) inputRef.current?.click();
            }}
            className={`cursor-pointer rounded-xl border-2 border-dashed p-8 text-center transition ${
              dragging
                ? "border-slate-900 bg-slate-100"
                : "border-slate-300 bg-white hover:border-slate-400"
            }`}
          >
            <input
              ref={inputRef}
              type="file"
              accept=".pdf,application/pdf"
              className="hidden"
              onChange={(e) => {
                const file = e.target.files?.[0];
                if (file) handleFile(file);
                e.target.value = "";
              }}
            />
            <Upload className="mx-auto h-8 w-8 text-slate-400" />
            <p className="mt-3 text-sm font-medium text-slate-900">
              {selectedFile ? selectedFile.name : "Drop a PDF invoice here, or browse"}
            </p>
            <p className="mt-1 text-xs text-slate-500">
              PDF only · max 20 MB · unlocked, up to 15 pages
            </p>
          </div>

          <section className="rounded-xl border border-slate-200 bg-white p-4">
            <h2 className="mb-2 text-sm font-semibold text-slate-900">
              Synthetic Sample Invoices
            </h2>
            {samples.length === 0 ? (
              <p className="text-xs text-slate-500">
                No PDFs found in <code>sample_data/pdfs/</code>. Run{" "}
                <code>python scripts/generate_samples.py</code>.
              </p>
            ) : (
              <div className="max-h-72 space-y-1.5 overflow-y-auto pr-1">
                {samples.map((s) => (
                  <button
                    key={s.filename}
                    disabled={starting}
                    onClick={() => handleSelectSample(s.filename)}
                    className={`flex w-full items-center justify-between rounded-lg border px-3 py-2 text-left text-xs transition ${
                      selectedSample === s.filename
                        ? "border-slate-900 bg-slate-50"
                        : "border-slate-200 hover:bg-slate-50"
                    }`}
                  >
                    <span className="flex items-center gap-2 font-medium text-slate-800">
                      <FileText className="h-3.5 w-3.5 text-slate-400" />
                      {s.label}
                    </span>
                    <span className="text-slate-400">
                      {Math.max(1, Math.round(s.size_bytes / 1024))} KB
                    </span>
                  </button>
                ))}
              </div>
            )}
          </section>

          <button
            disabled={!canStart || starting}
            onClick={() => void handleStart()}
            className="inline-flex w-full items-center justify-center gap-2 rounded-lg bg-slate-900 px-4 py-2.5 text-sm font-medium text-white hover:bg-slate-800 disabled:cursor-not-allowed disabled:bg-slate-300"
          >
            <Play className="h-4 w-4" />
            {starting ? "Starting pipeline..." : "Start Invoice Processing"}
          </button>
        </div>

        <div className="rounded-xl border border-slate-200 bg-white lg:col-span-3">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 px-4 py-3">
            <span className="text-sm font-semibold text-slate-900">Document Preview</span>
            {activeName && (
              <div className="flex items-center gap-2">
                <span className="text-xs text-slate-500">
                  {stagedInvoice ? `Staged #${stagedInvoice.id} · ` : "Preview · "}
                  {activeName}
                </span>
                {previewUrl && (
                  <a
                    href={previewUrl}
                    target="_blank"
                    rel="noreferrer"
                    className="inline-flex items-center gap-1 rounded border border-slate-200 px-2 py-0.5 text-[11px] font-medium text-slate-700 hover:bg-slate-50"
                  >
                    Open PDF <ExternalLink className="h-3 w-3" />
                  </a>
                )}
                {!starting && (
                  <button
                    onClick={clearSelection}
                    className="rounded p-0.5 text-slate-400 hover:bg-slate-100 hover:text-slate-700"
                    aria-label="Clear selected invoice"
                  >
                    <X className="h-3.5 w-3.5" />
                  </button>
                )}
              </div>
            )}
          </div>
          {previewUrl ? (
            <iframe
              key={previewUrl}
              src={previewUrl}
              title="Invoice PDF preview"
              className="h-[540px] w-full rounded-b-xl bg-slate-100"
            />
          ) : (
            <div className="flex h-[540px] items-center justify-center px-6 text-center text-sm text-slate-400">
              Select a synthetic sample or drop a PDF invoice to preview it here.
            </div>
          )}
        </div>
      </div>
    </div>
  );
}