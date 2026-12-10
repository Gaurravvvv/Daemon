"use client";

import React, { useState, useEffect, useRef, use } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { StyledSelect } from "@/components/styled-select";

interface EventLog {
  timestamp: string;
  source: string;
  level: string;
  message: string;
  worker_id?: string;
}

interface PreviewSample {
  doc_id: string;
  status: "retained" | "dropped";
  drop_reason?: string | null;
  dirty_snippet: string;
  clean_snippet: string;
  dirty_chars?: number;
  clean_chars?: number;
  estimated_tokens?: number;
}

export default function OrchestratorJobDetails({ params }: { params: Promise<{ id: string }> }) {
  const router = useRouter();
  const resolvedParams = use(params);
  const [job, setJob] = useState<any>(null);
  const [events, setEvents] = useState<EventLog[]>([]);
  const [logSearch, setLogSearch] = useState("");
  const [levelFilter, setLevelFilter] = useState("ALL");
  const [copiedLogs, setCopiedLogs] = useState(false);
  const [previewSamples, setPreviewSamples] = useState<PreviewSample[]>([]);
  const [selectedSampleIdx, setSelectedSampleIdx] = useState<number>(0);
  const [previewFilter, setPreviewFilter] = useState<"all" | "retained" | "dropped">("all");
  const hasFetchedPreviewRef = useRef<boolean>(false);
  const lastTimestampRef = useRef<string | null>(null);
  const terminalLogsRef = useRef<HTMLDivElement>(null);

  const handleHalt = async () => {
    if (!job) return;
    try {
      await fetch(`http://127.0.0.1:8000/api/v1/jobs/${resolvedParams.id}/halt`, {
        method: "PUT",
      });
      setJob({ ...job, status: "halted" });
    } catch (e) {
      console.error("Failed to halt job", e);
    }
  };

  // Poll job status
  useEffect(() => {
    const fetchJob = async () => {
      try {
        const res = await fetch(`http://127.0.0.1:8000/api/v1/jobs/${resolvedParams.id}`);
        if (!res.ok) {
           if (res.status === 404) router.push("/orchestrator");
           return;
        }
        setJob(await res.json());
      } catch (e) { /* retry next interval */ }
    };
    fetchJob();
    const interval = setInterval(fetchJob, 3000);
    return () => clearInterval(interval);
  }, [resolvedParams.id, router]);

  // Poll real events from the API
  useEffect(() => {
    const fetchEvents = async () => {
      try {
        const url = lastTimestampRef.current
          ? `http://127.0.0.1:8000/api/v1/jobs/${resolvedParams.id}/events?after=${encodeURIComponent(lastTimestampRef.current)}`
          : `http://127.0.0.1:8000/api/v1/jobs/${resolvedParams.id}/events`;
        const res = await fetch(url);
        if (!res.ok) return;
        const data = await res.json();
        const newEvents: EventLog[] = data.events || [];
        if (newEvents.length > 0) {
          setEvents(prev => [...prev, ...newEvents]);
          lastTimestampRef.current = newEvents[newEvents.length - 1].timestamp;
        }
      } catch (e) { /* retry next interval */ }
    };
    fetchEvents();
    const interval = setInterval(fetchEvents, 2000);
    return () => clearInterval(interval);
  }, [resolvedParams.id]);

  // Auto-scroll terminal internally
  useEffect(() => {
    if (terminalLogsRef.current) {
      terminalLogsRef.current.scrollTop = terminalLogsRef.current.scrollHeight;
    }
  }, [events]);

  // Populate or fetch dirty-vs-clean preview samples for completed unstructured jobs
  useEffect(() => {
    hasFetchedPreviewRef.current = false;
    setPreviewSamples([]);
    setSelectedSampleIdx(0);
    setPreviewFilter("all");
  }, [resolvedParams.id]);

  useEffect(() => {
    if (!job) return;
    const inlineSamples = job.audit_summary?.preview_samples;
    if (Array.isArray(inlineSamples) && inlineSamples.length > 0) {
      setPreviewSamples(inlineSamples);
      return;
    }

    const isUnstructured = Boolean(
      job.audit_summary?.dataset_type?.toLowerCase().includes("unstructured") ||
        (job.audit_summary && "documents_retained" in job.audit_summary) ||
        ["text_cleaning", "text", "jsonl", "ndjson", "unstructured", "corpus", "llm_prep"].includes(
          (job.job_type || "").toLowerCase()
        )
    );

    if (
      isUnstructured &&
      job.status === "completed" &&
      previewSamples.length === 0 &&
      !hasFetchedPreviewRef.current
    ) {
      hasFetchedPreviewRef.current = true;
      let cancelled = false;
      fetch(`http://127.0.0.1:8000/api/v1/jobs/${resolvedParams.id}/preview`)
        .then((res) => (res.ok ? res.json() : null))
        .then((data) => {
          if (!cancelled && data && Array.isArray(data.preview_samples)) {
            setPreviewSamples(data.preview_samples);
          }
        })
        .catch(() => {
          /* ignore transient preview fetch failure */
        });
      return () => {
        cancelled = true;
      };
    }
  }, [job, resolvedParams.id, previewSamples.length]);

  const copyAllLogs = () => {
    const text = events.map(e => `[${new Date(e.timestamp).toISOString()}] [${e.source}] [${e.level}] ${e.message}`).join("\n");
    navigator.clipboard.writeText(text);
    setCopiedLogs(true);
    setTimeout(() => setCopiedLogs(false), 2000);
  };

  if (!job) {
    return (
      <div className="h-64 flex flex-col items-center justify-center gap-3">
        <span className="material-symbols-outlined text-4xl text-primary animate-spin">sync</span>
        <span className="micro-label text-secondary">Connecting to Orchestrator Node...</span>
      </div>
    );
  }

  const getLogColor = (level: string) => {
    switch (level?.toUpperCase()) {
      case "SUCCESS": return "text-success-emerald";
      case "WARNING": return "text-amber-400";
      case "ERROR": return "text-error-crimson font-semibold";
      case "SYSTEM": return "text-primary";
      case "INFO": return "text-secondary";
      default: return "text-foreground";
    }
  };

  const formatStrategyName = (type: string) => {
    switch ((type || "").toLowerCase()) {
      case "csv_cleaning":
      case "csv":
      case "tabular":
      case "data_cleaning":
        return "CSV Dataset Cleaning";
      case "text_cleaning":
      case "text":
      case "jsonl":
      case "ndjson":
      case "unstructured":
      case "corpus":
      case "llm_prep":
        return "Text / JSONL Cleaning";
      case "math":
      case "matrix":
        return "Matrix Compute";
      case "image":
        return "Image Processing";
      case "crypto":
        return "Cryptography";
      default:
        return type || "Compute";
    }
  };

  const formatDropReasonLabel = (reason: string) => {
    switch (reason) {
      case "empty_or_invalid_json":
        return "Empty / Invalid JSON";
      case "below_min_words":
        return "Below Min Words";
      case "high_symbol_ratio":
        return "High Symbol Ratio";
      case "char_repetition_loop":
        return "Char Repetition Loop";
      case "duplicate":
        return "Duplicate Document";
      default:
        return reason.replace(/_/g, " ");
    }
  };

  const isTextAudit = Boolean(
    job?.audit_summary?.dataset_type?.toLowerCase().includes("unstructured") ||
      (job?.audit_summary && "documents_retained" in job.audit_summary)
  );

  const dropReasonEntries: [string, number][] = Object.entries(
    job?.audit_summary?.drop_reasons || {}
  ).map(([k, v]) => [k, Number(v) || 0]);
  const totalDropReasonCount = dropReasonEntries.reduce((acc, [, c]) => acc + c, 0);

  const retainedSampleCount = previewSamples.filter((s) => s.status !== "dropped").length;
  const droppedSampleCount = previewSamples.filter((s) => s.status === "dropped").length;
  const filteredSamples = previewSamples.filter((s) => {
    if (previewFilter === "all") return true;
    if (previewFilter === "dropped") return s.status === "dropped";
    return s.status !== "dropped";
  });
  const safeSampleIdx =
    filteredSamples.length > 0 ? Math.min(selectedSampleIdx, filteredSamples.length - 1) : 0;
  const activeSample = filteredSamples[safeSampleIdx] || null;

  const filteredEvents = events.filter(e => {
    if (levelFilter !== "ALL" && e.level?.toUpperCase() !== levelFilter) return false;
    if (!logSearch.trim()) return true;
    const q = logSearch.toLowerCase();
    return (
      (e.message || "").toLowerCase().includes(q) ||
      (e.source || "").toLowerCase().includes(q)
    );
  });

  return (
    <div className="flex flex-col lg:flex-row gap-5 lg:gap-6 flex-1 min-h-0 lg:h-[calc(100vh-125px)]" suppressHydrationWarning>
      
      {/* Left Column: Metrics & Controls */}
      <div className="w-full lg:w-[48%] flex flex-col gap-4 sm:gap-5 lg:h-full overflow-y-auto custom-scrollbar pr-0 lg:pr-2 min-h-0 shrink-0">
        
        {/* Header Breadcrumb & Status */}
        <div className="space-y-1 shrink-0">
          <Link href="/orchestrator" className="text-secondary hover:text-primary micro-label inline-flex items-center gap-1.5 transition-colors">
            <span className="material-symbols-outlined text-[15px]">arrow_back</span>
            Back to Dispatched Jobs
          </Link>
          <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
            <div className="flex items-center gap-2.5 min-w-0">
              <h1 className="text-xl sm:text-2xl font-bold title-tight text-primary truncate">
                Job #{resolvedParams.id.substring(0, 12)}
              </h1>
              <span className={`ide-chip ${
                job.status === 'completed' ? 'border-primary text-primary bg-primary/5' :
                job.status === 'halted' ? 'border-error-crimson text-error-crimson bg-error-crimson/5' :
                job.status === 'processing' ? 'border-success-emerald text-success-emerald bg-success-emerald/5' :
                'border-border-base text-secondary'
              }`}>
                <span className={job.status === 'processing' ? 'active-dot' : 'w-1.5 h-1.5 rounded-full bg-border-base'}></span>
                {job.status.toUpperCase()}
              </span>
            </div>
            
            {job.status === "completed" && (
              <div className="flex flex-wrap items-center gap-2">
                <a
                  href={`http://127.0.0.1:8000/api/v1/jobs/${resolvedParams.id}/report.json`}
                  download={`${resolvedParams.id}_execution_report.json`}
                  className="btn-interactive px-3 py-1.5 bg-surface border border-border-base hover:border-primary text-foreground text-xs micro-label font-bold rounded-[8px] inline-flex items-center gap-1.5 shadow-sm"
                >
                  <span className="material-symbols-outlined text-[15px]">data_object</span>
                  Download JSON
                </a>
                <a
                  href={`http://127.0.0.1:8000/api/v1/jobs/${resolvedParams.id}/download`}
                  className="btn-interactive px-3 py-1.5 bg-primary text-on-primary text-xs micro-label font-bold rounded-[8px] inline-flex items-center gap-1.5 shadow-sm"
                >
                  <span className="material-symbols-outlined text-[15px]">download</span>
                  Download ZIP
                </a>
              </div>
            )}
          </div>
          <p className="text-xs sm:text-sm font-sans text-secondary truncate">{job.job_name || 'Unnamed Compute Job'}</p>
        </div>

        {/* Big Metrics Grid */}
        <div className="flex flex-col gap-2.5 shrink-0">
          {/* Progress Card */}
          <div className="card-interactive bg-surface border border-border-base p-3.5 rounded-[12px] flex flex-col justify-between shadow-sm">
            <div className="flex justify-between items-center mb-1">
              <span className="micro-label text-secondary">Cluster Progress</span>
              <span className="kpi-numeral text-2xl text-primary">{job?.progress || 0}%</span>
            </div>
            <div className="w-full bg-surface-container h-2.5 rounded-full overflow-hidden border border-border-base/50 mt-1">
              <div 
                className={`h-full transition-all duration-500 rounded-full ${
                  job.status === 'processing' ? 'bg-success-emerald' : 
                  job.status === 'completed' ? 'bg-primary' :
                  'bg-primary/50'
                }`}
                style={{ width: `${job?.progress || 0}%` }}
              ></div>
            </div>
          </div>
          
          {/* 6 Metadata Cards in 2x3 Grid */}
          <div className="grid grid-cols-2 sm:grid-cols-3 gap-2.5">
            <div className="card-interactive bg-surface border border-border-base p-2.5 rounded-[10px] flex flex-col justify-between shadow-sm min-h-[72px]">
              <span className="micro-label text-secondary text-[10px] mb-1">Strategy</span>
              <span className="ide-chip self-start font-medium text-foreground text-[11px] truncate max-w-full">
                {formatStrategyName(job?.job_type)}
              </span>
            </div>
            
            <div className="card-interactive bg-surface border border-border-base p-2.5 rounded-[10px] flex flex-col justify-between shadow-sm min-h-[72px]">
              <span className="micro-label text-secondary text-[10px] mb-1">Target Pool</span>
              <span className="ide-chip self-start font-mono text-secondary truncate max-w-full text-[11px]">
                {job?.pool_id || "public_pool"}
              </span>
            </div>

            <div className="card-interactive bg-surface border border-border-base p-2.5 rounded-[10px] flex flex-col justify-between shadow-sm min-h-[72px]">
              <span className="micro-label text-secondary text-[10px] mb-1">Compute Mode</span>
              <span className={`ide-chip self-start text-[10px] ${
                job?.compute_mode === 'gpu_only' ? 'border-amber-400/40 text-amber-400' :
                job?.compute_mode === 'cpu_only' ? 'border-blue-400/40 text-blue-400' :
                'border-success-emerald/40 text-success-emerald'
              }`}>
                {job?.compute_mode === 'gpu_only' ? 'GPU' :
                 job?.compute_mode === 'cpu_only' ? 'CPU' :
                 'Hybrid'}
              </span>
            </div>

            <div className="card-interactive bg-surface border border-border-base p-2.5 rounded-[10px] flex flex-col justify-between shadow-sm min-h-[72px]">
              <span className="micro-label text-secondary text-[10px] mb-1">Partitions</span>
              <span className="kpi-numeral text-base text-foreground mt-0.5">
                {job?.completed_chunks || 0} / {job?.total_chunks || 10}
              </span>
            </div>

            <div
              className="card-interactive bg-surface border border-border-base p-2.5 rounded-[10px] flex flex-col justify-between shadow-sm min-h-[72px]"
              title={
                job?.worker_chunks && Object.keys(job.worker_chunks).length > 0
                  ? Object.entries(job.worker_chunks)
                      .map(([wid, cnt]) => `${wid}: ${cnt} chunk${Number(cnt) === 1 ? "" : "s"}`)
                      .join("\n")
                  : (job?.workers_participated?.join(", ") || "Waiting for workers")
              }
            >
              <span className="micro-label text-secondary text-[10px] mb-1">Systems Worked</span>
              <div className="flex items-baseline gap-1.5 mt-0.5">
                <span className="kpi-numeral text-base text-foreground">
                  {job?.total_systems_used ?? job?.workers_participated?.length ?? 0}
                </span>
                <span className="text-[11px] font-mono text-secondary">
                  {(job?.total_systems_used ?? job?.workers_participated?.length ?? 0) === 1 ? "node" : "nodes"}
                </span>
              </div>
              {job?.workers_participated?.length > 0 && (
                <span className="text-[10px] font-mono text-secondary truncate max-w-full mt-0.5">
                  {job.workers_participated.join(", ")}
                </span>
              )}
            </div>

            <div className="card-interactive bg-surface border border-border-base p-2.5 rounded-[10px] flex flex-col justify-between shadow-sm min-h-[72px]">
              <span className="micro-label text-secondary text-[10px] mb-1">Total Time</span>
              <div className="flex items-baseline gap-1.5 mt-0.5">
                <span className="kpi-numeral text-base text-foreground">
                  {job?.wall_time_seconds != null
                    ? `${job.wall_time_seconds}s`
                    : job?.audit_summary?.total_cleaning_time_seconds != null
                      ? `${job.audit_summary.total_cleaning_time_seconds}s`
                      : "--"}
                </span>
                {job?.audit_summary?.effective_speedup != null && Number(job.audit_summary.effective_speedup) > 1 && (
                  <span className="text-[10px] font-mono text-success-emerald">
                    {job.audit_summary.effective_speedup}x
                  </span>
                )}
              </div>
              {job?.audit_summary?.total_cleaning_time_seconds != null && (
                <span className="text-[10px] font-mono text-secondary truncate max-w-full mt-0.5">
                  Compute: {job.audit_summary.total_cleaning_time_seconds}s
                </span>
              )}
            </div>
          </div>
        </div>

        {/* Dataset Cleaning Audit Card (if available) */}
        {job?.audit_summary && (
          <div className="bg-surface border border-border-base rounded-[16px] shadow-sm p-4 sm:p-5 space-y-3.5 shrink-0">
            <div className="flex items-center justify-between border-b border-border-base pb-3">
              <span className="micro-label font-bold text-primary flex items-center gap-2">
                <span className="material-symbols-outlined text-[18px]">verified</span>
                Distributed Cleaning Audit Report
              </span>
              <span className="ide-chip text-[11px] font-bold text-primary border-primary/40 bg-primary/5">
                {job.audit_summary.retention_rate_pct}% RETAINED
              </span>
            </div>

            {isTextAudit ? (
              <>
                <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5">
                  <div className="p-3 bg-surface-container rounded-[10px] border border-border-base">
                    <span className="micro-label text-secondary text-[10px] block mb-1">Clean Docs</span>
                    <span className="kpi-numeral text-lg text-primary">
                      {(job.audit_summary.documents_retained ?? 0).toLocaleString()}
                    </span>
                  </div>
                  <div className="p-3 bg-surface-container rounded-[10px] border border-border-base">
                    <span className="micro-label text-secondary text-[10px] block mb-1">Low-Quality / Dups</span>
                    <span className="kpi-numeral text-lg text-error-crimson">
                      {(
                        (job.audit_summary.low_quality_docs_dropped || 0) +
                        (job.audit_summary.total_duplicates_removed || 0)
                      ).toLocaleString()}
                    </span>
                  </div>
                  <div className="p-3 bg-surface-container rounded-[10px] border border-border-base">
                    <span className="micro-label text-secondary text-[10px] block mb-1">Est. Tokens</span>
                    <span className="kpi-numeral text-lg text-amber-400">
                      {(job.audit_summary.estimated_token_count ?? 0).toLocaleString()}
                    </span>
                  </div>
                  <div className="p-3 bg-surface-container rounded-[10px] border border-border-base">
                    <span className="micro-label text-secondary text-[10px] block mb-1">PII Scrubbed</span>
                    <span className="kpi-numeral text-lg text-success-emerald">
                      {(job.audit_summary.total_pii_entities_masked ?? 0).toLocaleString()}
                    </span>
                  </div>
                </div>

                <div className="flex flex-wrap items-center justify-between gap-2 text-xs font-mono text-secondary pt-1 border-t border-border-base/50">
                  <span className="flex items-center gap-1.5">
                    <span className="material-symbols-outlined text-[14px]">speed</span>
                    Throughput: {(job.audit_summary.aggregate_cluster_throughput_docs_per_sec ?? 0).toLocaleString()} docs/s
                  </span>
                  <span className="flex items-center gap-1.5">
                    <span className="material-symbols-outlined text-[14px]">cleaning_services</span>
                    {(job.audit_summary.total_characters_removed ?? 0).toLocaleString()} chars stripped
                  </span>
                  <span className="flex items-center gap-1.5">
                    <span className="material-symbols-outlined text-[14px]">timer</span>
                    {job?.wall_time_seconds != null
                      ? `Wall: ${job.wall_time_seconds}s | Compute: ${job.audit_summary.total_cleaning_time_seconds}s`
                      : `Time: ${job.audit_summary.total_cleaning_time_seconds}s`}
                  </span>
                </div>

                {dropReasonEntries.length > 0 && (
                  <div className="pt-2.5 border-t border-border-base/50 space-y-2">
                    <div className="flex items-center justify-between">
                      <span className="micro-label text-secondary text-[10px] font-bold">
                        Dropped Noise Categories Distribution
                      </span>
                      <span className="font-mono text-[10px] text-secondary">
                        {totalDropReasonCount.toLocaleString()} total dropped
                      </span>
                    </div>
                    <div className="space-y-2">
                      {dropReasonEntries.map(([reason, count]) => {
                        const pct =
                          totalDropReasonCount > 0
                            ? Math.min(100, Math.round((count / totalDropReasonCount) * 100))
                            : 0;
                        return (
                          <div key={reason} className="space-y-1">
                            <div className="flex items-center justify-between font-mono text-[11px]">
                              <span className="text-foreground/90">{formatDropReasonLabel(reason)}</span>
                              <span className="text-secondary">
                                {count.toLocaleString()} ({pct}%)
                              </span>
                            </div>
                            <div className="w-full bg-surface-container h-2 rounded-full overflow-hidden border border-border-base/50">
                              <div
                                className="h-full bg-error-crimson/80 rounded-full transition-all duration-300"
                                style={{ width: `${pct}%` }}
                              ></div>
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  </div>
                )}
              </>
            ) : (
              <>
                <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5">
                  <div className="p-3 bg-surface-container rounded-[10px] border border-border-base">
                    <span className="micro-label text-secondary text-[10px] block mb-1">Clean Rows</span>
                    <span className="kpi-numeral text-lg text-primary">{job.audit_summary.total_clean_rows?.toLocaleString()}</span>
                  </div>
                  <div className="p-3 bg-surface-container rounded-[10px] border border-border-base">
                    <span className="micro-label text-secondary text-[10px] block mb-1">Duplicates Purged</span>
                    <span className="kpi-numeral text-lg text-error-crimson">{job.audit_summary.total_duplicates_removed?.toLocaleString()}</span>
                  </div>
                  <div className="p-3 bg-surface-container rounded-[10px] border border-border-base">
                    <span className="micro-label text-secondary text-[10px] block mb-1">Nulls Cleaned</span>
                    <span className="kpi-numeral text-lg text-amber-400">{job.audit_summary.total_null_cells_sanitized?.toLocaleString()}</span>
                  </div>
                  <div className="p-3 bg-surface-container rounded-[10px] border border-border-base">
                    <span className="micro-label text-secondary text-[10px] block mb-1">PII Scrubbed</span>
                    <span className="kpi-numeral text-lg text-success-emerald">{job.audit_summary.total_pii_entities_masked?.toLocaleString()}</span>
                  </div>
                </div>

                <div className="flex items-center justify-between text-xs font-mono text-secondary pt-1 border-t border-border-base/50">
                  <span className="flex items-center gap-1.5">
                    <span className="material-symbols-outlined text-[14px]">speed</span>
                    Throughput: {job.audit_summary.aggregate_cluster_throughput_rows_per_sec?.toLocaleString()} rows/s
                  </span>
                  <span className="flex items-center gap-1.5">
                    <span className="material-symbols-outlined text-[14px]">timer</span>
                    {job?.wall_time_seconds != null
                      ? `Wall: ${job.wall_time_seconds}s | Compute: ${job.audit_summary.total_cleaning_time_seconds}s`
                      : `Time: ${job.audit_summary.total_cleaning_time_seconds}s`}
                  </span>
                </div>
              </>
            )}
          </div>
        )}

        {/* Dirty vs Clean Document Preview (Unstructured Corpus Audit) */}
        {isTextAudit && previewSamples.length > 0 && (
          <div className="bg-surface border border-border-base rounded-[16px] shadow-sm p-4 sm:p-5 space-y-3.5 shrink-0">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-base pb-3">
              <span className="micro-label font-bold text-primary flex items-center gap-2">
                <span className="material-symbols-outlined text-[18px]">compare_arrows</span>
                Dirty vs Clean Document Preview
              </span>
              <div className="flex items-center gap-1.5">
                <button
                  type="button"
                  onClick={() => {
                    setPreviewFilter("all");
                    setSelectedSampleIdx(0);
                  }}
                  className={`px-2 py-0.5 text-[10px] font-mono rounded-[6px] border transition-colors ${
                    previewFilter === "all"
                      ? "bg-primary text-on-primary font-bold border-primary"
                      : "bg-surface-container text-secondary hover:text-foreground border-border-base"
                  }`}
                >
                  All ({previewSamples.length})
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setPreviewFilter("retained");
                    setSelectedSampleIdx(0);
                  }}
                  className={`px-2 py-0.5 text-[10px] font-mono rounded-[6px] border transition-colors ${
                    previewFilter === "retained"
                      ? "bg-primary text-on-primary font-bold border-primary"
                      : "bg-surface-container text-secondary hover:text-foreground border-border-base"
                  }`}
                >
                  Retained ({retainedSampleCount})
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setPreviewFilter("dropped");
                    setSelectedSampleIdx(0);
                  }}
                  className={`px-2 py-0.5 text-[10px] font-mono rounded-[6px] border transition-colors ${
                    previewFilter === "dropped"
                      ? "bg-primary text-on-primary font-bold border-primary"
                      : "bg-surface-container text-secondary hover:text-foreground border-border-base"
                  }`}
                >
                  Dropped ({droppedSampleCount})
                </button>
              </div>
            </div>

            {filteredSamples.length === 0 ? (
              <div className="py-6 text-center text-xs font-mono text-secondary bg-bg-subtle border border-border-base rounded-[10px]">
                No preview samples match the selected filter.
              </div>
            ) : (
              <>
                <div className="flex flex-wrap items-center gap-1.5">
                  {filteredSamples.map((sample, idx) => {
                    const isSelected = idx === safeSampleIdx;
                    return (
                      <button
                        key={`${sample.doc_id}-${idx}`}
                        type="button"
                        onClick={() => setSelectedSampleIdx(idx)}
                        className={`px-2.5 py-1 text-[10px] font-mono rounded-[6px] border transition-colors inline-flex items-center gap-1.5 ${
                          isSelected
                            ? "bg-primary/15 text-primary border-primary font-bold"
                            : "bg-surface-container text-secondary hover:text-foreground border-border-base"
                        }`}
                      >
                        <span
                          className={`w-1.5 h-1.5 rounded-full ${
                            sample.status === "dropped" ? "bg-error-crimson" : "bg-success-emerald"
                          }`}
                        ></span>
                        Doc #{idx + 1}
                      </button>
                    );
                  })}
                </div>

                {activeSample && (
                  <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5">
                    <div className="space-y-1.5 min-w-0">
                      <div className="flex items-center justify-between gap-2">
                        <span className="ide-chip text-[10px] text-error-crimson border-error-crimson/30">
                          Dirty Input
                        </span>
                        <span className="font-mono text-[10px] text-secondary">
                          {(activeSample.dirty_chars ?? activeSample.dirty_snippet.length).toLocaleString()} chars
                        </span>
                      </div>
                      <div className="bg-bg-subtle border border-border-base rounded-[10px] p-3 custom-scrollbar max-h-56 overflow-y-auto">
                        <pre className="whitespace-pre-wrap break-words font-mono text-[11px] leading-relaxed text-foreground/90">
                          {activeSample.dirty_snippet}
                        </pre>
                      </div>
                    </div>

                    <div className="space-y-1.5 min-w-0">
                      <div className="flex items-center justify-between gap-2">
                        {activeSample.status === "dropped" ? (
                          <span className="ide-chip text-[10px] text-error-crimson border-error-crimson/30">
                            Dropped: {activeSample.drop_reason || "filtered"}
                          </span>
                        ) : (
                          <span className="ide-chip text-[10px] text-success-emerald border-success-emerald/30">
                            Clean Output
                          </span>
                        )}
                        <span className="font-mono text-[10px] text-secondary">
                          {activeSample.status === "dropped"
                            ? "0 tokens"
                            : `${(activeSample.clean_chars ?? activeSample.clean_snippet.length).toLocaleString()} chars`}
                        </span>
                      </div>
                      <div className="bg-bg-subtle border border-border-base rounded-[10px] p-3 custom-scrollbar max-h-56 overflow-y-auto">
                        <pre className="whitespace-pre-wrap break-words font-mono text-[11px] leading-relaxed text-foreground/90">
                          {activeSample.status === "dropped"
                            ? activeSample.clean_snippet ||
                              `Document dropped by quality filter (${activeSample.drop_reason || "filtered"}).`
                            : activeSample.clean_snippet}
                        </pre>
                      </div>
                    </div>
                  </div>
                )}
              </>
            )}
          </div>
        )}

        {/* Admin Controls */}
        <div className="bg-surface border border-border-base rounded-[16px] overflow-hidden shrink-0 shadow-sm">
          <div className="bg-surface-container border-b border-border-base px-4 py-3 flex justify-between items-center">
             <span className="micro-label text-foreground font-bold flex items-center gap-2">
               <span className="material-symbols-outlined text-[16px] text-primary">tune</span>
               Admin Orchestration Controls
             </span>
             <span className="text-[10px] font-mono text-secondary">Job ID: {resolvedParams.id}</span>
          </div>
          <div className="p-4 flex flex-wrap gap-3">
            <button 
              onClick={handleHalt}
              disabled={job.status === "halted" || job.status === "completed"}
              className="btn-interactive w-full sm:w-auto px-4 py-2 bg-error-crimson/10 text-error-crimson border border-error-crimson/30 hover:bg-error-crimson hover:text-white micro-label rounded-[8px] inline-flex items-center justify-center gap-2 disabled:opacity-50 disabled:cursor-not-allowed transition-all font-semibold"
            >
              <span className="material-symbols-outlined text-[16px]">stop_circle</span>
              {job.status === "halted" ? "Job Halted" : "Halt Entire Job"}
            </button>
            {job.status === "completed" && (
              <>
                <a
                  href={`http://127.0.0.1:8000/api/v1/jobs/${resolvedParams.id}/report.json`}
                  download={`${resolvedParams.id}_execution_report.json`}
                  className="btn-interactive w-full sm:w-auto px-4 py-2 bg-surface border border-border-base hover:border-primary text-foreground micro-label rounded-[8px] inline-flex items-center justify-center gap-2 transition-all shadow-sm font-bold"
                >
                  <span className="material-symbols-outlined text-[16px]">data_object</span>
                  Download Execution JSON
                </a>
                <a
                  href={`http://127.0.0.1:8000/api/v1/jobs/${resolvedParams.id}/download`}
                  className="btn-interactive w-full sm:w-auto px-4 py-2 bg-primary text-on-primary border border-primary hover:opacity-95 micro-label rounded-[8px] inline-flex items-center justify-center gap-2 transition-all shadow-sm font-bold"
                >
                  <span className="material-symbols-outlined text-[16px]">download</span>
                  Download Output Deliverable
                </a>
              </>
            )}
          </div>
        </div>

      </div>

      {/* Right Column: Live Terminal Feed */}
      <div className="w-full lg:flex-1 min-w-0 h-[480px] lg:h-full bg-surface border border-border-base rounded-[16px] flex flex-col overflow-hidden shadow-xl shrink-0 lg:shrink">
        {/* Terminal Header */}
        <div className="bg-surface-container border-b border-border-base px-4 py-2.5 flex flex-wrap items-center justify-between gap-2 shrink-0">
          <div className="flex items-center gap-2.5">
            <div className="flex gap-1.5 shrink-0">
              <div className="w-2.5 h-2.5 rounded-full bg-error-crimson/80 border border-error-crimson"></div>
              <div className="w-2.5 h-2.5 rounded-full bg-amber-400/80 border border-amber-400"></div>
              <div className="w-2.5 h-2.5 rounded-full bg-success-emerald/80 border border-success-emerald"></div>
            </div>
            <span className="micro-label text-foreground font-bold ml-1 truncate">Orchestrator Event Stream</span>
          </div>

          {/* Terminal Actions */}
          <div className="flex items-center gap-2 ml-auto">
            {/* Level Filter */}
            <StyledSelect
              size="compact"
              alignMenu="right"
              value={levelFilter}
              onChange={(val) => setLevelFilter(val)}
              options={[
                { value: "ALL", label: "All Levels" },
                { value: "INFO", label: "Info" },
                { value: "SUCCESS", label: "Success" },
                { value: "WARNING", label: "Warning" },
                { value: "ERROR", label: "Error" },
              ]}
            />

            {/* Copy Logs */}
            <button
              onClick={copyAllLogs}
              className="h-7 px-2.5 text-[10px] font-mono border border-border-base hover:border-primary text-secondary hover:text-primary rounded-[6px] bg-surface inline-flex items-center gap-1 transition-colors"
              title="Copy All Logs"
            >
              <span className="material-symbols-outlined text-[12px]">{copiedLogs ? "check" : "content_copy"}</span>
              {copiedLogs ? "Copied" : "Copy"}
            </button>
            
            <span className="ide-chip text-[10px] text-secondary shrink-0">{filteredEvents.length} events</span>
          </div>
        </div>
        
        {/* Log Viewer Body */}
        <div ref={terminalLogsRef} className="p-3.5 sm:p-4 flex-1 min-h-0 overflow-y-auto font-mono text-xs custom-scrollbar bg-bg-subtle">
          {filteredEvents.length === 0 && (
            <div className="text-secondary/70 py-6 text-center flex flex-col items-center justify-center gap-2">
              <span className="material-symbols-outlined text-2xl text-secondary/40 animate-spin">sync</span>
              <span>Awaiting worker event signals from AMQP queue...</span>
            </div>
          )}
          {filteredEvents.map((evt, idx) => {
            const time = new Date(evt.timestamp).toLocaleTimeString();
            return (
              <div key={idx} className="mb-1.5 flex items-start gap-2 leading-relaxed text-[11px] sm:text-xs hover:bg-surface-container/30 px-1 rounded transition-colors">
                <span className="text-secondary/60 select-none shrink-0 font-mono text-[10px]">[{time}]</span>
                <span className="ide-chip text-[9px] py-0 px-1.5 shrink-0 border-border-base/70">
                  {evt.source}
                </span>
                <span className={`${getLogColor(evt.level)} break-all`}>
                  {evt.message}
                </span>
              </div>
            );
          })}
          <div className="mt-2 text-primary font-bold animate-pulse">▋</div>
        </div>
      </div>

    </div>
  );
}
