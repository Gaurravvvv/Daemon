"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { apiFetch, setJobAccessToken } from "@/lib/api";
import {
  type JobStatus,
  type JobSummary,
  type WorkerNode,
  formatApiErrorDetail,
  formatComputeModeLabel,
  formatWorkloadLabel,
  normalizeWorkloadCategory,
} from "@/lib/types";
import {
  AlertCircleIcon,
  ArrowRightIcon,
  BrainIcon,
  CpuIcon,
  DatabaseIcon,
  FileTextIcon,
  ImageIcon,
  KeyIcon,
  LayersIcon,
  LockIcon,
  RefreshIcon,
  SearchIcon,
  ServerIcon,
  XIcon,
} from "@/components/icons";

function statusChipClasses(status: JobStatus): string {
  switch (status) {
    case "processing":
      return "border-success-emerald/40 text-success-emerald bg-success-emerald/10";
    case "partitioning":
    case "stitching":
      return "border-accent-indigo/40 text-accent-indigo bg-accent-indigo/10";
    case "completed":
      return "border-primary/40 text-primary bg-primary/10";
    case "failed":
      return "border-error-crimson/40 text-error-crimson bg-error-crimson/10";
    case "halted":
      return "border-border-hover text-secondary bg-surface-container";
    default:
      return "border-border-base text-secondary bg-surface-container";
  }
}

function renderWorkloadIcon(jobType?: string) {
  const label = formatWorkloadLabel(jobType);
  switch (label) {
    case "CSV Cleaning":
      return <DatabaseIcon className="text-[14px] text-primary" />;
    case "Text Cleaning":
      return <FileTextIcon className="text-[14px] text-accent-indigo" />;
    case "Model Training":
      return <BrainIcon className="text-[14px] text-success-emerald" />;
    case "Image Processing":
      return <ImageIcon className="text-[14px] text-primary" />;
    default:
      return <CpuIcon className="text-[14px] text-secondary" />;
  }
}

export default function WorkerDashboard() {
  const router = useRouter();
  const [searchQuery, setSearchQuery] = useState("");
  const [jobs, setJobs] = useState<JobSummary[]>([]);
  const [onlineWorkers, setOnlineWorkers] = useState<WorkerNode[]>([]);
  const [fetchError, setFetchError] = useState<string | null>(null);
  const [isLoading, setIsLoading] = useState(true);

  const [poolFilter, setPoolFilter] = useState<"public" | "private">("public");
  const [clusterIdInput, setClusterIdInput] = useState("private_cluster_01");
  const [workloadFilter, setWorkloadFilter] = useState<
    "all" | "training" | "csv" | "text" | "image"
  >("all");

  const [selectedJob, setSelectedJob] = useState<JobSummary | null>(null);
  const [passwordInput, setPasswordInput] = useState("");
  const [passwordError, setPasswordError] = useState("");
  const [isVerifying, setIsVerifying] = useState(false);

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
          apiFetch("/api/v1/jobs", { signal: activeController.signal }),
          apiFetch("/api/v1/workers", { signal: activeController.signal }),
        ]);
        if (cancelled) return;

        let nextError: string | null = null;

        if (jobsRes.status === "fulfilled") {
          if (jobsRes.value.ok) {
            const data = (await jobsRes.value.json()) as { jobs?: JobSummary[] };
            if (!cancelled) {
              setJobs(Array.isArray(data?.jobs) ? data.jobs : []);
            }
          } else {
            let detail: unknown = null;
            try {
              const errBody = (await jobsRes.value.json()) as { detail?: unknown };
              detail = errBody?.detail ?? errBody;
            } catch {
              detail = null;
            }
            nextError = formatApiErrorDetail(
              detail,
              `Failed to load pool workloads (HTTP ${jobsRes.value.status}).`
            );
          }
        } else if (
          !(
            jobsRes.reason instanceof DOMException &&
            jobsRes.reason.name === "AbortError"
          )
        ) {
          nextError = "Unable to reach orchestrator API. Retrying...";
        }

        if (workersRes.status === "fulfilled") {
          if (workersRes.value.ok) {
            const wdata = (await workersRes.value.json()) as {
              workers?: WorkerNode[];
            };
            if (!cancelled) {
              setOnlineWorkers(Array.isArray(wdata?.workers) ? wdata.workers : []);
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
          setIsLoading(false);
        }
      } catch {
        if (!cancelled) {
          setFetchError("Unable to reach orchestrator API. Retrying...");
          setIsLoading(false);
        }
      } finally {
        inFlight = false;
        activeController = null;
      }
    };

    fetchData();
    const interval = setInterval(fetchData, 3000);
    return () => {
      cancelled = true;
      activeController?.abort();
      clearInterval(interval);
    };
  }, []);

  const normalizedCluster = clusterIdInput.trim().toLowerCase();
  const normalizedQuery = searchQuery.trim().toLowerCase();

  const activeJobsAll = jobs.filter(
    (job) => job.status === "processing" || job.status === "partitioning"
  );

  const poolScopedJobs = activeJobsAll.filter((job) => {
    if (poolFilter === "public") {
      return !job.pool_id || job.pool_id === "public_pool";
    }
    if (!normalizedCluster) return false;
    return (job.pool_id ?? "").toLowerCase() === normalizedCluster;
  });

  const filteredJobs = poolScopedJobs.filter((job) => {
    if (workloadFilter !== "all") {
      if (normalizeWorkloadCategory(job.job_type) !== workloadFilter) {
        return false;
      }
    }
    if (!normalizedQuery) return true;
    const nameMatch = (job.job_name ?? "").toLowerCase().includes(normalizedQuery);
    const idMatch = (job.job_id ?? "").toLowerCase().includes(normalizedQuery);
    const typeMatch = formatWorkloadLabel(job.job_type)
      .toLowerCase()
      .includes(normalizedQuery);
    const poolMatch = (job.pool_id ?? "").toLowerCase().includes(normalizedQuery);
    return nameMatch || idMatch || typeMatch || poolMatch;
  });

  const liveWorkers = onlineWorkers.filter((w) => w.is_live !== false);
  const gpuWorkersCount = liveWorkers.filter((w) => Boolean(w.system_info?.has_gpu)).length;
  const poolWorkers = liveWorkers.filter((w) => {
    if (poolFilter === "public") {
      return !w.pool_id || w.pool_id === "public_pool";
    }
    if (!normalizedCluster) return false;
    return (w.pool_id ?? "").toLowerCase() === normalizedCluster;
  });

  const handleJobClick = (job: JobSummary) => {
    if (job.requires_password) {
      setSelectedJob(job);
      setPasswordInput("");
      setPasswordError("");
    } else {
      router.push(`/worker/job/${job.job_id}`);
    }
  };

  const handleVerifyPassword = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedJob) return;
    if (!passwordInput.trim()) {
      setPasswordError("Please enter the cluster password.");
      return;
    }

    setIsVerifying(true);
    setPasswordError("");

    try {
      const res = await apiFetch(`/api/v1/jobs/${selectedJob.job_id}/verify_password`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ password: passwordInput }),
      });

      let data: { access_token?: string; detail?: unknown } = {};
      try {
        data = (await res.json()) as { access_token?: string; detail?: unknown };
      } catch {
        data = {};
      }

      if (!res.ok) {
        setPasswordError(
          formatApiErrorDetail(data.detail, "Incorrect password. Access denied.")
        );
        return;
      }

      if (data.access_token) {
        setJobAccessToken(selectedJob.job_id, data.access_token);
      }

      const targetId = selectedJob.job_id;
      setSelectedJob(null);
      router.push(`/worker/job/${targetId}`);
    } catch {
      setPasswordError("Network error verifying password with orchestrator.");
    } finally {
      setIsVerifying(false);
    }
  };

  const activePoolLabel =
    poolFilter === "public"
      ? "public_pool"
      : normalizedCluster || "unspecified_cluster";

  return (
    <>
      {/* Protected Cluster Passkey Modal */}
      {selectedJob && (
        <div className="fixed inset-0 z-[100] flex items-center justify-center bg-black/75 backdrop-blur-sm p-3 sm:p-4">
          <div className="bg-surface border border-border-base w-full max-w-md rounded-[16px] shadow-2xl overflow-hidden">
            <div className="border-b border-border-base px-5 py-4 flex justify-between items-center bg-surface-container">
              <div className="flex items-center gap-2.5">
                <div className="w-8 h-8 rounded-[8px] bg-primary/10 border border-primary/30 flex items-center justify-center text-primary">
                  <LockIcon className="text-[16px]" />
                </div>
                <div>
                  <h2 className="micro-label font-bold text-foreground">
                    Protected Cluster Task
                  </h2>
                  <p className="font-mono text-[11px] text-secondary mt-0.5">
                    #{selectedJob.job_id} &middot; {selectedJob.pool_id}
                  </p>
                </div>
              </div>
              <button
                type="button"
                onClick={() => setSelectedJob(null)}
                className="text-secondary hover:text-foreground p-1 rounded-[6px] hover:bg-surface transition-colors cursor-pointer"
                aria-label="Close modal"
              >
                <XIcon className="text-[18px]" />
              </button>
            </div>

            <form onSubmit={handleVerifyPassword} className="p-5 space-y-4">
              <p className="text-xs font-sans text-secondary leading-relaxed">
                This task is protected. Enter the cluster passkey for{" "}
                <span className="font-semibold text-foreground">
                  {selectedJob.job_name || selectedJob.job_id}
                </span>{" "}
                to view attach commands and live node telemetry.
              </p>

              <div className="space-y-1.5">
                <label
                  htmlFor="worker-cluster-passkey"
                  className="block micro-label text-secondary"
                >
                  Cluster Passkey
                </label>
                <div className="relative">
                  <KeyIcon className="absolute left-3 top-1/2 -translate-y-1/2 text-secondary text-[15px] pointer-events-none" />
                  <input
                    id="worker-cluster-passkey"
                    type="password"
                    required
                    autoFocus
                    autoComplete="off"
                    value={passwordInput}
                    onChange={(e) => {
                      setPasswordInput(e.target.value);
                      if (passwordError) setPasswordError("");
                    }}
                    placeholder="Enter passkey..."
                    className="w-full h-10 bg-bg-subtle border border-border-base pl-9 pr-3 text-sm font-sans text-foreground rounded-[8px] focus:outline-none focus:border-primary focus:ring-1 focus:ring-primary transition-all placeholder:text-secondary/50"
                  />
                </div>
              </div>

              {passwordError && (
                <div className="p-2.5 bg-error-crimson/10 border border-error-crimson/30 rounded-[8px] text-xs font-mono text-error-crimson flex items-center gap-2">
                  <AlertCircleIcon className="text-[14px] shrink-0" />
                  <span>{passwordError}</span>
                </div>
              )}

              <div className="flex justify-end gap-2.5 pt-2 border-t border-border-base">
                <button
                  type="button"
                  onClick={() => setSelectedJob(null)}
                  className="px-3.5 py-2 text-xs micro-label font-semibold text-secondary hover:text-foreground border border-border-base rounded-[8px] bg-surface transition-colors cursor-pointer"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  disabled={isVerifying}
                  className="btn-interactive px-4 py-2 bg-primary text-on-primary text-xs micro-label font-bold rounded-[8px] border border-primary inline-flex items-center gap-1.5 disabled:opacity-50 cursor-pointer"
                >
                  <span>{isVerifying ? "Verifying..." : "Unlock & Attach"}</span>
                  <ArrowRightIcon className="text-[13px]" />
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Header */}
      <div className="flex flex-col sm:flex-row justify-between items-start sm:items-end gap-4 border-b border-border-base pb-4">
        <div className="space-y-1">
          <div className="flex items-center gap-2.5">
            <h1 className="text-xl sm:text-2xl font-sans font-bold text-foreground tracking-tight">
              Worker Compute Pool
            </h1>
            <span className="ide-chip border-success-emerald/30 text-success-emerald text-[10px]">
              <span className="active-dot" />
              <span>{activePoolLabel}</span>
            </span>
          </div>
          <p className="text-xs sm:text-sm font-sans text-secondary">
            Attach GPU or CPU worker nodes to public compute tasks or private clusters.
          </p>
        </div>

        {/* Pool Mode Switcher */}
        <div className="flex flex-wrap items-center gap-2 bg-surface-container p-1.5 rounded-[10px] border border-border-base shrink-0">
          <button
            type="button"
            onClick={() => setPoolFilter("public")}
            className={`px-3 py-1.5 text-xs micro-label font-semibold rounded-[7px] transition-all cursor-pointer ${
              poolFilter === "public"
                ? "bg-primary text-on-primary font-bold shadow-sm"
                : "text-secondary hover:text-foreground"
            }`}
          >
            Public Pool
          </button>
          <button
            type="button"
            onClick={() => setPoolFilter("private")}
            className={`px-3 py-1.5 text-xs micro-label font-semibold rounded-[7px] transition-all flex items-center gap-1.5 cursor-pointer ${
              poolFilter === "private"
                ? "bg-primary text-on-primary font-bold shadow-sm"
                : "text-secondary hover:text-foreground"
            }`}
          >
            <LockIcon className="text-[12px]" />
            <span>Private Cluster</span>
          </button>
        </div>
      </div>

      {/* Fetch Error Banner */}
      {fetchError && (
        <div className="p-3 bg-error-crimson/10 border border-error-crimson/30 rounded-[10px] text-xs font-mono text-error-crimson flex items-center gap-2">
          <AlertCircleIcon className="text-[15px] shrink-0" />
          <span>{fetchError}</span>
        </div>
      )}

      {/* KPI Summary Row (matches Orchestrator Console) */}
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3 sm:gap-4">
        <div className="card-interactive studio-card p-4 flex flex-col justify-between min-h-[94px]">
          <div className="flex items-center justify-between">
            <span className="micro-label text-secondary">Pool Queue</span>
            <LayersIcon className="text-[17px] text-primary" />
          </div>
          <div className="mt-2 flex items-baseline justify-between gap-2">
            <span className="kpi-numeral text-2xl sm:text-3xl text-primary tabular-nums">
              {poolScopedJobs.length}
            </span>
            <span className="ide-chip border-primary/30 text-primary text-[10px] shrink-0">
              AVAILABLE
            </span>
          </div>
        </div>

        <div className="card-interactive studio-card p-4 flex flex-col justify-between min-h-[94px]">
          <div className="flex items-center justify-between">
            <span className="micro-label text-secondary">Online Nodes</span>
            <ServerIcon className="text-[17px] text-success-emerald" />
          </div>
          <div className="mt-2 flex items-baseline justify-between gap-2">
            <span className="kpi-numeral text-2xl sm:text-3xl text-success-emerald tabular-nums">
              {poolWorkers.length}
            </span>
            <div className="flex items-center gap-1.5 ide-chip border-success-emerald/30 text-success-emerald text-[10px] shrink-0">
              <span className="active-dot" />
              <span>IN POOL</span>
            </div>
          </div>
        </div>

        <div className="card-interactive studio-card p-4 flex flex-col justify-between min-h-[94px]">
          <div className="flex items-center justify-between">
            <span className="micro-label text-secondary">GPU Nodes</span>
            <CpuIcon className="text-[17px] text-foreground/80" />
          </div>
          <div className="mt-2 flex items-baseline justify-between gap-2">
            <span className="kpi-numeral text-2xl sm:text-3xl text-foreground tabular-nums">
              {gpuWorkersCount}
            </span>
            <span className="ide-chip text-secondary text-[10px] shrink-0">
              CUDA READY
            </span>
          </div>
        </div>

        <div className="card-interactive studio-card p-4 flex flex-col justify-between min-h-[94px]">
          <div className="flex items-center justify-between">
            <span className="micro-label text-secondary">Mesh Total</span>
            <BrainIcon className="text-[17px] text-accent-indigo" />
          </div>
          <div className="mt-2 flex items-baseline justify-between gap-2">
            <span className="kpi-numeral text-2xl sm:text-3xl text-foreground tabular-nums">
              {activeJobsAll.length}
            </span>
            <span className="ide-chip text-secondary text-[10px] shrink-0">
              GLOBAL JOBS
            </span>
          </div>
        </div>
      </div>

      {/* Pool Workloads Table */}
      <section className="studio-card overflow-hidden shadow-sm">
        {/* Toolbar: Private Cluster Input / Workload Filters + Search */}
        <div className="px-4 py-3 border-b border-border-base bg-surface-container flex flex-col lg:flex-row justify-between items-start lg:items-center gap-3">
          <div className="flex flex-wrap items-center gap-2 w-full lg:w-auto">
            {poolFilter === "private" && (
              <div className="flex items-center gap-2 pr-2 mr-1 border-r border-border-base">
                <label
                  htmlFor="target-cluster-input"
                  className="micro-label text-[10px] text-secondary whitespace-nowrap"
                >
                  Cluster ID
                </label>
                <input
                  id="target-cluster-input"
                  type="text"
                  value={clusterIdInput}
                  onChange={(e) => setClusterIdInput(e.target.value)}
                  placeholder="private_cluster_01"
                  className="h-8 w-44 bg-surface border border-border-base rounded-[6px] px-2.5 text-xs font-mono text-primary focus:outline-none focus:border-primary focus:ring-1 focus:ring-primary placeholder:text-secondary/40"
                />
              </div>
            )}

            <div className="flex flex-wrap items-center gap-1.5">
              {(
                [
                  ["all", "All Workloads"],
                  ["training", "Model Training"],
                  ["csv", "CSV Cleaning"],
                  ["text", "Text Cleaning"],
                  ["image", "Image"],
                ] as const
              ).map(([key, label]) => {
                const isSelected = workloadFilter === key;
                return (
                  <button
                    key={key}
                    type="button"
                    onClick={() => setWorkloadFilter(key)}
                    className={`px-2.5 py-1 text-[11px] font-mono rounded-[6px] transition-all border cursor-pointer ${
                      isSelected
                        ? "bg-primary text-on-primary font-bold border-primary shadow-xs"
                        : "bg-surface text-secondary hover:text-foreground border-border-base"
                    }`}
                  >
                    {label}
                  </button>
                );
              })}
            </div>
          </div>

          <div className="relative w-full lg:w-72 shrink-0">
            <SearchIcon className="absolute left-2.5 top-1/2 -translate-y-1/2 text-secondary text-[15px] pointer-events-none" />
            <input
              type="text"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Search job ID, alias, workload..."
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

        {/* Workloads Table */}
        <div className="overflow-x-auto custom-scrollbar">
          <table className="w-full text-left border-collapse">
            <thead>
              <tr className="bg-bg-subtle text-[11px] font-mono text-secondary uppercase tracking-[0.4px] border-b border-border-base">
                <th className="px-4 py-3 font-semibold whitespace-nowrap">Job ID</th>
                <th className="px-4 py-3 font-semibold min-w-[170px]">Alias</th>
                <th className="px-4 py-3 font-semibold whitespace-nowrap">Workload</th>
                <th className="px-4 py-3 font-semibold whitespace-nowrap">Hardware</th>
                <th className="px-4 py-3 font-semibold whitespace-nowrap">Status</th>
                <th className="px-4 py-3 font-semibold min-w-[175px]">Progress</th>
                <th className="px-4 py-3 font-semibold text-right whitespace-nowrap">
                  Action
                </th>
              </tr>
            </thead>
            <tbody className="text-sm font-sans">
              {isLoading ? (
                <tr>
                  <td
                    colSpan={7}
                    className="px-4 py-12 text-center text-secondary font-mono text-xs"
                  >
                    <div className="flex flex-col items-center justify-center gap-2.5">
                      <RefreshIcon className="text-xl text-primary animate-spin" />
                      <span>Polling active compute tasks...</span>
                    </div>
                  </td>
                </tr>
              ) : filteredJobs.length === 0 ? (
                <tr>
                  <td
                    colSpan={7}
                    className="px-4 py-12 text-center text-secondary font-mono text-xs"
                  >
                    <div className="space-y-2 max-w-md mx-auto">
                      <p className="text-foreground font-sans font-semibold text-sm">
                        {poolFilter === "public"
                          ? "No active tasks in public_pool"
                          : `No active tasks in "${clusterIdInput || "cluster"}"`}
                      </p>
                      <p className="text-secondary text-xs font-sans">
                        {workloadFilter !== "all" || searchQuery.trim()
                          ? "No tasks match your active search or workload filters."
                          : "Only jobs currently partitioning or processing appear here for worker attachment."}
                      </p>
                      {(workloadFilter !== "all" || searchQuery.trim()) && (
                        <button
                          type="button"
                          onClick={() => {
                            setWorkloadFilter("all");
                            setSearchQuery("");
                          }}
                          className="text-primary hover:underline font-sans text-xs cursor-pointer pt-1"
                        >
                          Reset Filters
                        </button>
                      )}
                    </div>
                  </td>
                </tr>
              ) : (
                filteredJobs.map((job) => {
                  const pct = Math.max(0, Math.min(100, job.progress ?? 0));
                  const completedChunks = job.completed_chunks ?? 0;
                  const totalChunks = job.total_chunks ?? 10;
                  const isGpuOnly = job.compute_mode === "gpu_only";
                  return (
                    <tr
                      key={job.job_id}
                      onClick={() => handleJobClick(job)}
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
                            {job.job_name || "Unnamed Task"}
                          </span>
                          {job.requires_password && (
                            <span
                              className="ide-chip text-[10px] border-primary/30 text-primary shrink-0"
                              title="Password protected task"
                            >
                              <LockIcon className="text-[11px]" />
                              <span>Locked</span>
                            </span>
                          )}
                        </div>
                      </td>

                      <td className="px-4 py-3.5 whitespace-nowrap">
                        <span className="ide-chip text-[10px] font-sans font-medium inline-flex items-center gap-1.5">
                          {renderWorkloadIcon(job.job_type)}
                          <span>{formatWorkloadLabel(job.job_type)}</span>
                        </span>
                      </td>

                      <td className="px-4 py-3.5 whitespace-nowrap">
                        <span
                          className={`ide-chip text-[10px] ${
                            isGpuOnly
                              ? "border-primary/40 text-primary bg-primary/5"
                              : "text-secondary"
                          }`}
                        >
                          {formatComputeModeLabel(job.compute_mode)}
                        </span>
                      </td>

                      <td className="px-4 py-3.5 whitespace-nowrap">
                        <span className={`ide-chip text-[10px] ${statusChipClasses(job.status)}`}>
                          <span
                            className={
                              job.status === "processing"
                                ? "active-dot"
                                : "w-1.5 h-1.5 rounded-full bg-current opacity-70"
                            }
                          />
                          <span>{String(job.status || "processing").toUpperCase()}</span>
                        </span>
                      </td>

                      <td className="px-4 py-3.5">
                        <div className="flex items-center gap-3">
                          <div className="flex-grow bg-surface-container rounded-full h-2 relative overflow-hidden border border-border-base/50 min-w-[80px]">
                            <div
                              className="bg-primary rounded-full h-full transition-all duration-500"
                              style={{ width: `${pct}%` }}
                            />
                          </div>
                          <span className="font-mono text-[11px] text-secondary tabular-nums whitespace-nowrap shrink-0">
                            {pct}% ({completedChunks}/{totalChunks})
                          </span>
                        </div>
                      </td>

                      <td className="px-4 py-3.5 text-right whitespace-nowrap">
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation();
                            handleJobClick(job);
                          }}
                          className="btn-interactive px-3 py-1.5 inline-flex items-center gap-1.5 text-[11px] micro-label font-bold rounded-[7px] border border-primary/40 bg-primary/10 text-primary hover:bg-primary hover:text-on-primary transition-all cursor-pointer"
                        >
                          <span>{job.requires_password ? "Unlock" : "Attach Node"}</span>
                          <ArrowRightIcon className="text-[12px]" />
                        </button>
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
