"use client";

import React, { use, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { StyledSelect } from "@/components/styled-select";
import {
  apiFetch,
  downloadArtifact,
  getJobAccessToken,
  setJobAccessToken,
} from "@/lib/api";
import {
  type EventLog,
  type JobDetail,
  type JobStatus,
  type PreviewSample,
  type RoundMetric,
  formatApiErrorDetail,
  formatWorkloadLabel,
} from "@/lib/types";
import {
  AlertCircleIcon,
  ArrowLeftIcon,
  BrainIcon,
  CheckIcon,
  CopyIcon,
  CpuIcon,
  DatabaseIcon,
  DownloadIcon,
  FileTextIcon,
  ImageIcon,
  KeyIcon,
  LayersIcon,
  LockIcon,
  RefreshIcon,
  SearchIcon,
  ServerIcon,
  ShieldCheckIcon,
  StopCircleIcon,
  TerminalIcon,
  UnlockIcon,
  XIcon,
} from "@/components/icons";

type InspectorTab = "overview" | "logs" | "output";
type PreviewFilter = "all" | "retained" | "dropped";

function statusBadgeClasses(status: JobStatus): string {
  switch (status) {
    case "completed":
      return "border-primary/40 text-primary bg-primary/10";
    case "processing":
      return "border-success-emerald/40 text-success-emerald bg-success-emerald/10";
    case "partitioning":
    case "stitching":
      return "border-accent-indigo/40 text-accent-indigo bg-accent-indigo/10";
    case "failed":
      return "border-error-crimson/40 text-error-crimson bg-error-crimson/10";
    case "halted":
      return "border-border-hover text-secondary bg-surface-container";
    default:
      return "border-border-base text-secondary bg-surface-container";
  }
}

function getLogLevelClass(level: string): string {
  switch (level?.toUpperCase()) {
    case "SUCCESS":
      return "text-success-emerald";
    case "WARNING":
      return "text-primary";
    case "ERROR":
      return "text-error-crimson font-semibold";
    case "SYSTEM":
      return "text-accent-indigo";
    case "INFO":
      return "text-secondary";
    default:
      return "text-foreground";
  }
}

function formatDropReasonLabel(reason: string): string {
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
}

function sanitizeWorkerKey(workerId: string): string {
  return workerId.replace(/[.$]/g, "_");
}

function formatComputeModeLabel(mode?: string): string {
  if (mode === "gpu_only") return "GPU Only (CUDA)";
  return "CPU Only";
}

function normalizeWorkloadCategory(jobType?: string): "csv" | "text" | "training" | "image" {
  const normalized = (jobType ?? "").toLowerCase().trim();
  if (
    [
      "model_training",
      "training",
      "train",
      "ml_training",
      "nn_training",
      "fedavg",
      "pytorch",
    ].includes(normalized)
  ) {
    return "training";
  }
  if (
    [
      "text_cleaning",
      "text",
      "jsonl",
      "ndjson",
      "unstructured",
      "corpus",
      "llm_prep",
    ].includes(normalized)
  ) {
    return "text";
  }
  if (normalized === "image" || normalized === "image_processing") {
    return "image";
  }
  return "csv";
}

function OrchestratorJobContent({ jobId }: { jobId: string }) {
  const router = useRouter();

  const [job, setJob] = useState<JobDetail | null>(null);
  const [jobPollError, setJobPollError] = useState<string | null>(null);
  const [events, setEvents] = useState<EventLog[]>([]);
  const [activeTab, setActiveTab] = useState<InspectorTab>("overview");

  // Logs state
  const [logSearch, setLogSearch] = useState("");
  const [levelFilter, setLevelFilter] = useState("ALL");
  const [copiedLogs, setCopiedLogs] = useState(false);

  // Output / Preview state
  const [fetchedPreviewSamples, setFetchedPreviewSamples] = useState<PreviewSample[]>([]);
  const [previewStatus, setPreviewStatus] = useState<"idle" | "loaded" | "locked" | "error">(
    "idle"
  );
  const [selectedSampleIdx, setSelectedSampleIdx] = useState<number>(0);
  const [previewFilter, setPreviewFilter] = useState<PreviewFilter>("all");

  // Auth & Unlock state
  const [hasJobToken, setHasJobToken] = useState<boolean>(() =>
    Boolean(getJobAccessToken(jobId))
  );
  const [previewNeedsAuth, setPreviewNeedsAuth] = useState(false);
  const [unlockPassword, setUnlockPassword] = useState("");
  const [unlockError, setUnlockError] = useState<string | null>(null);
  const [isUnlocking, setIsUnlocking] = useState(false);

  // Halt & Download state
  const [isHalting, setIsHalting] = useState(false);
  const [haltError, setHaltError] = useState<string | null>(null);
  const [downloadingType, setDownloadingType] = useState<"zip" | "report" | null>(null);
  const [downloadError, setDownloadError] = useState<string | null>(null);

  const lastTimestampRef = useRef<string | null>(null);
  const terminalLogsRef = useRef<HTMLDivElement>(null);
  const unlockInputRef = useRef<HTMLInputElement>(null);

  // Poll job detail every 3s
  useEffect(() => {
    let cancelled = false;
    let inFlight = false;
    let activeController: AbortController | null = null;

    const fetchJob = async () => {
      if (inFlight || cancelled) return;
      inFlight = true;
      activeController = new AbortController();
      try {
        const res = await apiFetch(`/api/v1/jobs/${jobId}`, {
          jobId,
          signal: activeController.signal,
        });
        if (cancelled) return;
        if (!res.ok) {
          if (res.status === 404) {
            router.push("/orchestrator");
            return;
          }
          let detail: unknown = null;
          try {
            const errBody = (await res.json()) as { detail?: unknown };
            detail = errBody?.detail;
          } catch {
            detail = null;
          }
          setJobPollError(
            formatApiErrorDetail(detail, `Failed to load job status (HTTP ${res.status}).`)
          );
          return;
        }
        const data = (await res.json()) as JobDetail;
        if (!cancelled) {
          setJob(data);
          setJobPollError(null);
        }
      } catch (err) {
        if (!cancelled && !(err instanceof DOMException && err.name === "AbortError")) {
          setJobPollError("Lost connection to orchestrator API. Retrying...");
        }
      } finally {
        inFlight = false;
        activeController = null;
      }
    };

    fetchJob();
    const interval = setInterval(fetchJob, 3000);
    return () => {
      cancelled = true;
      activeController?.abort();
      clearInterval(interval);
    };
  }, [jobId, router]);

  // Poll live events with Strict Mode cancelled flag and deduplication
  useEffect(() => {
    let cancelled = false;
    let inFlight = false;
    let activeController: AbortController | null = null;
    lastTimestampRef.current = null;

    const eventKey = (evt: EventLog) =>
      evt._id || `${evt.timestamp}|${evt.source}|${evt.level}|${evt.message}`;

    const fetchEvents = async () => {
      if (inFlight || cancelled) return;
      inFlight = true;
      activeController = new AbortController();
      try {
        const url = lastTimestampRef.current
          ? `/api/v1/jobs/${jobId}/events?after=${encodeURIComponent(lastTimestampRef.current)}`
          : `/api/v1/jobs/${jobId}/events`;
        const res = await apiFetch(url, {
          jobId,
          signal: activeController.signal,
        });
        if (!res.ok || cancelled) return;
        const data = (await res.json()) as { events?: EventLog[] };
        if (cancelled) return;
        const newEvents = Array.isArray(data.events) ? data.events : [];
        if (newEvents.length > 0) {
          setEvents((prev) => {
            const seen = new Set(prev.map(eventKey));
            const unique = newEvents.filter((evt) => {
              const key = eventKey(evt);
              if (seen.has(key)) return false;
              seen.add(key);
              return true;
            });
            return unique.length > 0 ? [...prev, ...unique] : prev;
          });
          lastTimestampRef.current = newEvents[newEvents.length - 1].timestamp;
        }
      } catch {
        /* retry next interval */
      } finally {
        inFlight = false;
        activeController = null;
      }
    };

    fetchEvents();
    const interval = setInterval(fetchEvents, 2000);
    return () => {
      cancelled = true;
      activeController?.abort();
      clearInterval(interval);
    };
  }, [jobId]);

  // Auto-scroll live logs when new events arrive while viewing Logs tab
  useEffect(() => {
    if (activeTab === "logs" && terminalLogsRef.current) {
      terminalLogsRef.current.scrollTop = terminalLogsRef.current.scrollHeight;
    }
  }, [events, activeTab]);

  // Derive inline vs fetched preview samples cleanly without set-state-in-effect
  const inlineSamples = job?.audit_summary?.preview_samples ?? job?.preview_samples;
  const hasInlineSamples = Array.isArray(inlineSamples) && inlineSamples.length > 0;
  const previewSamples: PreviewSample[] = hasInlineSamples
    ? inlineSamples
    : fetchedPreviewSamples;

  const workloadCategory = normalizeWorkloadCategory(job?.job_type);
  const isTextJob =
    workloadCategory === "text" ||
    Boolean(job?.audit_summary?.dataset_type?.toLowerCase().includes("unstructured")) ||
    Boolean(job?.audit_summary && "documents_retained" in job.audit_summary);

  const jobStatusValue = job?.status;
  const jobIsCompleted = jobStatusValue === "completed";

  // Fetch /preview when completed text job has no inline samples yet
  useEffect(() => {
    if (!jobIsCompleted || !isTextJob || hasInlineSamples || previewStatus !== "idle") {
      return;
    }

    let cancelled = false;
    const controller = new AbortController();
    (async () => {
      try {
        const res = await apiFetch(`/api/v1/jobs/${jobId}/preview`, {
          jobId,
          signal: controller.signal,
        });
        if (cancelled) return;
        if (res.status === 401 || res.status === 403) {
          setPreviewNeedsAuth(true);
          setPreviewStatus("locked");
          return;
        }
        if (!res.ok) {
          setPreviewStatus("error");
          return;
        }
        const data = (await res.json()) as { preview_samples?: PreviewSample[] };
        if (cancelled) return;
        setFetchedPreviewSamples(
          Array.isArray(data.preview_samples) ? data.preview_samples : []
        );
        setPreviewNeedsAuth(false);
        setPreviewStatus("loaded");
      } catch {
        if (!cancelled) {
          setPreviewStatus("error");
        }
      }
    })();

    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [jobId, jobIsCompleted, isTextJob, hasInlineSamples, previewStatus]);

  const handleHalt = async () => {
    if (!job || isHalting) return;
    setIsHalting(true);
    setHaltError(null);
    try {
      const res = await apiFetch(`/api/v1/jobs/${jobId}/halt`, {
        method: "PUT",
        jobId,
      });
      if (!res.ok) {
        let detail: unknown = null;
        try {
          const parsed = (await res.json()) as { detail?: unknown };
          detail = parsed?.detail;
        } catch {
          detail = null;
        }
        setHaltError(
          formatApiErrorDetail(detail, `Failed to halt job (HTTP ${res.status}).`)
        );
        return;
      }
      setJob((prev) => (prev ? { ...prev, status: "halted" } : prev));
    } catch {
      setHaltError("Failed to halt job. Orchestrator API may be unreachable.");
    } finally {
      setIsHalting(false);
    }
  };

  const handleUnlockJob = async (e: React.FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    if (!unlockPassword.trim()) {
      setUnlockError("Enter the job access password.");
      return;
    }

    setIsUnlocking(true);
    setUnlockError(null);
    try {
      const res = await apiFetch(`/api/v1/jobs/${jobId}/verify_password`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ password: unlockPassword }),
      });

      let parsed: { access_token?: string; detail?: unknown } = {};
      try {
        parsed = (await res.json()) as { access_token?: string; detail?: unknown };
      } catch {
        parsed = {};
      }

      if (!res.ok) {
        setUnlockError(
          formatApiErrorDetail(parsed.detail, `Unlock failed (HTTP ${res.status}).`)
        );
        return;
      }

      if (parsed.access_token) {
        setJobAccessToken(jobId, parsed.access_token);
      }
      setHasJobToken(true);
      setPreviewNeedsAuth(false);
      setPreviewStatus("idle");
      setUnlockPassword("");
    } catch {
      setUnlockError("Unable to verify password. Orchestrator API may be offline.");
    } finally {
      setIsUnlocking(false);
    }
  };

  const copyAllLogs = () => {
    const text = events
      .map(
        (evt) =>
          `[${new Date(evt.timestamp).toISOString()}] [${evt.source}] [${evt.level}] ${evt.message}`
      )
      .join("\n");
    navigator.clipboard?.writeText(text).catch(() => {
      /* ignore clipboard permission errors */
    });
    setCopiedLogs(true);
    setTimeout(() => setCopiedLogs(false), 2000);
  };

  const handleDownload = async (kind: "zip" | "report") => {
    if (downloadingType) return;
    setDownloadingType(kind);
    setDownloadError(null);
    try {
      if (kind === "zip") {
        await downloadArtifact(
          `/api/v1/jobs/${jobId}/download`,
          `${jobId}_final_deliverable.zip`,
          jobId
        );
      } else {
        await downloadArtifact(
          `/api/v1/jobs/${jobId}/report.json`,
          `${jobId}_execution_report.json`,
          jobId
        );
      }
    } catch (err) {
      setDownloadError(
        err instanceof Error ? err.message : "Failed to download artifact."
      );
    } finally {
      setDownloadingType(null);
    }
  };

  if (!job) {
    return (
      <div className="h-64 flex flex-col items-center justify-center gap-3">
        <RefreshIcon className="text-3xl text-primary animate-spin" />
        <span className="micro-label text-secondary">
          {jobPollError || "Loading Job Telemetry..."}
        </span>
      </div>
    );
  }

  const showUnlockPrompt = Boolean(job.requires_password && (!hasJobToken || previewNeedsAuth));
  const downloadsLocked = Boolean(job.requires_password && !hasJobToken);

  const progressPct = Math.max(0, Math.min(100, job.progress ?? 0));
  const totalTimeSeconds =
    job.wall_time_seconds ??
    job.audit_summary?.wall_time_seconds ??
    job.audit_summary?.total_cleaning_time_seconds ??
    job.audit_summary?.total_compute_time_seconds ??
    null;

  // Workers breakdown aggregation
  const rawChunks = job.worker_chunks ?? job.audit_summary?.worker_chunks ?? {};
  const rawTimes =
    job.worker_times_seconds ??
    job.worker_times ??
    job.audit_summary?.worker_times_seconds ??
    {};
  const participatedList =
    job.workers_participated ?? job.audit_summary?.workers_participated ?? [];
  const workerKeysSet = new Set<string>();
  const workerBreakdownIds: string[] = [];
  for (const wid of [...participatedList, ...Object.keys(rawChunks)]) {
    const safe = sanitizeWorkerKey(wid);
    if (!workerKeysSet.has(safe)) {
      workerKeysSet.add(safe);
      workerBreakdownIds.push(wid);
    }
  }
  const systemsWorkedCount =
    job.total_systems_used ??
    job.audit_summary?.total_systems_used ??
    (workerBreakdownIds.length > 0 ? workerBreakdownIds.length : 0);

  // Training telemetry
  const roundHistory: RoundMetric[] = Array.isArray(job.round_history)
    ? job.round_history
    : Array.isArray(job.audit_summary?.round_history)
      ? job.audit_summary.round_history
      : [];
  const latestRound = roundHistory.length > 0 ? roundHistory[roundHistory.length - 1] : null;
  const currentRound = Number(job.current_round || roundHistory.length || 1);
  const totalRounds = Number(job.total_rounds || job.audit_summary?.total_rounds || 1);
  const parsedLocalEpochs = Number(job.rules?.local_epochs);
  const localEpochs =
    Number.isFinite(parsedLocalEpochs) && parsedLocalEpochs > 0
      ? parsedLocalEpochs
      : 2;
  const trainingModeRaw = String(
    job.training_mode ||
      job.audit_summary?.training_mode ||
      job.rules?.training_mode ||
      "preset"
  ).toLowerCase();
  const trainingModeLabel =
    trainingModeRaw === "custom"
      ? "Custom model.py"
      : String(
          job.preset ||
            job.audit_summary?.preset ||
            job.rules?.preset ||
            "tabular_classifier"
        ).replace(/_/g, " ");

  const latestLossVal = latestRound ? (latestRound.val_loss ?? latestRound.train_loss) : null;
  const latestAccVal = latestRound
    ? (latestRound.val_accuracy ?? latestRound.train_accuracy)
    : null;
  const latestRmseVal = latestRound ? latestRound.val_rmse : null;

  const gpusFromAudit = Array.isArray(job.audit_summary?.gpus_used)
    ? job.audit_summary.gpus_used
    : Array.isArray(job.gpus_used)
      ? job.gpus_used
      : [];
  const devicesFromHistory = Array.from(
    new Set(
      roundHistory
        .flatMap((r) => (Array.isArray(r.devices) ? r.devices : []))
        .filter(Boolean)
    )
  );
  const allDetectedDevices = gpusFromAudit.length > 0 ? gpusFromAudit : devicesFromHistory;
  const trainingGpuCount =
    allDetectedDevices.length > 0 ? allDetectedDevices.length : systemsWorkedCount;

  // Text cleaning drop reasons & preview filter
  const dropReasonEntries: Array<[string, number]> = Object.entries(
    job.audit_summary?.drop_reasons ?? {}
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
  const activeSample = filteredSamples[safeSampleIdx] ?? null;

  // Live logs filter (level + logSearch across message, source, worker_id)
  const filteredEvents = events.filter((evt) => {
    if (levelFilter !== "ALL" && evt.level?.toUpperCase() !== levelFilter) return false;
    if (!logSearch.trim()) return true;
    const q = logSearch.toLowerCase();
    return (
      (evt.message || "").toLowerCase().includes(q) ||
      (evt.source || "").toLowerCase().includes(q) ||
      (evt.worker_id || "").toLowerCase().includes(q)
    );
  });

  const isHaltDisabled =
    isHalting ||
    job.status === "halted" ||
    job.status === "completed" ||
    job.status === "failed";

  return (
    <div className="flex flex-col gap-5 flex-1 min-h-0" suppressHydrationWarning>
      {/* Executive Top Summary Bar */}
      <section className="studio-card p-4 sm:p-5 space-y-4 shrink-0 shadow-sm">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="space-y-1.5 min-w-0">
            <Link
              href="/orchestrator"
              className="text-secondary hover:text-primary micro-label inline-flex items-center gap-1.5 transition-colors"
            >
              <ArrowLeftIcon className="text-[14px]" />
              <span>Back to Orchestrator Console</span>
            </Link>

            <div className="flex flex-wrap items-center gap-2.5">
              <h1 className="text-xl sm:text-2xl font-bold title-tight text-foreground truncate max-w-[480px]">
                {job.job_name || "Unnamed Compute Job"}
              </h1>
              <span className="ide-chip font-bold text-primary border-primary/30">
                #{jobId.slice(0, 12)}
              </span>
              <span className={`ide-chip text-[11px] ${statusBadgeClasses(job.status)}`}>
                <span
                  className={
                    job.status === "processing"
                      ? "active-dot"
                      : job.status === "failed"
                        ? "w-1.5 h-1.5 rounded-full bg-error-crimson"
                        : "w-1.5 h-1.5 rounded-full bg-current opacity-60"
                  }
                />
                <span>
                  {job.status === "stitching"
                    ? "STITCHING DELIVERABLES..."
                    : String(job.status || "unknown").toUpperCase()}
                </span>
              </span>
              {job.requires_password && (
                <span className="ide-chip text-[10px] border-primary/30 text-primary">
                  {downloadsLocked ? (
                    <>
                      <LockIcon className="text-[11px]" />
                      <span>Locked</span>
                    </>
                  ) : (
                    <>
                      <UnlockIcon className="text-[11px]" />
                      <span>Unlocked</span>
                    </>
                  )}
                </span>
              )}
            </div>
          </div>

          {/* Primary Action Buttons */}
          <div className="flex flex-wrap items-center gap-2 shrink-0">
            {jobIsCompleted &&
              (downloadsLocked ? (
                <button
                  type="button"
                  onClick={() => {
                    setActiveTab("output");
                    unlockInputRef.current?.focus();
                  }}
                  className="btn-interactive px-3.5 py-2 bg-primary/10 border border-primary/40 text-primary text-xs micro-label font-bold rounded-[8px] inline-flex items-center gap-1.5 cursor-pointer"
                >
                  <LockIcon className="text-[14px]" />
                  <span>Unlock Downloads</span>
                </button>
              ) : (
                <>
                  <button
                    type="button"
                    disabled={downloadingType !== null}
                    onClick={() => void handleDownload("report")}
                    className="btn-interactive px-3 py-2 bg-surface border border-border-base hover:border-primary text-foreground text-xs micro-label font-bold rounded-[8px] inline-flex items-center gap-1.5 shadow-sm disabled:opacity-50 cursor-pointer"
                  >
                    <FileTextIcon className="text-[14px]" />
                    <span>
                      {downloadingType === "report"
                        ? "Downloading..."
                        : "Execution Report (JSON)"}
                    </span>
                  </button>
                  <button
                    type="button"
                    disabled={downloadingType !== null}
                    onClick={() => void handleDownload("zip")}
                    className="btn-interactive px-3.5 py-2 bg-primary text-on-primary text-xs micro-label font-bold rounded-[8px] inline-flex items-center gap-1.5 shadow-sm disabled:opacity-50 cursor-pointer"
                  >
                    <DownloadIcon className="text-[14px]" />
                    <span>
                      {downloadingType === "zip"
                        ? "Downloading..."
                        : "Download Master Archive"}
                    </span>
                  </button>
                </>
              ))}

            <button
              type="button"
              onClick={handleHalt}
              disabled={isHaltDisabled}
              className="btn-interactive px-3.5 py-2 bg-error-crimson/10 text-error-crimson border border-error-crimson/30 hover:bg-error-crimson hover:text-white text-xs micro-label font-semibold rounded-[8px] inline-flex items-center gap-1.5 disabled:opacity-45 disabled:cursor-not-allowed cursor-pointer transition-colors"
            >
              <StopCircleIcon className="text-[14px]" />
              <span>
                {isHalting
                  ? "Halting..."
                  : job.status === "halted"
                    ? "Halted"
                    : "Halt Job"}
              </span>
            </button>
          </div>
        </div>

        {/* Progress Bar + Executive Summary Metrics */}
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-3 items-center pt-1">
          <div className="lg:col-span-7 space-y-1.5">
            <div className="flex items-center justify-between text-xs">
              <span className="micro-label text-secondary">Cluster Progress</span>
              <span className="font-mono font-bold text-primary tabular-nums">
                {progressPct}%
              </span>
            </div>
            <div className="w-full bg-surface-container h-2.5 rounded-full overflow-hidden border border-border-base/60">
              <div
                className={`h-full transition-all duration-500 rounded-full ${
                  job.status === "processing"
                    ? "bg-success-emerald"
                    : job.status === "stitching"
                      ? "bg-accent-indigo animate-pulse"
                      : job.status === "completed"
                        ? "bg-primary"
                        : job.status === "failed"
                          ? "bg-error-crimson"
                          : "bg-primary/50"
                }`}
                style={{ width: `${progressPct}%` }}
              />
            </div>
          </div>

          <div className="lg:col-span-5 grid grid-cols-3 gap-2.5">
            <div className="px-3 py-2 rounded-[10px] bg-surface-container border border-border-base">
              <span className="micro-label text-[10px] text-secondary block">
                Systems Worked
              </span>
              <span className="kpi-numeral text-base text-foreground tabular-nums">
                {systemsWorkedCount} {systemsWorkedCount === 1 ? "node" : "nodes"}
              </span>
            </div>
            <div className="px-3 py-2 rounded-[10px] bg-surface-container border border-border-base">
              <span className="micro-label text-[10px] text-secondary block">
                Total Time
              </span>
              <span className="kpi-numeral text-base text-foreground tabular-nums">
                {totalTimeSeconds != null ? `${totalTimeSeconds}s` : "--"}
              </span>
            </div>
            <div className="px-3 py-2 rounded-[10px] bg-surface-container border border-border-base">
              <span className="micro-label text-[10px] text-secondary block">
                Workload
              </span>
              <span className="font-sans font-semibold text-xs text-foreground truncate block mt-0.5">
                {formatWorkloadLabel(job.job_type)}
              </span>
            </div>
          </div>
        </div>

        {/* Inline Error Alerts */}
        {haltError && (
          <div className="p-2.5 bg-error-crimson/10 border border-error-crimson/30 rounded-[8px] text-xs font-mono text-error-crimson flex items-center gap-2">
            <AlertCircleIcon className="text-[15px] shrink-0" />
            <span>{haltError}</span>
          </div>
        )}
        {jobPollError && (
          <div className="p-2.5 bg-error-crimson/10 border border-error-crimson/30 rounded-[8px] text-xs font-mono text-error-crimson flex items-center gap-2">
            <AlertCircleIcon className="text-[15px] shrink-0" />
            <span>{jobPollError}</span>
          </div>
        )}
        {downloadError && (
          <div className="p-2.5 bg-error-crimson/10 border border-error-crimson/30 rounded-[8px] text-xs font-mono text-error-crimson flex items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <AlertCircleIcon className="text-[15px] shrink-0" />
              <span>{downloadError}</span>
            </div>
            <button
              type="button"
              onClick={() => setDownloadError(null)}
              className="text-error-crimson hover:opacity-80 cursor-pointer"
              aria-label="Dismiss download error"
            >
              <XIcon className="text-[14px]" />
            </button>
          </div>
        )}

        {/* Inline Unlock Downloads & Preview Prompt */}
        {showUnlockPrompt && (
          <form
            onSubmit={handleUnlockJob}
            className="p-3.5 rounded-[12px] bg-primary/5 border border-primary/30 flex flex-col md:flex-row md:items-center justify-between gap-3"
          >
            <div className="flex items-start gap-2.5 min-w-0">
              <KeyIcon className="text-[17px] text-primary shrink-0 mt-0.5" />
              <div className="min-w-0">
                <span className="micro-label font-bold text-primary block">
                  Unlock Downloads &amp; Preview
                </span>
                <p className="font-sans text-xs text-secondary mt-0.5">
                  This job is protected by an access password. Verify to unlock ZIP/JSON
                  downloads and document previews.
                </p>
                {unlockError && (
                  <p className="font-mono text-[11px] text-error-crimson mt-1">
                    {unlockError}
                  </p>
                )}
              </div>
            </div>

            <div className="flex items-center gap-2 shrink-0">
              <input
                ref={unlockInputRef}
                type="password"
                autoComplete="off"
                value={unlockPassword}
                onChange={(e) => {
                  setUnlockPassword(e.target.value);
                  if (unlockError) setUnlockError(null);
                }}
                placeholder="Enter job password"
                className="h-9 w-48 sm:w-56 bg-surface border border-border-base px-3 text-xs font-sans text-foreground rounded-[8px] focus:outline-none focus:border-primary focus:ring-1 focus:ring-primary placeholder:text-secondary/50"
              />
              <button
                type="submit"
                disabled={isUnlocking}
                className="btn-interactive h-9 px-3.5 bg-primary text-on-primary text-xs micro-label font-bold rounded-[8px] inline-flex items-center gap-1.5 disabled:opacity-50 cursor-pointer shrink-0"
              >
                <UnlockIcon className="text-[14px]" />
                <span>{isUnlocking ? "Verifying..." : "Unlock"}</span>
              </button>
            </div>
          </form>
        )}
      </section>

      {/* 3-Tab Navigation Bar */}
      <div
        role="tablist"
        aria-label="Job inspection views"
        className="flex flex-wrap items-center gap-2 border-b border-border-base pb-2.5 shrink-0"
      >
        {(
          [
            { id: "overview", label: "Overview & Metrics", icon: LayersIcon },
            {
              id: "logs",
              label: "Live Logs",
              icon: TerminalIcon,
              badge: events.length,
            },
            { id: "output", label: "Output & Preview", icon: DownloadIcon },
          ] as const
        ).map((tab) => {
          const Icon = tab.icon;
          const isActive = activeTab === tab.id;
          return (
            <button
              key={tab.id}
              role="tab"
              type="button"
              aria-selected={isActive}
              onClick={() => setActiveTab(tab.id)}
              className={`px-3.5 py-2 rounded-[8px] text-xs micro-label font-semibold inline-flex items-center gap-2 border transition-all cursor-pointer ${
                isActive
                  ? "bg-primary text-on-primary border-primary shadow-sm"
                  : "bg-surface text-secondary hover:text-foreground border-border-base hover:border-border-hover"
              }`}
            >
              <Icon className="text-[14px]" />
              <span>{tab.label}</span>
              {"badge" in tab && (
                <span
                  className={`px-1.5 py-0.5 rounded text-[10px] font-mono tabular-nums ${
                    isActive
                      ? "bg-on-primary/15 text-on-primary"
                      : "bg-surface-container text-secondary"
                  }`}
                >
                  {tab.badge}
                </span>
              )}
            </button>
          );
        })}
      </div>

      {/* Tab 1: Overview & Metrics */}
      {activeTab === "overview" && (
        <div className="space-y-5 pb-4">
          {/* Cluster KPI Cards */}
          <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-3">
            <div className="studio-card p-3.5 flex flex-col justify-between min-h-[78px]">
              <span className="micro-label text-[10px] text-secondary">Progress</span>
              <span className="kpi-numeral text-xl text-primary tabular-nums">
                {progressPct}%
              </span>
            </div>

            <div className="studio-card p-3.5 flex flex-col justify-between min-h-[78px]">
              <span className="micro-label text-[10px] text-secondary">Workload</span>
              <span className="font-sans font-semibold text-sm text-foreground truncate">
                {formatWorkloadLabel(job.job_type)}
              </span>
            </div>

            <div className="studio-card p-3.5 flex flex-col justify-between min-h-[78px]">
              <span className="micro-label text-[10px] text-secondary">
                {workloadCategory === "training" ? "Epochs" : "Target Pool"}
              </span>
              {workloadCategory === "training" ? (
                <div className="space-y-0.5">
                  <span className="kpi-numeral text-base text-foreground tabular-nums block">
                    {localEpochs} / round
                  </span>
                  <span className="font-mono text-[10px] text-secondary tabular-nums block">
                    {localEpochs * totalRounds} total epochs
                  </span>
                </div>
              ) : (
                <span className="font-mono text-xs text-foreground truncate">
                  {job.pool_id || "public_pool"}
                </span>
              )}
            </div>

            <div className="studio-card p-3.5 flex flex-col justify-between min-h-[78px]">
              <span className="micro-label text-[10px] text-secondary">Compute Mode</span>
              <span className="font-mono text-xs text-foreground truncate">
                {formatComputeModeLabel(job.compute_mode)}
              </span>
            </div>

            <div className="studio-card p-3.5 flex flex-col justify-between min-h-[78px]">
              <span className="micro-label text-[10px] text-secondary">
                {workloadCategory === "training" ? "Rounds / Shards" : "Partitions"}
              </span>
              {workloadCategory === "training" ? (
                <div className="space-y-0.5">
                  <span className="kpi-numeral text-base text-foreground tabular-nums block">
                    Round {currentRound} / {totalRounds}
                  </span>
                  <span className="font-mono text-[10px] text-secondary tabular-nums block">
                    {job.completed_chunks ?? 0} / {job.total_chunks ?? 0} shards
                  </span>
                </div>
              ) : (
                <span className="kpi-numeral text-lg text-foreground tabular-nums">
                  {job.completed_chunks ?? 0} / {job.total_chunks ?? 10}
                </span>
              )}
            </div>

            <div className="studio-card p-3.5 flex flex-col justify-between min-h-[78px]">
              <span className="micro-label text-[10px] text-secondary">
                Systems &amp; Time
              </span>
              <div className="flex items-baseline justify-between gap-2">
                <span className="kpi-numeral text-base text-foreground tabular-nums">
                  {systemsWorkedCount}n
                </span>
                <span className="font-mono text-xs text-secondary tabular-nums">
                  {totalTimeSeconds != null ? `${totalTimeSeconds}s` : "--"}
                </span>
              </div>
            </div>
          </div>

          {/* Systems Worked Breakdown */}
          <section className="studio-card p-4 sm:p-5 space-y-3.5">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-base pb-3">
              <div className="flex items-center gap-2">
                <ServerIcon className="text-[17px] text-primary" />
                <h2 className="micro-label font-bold text-foreground">
                  Systems Worked Breakdown
                </h2>
              </div>
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="ide-chip text-[10px] tabular-nums">
                  {systemsWorkedCount} participating{" "}
                  {systemsWorkedCount === 1 ? "node" : "nodes"}
                </span>
                {job.audit_summary?.effective_speedup != null &&
                  Number(job.audit_summary.effective_speedup) > 1 && (
                    <span className="ide-chip text-[10px] border-success-emerald/40 text-success-emerald tabular-nums">
                      {job.audit_summary.effective_speedup}x speedup
                    </span>
                  )}
              </div>
            </div>

            {workerBreakdownIds.length === 0 ? (
              <p className="text-xs font-mono text-secondary py-2">
                Awaiting worker node claims and chunk completion metrics...
              </p>
            ) : (
              <div className="max-h-[404px] overflow-y-auto overflow-x-auto custom-scrollbar rounded-[10px] border border-border-base/60 bg-bg-subtle">
                <table className="w-full text-left border-collapse font-mono text-xs">
                  <thead className="sticky top-0 z-10 bg-surface-container">
                    <tr className="border-b border-border-base text-[10px] text-secondary uppercase">
                      <th className="py-2 px-3 font-semibold">Worker Node ID</th>
                      <th className="py-2 px-3 font-semibold">Chunks Completed</th>
                      <th className="py-2 px-3 font-semibold">Compute Time</th>
                      <th className="py-2 px-3 font-semibold text-right">Avg / Chunk</th>
                    </tr>
                  </thead>
                  <tbody>
                    {workerBreakdownIds.map((wid) => {
                      const safe = sanitizeWorkerKey(wid);
                      const chunksCount = Number(
                        rawChunks[safe] ?? rawChunks[wid] ?? 0
                      );
                      const timeVal = rawTimes[safe] ?? rawTimes[wid];
                      const timeNum = timeVal != null ? Number(timeVal) : null;
                      return (
                        <tr
                          key={wid}
                          className="border-b border-border-base/50 last:border-0"
                        >
                          <td className="py-2.5 px-3 text-foreground font-medium">
                            {wid}
                          </td>
                          <td className="py-2.5 px-3 text-primary tabular-nums">
                            {chunksCount.toLocaleString()}
                          </td>
                          <td className="py-2.5 px-3 text-secondary tabular-nums">
                            {timeNum != null ? `${timeNum.toFixed(2)}s` : "--"}
                          </td>
                          <td className="py-2.5 px-3 text-secondary tabular-nums text-right">
                            {timeNum != null && chunksCount > 0
                              ? `${(timeNum / chunksCount).toFixed(2)}s`
                              : "--"}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}

            {allDetectedDevices.length > 0 && (
              <div className="flex flex-wrap items-center gap-1.5 pt-2 border-t border-border-base/50">
                <span className="micro-label text-[10px] text-secondary mr-1">
                  Devices:
                </span>
                {allDetectedDevices.map((dev) => (
                  <span key={dev} className="ide-chip text-[10px]">
                    <CpuIcon className="text-[11px] text-primary" />
                    <span>{dev}</span>
                  </span>
                ))}
              </div>
            )}
          </section>

          {/* Strategy-Specific Telemetry: Model Training */}
          {workloadCategory === "training" && (
            <section className="studio-card p-4 sm:p-5 space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-base pb-3">
                <div className="flex items-center gap-2">
                  <BrainIcon className="text-[17px] text-primary" />
                  <h2 className="micro-label font-bold text-foreground">
                    Training Convergence &amp; Round Metrics
                  </h2>
                </div>
                <div className="flex items-center gap-1.5">
                  <span className="ide-chip text-[10px] capitalize">
                    {trainingModeLabel}
                  </span>
                  <span className="ide-chip text-[10px] font-bold text-primary border-primary/40 bg-primary/5 tabular-nums">
                    Round {currentRound} / {totalRounds}
                  </span>
                </div>
              </div>

              <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
                <div className="p-3 bg-surface-container rounded-[10px] border border-border-base">
                  <span className="micro-label text-secondary text-[10px] block mb-1">
                    Latest Loss
                  </span>
                  <span className="kpi-numeral text-lg text-primary tabular-nums">
                    {latestLossVal != null ? Number(latestLossVal).toFixed(4) : "--"}
                  </span>
                </div>
                <div className="p-3 bg-surface-container rounded-[10px] border border-border-base">
                  <span className="micro-label text-secondary text-[10px] block mb-1">
                    {latestAccVal == null && latestRmseVal != null
                      ? "Latest RMSE"
                      : "Latest Accuracy"}
                  </span>
                  <span className="kpi-numeral text-lg text-success-emerald tabular-nums">
                    {latestAccVal != null
                      ? `${(Number(latestAccVal) * 100).toFixed(1)}%`
                      : latestRmseVal != null
                        ? Number(latestRmseVal).toFixed(4)
                        : "--"}
                  </span>
                </div>
                <div className="p-3 bg-surface-container rounded-[10px] border border-border-base">
                  <span className="micro-label text-secondary text-[10px] block mb-1">
                    GPUs / Nodes
                  </span>
                  <span className="kpi-numeral text-lg text-foreground tabular-nums">
                    {trainingGpuCount}
                  </span>
                </div>
                <div className="p-3 bg-surface-container rounded-[10px] border border-border-base">
                  <span className="micro-label text-secondary text-[10px] block mb-1">
                    Compute Time
                  </span>
                  <span className="kpi-numeral text-lg text-foreground tabular-nums">
                    {job.audit_summary?.total_compute_time_seconds != null
                      ? `${job.audit_summary.total_compute_time_seconds}s`
                      : totalTimeSeconds != null
                        ? `${totalTimeSeconds}s`
                        : "--"}
                  </span>
                </div>
              </div>

              {/* Pure-SVG Round Convergence Chart */}
              <div className="bg-bg-subtle border border-border-base rounded-[12px] p-4 space-y-2">
                <div className="flex items-center justify-between text-[11px] font-mono text-secondary">
                  <span>Round Convergence</span>
                  <div className="flex items-center gap-4">
                    <span className="inline-flex items-center gap-1.5">
                      <span className="w-2.5 h-2.5 rounded-full bg-primary" />
                      <span>Loss</span>
                    </span>
                    <span className="inline-flex items-center gap-1.5">
                      <span className="w-2.5 h-2.5 rounded-full bg-accent-indigo" />
                      <span>Accuracy</span>
                    </span>
                  </div>
                </div>

                {roundHistory.length === 0 ? (
                  <div className="h-[140px] flex items-center justify-center text-xs font-mono text-secondary">
                    Awaiting first FedAvg round aggregation...
                  </div>
                ) : (
                  (() => {
                    const padLeft = 36;
                    const padRight = 18;
                    const padTop = 14;
                    const padBottom = 24;
                    const plotW = 560 - padLeft - padRight;
                    const plotH = 160 - padTop - padBottom;

                    const lossVals = roundHistory.map((r) => {
                      const v = r.val_loss ?? r.train_loss;
                      return v != null ? Number(v) : null;
                    });
                    const validLosses = lossVals.filter(
                      (v): v is number => v !== null && Number.isFinite(v)
                    );
                    const minLoss = validLosses.length > 0 ? Math.min(...validLosses) : 0;
                    const maxLoss = validLosses.length > 0 ? Math.max(...validLosses) : 1;
                    const lossSpan = maxLoss - minLoss;

                    const xForIdx = (idx: number) =>
                      roundHistory.length === 1
                        ? padLeft + plotW / 2
                        : padLeft + (idx / (roundHistory.length - 1)) * plotW;

                    const lossPoints = roundHistory
                      .map((r, idx) => {
                        const v = r.val_loss ?? r.train_loss;
                        if (v == null || !Number.isFinite(Number(v))) return null;
                        const norm =
                          lossSpan > 1e-9 ? (Number(v) - minLoss) / lossSpan : 0.5;
                        const x = xForIdx(idx);
                        const y = padTop + (1 - norm) * plotH;
                        return { x, y, val: Number(v), round: Number(r.round || idx + 1) };
                      })
                      .filter(
                        (p): p is { x: number; y: number; val: number; round: number } =>
                          p !== null
                      );

                    const accPoints = roundHistory
                      .map((r, idx) => {
                        const v = r.val_accuracy ?? r.train_accuracy;
                        if (v == null || !Number.isFinite(Number(v))) return null;
                        const clamped = Math.max(0, Math.min(1, Number(v)));
                        const x = xForIdx(idx);
                        const y = padTop + (1 - clamped) * plotH;
                        return { x, y, val: Number(v), round: Number(r.round || idx + 1) };
                      })
                      .filter(
                        (p): p is { x: number; y: number; val: number; round: number } =>
                          p !== null
                      );

                    return (
                      <svg viewBox="0 0 560 160" className="w-full h-40 overflow-visible">
                        {[0, 0.5, 1].map((frac) => {
                          const gy = padTop + frac * plotH;
                          return (
                            <line
                              key={frac}
                              x1={padLeft}
                              y1={gy}
                              x2={padLeft + plotW}
                              y2={gy}
                              stroke="currentColor"
                              strokeOpacity={0.14}
                              strokeDasharray="3 3"
                              className="text-secondary"
                            />
                          );
                        })}

                        {lossPoints.length > 1 && (
                          <polyline
                            fill="none"
                            stroke="var(--primary)"
                            strokeWidth="2.2"
                            strokeLinejoin="round"
                            strokeLinecap="round"
                            points={lossPoints
                              .map((p) => `${p.x.toFixed(1)},${p.y.toFixed(1)}`)
                              .join(" ")}
                          />
                        )}
                        {accPoints.length > 1 && (
                          <polyline
                            fill="none"
                            stroke="var(--accent-indigo)"
                            strokeWidth="2.2"
                            strokeLinejoin="round"
                            strokeLinecap="round"
                            points={accPoints
                              .map((p) => `${p.x.toFixed(1)},${p.y.toFixed(1)}`)
                              .join(" ")}
                          />
                        )}

                        {lossPoints.map((p) => (
                          <circle
                            key={`loss-${p.round}`}
                            cx={p.x}
                            cy={p.y}
                            r="3.8"
                            fill="var(--primary)"
                          >
                            <title>{`Round ${p.round}: Loss ${p.val.toFixed(4)}`}</title>
                          </circle>
                        ))}
                        {accPoints.map((p) => (
                          <circle
                            key={`acc-${p.round}`}
                            cx={p.x}
                            cy={p.y}
                            r="3.8"
                            fill="var(--accent-indigo)"
                          >
                            <title>{`Round ${p.round}: Accuracy ${(p.val * 100).toFixed(1)}%`}</title>
                          </circle>
                        ))}

                        {roundHistory.map((r, idx) => (
                          <text
                            key={`lbl-${r.round ?? idx}`}
                            x={xForIdx(idx)}
                            y={152}
                            textAnchor="middle"
                            fontSize="9.5"
                            className="fill-secondary font-mono"
                          >
                            R{r.round || idx + 1}
                          </text>
                        ))}
                      </svg>
                    );
                  })()
                )}
              </div>

              {/* Round Summary Table */}
              {roundHistory.length > 0 && (
                <div className="bg-bg-subtle border border-border-base rounded-[10px] max-h-[380px] overflow-y-auto overflow-x-auto custom-scrollbar">
                  <table className="w-full text-left border-collapse font-mono text-[11px]">
                    <thead className="sticky top-0 z-10 bg-surface-container">
                      <tr className="border-b border-border-base text-[10px] text-secondary uppercase">
                        <th className="px-3 py-2 font-semibold">Round</th>
                        <th className="px-3 py-2 font-semibold">Train Loss</th>
                        <th className="px-3 py-2 font-semibold">Val Loss</th>
                        <th className="px-3 py-2 font-semibold">Acc / RMSE</th>
                        <th className="px-3 py-2 font-semibold">Samples</th>
                        <th className="px-3 py-2 font-semibold">Shards</th>
                        <th className="px-3 py-2 font-semibold">Avg Shard</th>
                        <th className="px-3 py-2 font-semibold text-right">Devices</th>
                      </tr>
                    </thead>
                    <tbody>
                      {roundHistory.map((r, idx) => {
                        const acc = r.val_accuracy ?? r.train_accuracy;
                        return (
                          <tr
                            key={r.round ?? idx}
                            className="border-b border-border-base/50 last:border-0"
                          >
                            <td className="px-3 py-2 text-foreground font-semibold tabular-nums">
                              R{r.round ?? idx + 1}
                            </td>
                            <td className="px-3 py-2 text-foreground tabular-nums">
                              {r.train_loss != null ? Number(r.train_loss).toFixed(4) : "--"}
                            </td>
                            <td className="px-3 py-2 text-primary tabular-nums">
                              {r.val_loss != null ? Number(r.val_loss).toFixed(4) : "--"}
                            </td>
                            <td className="px-3 py-2 text-success-emerald tabular-nums">
                              {acc != null
                                ? `${(Number(acc) * 100).toFixed(1)}%`
                                : r.val_rmse != null
                                  ? `RMSE ${Number(r.val_rmse).toFixed(4)}`
                                  : "--"}
                            </td>
                            <td className="px-3 py-2 text-secondary tabular-nums">
                              {r.samples != null ? Number(r.samples).toLocaleString() : "--"}
                            </td>
                            <td className="px-3 py-2 text-secondary tabular-nums">
                              {r.shards_succeeded ?? "--"}
                            </td>
                            <td className="px-3 py-2 text-secondary tabular-nums">
                              {r.avg_shard_time_s != null
                                ? `${Number(r.avg_shard_time_s).toFixed(2)}s`
                                : "--"}
                            </td>
                            <td className="px-3 py-2 text-secondary text-right truncate max-w-[180px]">
                              {Array.isArray(r.devices) && r.devices.length > 0
                                ? r.devices.join(", ")
                                : "--"}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </section>
          )}

          {/* Strategy-Specific Telemetry: CSV Cleaning */}
          {workloadCategory === "csv" && job.audit_summary && (
            <section className="studio-card p-4 sm:p-5 space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-base pb-3">
                <div className="flex items-center gap-2">
                  <DatabaseIcon className="text-[17px] text-primary" />
                  <h2 className="micro-label font-bold text-foreground">
                    Distributed Cleaning Audit Summary
                  </h2>
                </div>
                <span className="ide-chip text-[11px] font-bold text-primary border-primary/40 bg-primary/5 tabular-nums">
                  {job.audit_summary.retention_rate_pct ?? 0}% RETAINED
                </span>
              </div>

              <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-3">
                <div className="p-3 bg-surface-container rounded-[10px] border border-border-base">
                  <span className="micro-label text-secondary text-[10px] block mb-1">
                    Input Rows
                  </span>
                  <span className="kpi-numeral text-lg text-foreground tabular-nums">
                    {(job.audit_summary.total_input_rows ?? 0).toLocaleString()}
                  </span>
                </div>
                <div className="p-3 bg-surface-container rounded-[10px] border border-border-base">
                  <span className="micro-label text-secondary text-[10px] block mb-1">
                    Clean Rows
                  </span>
                  <span className="kpi-numeral text-lg text-primary tabular-nums">
                    {(job.audit_summary.total_clean_rows ?? 0).toLocaleString()}
                  </span>
                </div>
                <div className="p-3 bg-surface-container rounded-[10px] border border-border-base">
                  <span className="micro-label text-secondary text-[10px] block mb-1">
                    Duplicates Purged
                  </span>
                  <span className="kpi-numeral text-lg text-error-crimson tabular-nums">
                    {(job.audit_summary.total_duplicates_removed ?? 0).toLocaleString()}
                  </span>
                </div>
                <div className="p-3 bg-surface-container rounded-[10px] border border-border-base">
                  <span className="micro-label text-secondary text-[10px] block mb-1">
                    Nulls Sanitized
                  </span>
                  <span className="kpi-numeral text-lg text-primary tabular-nums">
                    {(job.audit_summary.total_null_cells_sanitized ?? 0).toLocaleString()}
                  </span>
                </div>
                <div className="p-3 bg-surface-container rounded-[10px] border border-border-base">
                  <span className="micro-label text-secondary text-[10px] block mb-1">
                    PII Masked
                  </span>
                  <span className="kpi-numeral text-lg text-success-emerald tabular-nums">
                    {(job.audit_summary.total_pii_entities_masked ?? 0).toLocaleString()}
                  </span>
                </div>
                <div className="p-3 bg-surface-container rounded-[10px] border border-border-base">
                  <span className="micro-label text-secondary text-[10px] block mb-1">
                    Corrupt Dropped
                  </span>
                  <span className="kpi-numeral text-lg text-error-crimson tabular-nums">
                    {(job.audit_summary.total_corrupt_rows_dropped ?? 0).toLocaleString()}
                  </span>
                </div>
              </div>

              <div className="flex flex-wrap items-center justify-between gap-3 text-xs font-mono text-secondary pt-2 border-t border-border-base/50 tabular-nums">
                <span>
                  Throughput:{" "}
                  {(
                    job.audit_summary.aggregate_cluster_throughput_rows_per_sec ?? 0
                  ).toLocaleString()}{" "}
                  rows/s
                </span>
                <span>
                  Cleaning Time: {job.audit_summary.total_cleaning_time_seconds ?? "--"}s
                </span>
                <span>
                  Columns: {job.audit_summary.total_columns ?? job.audit_summary.columns?.length ?? "--"}
                </span>
              </div>

              {Array.isArray(job.audit_summary.columns) &&
                job.audit_summary.columns.length > 0 && (
                  <div className="flex flex-wrap items-center gap-1.5 pt-2 border-t border-border-base/50">
                    <span className="micro-label text-[10px] text-secondary mr-1">
                      Normalized Schema:
                    </span>
                    {job.audit_summary.columns.map((col) => (
                      <span key={col} className="ide-chip text-[10px]">
                        {col}
                      </span>
                    ))}
                  </div>
                )}
            </section>
          )}

          {/* Strategy-Specific Telemetry: Text Cleaning */}
          {workloadCategory === "text" && job.audit_summary && (
            <section className="studio-card p-4 sm:p-5 space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-base pb-3">
                <div className="flex items-center gap-2">
                  <ShieldCheckIcon className="text-[17px] text-primary" />
                  <h2 className="micro-label font-bold text-foreground">
                    Distributed Unstructured Cleaning Audit Summary
                  </h2>
                </div>
                <span className="ide-chip text-[11px] font-bold text-primary border-primary/40 bg-primary/5 tabular-nums">
                  {job.audit_summary.retention_rate_pct ?? 0}% RETAINED
                </span>
              </div>

              <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
                <div className="p-3 bg-surface-container rounded-[10px] border border-border-base">
                  <span className="micro-label text-secondary text-[10px] block mb-1">
                    Docs Ingested
                  </span>
                  <span className="kpi-numeral text-lg text-foreground tabular-nums">
                    {(job.audit_summary.total_documents_ingested ?? 0).toLocaleString()}
                  </span>
                </div>
                <div className="p-3 bg-surface-container rounded-[10px] border border-border-base">
                  <span className="micro-label text-secondary text-[10px] block mb-1">
                    Docs Retained
                  </span>
                  <span className="kpi-numeral text-lg text-primary tabular-nums">
                    {(job.audit_summary.documents_retained ?? 0).toLocaleString()}
                  </span>
                </div>
                <div className="p-3 bg-surface-container rounded-[10px] border border-border-base">
                  <span className="micro-label text-secondary text-[10px] block mb-1">
                    Low-Quality Dropped
                  </span>
                  <span className="kpi-numeral text-lg text-error-crimson tabular-nums">
                    {(job.audit_summary.low_quality_docs_dropped ?? 0).toLocaleString()}
                  </span>
                </div>
                <div className="p-3 bg-surface-container rounded-[10px] border border-border-base">
                  <span className="micro-label text-secondary text-[10px] block mb-1">
                    Duplicates Removed
                  </span>
                  <span className="kpi-numeral text-lg text-error-crimson tabular-nums">
                    {(job.audit_summary.total_duplicates_removed ?? 0).toLocaleString()}
                  </span>
                </div>
                <div className="p-3 bg-surface-container rounded-[10px] border border-border-base">
                  <span className="micro-label text-secondary text-[10px] block mb-1">
                    HTML Tags Stripped
                  </span>
                  <span className="kpi-numeral text-lg text-foreground tabular-nums">
                    {(job.audit_summary.html_tags_stripped ?? 0).toLocaleString()}
                  </span>
                </div>
                <div className="p-3 bg-surface-container rounded-[10px] border border-border-base">
                  <span className="micro-label text-secondary text-[10px] block mb-1">
                    Boilerplate Removed
                  </span>
                  <span className="kpi-numeral text-lg text-foreground tabular-nums">
                    {(job.audit_summary.boilerplate_lines_removed ?? 0).toLocaleString()}
                  </span>
                </div>
                <div className="p-3 bg-surface-container rounded-[10px] border border-border-base">
                  <span className="micro-label text-secondary text-[10px] block mb-1">
                    PII &amp; Secrets Masked
                  </span>
                  <span className="kpi-numeral text-lg text-success-emerald tabular-nums">
                    {(job.audit_summary.total_pii_entities_masked ?? 0).toLocaleString()}
                  </span>
                </div>
                <div className="p-3 bg-surface-container rounded-[10px] border border-border-base">
                  <span className="micro-label text-secondary text-[10px] block mb-1">
                    Est. Token Count
                  </span>
                  <span className="kpi-numeral text-lg text-accent-indigo tabular-nums">
                    {(job.audit_summary.estimated_token_count ?? 0).toLocaleString()}
                  </span>
                </div>
              </div>

              <div className="flex flex-wrap items-center justify-between gap-3 text-xs font-mono text-secondary pt-2 border-t border-border-base/50 tabular-nums">
                <span>
                  Throughput:{" "}
                  {(
                    job.audit_summary.aggregate_cluster_throughput_docs_per_sec ?? 0
                  ).toLocaleString()}{" "}
                  docs/s
                </span>
                <span>
                  {(job.audit_summary.total_characters_removed ?? 0).toLocaleString()} chars
                  stripped
                </span>
                <span>
                  Cleaning Time: {job.audit_summary.total_cleaning_time_seconds ?? "--"}s
                </span>
              </div>

              {dropReasonEntries.length > 0 && (
                <div className="pt-3 border-t border-border-base/50 space-y-2.5">
                  <div className="flex items-center justify-between">
                    <span className="micro-label text-secondary text-[10px] font-bold">
                      Drop-Reason Distribution
                    </span>
                    <span className="font-mono text-[10px] text-secondary tabular-nums">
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
                            <span className="text-foreground">
                              {formatDropReasonLabel(reason)}
                            </span>
                            <span className="text-secondary tabular-nums">
                              {count.toLocaleString()} ({pct}%)
                            </span>
                          </div>
                          <div className="w-full bg-surface-container h-2 rounded-full overflow-hidden border border-border-base/50">
                            <div
                              className="h-full bg-error-crimson/80 rounded-full transition-all duration-300"
                              style={{ width: `${pct}%` }}
                            />
                          </div>
                        </div>
                      );
                    })}
                  </div>
                </div>
              )}
            </section>
          )}

          {/* Strategy-Specific Telemetry: Image Processing */}
          {workloadCategory === "image" && (
            <section className="studio-card p-4 sm:p-5 space-y-3.5">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-base pb-3">
                <div className="flex items-center gap-2">
                  <ImageIcon className="text-[17px] text-primary" />
                  <h2 className="micro-label font-bold text-foreground">
                    Distributed Image Processing Summary
                  </h2>
                </div>
                <span className="ide-chip text-[10px] border-primary/40 text-primary">
                  2D Spatial Convolution
                </span>
              </div>

              <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
                <div className="p-3 bg-surface-container rounded-[10px] border border-border-base">
                  <span className="micro-label text-secondary text-[10px] block mb-1">
                    Processed Shards
                  </span>
                  <span className="kpi-numeral text-lg text-primary tabular-nums">
                    {job.completed_chunks ?? 0} / {job.total_chunks ?? 10}
                  </span>
                </div>
                <div className="p-3 bg-surface-container rounded-[10px] border border-border-base">
                  <span className="micro-label text-secondary text-[10px] block mb-1">
                    Filters Applied
                  </span>
                  <span className="font-mono text-xs text-foreground block mt-1">
                    Sobel Edge + Contrast
                  </span>
                </div>
                <div className="p-3 bg-surface-container rounded-[10px] border border-border-base">
                  <span className="micro-label text-secondary text-[10px] block mb-1">
                    Systems Worked
                  </span>
                  <span className="kpi-numeral text-lg text-foreground tabular-nums">
                    {systemsWorkedCount}
                  </span>
                </div>
                <div className="p-3 bg-surface-container rounded-[10px] border border-border-base">
                  <span className="micro-label text-secondary text-[10px] block mb-1">
                    Total Time
                  </span>
                  <span className="kpi-numeral text-lg text-foreground tabular-nums">
                    {totalTimeSeconds != null ? `${totalTimeSeconds}s` : "--"}
                  </span>
                </div>
              </div>
            </section>
          )}
        </div>
      )}

      {/* Tab 2: Live Logs */}
      {activeTab === "logs" && (
        <section className="studio-card flex-1 min-h-[460px] flex flex-col overflow-hidden shadow-sm">
          {/* Terminal Toolbar */}
          <div className="bg-surface-container border-b border-border-base px-4 py-3 flex flex-wrap items-center justify-between gap-3 shrink-0">
            <div className="flex items-center gap-2.5 min-w-0">
              <TerminalIcon className="text-[16px] text-primary shrink-0" />
              <span className="micro-label text-foreground font-bold truncate">
                Orchestrator Event Stream
              </span>
              <span className="ide-chip text-[10px] text-secondary tabular-nums shrink-0">
                {filteredEvents.length} / {events.length} events
              </span>
            </div>

            <div className="flex flex-wrap items-center gap-2 flex-1 justify-end">
              {/* Working logSearch Input */}
              <div className="relative w-full sm:w-64">
                <SearchIcon className="absolute left-2.5 top-1/2 -translate-y-1/2 text-secondary text-[14px] pointer-events-none" />
                <input
                  type="text"
                  value={logSearch}
                  onChange={(e) => setLogSearch(e.target.value)}
                  placeholder="Search messages, sources, worker IDs..."
                  className="w-full h-7 bg-surface border border-border-base rounded-[6px] pl-8 pr-7 text-[11px] font-mono text-foreground focus:outline-none focus:border-primary focus:ring-1 focus:ring-primary transition-all placeholder:text-secondary/50"
                />
                {logSearch && (
                  <button
                    type="button"
                    onClick={() => setLogSearch("")}
                    className="absolute right-2 top-1/2 -translate-y-1/2 text-secondary hover:text-foreground cursor-pointer"
                    aria-label="Clear log search"
                  >
                    <XIcon className="text-[13px]" />
                  </button>
                )}
              </div>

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

              <button
                type="button"
                onClick={copyAllLogs}
                className="h-7 px-2.5 text-[11px] font-mono border border-border-base hover:border-primary text-secondary hover:text-primary rounded-[6px] bg-surface inline-flex items-center gap-1.5 transition-colors cursor-pointer"
              >
                {copiedLogs ? (
                  <>
                    <CheckIcon className="text-[12px] text-success-emerald" />
                    <span className="text-success-emerald">Copied</span>
                  </>
                ) : (
                  <>
                    <CopyIcon className="text-[12px]" />
                    <span>Copy Logs</span>
                  </>
                )}
              </button>
            </div>
          </div>

          {/* Terminal Feed */}
          <div
            ref={terminalLogsRef}
            className="p-4 flex-1 min-h-0 overflow-y-auto font-mono text-xs custom-scrollbar bg-bg-subtle"
          >
            {filteredEvents.length === 0 ? (
              <div className="text-secondary/75 py-10 text-center flex flex-col items-center justify-center gap-2">
                <RefreshIcon className="text-xl text-secondary/50 animate-spin" />
                <span>
                  {events.length === 0
                    ? "Awaiting worker event signals from AMQP queue..."
                    : "No log lines match the active search or level filter."}
                </span>
              </div>
            ) : (
              filteredEvents.map((evt, idx) => {
                const timeStr = new Date(evt.timestamp).toLocaleTimeString();
                return (
                  <div
                    key={evt._id || `${evt.timestamp}-${idx}`}
                    className="mb-1.5 flex items-start gap-2 leading-relaxed text-[11px] sm:text-xs hover:bg-surface-container/40 px-1.5 py-0.5 rounded transition-colors"
                  >
                    <span className="text-secondary/70 select-none shrink-0 font-mono text-[10px] tabular-nums">
                      [{timeStr}]
                    </span>
                    <span className="ide-chip text-[9px] py-0 px-1.5 shrink-0 border-border-base/80">
                      {evt.source}
                    </span>
                    {evt.worker_id && (
                      <span className="ide-chip text-[9px] py-0 px-1.5 shrink-0 text-primary border-primary/30">
                        {evt.worker_id}
                      </span>
                    )}
                    <span className={`${getLogLevelClass(evt.level)} break-words min-w-0`}>
                      {evt.message}
                    </span>
                  </div>
                );
              })
            )}
            <div className="mt-2 flex items-center text-[11px] text-secondary">
              <span>stream</span>
              <span className="inline-block w-1.5 h-3.5 bg-primary animate-pulse align-middle ml-1" />
            </div>
          </div>
        </section>
      )}

      {/* Tab 3: Output & Preview */}
      {activeTab === "output" && (
        <div className="space-y-5 pb-4">
          {/* Deliverable Bundle Summary & Downloads */}
          <section className="studio-card p-4 sm:p-5 space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border-base pb-3">
              <div className="flex items-center gap-2">
                <DownloadIcon className="text-[17px] text-primary" />
                <h2 className="micro-label font-bold text-foreground">
                  Deliverable Artifacts
                </h2>
              </div>
              <span className="ide-chip text-[10px]">
                {formatWorkloadLabel(job.job_type)}
              </span>
            </div>

            <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
              <div className="p-3.5 rounded-[10px] bg-surface-container border border-border-base space-y-1.5">
                <span className="micro-label text-[10px] text-secondary block">
                  Primary Output Archive (ZIP)
                </span>
                <p className="font-mono text-xs text-foreground">
                  {workloadCategory === "csv" &&
                    `cleaned_master_${jobId}.csv + cleaning_audit_summary.json`}
                  {workloadCategory === "text" &&
                    `cleaned_corpus_${jobId}.jsonl + cleaning_audit_summary.json`}
                  {workloadCategory === "training" &&
                    (trainingModeRaw === "custom"
                      ? "trained_weights.pt + training_report.json"
                      : "model.pt + preprocessor.json + training_report.json")}
                  {workloadCategory === "image" &&
                    "edges/ + enhanced/ processed image bundle"}
                </p>
              </div>

              <div className="p-3.5 rounded-[10px] bg-surface-container border border-border-base space-y-1.5">
                <span className="micro-label text-[10px] text-secondary block">
                  Execution Telemetry Report (JSON)
                </span>
                <p className="font-mono text-xs text-foreground">
                  {jobId}_execution_report.json (per-worker timings, chunks, wall time)
                </p>
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-3 pt-1">
              {!jobIsCompleted ? (
                <span className="font-mono text-xs text-secondary">
                  Downloads will unlock once job execution completes (current status:{" "}
                  {job.status}).
                </span>
              ) : downloadsLocked ? (
                <div className="flex items-center gap-2 text-xs font-mono text-primary">
                  <LockIcon className="text-[14px]" />
                  <span>
                    Use the Unlock Downloads &amp; Preview prompt above to enable downloads.
                  </span>
                </div>
              ) : (
                <>
                  <button
                    type="button"
                    disabled={downloadingType !== null}
                    onClick={() => void handleDownload("zip")}
                    className="btn-interactive px-4 py-2 bg-primary text-on-primary text-xs micro-label font-bold rounded-[8px] inline-flex items-center gap-2 shadow-sm disabled:opacity-50 cursor-pointer"
                  >
                    <DownloadIcon className="text-[15px]" />
                    <span>
                      {downloadingType === "zip"
                        ? "Downloading..."
                        : "Master Results ZIP"}
                    </span>
                  </button>
                  <button
                    type="button"
                    disabled={downloadingType !== null}
                    onClick={() => void handleDownload("report")}
                    className="btn-interactive px-4 py-2 bg-surface border border-border-base hover:border-primary text-foreground text-xs micro-label font-bold rounded-[8px] inline-flex items-center gap-2 shadow-sm disabled:opacity-50 cursor-pointer"
                  >
                    <FileTextIcon className="text-[15px]" />
                    <span>
                      {downloadingType === "report"
                        ? "Downloading..."
                        : "Execution Report (JSON)"}
                    </span>
                  </button>
                </>
              )}
            </div>
          </section>

          {/* Dirty vs Clean Preview (Text Cleaning) */}
          {isTextJob && (
            <section className="studio-card p-4 sm:p-5 space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-base pb-3">
                <div className="flex items-center gap-2">
                  <FileTextIcon className="text-[17px] text-primary" />
                  <h2 className="micro-label font-bold text-foreground">
                    Dirty vs Clean Document Preview
                  </h2>
                </div>

                <div className="flex items-center gap-1.5">
                  {(
                    [
                      ["all", `All (${previewSamples.length})`],
                      ["retained", `Retained (${retainedSampleCount})`],
                      ["dropped", `Dropped (${droppedSampleCount})`],
                    ] as const
                  ).map(([filterKey, label]) => (
                    <button
                      key={filterKey}
                      type="button"
                      onClick={() => {
                        setPreviewFilter(filterKey);
                        setSelectedSampleIdx(0);
                      }}
                      className={`px-2.5 py-1 text-[10px] font-mono tabular-nums rounded-[6px] border transition-colors cursor-pointer ${
                        previewFilter === filterKey
                          ? "bg-primary text-on-primary font-bold border-primary"
                          : "bg-surface-container text-secondary hover:text-foreground border-border-base"
                      }`}
                    >
                      {label}
                    </button>
                  ))}
                </div>
              </div>

              {previewNeedsAuth ? (
                <div className="py-8 text-center text-xs font-mono text-primary bg-bg-subtle border border-border-base rounded-[10px] flex flex-col items-center gap-2">
                  <LockIcon className="text-xl" />
                  <span>
                    Preview samples are locked. Enter the job password above to inspect
                    documents.
                  </span>
                </div>
              ) : previewSamples.length === 0 ? (
                <div className="py-8 text-center text-xs font-mono text-secondary bg-bg-subtle border border-border-base rounded-[10px]">
                  {jobIsCompleted
                    ? "No preview samples were recorded for this corpus."
                    : "Dirty vs clean document previews will appear once cleaning completes."}
                </div>
              ) : filteredSamples.length === 0 ? (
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
                          className={`px-2.5 py-1 text-[10px] font-mono rounded-[6px] border transition-colors inline-flex items-center gap-1.5 cursor-pointer ${
                            isSelected
                              ? "bg-primary/15 text-primary border-primary font-bold"
                              : "bg-surface-container text-secondary hover:text-foreground border-border-base"
                          }`}
                        >
                          <span
                            className={`w-1.5 h-1.5 rounded-full ${
                              sample.status === "dropped"
                                ? "bg-error-crimson"
                                : "bg-success-emerald"
                            }`}
                          />
                          <span>Doc #{idx + 1}</span>
                        </button>
                      );
                    })}
                  </div>

                  {activeSample && (
                    <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                      <div className="space-y-1.5 min-w-0">
                        <div className="flex items-center justify-between gap-2">
                          <span className="ide-chip text-[10px] text-error-crimson border-error-crimson/30">
                            Dirty Input
                          </span>
                          <span className="font-mono text-[10px] text-secondary tabular-nums">
                            {(
                              activeSample.dirty_chars ?? activeSample.dirty_snippet.length
                            ).toLocaleString()}{" "}
                            chars
                          </span>
                        </div>
                        <div className="bg-bg-subtle border border-border-base rounded-[10px] p-3 custom-scrollbar max-h-64 overflow-y-auto">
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
                          <span className="font-mono text-[10px] text-secondary tabular-nums">
                            {activeSample.status === "dropped"
                              ? "0 tokens"
                              : `${(
                                  activeSample.clean_chars ??
                                  activeSample.clean_snippet.length
                                ).toLocaleString()} chars`}
                          </span>
                        </div>
                        <div className="bg-bg-subtle border border-border-base rounded-[10px] p-3 custom-scrollbar max-h-64 overflow-y-auto">
                          <pre className="whitespace-pre-wrap break-words font-mono text-[11px] leading-relaxed text-foreground/90">
                            {activeSample.status === "dropped"
                              ? activeSample.clean_snippet ||
                                `Document dropped by quality filter (${
                                  activeSample.drop_reason || "filtered"
                                }).`
                              : activeSample.clean_snippet}
                          </pre>
                        </div>
                      </div>
                    </div>
                  )}
                </>
              )}
            </section>
          )}
        </div>
      )}
    </div>
  );
}

export default function OrchestratorJobDetails({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const resolvedParams = use(params);
  return <OrchestratorJobContent key={resolvedParams.id} jobId={resolvedParams.id} />;
}
