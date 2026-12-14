"use client";

import React, { useState, useEffect, useRef, use } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { StyledSelect } from "@/components/styled-select";
import { API_BASE_URL, apiFetch, isLoopbackApiBase } from "@/lib/api";

interface EventLog {
  _id?: string;
  timestamp: string;
  source: string;
  level: string;
  message: string;
  worker_id?: string;
}

export default function WorkerJobDetails({ params }: { params: Promise<{ id: string }> }) {
  const router = useRouter();
  const resolvedParams = use(params);
  const [job, setJob] = useState<any>(null);
  const [copied, setCopied] = useState(false);
  const [copiedLogs, setCopiedLogs] = useState(false);
  const [events, setEvents] = useState<EventLog[]>([]);
  const [levelFilter, setLevelFilter] = useState("ALL");
  const lastTimestampRef = useRef<string | null>(null);
  const terminalLogsRef = useRef<HTMLDivElement>(null);

  // Poll job status
  useEffect(() => {
    const fetchJob = async () => {
      try {
        const res = await apiFetch(`/api/v1/jobs/${resolvedParams.id}`, {
          jobId: resolvedParams.id,
        });
        if (!res.ok) {
           if (res.status === 404) router.push("/worker");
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
    let cancelled = false;
    lastTimestampRef.current = null;
    setEvents([]);

    const eventKey = (e: EventLog) =>
      e._id || `${e.timestamp}|${e.source}|${e.level}|${e.message}`;

    const fetchEvents = async () => {
      try {
        const url = lastTimestampRef.current
          ? `/api/v1/jobs/${resolvedParams.id}/events?after=${encodeURIComponent(lastTimestampRef.current)}`
          : `/api/v1/jobs/${resolvedParams.id}/events`;
        const res = await apiFetch(url, { jobId: resolvedParams.id });
        if (!res.ok || cancelled) return;
        const data = await res.json();
        if (cancelled) return;
        const newEvents: EventLog[] = data.events || [];
        if (newEvents.length > 0) {
          setEvents(prev => {
            const seen = new Set(prev.map(eventKey));
            const unique = newEvents.filter(e => {
              const key = eventKey(e);
              if (seen.has(key)) return false;
              seen.add(key);
              return true;
            });
            return unique.length > 0 ? [...prev, ...unique] : prev;
          });
          lastTimestampRef.current = newEvents[newEvents.length - 1].timestamp;
        }
      } catch (e) { /* retry next interval */ }
    };
    fetchEvents();
    const interval = setInterval(fetchEvents, 2000);
    return () => {
      cancelled = true;
      clearInterval(interval);
    };
  }, [resolvedParams.id]);

  // Auto-scroll terminal internally
  useEffect(() => {
    if (terminalLogsRef.current) {
      terminalLogsRef.current.scrollTop = terminalLogsRef.current.scrollHeight;
    }
  }, [events]);

  const [attachMode, setAttachMode] = useState<"script" | "docker">("script");
  const [dockerTarget, setDockerTarget] = useState<"remote" | "local">("remote");
  const [networkInfo, setNetworkInfo] = useState<{
    master_ip?: string;
    tailscale_ip?: string | null;
    lan_ip?: string | null;
    env?: string;
  } | null>(null);

  useEffect(() => {
    const fetchNetworkInfo = async () => {
      try {
        const res = await apiFetch("/api/v1/network-info", {
          jobId: resolvedParams.id,
        });
        if (res.ok) {
          setNetworkInfo(await res.json());
        }
      } catch (e) { /* keep local fallback if unreachable */ }
    };
    fetchNetworkInfo();
  }, []);

  const poolId = job?.pool_id || "public_pool";
  const isTrainingJob = [
    "model_training",
    "training",
    "train",
    "ml_training",
    "nn_training",
    "fedavg",
    "pytorch",
  ].includes((job?.job_type || "").toLowerCase());
  const dockerImage = isTrainingJob ? "daemon-worker-train" : "daemon-worker";
  const dockerBuildCmd = isTrainingJob
    ? "docker build -f worker/Dockerfile.train -t daemon-worker-train ./worker"
    : "docker build -t daemon-worker ./worker";
  const resolvedMasterIp =
    networkInfo?.master_ip && networkInfo.master_ip !== "host.docker.internal"
      ? networkInfo.master_ip
      : "";
  const remoteOrchestratorUrl =
    API_BASE_URL && !isLoopbackApiBase()
      ? API_BASE_URL
      : API_BASE_URL === "" && typeof window !== "undefined"
        ? window.location.origin
        : resolvedMasterIp
          ? `http://${resolvedMasterIp}:8000`
          : "";
  const remoteRabbitHost = resolvedMasterIp || "<rabbitmq-host>";
  const canUseRemoteTarget = Boolean(remoteOrchestratorUrl || resolvedMasterIp);
  const isProdMode = networkInfo?.env === "production";
  const remoteRabbitUrl = isProdMode
    ? `amqp://<user>:<pass>@${remoteRabbitHost}:5672/`
    : `amqp://guest:guest@${remoteRabbitHost}:5672/`;
  const authTokenFlag = isProdMode ? ' -e WORKER_AUTH_TOKEN="<worker-token>"' : "";
  const minioFlag = !isProdMode && resolvedMasterIp ? ` -e MINIO_URL="http://${resolvedMasterIp}:9090"` : "";
  const nativeCommand = `start_worker.bat`;
  const dockerCommand =
    dockerTarget === "remote" && canUseRemoteTarget
      ? `docker run --rm -it --gpus all -e ORCHESTRATOR_URL="${remoteOrchestratorUrl}" -e RABBITMQ_URL="${remoteRabbitUrl}"${minioFlag}${authTokenFlag} -e POOL_ID="${poolId}" ${dockerImage}`
      : `docker run --rm -it --gpus all --add-host=host.docker.internal:host-gateway -e ORCHESTRATOR_URL="http://host.docker.internal:8000" -e RABBITMQ_URL="amqp://${isProdMode ? "<user>:<pass>" : "guest:guest"}@host.docker.internal:5672/"${!isProdMode ? ' -e MINIO_URL="http://host.docker.internal:9090"' : ""}${authTokenFlag} -e POOL_ID="${poolId}" ${dockerImage}`;

  const copyCommand = () => {
    navigator.clipboard.writeText(attachMode === "script" ? nativeCommand : dockerCommand);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  };

  const copyAllLogs = () => {
    const text = events.map(e => `[${new Date(e.timestamp).toISOString()}] [${e.source}] [${e.level}] ${e.message}`).join("\n");
    navigator.clipboard.writeText(text);
    setCopiedLogs(true);
    setTimeout(() => setCopiedLogs(false), 2000);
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
      case "model_training":
      case "training":
      case "train":
      case "ml_training":
      case "nn_training":
      case "fedavg":
      case "pytorch":
        return "Distributed Model Training";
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

  const filteredEvents = events.filter(e => {
    if (levelFilter !== "ALL" && e.level?.toUpperCase() !== levelFilter) return false;
    return true;
  });

  return (
    <div className="flex flex-col lg:flex-row gap-5 lg:gap-6 flex-1 min-h-0 lg:h-[calc(100vh-125px)]" suppressHydrationWarning>
      
      {/* Left Column: Details & Instructions */}
      <div className="w-full lg:w-[48%] flex flex-col gap-4 sm:gap-5 lg:h-full overflow-y-auto custom-scrollbar pr-0 lg:pr-2 min-h-0 shrink-0">
        
        {/* Header */}
        <div className="flex flex-col sm:flex-row sm:justify-between sm:items-start gap-3 shrink-0">
          <div className="min-w-0">
            <Link href="/worker" className="text-secondary hover:text-primary micro-label inline-flex items-center gap-1.5 mb-1.5 transition-colors">
              <span className="material-symbols-outlined text-[15px]">arrow_back</span>
              Back to Global Pool
            </Link>
            <h1 className="text-xl sm:text-2xl font-bold title-tight text-primary mb-1 break-words">{job?.job_name || "Compute Job"}</h1>
            <div className="flex flex-wrap items-center gap-2 mt-1">
              <span className="ide-chip text-[10px] text-secondary font-mono">
                POOL: {job?.pool_id || "public_pool"}
              </span>
              <span className="ide-chip text-[10px] text-foreground font-medium">
                {formatStrategyName(job?.job_type)}
              </span>
            </div>
          </div>
          
          <button 
            onClick={copyCommand}
            className={`btn-interactive px-4 py-2 border micro-label rounded-[8px] inline-flex items-center justify-center gap-2 transition-all shadow-sm shrink-0 w-full sm:w-auto font-bold ${
              copied 
                ? "bg-success-emerald text-on-primary border-success-emerald" 
                : "bg-primary text-on-primary border-primary hover:opacity-90"
            }`}
          >
            <span className="material-symbols-outlined text-[16px]">{copied ? "check" : "content_copy"}</span>
            {copied ? "Command Copied" : attachMode === "script" ? "Copy Batch Command" : "Copy Docker Run"}
          </button>
        </div>

        {/* Task Details Card */}
        <div className="card-interactive bg-surface border border-border-base rounded-[16px] p-4 sm:p-5 shadow-sm shrink-0">
          <div className="flex items-center gap-2 border-b border-border-base pb-3 mb-4">
            <span className="material-symbols-outlined text-primary text-[18px]">tune</span>
            <h2 className="micro-label font-bold text-foreground">Task Specifications</h2>
          </div>

          <div className="space-y-4">
            <div>
              <span className="micro-label text-secondary block mb-1">Payload MinIO URI</span>
              <div className="ide-chip w-full justify-between py-2 px-3 break-all border-border-base bg-surface-container select-all font-mono text-xs">
                <span className="truncate">{job?.raw_data_url || "Awaiting payload upload..."}</span>
              </div>
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
              <div className="p-3 bg-surface-container rounded-[10px] border border-border-base">
                <span className="micro-label text-secondary block mb-1">Progress</span>
                <span className="kpi-numeral text-xl text-primary">{job?.progress || 0}%</span>
              </div>
              <div className="p-3 bg-surface-container rounded-[10px] border border-border-base">
                <span className="micro-label text-secondary block mb-1">Status</span>
                <span className={`ide-chip mt-0.5 text-[10px] uppercase font-bold ${
                  job?.status === 'completed' ? 'border-primary text-primary' :
                  job?.status === 'halted' ? 'border-error-crimson text-error-crimson' :
                  'border-success-emerald text-success-emerald'
                }`}>
                  {job?.status || "partitioning"}
                </span>
              </div>
              <div className="p-3 bg-surface-container rounded-[10px] border border-border-base">
                <span className="micro-label text-secondary block mb-1">Compute Mode</span>
                <span className={`ide-chip mt-0.5 text-[10px] ${
                  job?.compute_mode === 'gpu_only' ? 'border-amber-400/40 text-amber-400' :
                  job?.compute_mode === 'cpu_only' ? 'border-blue-400/40 text-blue-400' :
                  'border-success-emerald/40 text-success-emerald'
                }`}>
                  {job?.compute_mode === 'gpu_only' ? 'GPU' :
                   job?.compute_mode === 'cpu_only' ? 'CPU' :
                   'Hybrid'}
                </span>
              </div>
            </div>
          </div>
        </div>

        {/* Onboarding Instructions */}
        <div className="bg-surface border border-border-base rounded-[16px] p-4 sm:p-5 shadow-sm mt-auto shrink-0">
          <div className="flex items-center justify-between border-b border-border-base pb-3 mb-4">
            <div className="flex items-center gap-2">
              <span className="material-symbols-outlined text-primary text-[18px]">terminal</span>
              <h2 className="micro-label font-bold text-foreground">Worker Node Attachment</h2>
            </div>
            
            {/* Attachment Mode Switcher */}
            <div className="flex items-center gap-1 bg-surface-container p-1 rounded-[8px] border border-border-base">
              <button
                type="button"
                onClick={() => setAttachMode("script")}
                className={`px-2.5 py-0.5 text-[11px] font-mono rounded-[6px] transition-all ${
                  attachMode === "script" 
                    ? "bg-primary text-on-primary font-bold shadow-xs" 
                    : "text-secondary hover:text-foreground"
                }`}
              >
                Native Batch
              </button>
              <button
                type="button"
                onClick={() => setAttachMode("docker")}
                className={`px-2.5 py-0.5 text-[11px] font-mono rounded-[6px] transition-all ${
                  attachMode === "docker" 
                    ? "bg-primary text-on-primary font-bold shadow-xs" 
                    : "text-secondary hover:text-foreground"
                }`}
              >
                Docker
              </button>
            </div>
          </div>

          {attachMode === "script" ? (
            <div className="space-y-3 font-sans text-xs text-secondary">
              <p>Execute the volunteer worker node directly on your host operating system using the dedicated launcher:</p>
              <div className="p-3 bg-surface-container border border-border-base rounded-[8px] font-mono text-[11px] text-primary break-all select-all">
                {nativeCommand}
              </div>
              <p className="text-[11px] text-secondary">
                This automatically activates the local virtual environment, detects CUDA GPU hardware (RTX), and streams chunk events directly to the grid.
              </p>
            </div>
          ) : (
            <div className="space-y-3 font-sans text-xs text-secondary">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <p>Run the containerized worker node from any terminal or directory:</p>
                {canUseRemoteTarget && (
                  <div className="flex items-center gap-1 bg-surface-container p-0.5 rounded-[6px] border border-border-base">
                    <button
                      type="button"
                      onClick={() => setDockerTarget("remote")}
                      className={`px-2 py-0.5 text-[10px] font-mono rounded-[4px] transition-all ${
                        dockerTarget === "remote"
                          ? "bg-primary text-on-primary font-bold"
                          : "text-secondary hover:text-foreground"
                      }`}
                    >
                      {resolvedMasterIp ? `Network (${resolvedMasterIp})` : "Network (Remote)"}
                    </button>
                    <button
                      type="button"
                      onClick={() => setDockerTarget("local")}
                      className={`px-2 py-0.5 text-[10px] font-mono rounded-[4px] transition-all ${
                        dockerTarget === "local"
                          ? "bg-primary text-on-primary font-bold"
                          : "text-secondary hover:text-foreground"
                      }`}
                    >
                      Localhost
                    </button>
                  </div>
                )}
              </div>
              <div className="p-3 bg-surface-container border border-border-base rounded-[8px] font-mono text-[11px] text-primary break-all select-all overflow-x-auto">
                {dockerCommand}
              </div>
              {isTrainingJob && (
                <p className="text-[11px] font-mono text-amber-400 bg-amber-400/5 border border-amber-400/30 rounded-[8px] px-3 py-2">
                  Distributed Model Training uses <span className="font-bold">daemon-worker-train</span> (isolated PyTorch + CUDA runtime from <code className="text-foreground">worker/Dockerfile.train</code>) instead of the base <code className="text-foreground">daemon-worker</code> image.
                </p>
              )}
              <p className="text-[11px] text-secondary">
                First time on a machine? Build the image once from the repo root:{" "}
                <code className="text-primary font-bold">{dockerBuildCmd}</code>. To run on CPU-only machines (Hybrid mode), remove <code className="text-primary font-bold">--gpus all</code>.
              </p>
            </div>
          )}
        </div>

      </div>

      {/* Right Column: Live Terminal Feed */}
      <div className="w-full lg:flex-1 min-w-0 h-[480px] lg:h-full bg-surface border border-border-base rounded-[16px] flex flex-col overflow-hidden shadow-xl shrink-0 lg:shrink">
        <div className="bg-surface-container border-b border-border-base px-4 py-2.5 flex items-center justify-between gap-3 shrink-0">
          <div className="flex items-center gap-2.5 min-w-0">
            <div className="flex gap-1.5 shrink-0">
              <div className="w-2.5 h-2.5 rounded-full bg-error-crimson/80 border border-error-crimson"></div>
              <div className="w-2.5 h-2.5 rounded-full bg-amber-400/80 border border-amber-400"></div>
              <div className="w-2.5 h-2.5 rounded-full bg-success-emerald/80 border border-success-emerald"></div>
            </div>
            <span className="micro-label text-foreground font-bold ml-1 truncate">Worker Telemetry Stream</span>
          </div>

          <div className="flex items-center gap-2">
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
        
        <div ref={terminalLogsRef} className="p-4 flex-1 min-h-0 overflow-y-auto font-mono text-xs custom-scrollbar bg-bg-subtle">
          {filteredEvents.length === 0 && (
            <div className="text-secondary/70 py-6 text-center flex flex-col items-center justify-center gap-2">
              <span className="material-symbols-outlined text-2xl text-secondary/40 animate-spin">sync</span>
              <span>Awaiting worker node event packets...</span>
            </div>
          )}
          {filteredEvents.map((evt, idx) => {
            const time = new Date(evt.timestamp).toLocaleTimeString();
            return (
              <div key={idx} className="mb-1.5 flex items-start gap-2 leading-relaxed text-[11px] sm:text-xs hover:bg-surface-container/30 px-1 rounded transition-colors">
                <span className="text-secondary/60 select-none shrink-0 text-[10px] font-mono">[{time}]</span>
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
