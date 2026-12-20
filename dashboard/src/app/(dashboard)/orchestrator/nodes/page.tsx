"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { apiFetch } from "@/lib/api";
import {
  DEMO_CLUSTER_JOB,
  DEMO_CLUSTER_JOB_ID,
  DEMO_CLUSTER_NODES,
} from "@/lib/demo-cluster";
import {
  type JobStatus,
  type JobSummary,
  type WorkerNode,
  formatApiErrorDetail,
  formatWorkloadLabel,
} from "@/lib/types";
import {
  AlertCircleIcon,
  ArrowRightIcon,
  BrainIcon,
  CpuIcon,
  LayersIcon,
  SearchIcon,
  ServerIcon,
  XIcon,
} from "@/components/icons";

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
    default:
      return "border-border-base text-secondary bg-surface-container";
  }
}

export default function ClusterNodesTaskListPage() {
  const router = useRouter();
  const [jobs, setJobs] = useState<JobSummary[]>([]);
  const [liveWorkersCount, setLiveWorkersCount] = useState<number>(0);
  const [fetchError, setFetchError] = useState<string | null>(null);
  const [searchQuery, setSearchQuery] = useState("");

  useEffect(() => {
    let cancelled = false;
    let inFlight = false;
    let activeController: AbortController | null = null;

    const loadData = async () => {
      if (inFlight || cancelled) return;
      inFlight = true;
      activeController = new AbortController();
      try {
        const [jobsRes, workersRes] = await Promise.allSettled([
          apiFetch("/api/v1/jobs?scope=mine", { signal: activeController.signal }),
          apiFetch("/api/v1/workers", { signal: activeController.signal }),
        ]);
        if (cancelled) return;

        let errMsg: string | null = null;
        if (jobsRes.status === "fulfilled") {
          if (jobsRes.value.ok) {
            const payload = (await jobsRes.value.json()) as {
              jobs?: JobSummary[];
            };
            if (!cancelled) {
              setJobs(Array.isArray(payload.jobs) ? payload.jobs : []);
            }
          } else {
            let detail: unknown = null;
            try {
              const errBody = (await jobsRes.value.json()) as {
                detail?: unknown;
              };
              detail = errBody?.detail;
            } catch {
              detail = null;
            }
            errMsg = formatApiErrorDetail(
              detail,
              `Failed to load jobs (HTTP ${jobsRes.value.status}).`
            );
          }
        } else if (
          !(
            jobsRes.reason instanceof DOMException &&
            jobsRes.reason.name === "AbortError"
          )
        ) {
          errMsg = "Unable to reach orchestrator API. Showing showcase task.";
        }

        if (workersRes.status === "fulfilled" && workersRes.value.ok) {
          const wdata = (await workersRes.value.json()) as {
            active_count?: number;
            workers?: WorkerNode[];
          };
          if (!cancelled) {
            const liveCount = Array.isArray(wdata.workers)
              ? wdata.workers.filter((w) => w.is_live !== false).length
              : (wdata.active_count ?? 0);
            setLiveWorkersCount(liveCount);
          }
        }

        if (!cancelled) {
          setFetchError(errMsg);
        }
      } catch {
        if (!cancelled) {
          setFetchError(
            "Unable to reach orchestrator API. Showcase cluster remains available."
          );
        }
      } finally {
        inFlight = false;
        activeController = null;
      }
    };

    loadData();
    const timer = setInterval(loadData, 4000);
    return () => {
      cancelled = true;
      activeController?.abort();
      clearInterval(timer);
    };
  }, []);

  const q = searchQuery.trim().toLowerCase();
  const filteredRealJobs = jobs.filter((job) => {
    if (!q) return true;
    return (
      (job.job_name || "").toLowerCase().includes(q) ||
      (job.job_id || "").toLowerCase().includes(q) ||
      (job.pool_id || "").toLowerCase().includes(q) ||
      formatWorkloadLabel(job.job_type).toLowerCase().includes(q)
    );
  });

  const showDemoCard =
    !q ||
    DEMO_CLUSTER_JOB.job_name.toLowerCase().includes(q) ||
    DEMO_CLUSTER_JOB_ID.toLowerCase().includes(q) ||
    DEMO_CLUSTER_JOB.pool_id.toLowerCase().includes(q) ||
    "20 nodes showcase".includes(q);

  return (
    <>
      {/* Header */}
      <div className="flex flex-col sm:flex-row justify-between items-start sm:items-end gap-3 border-b border-border-base pb-4">
        <div className="space-y-1">
          <div className="flex items-center gap-2.5">
            <h1 className="text-2xl sm:text-3xl font-bold title-tight text-foreground">
              Cluster Nodes Explorer
            </h1>
            <span className="ide-chip text-[10px] border-primary/40 text-primary">
              ORCHESTRATOR VISUALIZER
            </span>
          </div>
          <p className="text-xs sm:text-sm font-sans text-secondary">
            Select any compute task below to inspect its live animated worker
            mesh, node join events, and per-node hardware telemetry.
          </p>
        </div>

        <div className="flex items-center gap-2.5 shrink-0">
          <span className="ide-chip text-[10px] border-success-emerald/30 text-success-emerald">
            <span className="active-dot" />
            <span>{liveWorkersCount} Live Grid Nodes</span>
          </span>
        </div>
      </div>

      {fetchError && (
        <div className="p-3 bg-error-crimson/10 border border-error-crimson/30 rounded-[10px] text-xs font-mono text-error-crimson flex items-center gap-2">
          <AlertCircleIcon className="text-[15px] shrink-0" />
          <span>{fetchError}</span>
        </div>
      )}

      {/* Featured 20-Node Visualization Showcase Card */}
      {showDemoCard && (
        <section
          onClick={() => router.push(`/orchestrator/nodes/${DEMO_CLUSTER_JOB_ID}`)}
          className="studio-card card-interactive p-5 border-primary/40 bg-gradient-to-br from-primary/10 via-surface to-surface cursor-pointer shadow-sm"
        >
          <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-4">
            <div className="space-y-2 min-w-0">
              <div className="flex flex-wrap items-center gap-2">
                <span className="ide-chip text-[10px] border-primary bg-primary text-on-primary font-bold">
                  DEMO VISUALIZATION ONLY
                </span>
                <span className="ide-chip text-[10px] border-success-emerald/40 text-success-emerald bg-success-emerald/10">
                  <span className="active-dot" />
                  <span>20 CONNECTED NODES</span>
                </span>
                <span className="ide-chip text-[10px] text-secondary">
                  Force Constellation
                </span>
              </div>

              <div className="flex items-center gap-2.5">
                <BrainIcon className="text-[20px] text-primary shrink-0" />
                <h2 className="text-lg font-sans font-bold text-foreground truncate">
                  {DEMO_CLUSTER_JOB.job_name}
                </h2>
              </div>

              <p className="text-xs sm:text-sm font-sans text-secondary max-w-2xl">
                Interactive showcase task pre-loaded with 20 heterogeneous GPU &amp;
                CPU worker nodes ({DEMO_CLUSTER_NODES.filter((n) => n.has_gpu).length} CUDA GPUs +{" "}
                {DEMO_CLUSTER_NODES.filter((n) => !n.has_gpu).length} CPU relays) so you
                can preview dynamic node joining and hover telemetry HUDs on the live Force Constellation mesh.
              </p>
            </div>

            <div className="flex items-center gap-3 shrink-0">
              <div className="hidden sm:grid grid-cols-2 gap-2.5 text-xs">
                <div className="px-3 py-2 rounded-[10px] bg-surface-container border border-border-base">
                  <span className="micro-label text-[9px] text-secondary block">
                    Simulated Nodes
                  </span>
                  <span className="kpi-numeral text-base text-primary tabular-nums">
                    {DEMO_CLUSTER_NODES.length} Nodes
                  </span>
                </div>
                <div className="px-3 py-2 rounded-[10px] bg-surface-container border border-border-base">
                  <span className="micro-label text-[9px] text-secondary block">
                    Pool ID
                  </span>
                  <span className="font-mono text-[11px] text-foreground block mt-0.5">
                    {DEMO_CLUSTER_JOB.pool_id}
                  </span>
                </div>
              </div>

              <Link
                href={`/orchestrator/nodes/${DEMO_CLUSTER_JOB_ID}`}
                onClick={(e) => e.stopPropagation()}
                className="btn-interactive px-4 py-2.5 bg-primary text-on-primary text-xs micro-label font-bold rounded-[10px] border border-primary inline-flex items-center gap-2 shadow-sm"
              >
                <span>Inspect 20-Node Cluster</span>
                <ArrowRightIcon className="text-[14px]" />
              </Link>
            </div>
          </div>
        </section>
      )}

      {/* Real Orchestrator Tasks List */}
      <section className="studio-card overflow-hidden shadow-sm">
        <div className="px-4 py-3 border-b border-border-base bg-surface-container flex flex-col sm:flex-row justify-between items-start sm:items-center gap-3">
          <div className="flex items-center gap-2">
            <ServerIcon className="text-[16px] text-primary" />
            <h2 className="micro-label font-bold text-foreground">
              Orchestrator Tasks ({filteredRealJobs.length})
            </h2>
          </div>

          <div className="relative w-full sm:w-72 shrink-0">
            <SearchIcon className="absolute left-2.5 top-1/2 -translate-y-1/2 text-secondary text-[15px] pointer-events-none" />
            <input
              type="text"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Filter tasks by name, ID, pool..."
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
                <th className="px-4 py-3 font-semibold whitespace-nowrap">Task ID</th>
                <th className="px-4 py-3 font-semibold min-w-[170px]">Task Name</th>
                <th className="px-4 py-3 font-semibold whitespace-nowrap">Workload</th>
                <th className="px-4 py-3 font-semibold whitespace-nowrap">Pool</th>
                <th className="px-4 py-3 font-semibold whitespace-nowrap">Systems</th>
                <th className="px-4 py-3 font-semibold whitespace-nowrap">Status</th>
                <th className="px-4 py-3 font-semibold text-right whitespace-nowrap">
                  Cluster View
                </th>
              </tr>
            </thead>
            <tbody className="text-sm font-sans">
              {filteredRealJobs.length === 0 ? (
                <tr>
                  <td
                    colSpan={7}
                    className="px-4 py-10 text-center text-secondary font-mono text-xs"
                  >
                    <div className="space-y-1.5">
                      <LayersIcon className="text-xl text-secondary/50 mx-auto" />
                      <p>
                        {jobs.length === 0
                          ? "No real compute tasks deployed yet. Open the 20-Node Demo Cluster above or use Quick Deploy (+) on the left."
                          : "No tasks match your search filter."}
                      </p>
                    </div>
                  </td>
                </tr>
              ) : (
                filteredRealJobs.map((job) => {
                  const nodeCount =
                    job.workers_participated?.length ??
                    job.total_systems_used ??
                    0;
                  return (
                    <tr
                      key={job.job_id}
                      onClick={() =>
                        router.push(`/orchestrator/nodes/${job.job_id}`)
                      }
                      className="cursor-pointer hover:bg-surface-container/60 transition-colors border-b border-border-base/60 last:border-0 group"
                    >
                      <td className="px-4 py-3.5 whitespace-nowrap">
                        <span className="ide-chip font-bold text-primary border-primary/30 group-hover:border-primary">
                          #{job.job_id.slice(0, 10)}
                        </span>
                      </td>
                      <td className="px-4 py-3.5 max-w-[250px]">
                        <span
                          className="font-semibold text-foreground truncate block"
                          title={job.job_name}
                        >
                          {job.job_name || "Unnamed Job"}
                        </span>
                      </td>
                      <td className="px-4 py-3.5 whitespace-nowrap">
                        <span className="ide-chip text-[10px] font-sans font-medium inline-flex items-center gap-1.5">
                          <CpuIcon className="text-[12px] text-primary" />
                          <span>{formatWorkloadLabel(job.job_type)}</span>
                        </span>
                      </td>
                      <td className="px-4 py-3.5 whitespace-nowrap">
                        <span className="ide-chip text-[10px] text-secondary">
                          {job.pool_id || "public_pool"}
                        </span>
                      </td>
                      <td className="px-4 py-3.5 whitespace-nowrap font-mono text-xs tabular-nums text-foreground">
                        {nodeCount} {nodeCount === 1 ? "node" : "nodes"}
                      </td>
                      <td className="px-4 py-3.5 whitespace-nowrap">
                        <span
                          className={`ide-chip text-[10px] ${statusChipClasses(
                            job.status
                          )}`}
                        >
                          <span
                            className={
                              job.status === "processing"
                                ? "active-dot"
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
                      <td className="px-4 py-3.5 text-right whitespace-nowrap">
                        <Link
                          href={`/orchestrator/nodes/${job.job_id}`}
                          onClick={(e) => e.stopPropagation()}
                          className="btn-interactive px-3 py-1.5 inline-flex items-center gap-1.5 text-[11px] micro-label font-semibold border border-border-base hover:border-primary text-secondary hover:text-primary transition-all rounded-[7px] bg-surface-container"
                        >
                          <span>View Mesh</span>
                          <ArrowRightIcon className="text-[12px]" />
                        </Link>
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
