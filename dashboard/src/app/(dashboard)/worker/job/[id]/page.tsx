"use client";

import { use, useEffect, useMemo, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { StyledSelect } from "@/components/styled-select";
import { API_BASE_URL, apiFetch, isLoopbackApiBase } from "@/lib/api";
import {
  type EventLog,
  type JobDetail,
  type JobStatus,
  type WorkerNetworkInfo,
  formatApiErrorDetail,
  formatComputeModeLabel,
  formatWorkloadLabel,
} from "@/lib/types";
import {
  AlertCircleIcon,
  ArrowLeftIcon,
  CheckIcon,
  CopyIcon,
  CpuIcon,
  LayersIcon,
  RefreshIcon,
  SearchIcon,
  ShieldCheckIcon,
  TerminalIcon,
  XIcon,
} from "@/components/icons";

function statusChipClasses(status?: JobStatus): string {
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

function getLogLevelClass(level: string): string {
  switch ((level || "").toUpperCase()) {
    case "SUCCESS":
      return "text-success-emerald font-semibold";
    case "ERROR":
      return "text-error-crimson font-semibold";
    case "WARNING":
      return "text-primary font-semibold";
    default:
      return "text-foreground/90";
  }
}

function getHostnameFromUrl(urlStr: string): string | null {
  try {
    return new URL(urlStr).hostname || null;
  } catch {
    return null;
  }
}

function WorkerJobContent({ jobId }: { jobId: string }) {
  const router = useRouter();

  const [job, setJob] = useState<JobDetail | null>(null);
  const [events, setEvents] = useState<EventLog[]>([]);
  const [networkInfo, setNetworkInfo] = useState<WorkerNetworkInfo | null>(null);
  const [pollError, setPollError] = useState<string | null>(null);

  const [activeTab, setActiveTab] = useState<"setup" | "telemetry">("setup");

  const [copiedCmd, setCopiedCmd] = useState(false);
  const [copiedBuildCmd, setCopiedBuildCmd] = useState(false);
  const [copiedLogs, setCopiedLogs] = useState(false);
  const [levelFilter, setLevelFilter] = useState<string>("ALL");
  const [logSearch, setLogSearch] = useState("");

  const terminalLogsRef = useRef<HTMLDivElement>(null);

  // Poll job detail (redirects to /worker on 404)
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

        if (res.status === 404) {
          router.push("/worker");
          return;
        }
        if (!res.ok) {
          let detail: unknown = null;
          try {
            const errBody = (await res.json()) as { detail?: unknown };
            detail = errBody?.detail ?? errBody;
          } catch {
            detail = null;
          }
          setPollError(
            formatApiErrorDetail(detail, `Job fetch failed (HTTP ${res.status}).`)
          );
          return;
        }

        const data = (await res.json()) as JobDetail;
        if (cancelled) return;
        setJob(data);
        setPollError(null);
      } catch (err) {
        if (!cancelled && !(err instanceof DOMException && err.name === "AbortError")) {
          setPollError("Unable to reach orchestrator API. Retrying...");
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

  // Poll telemetry events with deduplication
  useEffect(() => {
    let cancelled = false;
    let inFlight = false;
    let activeController: AbortController | null = null;

    const fetchEvents = async () => {
      if (inFlight || cancelled) return;
      inFlight = true;
      activeController = new AbortController();
      try {
        const res = await apiFetch(`/api/v1/jobs/${jobId}/events`, {
          jobId,
          signal: activeController.signal,
        });
        if (cancelled || !res.ok) return;
        const data = (await res.json()) as { events?: EventLog[] };
        if (cancelled || !Array.isArray(data.events)) return;
        const incoming = data.events;
        setEvents((prev) => {
          const seen = new Set(
            prev.map((e) => e._id || `${e.timestamp}-${e.source}-${e.message}`)
          );
          const merged = [...prev];
          for (const evt of incoming) {
            const key =
              evt._id || `${evt.timestamp}-${evt.source}-${evt.message}`;
            if (!seen.has(key)) {
              seen.add(key);
              merged.push(evt);
            }
          }
          return merged;
        });
      } catch {
        /* ignore transient telemetry poll failures */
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

  // Fetch Tailscale/LAN IP & env info once per jobId
  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();
    apiFetch("/api/v1/network-info", { signal: controller.signal })
      .then((res) => (res.ok ? res.json() : null))
      .then((data: WorkerNetworkInfo | null) => {
        if (!cancelled && data) {
          setNetworkInfo(data);
        }
      })
      .catch(() => {
        /* network info is optional enrichment */
      });
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [jobId]);

  // Auto-scroll telemetry terminal when visible and events arrive
  useEffect(() => {
    if (activeTab === "telemetry" && terminalLogsRef.current) {
      terminalLogsRef.current.scrollTop = terminalLogsRef.current.scrollHeight;
    }
  }, [events, activeTab]);

  const poolId = job?.pool_id || "public_pool";
  const normalizedJobType = (job?.job_type ?? "").toLowerCase().trim();
  const isGpuWorkload = [
    "model_training",
    "training",
    "train",
    "ml_training",
    "nn_training",
    "fedavg",
    "pytorch",
    "image",
    "image_processing",
  ].includes(normalizedJobType);

  const cpuImage =
    process.env.NEXT_PUBLIC_WORKER_IMAGE?.trim() || "daemon-worker";
  const gpuImage =
    process.env.NEXT_PUBLIC_WORKER_TRAIN_IMAGE?.trim() || "daemon-worker-train";
  const dockerImage = isGpuWorkload ? gpuImage : cpuImage;
  const isRegistryImage = dockerImage.includes("/");
  const dockerBuildCmd = isRegistryImage
    ? `docker pull ${dockerImage}`
    : isGpuWorkload
      ? `docker build -f worker/Dockerfile.train -t ${gpuImage} ./worker`
      : `docker build -t ${cpuImage} ./worker`;

  const originFallback =
    typeof window !== "undefined" ? window.location.origin : "";
  const effectiveApiBase = API_BASE_URL || originFallback;
  const loopbackApi = isLoopbackApiBase();
  const apiHost = useMemo(
    () => getHostnameFromUrl(effectiveApiBase),
    [effectiveApiBase]
  );

  const resolvedMasterIp =
    networkInfo?.tailscale_ip ||
    networkInfo?.lan_ip ||
    networkInfo?.master_ip ||
    (!loopbackApi ? apiHost : null);

  const hasNetworkHost = Boolean(resolvedMasterIp || !loopbackApi);
  const targetHost = resolvedMasterIp || apiHost || "host.docker.internal";
  const orchestratorUrl =
    loopbackApi && resolvedMasterIp
      ? `http://${resolvedMasterIp}:8000`
      : effectiveApiBase;

  const isProdMode =
    Boolean(networkInfo?.cloud_mode) ||
    networkInfo?.env?.toLowerCase() === "production";
  const cloudRabbitUrl = networkInfo?.worker_rabbitmq_url?.trim() || null;
  const rabbitCreds = isProdMode ? "<user>:<pass>" : "guest:guest";
  const rabbitUrl =
    cloudRabbitUrl || `amqp://${rabbitCreds}@${targetHost}:5672/`;

  const workerAuthToken = networkInfo?.worker_auth_token?.trim() || null;
  const authTokenFlag = workerAuthToken
    ? ` -e WORKER_AUTH_TOKEN="${workerAuthToken}"`
    : isProdMode
      ? ' -e WORKER_AUTH_TOKEN="<worker-token>"'
      : "";
  const minioFlag =
    !isProdMode && !cloudRabbitUrl
      ? ` -e MINIO_URL="http://${targetHost}:9090"`
      : "";
  const gpuDockerFlag = isGpuWorkload ? "--gpus all " : "";
  const localHostGatewayFlag =
    !hasNetworkHost && !cloudRabbitUrl
      ? "--add-host=host.docker.internal:host-gateway "
      : "";

  const dockerCommand = `docker run --rm -it ${gpuDockerFlag}${localHostGatewayFlag}-e ORCHESTRATOR_URL="${orchestratorUrl}" -e RABBITMQ_URL="${rabbitUrl}"${minioFlag}${authTokenFlag} -e POOL_ID="${poolId}" ${dockerImage}`;

  const filteredEvents = events.filter((evt) => {
    const levelMatch =
      levelFilter === "ALL" || (evt.level || "").toUpperCase() === levelFilter;
    if (!levelMatch) return false;
    const q = logSearch.trim().toLowerCase();
    if (!q) return true;
    return (
      (evt.message || "").toLowerCase().includes(q) ||
      (evt.source || "").toLowerCase().includes(q) ||
      (evt.worker_id || "").toLowerCase().includes(q)
    );
  });

  const copyCommand = () => {
    navigator.clipboard?.writeText(dockerCommand).catch(() => {
      /* ignore clipboard permission errors */
    });
    setCopiedCmd(true);
    setTimeout(() => setCopiedCmd(false), 2000);
  };

  const copyBuildCommand = () => {
    navigator.clipboard?.writeText(dockerBuildCmd).catch(() => {
      /* ignore clipboard permission errors */
    });
    setCopiedBuildCmd(true);
    setTimeout(() => setCopiedBuildCmd(false), 2000);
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

  const progressPct = Math.max(0, Math.min(100, job?.progress ?? 0));
  const completedChunks = job?.completed_chunks ?? 0;
  const totalChunks = job?.total_chunks ?? 10;

  return (
    <>
      {/* Executive Header Card */}
      <section className="studio-card p-5 space-y-4">
        <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-4 border-b border-border-base pb-4">
          <div className="flex items-start gap-3 min-w-0">
            <button
              type="button"
              onClick={() => router.push("/worker")}
              className="mt-0.5 p-2 rounded-[8px] border border-border-base hover:border-primary bg-surface-container text-secondary hover:text-primary transition-colors cursor-pointer shrink-0"
              aria-label="Back to worker pool"
              title="Back to Pool"
            >
              <ArrowLeftIcon className="text-[16px]" />
            </button>

            <div className="min-w-0 space-y-1.5">
              <div className="flex flex-wrap items-center gap-2">
                <h1 className="text-lg sm:text-xl font-sans font-bold text-foreground truncate">
                  {job?.job_name || "Loading Task..."}
                </h1>
                <span className="ide-chip font-bold text-primary border-primary/30">
                  #{jobId.slice(0, 10)}
                </span>
                {job && (
                  <span className={`ide-chip text-[10px] ${statusChipClasses(job.status)}`}>
                    <span
                      className={
                        job.status === "processing"
                          ? "active-dot"
                          : "w-1.5 h-1.5 rounded-full bg-current opacity-70"
                      }
                    />
                    <span>
                      {job.status === "stitching"
                        ? "STITCHING DELIVERABLES..."
                        : String(job.status || "processing").toUpperCase()}
                    </span>
                  </span>
                )}
                <span className="ide-chip text-[10px] text-secondary">{poolId}</span>
              </div>
              <p className="text-xs font-sans text-secondary">
                Connect a worker container or host process to pull shards and monitor execution live.
              </p>
            </div>
          </div>

          {/* Primary Header CTA */}
          <div className="flex flex-wrap items-center gap-2 shrink-0">
            <span className="ide-chip text-[10px] border-success-emerald/30 text-success-emerald">
              <span className="active-dot" />
              <span>LIVE TELEMETRY</span>
            </span>
            <button
              type="button"
              onClick={copyCommand}
              className="btn-interactive px-4 py-2 bg-primary text-on-primary text-xs micro-label font-bold rounded-[8px] border border-primary inline-flex items-center gap-2 shadow-sm cursor-pointer"
            >
              {copiedCmd ? (
                <>
                  <CheckIcon className="text-[14px]" />
                  <span>Copied Command</span>
                </>
              ) : (
                <>
                  <CopyIcon className="text-[14px]" />
                  <span>Copy Run Command</span>
                </>
              )}
            </button>
          </div>
        </div>

        {/* Cluster Progress Bar + Summary Stats */}
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-3 items-center pt-0.5">
          <div className="lg:col-span-6 space-y-1.5">
            <div className="flex items-center justify-between text-xs">
              <span className="micro-label text-secondary">Cluster Progress</span>
              <span className="font-mono font-bold text-primary tabular-nums">
                {progressPct}% ({completedChunks} / {totalChunks} chunks)
              </span>
            </div>
            <div className="w-full bg-surface-container h-2.5 rounded-full overflow-hidden border border-border-base/60">
              <div
                className={`h-full transition-all duration-500 rounded-full ${
                  job?.status === "processing"
                    ? "bg-success-emerald"
                    : job?.status === "completed"
                      ? "bg-primary"
                      : job?.status === "failed"
                        ? "bg-error-crimson"
                        : "bg-primary/50"
                }`}
                style={{ width: `${progressPct}%` }}
              />
            </div>
          </div>

          <div className="lg:col-span-6 grid grid-cols-3 gap-2.5">
            <div className="px-3 py-2 rounded-[10px] bg-surface-container border border-border-base">
              <span className="micro-label text-[10px] text-secondary block">
                Workload
              </span>
              <span className="font-sans font-semibold text-xs text-foreground truncate block mt-0.5">
                {job ? formatWorkloadLabel(job.job_type) : "--"}
              </span>
            </div>
            <div className="px-3 py-2 rounded-[10px] bg-surface-container border border-border-base">
              <span className="micro-label text-[10px] text-secondary block">
                Worker Image
              </span>
              <span className="font-mono text-[11px] text-primary truncate block mt-0.5">
                {dockerImage}
              </span>
            </div>
            <div className="px-3 py-2 rounded-[10px] bg-surface-container border border-border-base">
              <span className="micro-label text-[10px] text-secondary block">
                Hardware Req
              </span>
              <span className="font-mono text-[11px] text-foreground truncate block mt-0.5">
                {job ? formatComputeModeLabel(job.compute_mode) : "--"}
              </span>
            </div>
          </div>
        </div>

        {/* Poll Error Banner */}
        {pollError && (
          <div className="p-2.5 bg-error-crimson/10 border border-error-crimson/30 rounded-[8px] text-xs font-mono text-error-crimson flex items-center gap-2">
            <AlertCircleIcon className="text-[15px] shrink-0" />
            <span>{pollError}</span>
          </div>
        )}
      </section>

      {/* 2-Tab Navigation Bar */}
      <div
        role="tablist"
        aria-label="Worker node views"
        className="flex flex-wrap items-center gap-2 border-b border-border-base pb-2.5 shrink-0"
      >
        {(
          [
            { id: "setup", label: "Node Setup & Specs", icon: LayersIcon },
            {
              id: "telemetry",
              label: "Live Telemetry",
              icon: TerminalIcon,
              badge: events.length,
            },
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

      {/* Tab 1: Node Setup & Specs */}
      {activeTab === "setup" && (
        <div className="space-y-5 pb-4">
          {/* Stepped Worker Attachment Builder */}
          <section className="studio-card p-5 space-y-5">
            <div className="flex flex-col md:flex-row md:items-center justify-between gap-3 border-b border-border-base pb-3.5">
              <div className="flex items-center gap-2.5">
                <TerminalIcon className="text-[18px] text-primary" />
                <div>
                  <h2 className="micro-label font-bold text-foreground">
                    Attach Worker Node to Pool
                  </h2>
                  <p className="text-xs font-sans text-secondary mt-0.5">
                    Target cluster queue:{" "}
                    <span className="font-mono text-primary font-semibold">{poolId}</span>
                  </p>
                </div>
              </div>

              <div className="flex flex-wrap items-center gap-2">
                <span className="ide-chip text-[10px] border-primary/40 text-primary">
                  {isGpuWorkload
                    ? `GPU Only · ${gpuImage}`
                    : `CPU Only · ${cpuImage}`}
                </span>
                <span className="ide-chip text-[10px] text-secondary">
                  {cloudRabbitUrl ? "CloudAMQP TLS" : `Host: ${targetHost}`}
                </span>
              </div>
            </div>

            {!isRegistryImage ? (
              <div className="space-y-2">
                <div className="flex items-center justify-between gap-2">
                  <span className="micro-label text-[10px] text-secondary">
                    Step 1 &middot; Build Image Once (if not already built locally)
                  </span>
                  <button
                    type="button"
                    onClick={copyBuildCommand}
                    className="px-2.5 py-1 text-[10px] font-mono border border-border-base hover:border-primary rounded-[6px] text-secondary hover:text-primary bg-surface-container inline-flex items-center gap-1.5 transition-colors cursor-pointer"
                  >
                    {copiedBuildCmd ? (
                      <>
                        <CheckIcon className="text-[11px] text-success-emerald" />
                        <span className="text-success-emerald">Copied</span>
                      </>
                    ) : (
                      <>
                        <CopyIcon className="text-[11px]" />
                        <span>Copy Build</span>
                      </>
                    )}
                  </button>
                </div>
                <div className="px-3.5 py-2.5 bg-bg-subtle border border-border-base rounded-[10px] font-mono text-xs text-secondary select-all overflow-x-auto custom-scrollbar whitespace-nowrap">
                  {dockerBuildCmd}
                </div>
              </div>
            ) : (
              <div className="space-y-2">
                <div className="flex items-center justify-between gap-2">
                  <span className="micro-label text-[10px] text-secondary">
                    Step 1 &middot; Pull Published Registry Image (Optional &mdash; docker run pulls automatically)
                  </span>
                  <button
                    type="button"
                    onClick={copyBuildCommand}
                    className="px-2.5 py-1 text-[10px] font-mono border border-border-base hover:border-primary rounded-[6px] text-secondary hover:text-primary bg-surface-container inline-flex items-center gap-1.5 transition-colors cursor-pointer"
                  >
                    {copiedBuildCmd ? (
                      <>
                        <CheckIcon className="text-[11px] text-success-emerald" />
                        <span className="text-success-emerald">Copied</span>
                      </>
                    ) : (
                      <>
                        <CopyIcon className="text-[11px]" />
                        <span>Copy Pull</span>
                      </>
                    )}
                  </button>
                </div>
                <div className="px-3.5 py-2.5 bg-bg-subtle border border-border-base rounded-[10px] font-mono text-xs text-secondary select-all overflow-x-auto custom-scrollbar whitespace-nowrap">
                  {dockerBuildCmd}
                </div>
              </div>
            )}

            <div className="space-y-2">
              <div className="flex items-center justify-between gap-2">
                <span className="micro-label text-[10px] text-primary font-bold">
                  Step 2 &middot; Run Worker Container (
                  {cloudRabbitUrl
                    ? "Readymade Cloud Command"
                    : "Universal Command — Host & Remote Nodes"}
                  )
                </span>
                <button
                  type="button"
                  onClick={copyCommand}
                  className="px-3 py-1 text-[11px] font-mono border border-primary/40 hover:border-primary rounded-[6px] text-primary bg-primary/10 inline-flex items-center gap-1.5 transition-colors cursor-pointer"
                >
                  {copiedCmd ? (
                    <>
                      <CheckIcon className="text-[12px] text-success-emerald" />
                      <span className="text-success-emerald">Copied</span>
                    </>
                  ) : (
                    <>
                      <CopyIcon className="text-[12px]" />
                      <span>Copy</span>
                    </>
                  )}
                </button>
              </div>
              <pre className="p-4 bg-bg-subtle border border-primary/30 rounded-[12px] font-mono text-xs text-foreground whitespace-pre-wrap break-all leading-relaxed select-all shadow-inner">
                {dockerCommand}
              </pre>
            </div>

            {/* Contextual Environment Guidance */}
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3 pt-1">
              <div className="p-3 rounded-[10px] bg-surface-container border border-border-base flex items-start gap-2.5 text-xs font-sans text-secondary">
                <ShieldCheckIcon className="text-[16px] text-primary shrink-0 mt-0.5" />
                <div>
                  <span className="font-semibold text-foreground block">
                    {cloudRabbitUrl && workerAuthToken
                      ? "1-Click Cloud Worker Ready"
                      : isProdMode
                        ? "Production Auth Required"
                        : "LAN / Tailscale Ready"}
                  </span>
                  <span className="leading-relaxed">
                    {cloudRabbitUrl && workerAuthToken
                      ? "CloudAMQP TLS broker and worker authentication are pre-configured. Copy and run directly on any Docker host."
                      : isProdMode
                        ? "Replace any placeholder credentials with values provisioned by your cluster administrator."
                        : "MinIO presigned URLs and AMQP queue settings are pre-filled for your network host."}
                  </span>
                </div>
              </div>

              <div className="p-3 rounded-[10px] bg-surface-container border border-border-base flex items-start gap-2.5 text-xs font-sans text-secondary">
                <CpuIcon className="text-[16px] text-success-emerald shrink-0 mt-0.5" />
                <div>
                  <span className="font-semibold text-foreground block">
                    {isGpuWorkload ? "GPU Compute Image (CUDA)" : "Lightweight CPU Image"}
                  </span>
                  <span className="leading-relaxed">
                    {isGpuWorkload
                      ? `Model training and image processing run strictly on NVIDIA GPUs inside ${gpuImage}.`
                      : `CSV and unstructured text cleaning run strictly on CPU inside the slim ${cpuImage} container.`}
                  </span>
                </div>
              </div>
            </div>
          </section>

          {/* Workload Specifications */}
          <section className="studio-card p-5 space-y-3.5">
            <div className="flex items-center justify-between border-b border-border-base pb-3">
              <h2 className="micro-label font-bold text-foreground">
                Workload Specifications
              </h2>
              <span className="ide-chip text-[10px] text-secondary">
                {job ? formatWorkloadLabel(job.job_type) : "--"}
              </span>
            </div>

            <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 text-xs">
              <div className="p-3 rounded-[10px] bg-surface-container border border-border-base">
                <span className="micro-label text-[10px] text-secondary block mb-1">
                  Target Pool
                </span>
                <span className="font-mono text-primary font-semibold truncate block">
                  {poolId}
                </span>
              </div>
              <div className="p-3 rounded-[10px] bg-surface-container border border-border-base">
                <span className="micro-label text-[10px] text-secondary block mb-1">
                  Compute Mode
                </span>
                <span className="font-mono text-foreground truncate block">
                  {job ? formatComputeModeLabel(job.compute_mode) : "--"}
                </span>
              </div>
              <div className="p-3 rounded-[10px] bg-surface-container border border-border-base">
                <span className="micro-label text-[10px] text-secondary block mb-1">
                  Shards Done
                </span>
                <span className="kpi-numeral text-sm text-foreground tabular-nums">
                  {completedChunks} / {totalChunks}
                </span>
              </div>
              <div className="p-3 rounded-[10px] bg-surface-container border border-border-base">
                <span className="micro-label text-[10px] text-secondary block mb-1">
                  Client Origin
                </span>
                <span className="font-mono text-secondary truncate block">
                  {loopbackApi ? "Localhost Dev" : "Remote API"}
                </span>
              </div>
            </div>

            <div className="p-3 rounded-[10px] bg-bg-subtle border border-border-base">
              <span className="micro-label text-[10px] text-secondary block mb-1">
                Source Dataset URI
              </span>
              <p className="font-mono text-xs text-foreground/90 break-all">
                {job?.raw_data_url || "--"}
              </p>
            </div>
          </section>
        </div>
      )}

      {/* Tab 2: Live Telemetry */}
      {activeTab === "telemetry" && (
        <section className="studio-card flex-1 min-h-[460px] flex flex-col overflow-hidden shadow-sm">
          {/* Terminal Toolbar */}
          <div className="bg-surface-container border-b border-border-base px-4 py-3 flex flex-wrap items-center justify-between gap-3 shrink-0">
            <div className="flex items-center gap-2.5 min-w-0">
              <TerminalIcon className="text-[16px] text-primary shrink-0" />
              <span className="micro-label text-foreground font-bold truncate">
                Worker Telemetry Stream
              </span>
              <span className="ide-chip text-[10px] text-secondary tabular-nums shrink-0">
                {filteredEvents.length} / {events.length} events
              </span>
            </div>

            <div className="flex flex-wrap items-center gap-2 flex-1 justify-end">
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
                onChange={(val: string) => setLevelFilter(val)}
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
                    ? "Waiting for worker containers to claim partitions..."
                    : "No telemetry lines match your active search or level filter."}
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
            <div className="flex items-center gap-1.5 mt-3 text-primary font-mono text-[11px] pt-2 border-t border-border-base/40">
              <span>daemon@worker:~#</span>
              <span className="inline-block w-1.5 h-3.5 bg-primary animate-pulse" />
            </div>
          </div>
        </section>
      )}
    </>
  );
}

export default function WorkerJobDetails({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const resolvedParams = use(params);
  return <WorkerJobContent key={resolvedParams.id} jobId={resolvedParams.id} />;
}
