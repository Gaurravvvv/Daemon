"use client";

import { use, useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { apiFetch } from "@/lib/api";
import { ClusterVisualizer } from "@/components/cluster-visualizer";
import {
  type ClusterVisNode,
  DEMO_CLUSTER_JOB,
  DEMO_CLUSTER_JOB_ID,
  DEMO_CLUSTER_NODES,
  buildRealTaskClusterNodes,
  createSimulatedExtraNode,
} from "@/lib/demo-cluster";
import {
  type JobDetail,
  type JobStatus,
  type WorkerNode,
  formatApiErrorDetail,
  formatWorkloadLabel,
} from "@/lib/types";
import {
  AlertCircleIcon,
  ArrowLeftIcon,
  LayersIcon,
  PlusIcon,
  RefreshIcon,
} from "@/components/icons";

function statusChipClasses(status?: JobStatus): string {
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

function ClusterTaskVisualizerContent({ jobId }: { jobId: string }) {
  const router = useRouter();
  const isDemo = jobId === DEMO_CLUSTER_JOB_ID;

  const [job, setJob] = useState<JobDetail | null>(isDemo ? DEMO_CLUSTER_JOB : null);
  const [workers, setWorkers] = useState<WorkerNode[]>([]);
  const [fetchError, setFetchError] = useState<string | null>(null);
  const [extraSimNodes, setExtraSimNodes] = useState<ClusterVisNode[]>([]);
  const [visibleCount, setVisibleCount] = useState<number>(isDemo ? 1 : 0);
  const [replaySeed, setReplaySeed] = useState<number>(0);

  // Poll real task + live worker inventory when viewing a non-demo job
  useEffect(() => {
    if (isDemo) return;
    let cancelled = false;
    let inFlight = false;
    let activeController: AbortController | null = null;

    const loadTask = async () => {
      if (inFlight || cancelled) return;
      inFlight = true;
      activeController = new AbortController();
      try {
        const [jobRes, workersRes] = await Promise.allSettled([
          apiFetch(`/api/v1/jobs/${jobId}`, {
            jobId,
            signal: activeController.signal,
          }),
          apiFetch("/api/v1/workers", { signal: activeController.signal }),
        ]);
        if (cancelled) return;

        let nextError: string | null = null;

        if (jobRes.status === "fulfilled") {
          if (jobRes.value.status === 404) {
            router.push("/orchestrator/nodes");
            return;
          }
          if (jobRes.value.ok) {
            const jdata = (await jobRes.value.json()) as JobDetail;
            if (!cancelled) {
              setJob(jdata);
            }
          } else {
            let detail: unknown = null;
            try {
              const errBody = (await jobRes.value.json()) as { detail?: unknown };
              detail = errBody?.detail;
            } catch {
              detail = null;
            }
            nextError = formatApiErrorDetail(
              detail,
              `Failed to load task topology (HTTP ${jobRes.value.status}).`
            );
          }
        } else if (
          !(
            jobRes.reason instanceof DOMException &&
            jobRes.reason.name === "AbortError"
          )
        ) {
          nextError = "Unable to reach orchestrator API for task topology.";
        }

        if (workersRes.status === "fulfilled") {
          if (workersRes.value.ok) {
            const wdata = (await workersRes.value.json()) as {
              workers?: WorkerNode[];
            };
            if (!cancelled) {
              setWorkers(Array.isArray(wdata.workers) ? wdata.workers : []);
            }
          } else if (!nextError) {
            nextError = `Worker inventory returned HTTP ${workersRes.value.status}.`;
          }
        }

        if (!cancelled) {
          setFetchError(nextError);
        }
      } catch {
        if (!cancelled) {
          setFetchError("Unable to reach orchestrator API. Retrying...");
        }
      } finally {
        inFlight = false;
        activeController = null;
      }
    };

    loadTask();
    const timer = setInterval(loadTask, 3000);
    return () => {
      cancelled = true;
      activeController?.abort();
      clearInterval(timer);
    };
  }, [isDemo, jobId, router]);

  const baseNodes = isDemo
    ? DEMO_CLUSTER_NODES
    : buildRealTaskClusterNodes(job, workers);
  const allNodes = [...baseNodes, ...extraSimNodes];
  const targetNodeCount = allNodes.length;

  // Staggered dynamic node arrival (0 -> N smoothly)
  useEffect(() => {
    if (targetNodeCount === 0) return;
    const interval = setInterval(() => {
      setVisibleCount((prev) => {
        if (prev >= targetNodeCount) {
          clearInterval(interval);
          return prev;
        }
        return prev + 1;
      });
    }, 240);
    return () => clearInterval(interval);
  }, [targetNodeCount, replaySeed]);

  const handleReplayJoin = () => {
    setVisibleCount(1);
    setReplaySeed((prev) => prev + 1);
  };

  const handleSimulateNode = () => {
    setExtraSimNodes((prev) => [...prev, createSimulatedExtraNode(prev.length)]);
  };

  const activeJobName = job?.job_name || "Cluster Topology";
  const gpuCount = allNodes.filter((n) => n.has_gpu).length;
  const cpuCount = allNodes.length - gpuCount;

  return (
    <div className="flex flex-col flex-1 min-h-0 gap-4">
      {/* Top Bar: Task Identity + Dynamic Controls */}
      <section className="studio-card p-4 shrink-0">
        <div className="flex flex-col xl:flex-row xl:items-center justify-between gap-3">
          <div className="flex items-start gap-3 min-w-0">
            <button
              type="button"
              onClick={() => router.push("/orchestrator/nodes")}
              className="mt-0.5 p-2 rounded-[8px] border border-border-base hover:border-primary bg-surface-container text-secondary hover:text-primary transition-colors cursor-pointer shrink-0"
              aria-label="Back to task list"
              title="Back to Tasks"
            >
              <ArrowLeftIcon className="text-[16px]" />
            </button>

            <div className="min-w-0 space-y-1">
              <div className="flex flex-wrap items-center gap-2">
                <h1 className="text-base sm:text-lg font-sans font-bold text-foreground truncate">
                  {activeJobName}
                </h1>
                {isDemo ? (
                  <span className="ide-chip text-[10px] border-primary bg-primary text-on-primary font-bold">
                    DEMO · 20 NODES
                  </span>
                ) : (
                  <span className="ide-chip text-[10px] border-primary/30 text-primary">
                    #{jobId.slice(0, 10)}
                  </span>
                )}
                <span className={`ide-chip text-[10px] ${statusChipClasses(job?.status)}`}>
                  <span
                    className={
                      job?.status === "processing"
                        ? "active-dot"
                        : "w-1.5 h-1.5 rounded-full bg-current opacity-60"
                    }
                  />
                  <span>
                    {job?.status === "stitching"
                      ? "STITCHING DELIVERABLES..."
                      : String(job?.status || "processing").toUpperCase()}
                  </span>
                </span>
                <span className="ide-chip text-[10px] text-secondary">
                  {job ? formatWorkloadLabel(job.job_type) : "--"}
                </span>
              </div>

              <p className="text-xs font-sans text-secondary">
                Force Constellation · Live spring-physics mesh with neighbor ripples &middot; {gpuCount} GPU / {cpuCount} CPU
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2 shrink-0">
            <button
              type="button"
              onClick={handleReplayJoin}
              className="px-3 py-1.5 text-[11px] micro-label font-semibold rounded-[8px] border border-border-base hover:border-primary bg-surface-container text-foreground hover:text-primary inline-flex items-center gap-1.5 transition-colors cursor-pointer"
              title="Replay dynamic node join sequence"
            >
              <RefreshIcon className="text-[13px]" />
              <span>Replay Join</span>
            </button>

            <button
              type="button"
              onClick={handleSimulateNode}
              className="px-3 py-1.5 text-[11px] micro-label font-semibold rounded-[8px] border border-primary/40 bg-primary/10 text-primary hover:bg-primary hover:text-on-primary inline-flex items-center gap-1.5 transition-all cursor-pointer"
              title="Simulate a new worker node joining live"
            >
              <PlusIcon className="text-[13px]" />
              <span>Simulate Node</span>
            </button>

            {!isDemo && (
              <Link
                href={`/orchestrator/job/${jobId}`}
                className="px-3 py-1.5 text-[11px] micro-label font-semibold rounded-[8px] border border-border-base hover:border-border-hover bg-surface text-secondary hover:text-foreground inline-flex items-center gap-1.5 transition-colors"
              >
                <LayersIcon className="text-[13px]" />
                <span>Job Metrics</span>
              </Link>
            )}
          </div>
        </div>

        {fetchError && (
          <div className="mt-3 p-2.5 bg-error-crimson/10 border border-error-crimson/30 rounded-[8px] text-xs font-mono text-error-crimson flex items-center gap-2">
            <AlertCircleIcon className="text-[15px] shrink-0" />
            <span>{fetchError}</span>
          </div>
        )}
      </section>

      {/* Main Animated Cluster Canvas */}
      <div className="flex-1 min-h-[500px] flex flex-col">
        <ClusterVisualizer
          jobName={activeJobName}
          progressPct={job?.progress ?? 0}
          nodes={allNodes}
          visibleCount={visibleCount}
        />
      </div>
    </div>
  );
}

export default function ClusterTaskVisualizerPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const resolvedParams = use(params);
  return (
    <ClusterTaskVisualizerContent
      key={resolvedParams.id}
      jobId={resolvedParams.id}
    />
  );
}
