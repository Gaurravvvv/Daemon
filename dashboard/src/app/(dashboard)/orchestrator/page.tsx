"use client";

import { useState, useEffect } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { apiFetch } from "@/lib/api";
import { useDeployModal } from "@/components/deploy-job-modal";
import {
  type JobStatus,
  type JobSummary,
  type WorkerNode,
  formatApiErrorDetail,
  formatWorkloadLabel,
} from "@/lib/types";
import {
  AlertCircleIcon,
  CheckIcon,
  LayersIcon,
  LockIcon,
  PlusIcon,
  SearchIcon,
  ServerIcon,
  TrashIcon,
  XIcon,
} from "@/components/icons";

type StatusFilter = "all" | "processing" | "completed" | "halted" | "failed";

function statusChipClasses(status: JobStatus): string {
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

export default function OrchestratorDashboard() {
  const router = useRouter();
  const { openDeployModal } = useDeployModal();

  // Cluster polling state
  const [activeJobs, setActiveJobs] = useState<JobSummary[]>([]);
  const [onlineWorkers, setOnlineWorkers] = useState<WorkerNode[]>([]);
  const [activeWorkerCount, setActiveWorkerCount] = useState<number>(0);
  const [fetchError, setFetchError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [deletingJobId, setDeletingJobId] = useState<string | null>(null);
  const [searchQuery, setSearchQuery] = useState("");
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("all");

  useEffect(() => {
    let cancelled = false;
    let inFlight = false;
    let activeController: AbortController | null = null;

    const fetchData = async () => {
      if (inFlight || cancelled) return;
      inFlight = true;
      activeController = new AbortController();
      try {
        const [jobsRes, workersRes] = await Promise.allSettled([
          apiFetch("/api/v1/jobs?scope=mine", { signal: activeController.signal }),
          apiFetch("/api/v1/workers", { signal: activeController.signal }),
        ]);
        if (cancelled) return;

        let nextError: string | null = null;

        if (jobsRes.status === "fulfilled") {
          if (jobsRes.value.ok) {
            const data = (await jobsRes.value.json()) as { jobs?: JobSummary[] };
            if (!cancelled) {
              setActiveJobs(Array.isArray(data.jobs) ? data.jobs : []);
            }
          } else {
            let detail: unknown = null;
            try {
              const errBody = (await jobsRes.value.json()) as { detail?: unknown };
              detail = errBody?.detail;
            } catch {
              detail = null;
            }
            nextError = formatApiErrorDetail(
              detail,
              `Failed to fetch jobs (HTTP ${jobsRes.value.status}).`
            );
          }
        } else if (
          !(
            jobsRes.reason instanceof DOMException &&
            jobsRes.reason.name === "AbortError"
          )
        ) {
          nextError = "Unable to reach orchestrator API for job status.";
        }

        if (workersRes.status === "fulfilled") {
          if (workersRes.value.ok) {
            const wdata = (await workersRes.value.json()) as {
              active_count?: number;
              workers?: WorkerNode[];
            };
            if (!cancelled) {
              const workersList = Array.isArray(wdata.workers) ? wdata.workers : [];
              setOnlineWorkers(workersList);
              setActiveWorkerCount(wdata.active_count ?? workersList.length);
            }
          } else if (!nextError) {
            nextError = `Worker telemetry returned HTTP ${workersRes.value.status}.`;
          }
        } else if (
          !nextError &&
          !(
            workersRes.reason instanceof DOMException &&
            workersRes.reason.name === "AbortError"
          )
        ) {
          nextError = "Unable to reach orchestrator API for worker telemetry.";
        }

        if (!cancelled) {
          setFetchError(nextError);
        }
      } catch {
        if (!cancelled) {
          setFetchError("Orchestrator API connection failed. Retrying...");
        }
      } finally {
        inFlight = false;
        activeController = null;
      }
    };

    fetchData();
    const interval = setInterval(fetchData, 4000);
    return () => {
      cancelled = true;
      activeController?.abort();
      clearInterval(interval);
    };
  }, []);

  const handleDeleteJob = async (job: JobSummary, e: React.MouseEvent) => {
    e.stopPropagation();
    setActionError(null);
    const label = job.job_name ? `"${job.job_name}"` : job.job_id;
    if (!window.confirm(`Delete job ${label} and its execution logs?`)) {
      return;
    }

    setDeletingJobId(job.job_id);
    try {
      const res = await apiFetch(`/api/v1/jobs/${job.job_id}`, {
        method: "DELETE",
      });
      if (!res.ok) {
        let detail: unknown = null;
        try {
          const parsed = (await res.json()) as { detail?: unknown };
          detail = parsed?.detail;
        } catch {
          detail = null;
        }
        setActionError(
          formatApiErrorDetail(detail, `Failed to delete job (HTTP ${res.status}).`)
        );
        return;
      }
      setActiveJobs((prev) => prev.filter((j) => j.job_id !== job.job_id));
    } catch {
      setActionError("Failed to delete job. Orchestrator API may be offline.");
    } finally {
      setDeletingJobId(null);
    }
  };

  // Derived KPI counts
  const processingCount = activeJobs.filter(
    (j) =>
      j.status === "processing" ||
      j.status === "partitioning" ||
      j.status === "stitching"
  ).length;
  const completedCount = activeJobs.filter((j) => j.status === "completed").length;
  const haltedCount = activeJobs.filter((j) => j.status === "halted").length;
  const failedCount = activeJobs.filter((j) => j.status === "failed").length;
  const liveWorkerCount =
    onlineWorkers.length > 0
      ? onlineWorkers.filter((w) => w.is_live !== false).length
      : activeWorkerCount;

  const filteredJobs = activeJobs.filter((job) => {
    if (statusFilter !== "all") {
      if (statusFilter === "processing") {
        if (
          job.status !== "processing" &&
          job.status !== "partitioning" &&
          job.status !== "stitching"
        )
          return false;
      } else if (job.status !== statusFilter) {
        return false;
      }
    }
    if (!searchQuery.trim()) return true;
    const q = searchQuery.toLowerCase();
    return (
      (job.job_name || "").toLowerCase().includes(q) ||
      (job.job_id || "").toLowerCase().includes(q) ||
      (job.job_type || "").toLowerCase().includes(q) ||
      (job.pool_id || "").toLowerCase().includes(q)
    );
  });

  return (
    <>
      {/* Header */}
      <div className="flex flex-col sm:flex-row justify-between items-start sm:items-center gap-3 sm:gap-4">
        <div>
          <h1 className="text-2xl sm:text-3xl font-bold title-tight text-foreground mb-1">
            Orchestrator Console
          </h1>
          <p className="text-xs sm:text-sm font-sans text-secondary">
            Manage, schedule, and inspect distributed compute jobs across the worker mesh.
          </p>
        </div>
        <button
          type="button"
          onClick={openDeployModal}
          className="btn-interactive w-full sm:w-auto px-4 py-2.5 bg-primary text-on-primary text-xs micro-label font-bold rounded-[10px] border border-primary inline-flex items-center justify-center gap-2 shadow-sm shrink-0 cursor-pointer"
        >
          <PlusIcon className="text-[16px]" />
          <span>Deploy New Job</span>
        </button>
      </div>

      {/* API / Action Error Banners */}
      {fetchError && (
        <div className="p-3 bg-error-crimson/10 border border-error-crimson/30 rounded-[10px] text-xs font-mono text-error-crimson flex items-center gap-2">
          <AlertCircleIcon className="text-[15px] shrink-0" />
          <span>{fetchError}</span>
        </div>
      )}
      {actionError && (
        <div className="p-3 bg-error-crimson/10 border border-error-crimson/30 rounded-[10px] text-xs font-mono text-error-crimson flex items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <AlertCircleIcon className="text-[15px] shrink-0" />
            <span>{actionError}</span>
          </div>
          <button
            type="button"
            onClick={() => setActionError(null)}
            className="text-error-crimson hover:opacity-80 cursor-pointer"
            aria-label="Dismiss error"
          >
            <XIcon className="text-[14px]" />
          </button>
        </div>
      )}

      {/* KPI Summary Row */}
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3 sm:gap-4">
        <div className="card-interactive studio-card p-4 flex flex-col justify-between min-h-[96px]">
          <div className="flex items-center justify-between">
            <span className="micro-label text-secondary">Active Jobs</span>
            <LayersIcon className="text-[17px] text-primary" />
          </div>
          <div className="mt-2 flex items-baseline justify-between gap-2">
            <span className="kpi-numeral text-2xl sm:text-3xl text-primary tabular-nums">
              {processingCount}
            </span>
            <span className="ide-chip border-success-emerald/30 text-success-emerald text-[10px] shrink-0">
              LIVE
            </span>
          </div>
        </div>

        <div className="card-interactive studio-card p-4 flex flex-col justify-between min-h-[96px]">
          <div className="flex items-center justify-between">
            <span className="micro-label text-secondary">Online Workers</span>
            <ServerIcon className="text-[17px] text-success-emerald" />
          </div>
          <div className="mt-2 flex items-baseline justify-between gap-2">
            <span className="kpi-numeral text-2xl sm:text-3xl text-success-emerald tabular-nums">
              {liveWorkerCount}
            </span>
            <div className="flex items-center gap-1.5 ide-chip border-success-emerald/30 text-success-emerald text-[10px] shrink-0">
              <span className="active-dot" />
              <span>MESH</span>
            </div>
          </div>
        </div>

        <div className="card-interactive studio-card p-4 flex flex-col justify-between min-h-[96px]">
          <div className="flex items-center justify-between">
            <span className="micro-label text-secondary">Completed</span>
            <CheckIcon className="text-[17px] text-foreground/80" />
          </div>
          <div className="mt-2 flex items-baseline justify-between gap-2">
            <span className="kpi-numeral text-2xl sm:text-3xl text-foreground tabular-nums">
              {completedCount}
            </span>
            <span className="ide-chip text-secondary text-[10px] shrink-0">
              VERIFIED
            </span>
          </div>
        </div>

        <div className="card-interactive studio-card p-4 flex flex-col justify-between min-h-[96px]">
          <div className="flex items-center justify-between">
            <span className="micro-label text-secondary">Failed</span>
            <AlertCircleIcon className="text-[17px] text-error-crimson" />
          </div>
          <div className="mt-2 flex items-baseline justify-between gap-2">
            <span
              className={`kpi-numeral text-2xl sm:text-3xl tabular-nums ${
                failedCount > 0 ? "text-error-crimson" : "text-secondary"
              }`}
            >
              {failedCount}
            </span>
            <span
              className={`ide-chip text-[10px] shrink-0 ${
                failedCount > 0
                  ? "border-error-crimson/40 text-error-crimson bg-error-crimson/5"
                  : "text-secondary"
              }`}
            >
              ALERTS
            </span>
          </div>
        </div>
      </div>

      {/* Job Queue Table */}
      <section className="studio-card overflow-hidden shadow-sm">
        <div className="px-4 py-3 border-b border-border-base bg-surface-container flex flex-col md:flex-row justify-between items-start md:items-center gap-3">
          {/* Status Filter Pills */}
          <div className="flex flex-wrap items-center gap-1.5">
            {(
              [
                ["all", `All (${activeJobs.length})`],
                ["processing", `Processing (${processingCount})`],
                ["completed", `Completed (${completedCount})`],
                ["halted", `Halted (${haltedCount})`],
                ["failed", `Failed (${failedCount})`],
              ] as const
            ).map(([statusKey, label]) => {
              const isSelected = statusFilter === statusKey;
              const isFailedPill = statusKey === "failed";
              return (
                <button
                  key={statusKey}
                  type="button"
                  onClick={() => setStatusFilter(statusKey)}
                  className={`px-2.5 py-1 text-[11px] font-mono tabular-nums rounded-[6px] transition-all border cursor-pointer ${
                    isSelected
                      ? isFailedPill
                        ? "bg-error-crimson text-white font-bold border-error-crimson shadow-xs"
                        : "bg-primary text-on-primary font-bold border-primary shadow-xs"
                      : isFailedPill && failedCount > 0
                        ? "bg-error-crimson/10 text-error-crimson border-error-crimson/30 hover:border-error-crimson"
                        : "bg-surface text-secondary hover:text-foreground border-border-base"
                  }`}
                >
                  {label}
                </button>
              );
            })}
          </div>

          {/* Search Box */}
          <div className="relative w-full md:w-72 shrink-0">
            <SearchIcon className="absolute left-2.5 top-1/2 -translate-y-1/2 text-secondary text-[15px] pointer-events-none" />
            <input
              type="text"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Search alias, job ID, workload, pool..."
              className="w-full h-8 bg-surface border border-border-base rounded-[6px] pl-8 pr-7 text-xs font-mono text-foreground focus:outline-none focus:border-primary focus:ring-1 focus:ring-primary transition-all placeholder:text-secondary/50"
            />
            {searchQuery && (
              <button
                type="button"
                onClick={() => setSearchQuery("")}
                className="absolute right-2 top-1/2 -translate-y-1/2 text-secondary hover:text-foreground cursor-pointer"
                aria-label="Clear search"
              >
                <XIcon className="text-[14px]" />
              </button>
            )}
          </div>
        </div>

        <div className="overflow-x-auto custom-scrollbar">
          <table className="w-full text-left border-collapse">
            <thead>
              <tr className="bg-bg-subtle text-[11px] font-mono text-secondary uppercase tracking-[0.4px] border-b border-border-base">
                <th className="px-4 py-3 font-semibold whitespace-nowrap">Job ID</th>
                <th className="px-4 py-3 font-semibold min-w-[160px]">Alias</th>
                <th className="px-4 py-3 font-semibold whitespace-nowrap">Workload</th>
                <th className="px-4 py-3 font-semibold whitespace-nowrap">Pool</th>
                <th className="px-4 py-3 font-semibold whitespace-nowrap">Status</th>
                <th className="px-4 py-3 font-semibold min-w-[160px]">Progress</th>
                <th className="px-4 py-3 font-semibold text-right whitespace-nowrap">
                  Actions
                </th>
              </tr>
            </thead>
            <tbody className="text-sm font-sans">
              {filteredJobs.length === 0 ? (
                <tr>
                  <td
                    colSpan={7}
                    className="px-4 py-12 text-center text-secondary font-mono text-xs"
                  >
                    {activeJobs.length === 0 ? (
                      <div className="space-y-3">
                        <p>
                          No compute jobs in the queue. Deploy a new job to start
                          distributed execution.
                        </p>
                        <button
                          type="button"
                          onClick={openDeployModal}
                          className="btn-interactive px-3.5 py-1.5 text-xs micro-label bg-primary text-on-primary font-bold rounded-[8px] border border-primary inline-flex items-center gap-1.5 shadow-sm cursor-pointer"
                        >
                          <PlusIcon className="text-[14px]" />
                          <span>Deploy First Job</span>
                        </button>
                      </div>
                    ) : (
                      <div className="space-y-2">
                        <p>No jobs match the current search and status filters.</p>
                        <button
                          type="button"
                          onClick={() => {
                            setSearchQuery("");
                            setStatusFilter("all");
                          }}
                          className="text-primary hover:underline font-sans text-xs cursor-pointer"
                        >
                          Reset Filters
                        </button>
                      </div>
                    )}
                  </td>
                </tr>
              ) : (
                filteredJobs.map((job) => {
                  const progressPct = Math.max(0, Math.min(100, job.progress ?? 0));
                  return (
                    <tr
                      key={job.job_id}
                      onClick={() => router.push(`/orchestrator/job/${job.job_id}`)}
                      className="cursor-pointer hover:bg-surface-container/60 transition-colors border-b border-border-base/60 last:border-0 group"
                    >
                      <td className="px-4 py-3.5 whitespace-nowrap">
                        <span className="ide-chip font-bold text-primary border-primary/30 group-hover:border-primary">
                          #{job.job_id.slice(0, 10)}
                        </span>
                      </td>
                      <td className="px-4 py-3.5 max-w-[240px]">
                        <div className="flex items-center gap-2 min-w-0">
                          <span
                            className="font-semibold text-foreground truncate"
                            title={job.job_name}
                          >
                            {job.job_name || "Unnamed Job"}
                          </span>
                          {job.requires_password && (
                            <span
                              className="ide-chip text-[10px] border-primary/30 text-primary shrink-0"
                              title="Password protected job"
                            >
                              <LockIcon className="text-[11px]" />
                              <span>Locked</span>
                            </span>
                          )}
                        </div>
                      </td>
                      <td className="px-4 py-3.5 whitespace-nowrap">
                        <span className="ide-chip text-[10px] font-sans font-medium">
                          {formatWorkloadLabel(job.job_type)}
                        </span>
                      </td>
                      <td className="px-4 py-3.5 whitespace-nowrap">
                        <span className="ide-chip text-[10px] text-secondary">
                          {job.pool_id || "public_pool"}
                        </span>
                      </td>
                      <td className="px-4 py-3.5 whitespace-nowrap">
                        <span className={`ide-chip text-[10px] ${statusChipClasses(job.status)}`}>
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
                      </td>
                      <td className="px-4 py-3.5">
                        <div className="flex items-center gap-3">
                          <div className="flex-grow bg-surface-container rounded-full h-2 relative overflow-hidden border border-border-base/50 min-w-[80px]">
                            <div
                              className={`rounded-full h-full transition-all duration-500 ${
                                job.status === "processing"
                                  ? "bg-success-emerald"
                                  : job.status === "completed"
                                    ? "bg-primary"
                                    : job.status === "failed"
                                      ? "bg-error-crimson"
                                      : "bg-primary/50"
                              }`}
                              style={{ width: `${progressPct}%` }}
                            />
                          </div>
                          <span className="font-mono text-[11px] text-secondary font-medium tabular-nums w-9 shrink-0 text-right">
                            {progressPct}%
                          </span>
                        </div>
                      </td>
                      <td className="px-4 py-3.5 text-right whitespace-nowrap">
                        <div className="flex justify-end items-center gap-2">
                          <button
                            type="button"
                            disabled={deletingJobId === job.job_id}
                            onClick={(e) => handleDeleteJob(job, e)}
                            className="px-2 py-1 text-[11px] font-mono border border-error-crimson/30 hover:bg-error-crimson/15 text-error-crimson transition-all rounded-[6px] inline-flex items-center justify-center disabled:opacity-50 cursor-pointer"
                            title="Delete Job"
                            aria-label={`Delete job ${job.job_name || job.job_id}`}
                          >
                            <TrashIcon className="text-[14px]" />
                          </button>
                          <Link
                            href={`/orchestrator/job/${job.job_id}`}
                            onClick={(e) => e.stopPropagation()}
                            className="btn-interactive px-3 py-1 inline-flex items-center justify-center text-[11px] micro-label border border-border-base hover:border-primary text-secondary hover:text-primary transition-all rounded-[6px] bg-surface-container font-semibold"
                          >
                            Inspect
                          </Link>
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
    </>
  );
}
