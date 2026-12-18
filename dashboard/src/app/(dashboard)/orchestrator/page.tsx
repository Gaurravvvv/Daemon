"use client";

import { useState, useEffect, useRef } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { StyledSelect } from "@/components/styled-select";
import {
  API_BASE_URL,
  apiFetch,
  apiUrl,
  getAuthHeaders,
  setJobAccessToken,
} from "@/lib/api";
import {
  type JobStatus,
  type JobSummary,
  type WorkerNode,
  type WorkloadType,
  formatApiErrorDetail,
  formatWorkloadLabel,
} from "@/lib/types";
import {
  AlertCircleIcon,
  ArrowRightIcon,
  BrainIcon,
  CheckIcon,
  ChevronDownIcon,
  DatabaseIcon,
  DownloadIcon,
  FileTextIcon,
  ImageIcon,
  LayersIcon,
  LockIcon,
  PlusIcon,
  RefreshIcon,
  SearchIcon,
  ServerIcon,
  SlidersIcon,
  TerminalIcon,
  TrashIcon,
  UploadCloudIcon,
  XIcon,
} from "@/components/icons";

type StatusFilter = "all" | "processing" | "completed" | "halted" | "failed";
type PoolMode = "public_pool" | "private_cluster_01" | "custom";
type ComputeMode = "any" | "gpu_only" | "cpu_only";
type TrainingPreset =
  | "tabular_classifier"
  | "tabular_regressor"
  | "text_classifier"
  | "image_classifier";

interface CsvRulesState {
  deduplicate: boolean;
  standardize_nulls: boolean;
  redact_pii: boolean;
  standardize_dates: boolean;
  clean_headers: boolean;
}

interface TextRulesState {
  strip_html: boolean;
  remove_boilerplate: boolean;
  normalize_unicode: boolean;
  quality_filter: boolean;
  redact_pii: boolean;
  deduplicate: boolean;
  min_words: number;
  text_field: string;
}

interface TrainingParamsState {
  rounds: number;
  local_epochs: number;
  batch_size: number;
  learning_rate: number;
  target_column: string;
  text_field: string;
  label_field: string;
}

const DEFAULT_CSV_RULES: CsvRulesState = {
  deduplicate: true,
  standardize_nulls: true,
  redact_pii: true,
  standardize_dates: true,
  clean_headers: true,
};

const DEFAULT_TEXT_RULES: TextRulesState = {
  strip_html: true,
  remove_boilerplate: true,
  normalize_unicode: true,
  quality_filter: true,
  redact_pii: true,
  deduplicate: true,
  min_words: 30,
  text_field: "",
};

const DEFAULT_TRAINING_PARAMS: TrainingParamsState = {
  rounds: 5,
  local_epochs: 2,
  batch_size: 32,
  learning_rate: 0.001,
  target_column: "",
  text_field: "",
  label_field: "",
};

const WORKLOAD_CARDS: Array<{
  id: WorkloadType;
  title: string;
  tag: string;
  description: string;
}> = [
  {
    id: "csv_cleaning",
    title: "CSV Cleaning",
    tag: "Tabular ETL",
    description: "Clean headers, deduplicate rows, redact PII, normalize dates",
  },
  {
    id: "text_cleaning",
    title: "Text Cleaning",
    tag: "LLM & RAG",
    description: "Strip HTML, remove boilerplate, filter noise, scrub secrets",
  },
  {
    id: "model_training",
    title: "Model Training",
    tag: "PyTorch FedAvg",
    description: "Train built-in NN presets or custom model.py across GPUs",
  },
  {
    id: "image",
    title: "Image Processing",
    tag: "2D Spatial",
    description: "Distributed Sobel edge detection and contrast enhancement",
  },
];

function renderWorkloadIcon(id: WorkloadType, className = "text-[18px]") {
  switch (id) {
    case "csv_cleaning":
      return <DatabaseIcon className={className} />;
    case "text_cleaning":
      return <FileTextIcon className={className} />;
    case "model_training":
      return <BrainIcon className={className} />;
    case "image":
      return <ImageIcon className={className} />;
  }
}

function statusChipClasses(status: JobStatus): string {
  switch (status) {
    case "completed":
      return "border-primary/40 text-primary bg-primary/10";
    case "processing":
      return "border-success-emerald/40 text-success-emerald bg-success-emerald/10";
    case "partitioning":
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

  // Cluster polling state
  const [activeJobs, setActiveJobs] = useState<JobSummary[]>([]);
  const [onlineWorkers, setOnlineWorkers] = useState<WorkerNode[]>([]);
  const [activeWorkerCount, setActiveWorkerCount] = useState<number>(0);
  const [fetchError, setFetchError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [deletingJobId, setDeletingJobId] = useState<string | null>(null);
  const [searchQuery, setSearchQuery] = useState("");
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("all");

  // Compact Deploy Modal state
  const [showSubmitModal, setShowSubmitModal] = useState(false);
  const [showAdvanced, setShowAdvanced] = useState(false);
  const [jobName, setJobName] = useState("");
  const [selectedJobType, setSelectedJobType] = useState<WorkloadType>("csv_cleaning");
  const [trainingMode, setTrainingMode] = useState<"preset" | "custom">("preset");
  const [selectedPreset, setSelectedPreset] = useState<TrainingPreset>("tabular_classifier");
  const [customModelFile, setCustomModelFile] = useState<File | null>(null);
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [isDraggingFile, setIsDraggingFile] = useState(false);

  // Advanced Settings state (always backed by React state so defaults serialize when collapsed)
  const [splitCount, setSplitCount] = useState<number>(10);
  const [poolMode, setPoolMode] = useState<PoolMode>("public_pool");
  const [customPoolId, setCustomPoolId] = useState<string>("");
  const [computeMode, setComputeMode] = useState<ComputeMode>("any");
  const [jobPassword, setJobPassword] = useState<string>("");
  const [csvRules, setCsvRules] = useState<CsvRulesState>(DEFAULT_CSV_RULES);
  const [textRules, setTextRules] = useState<TextRulesState>(DEFAULT_TEXT_RULES);
  const [trainingParams, setTrainingParams] = useState<TrainingParamsState>(
    DEFAULT_TRAINING_PARAMS
  );

  // Submission & XHR progress state
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [uploadProgress, setUploadProgress] = useState(0);
  const [uploadBytes, setUploadBytes] = useState<{ loaded: number; total: number }>({
    loaded: 0,
    total: 0,
  });
  const [uploadStage, setUploadStage] = useState<"idle" | "uploading" | "partitioning">(
    "idle"
  );
  const [uploadError, setUploadError] = useState<string | null>(null);

  const fileInputRef = useRef<HTMLInputElement>(null);
  const modelFileInputRef = useRef<HTMLInputElement>(null);
  const uploadXhrRef = useRef<XMLHttpRequest | null>(null);

  useEffect(() => {
    let cancelled = false;

    const fetchData = async () => {
      try {
        const [jobsRes, workersRes] = await Promise.allSettled([
          apiFetch("/api/v1/jobs"),
          apiFetch("/api/v1/workers"),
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
        } else {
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
        } else if (!nextError) {
          nextError = "Unable to reach orchestrator API for worker telemetry.";
        }

        if (!cancelled) {
          setFetchError(nextError);
        }
      } catch {
        if (!cancelled) {
          setFetchError("Orchestrator API connection failed. Retrying...");
        }
      }
    };

    fetchData();
    const interval = setInterval(fetchData, 4000);
    return () => {
      cancelled = true;
      clearInterval(interval);
    };
  }, []);

  const resetModalState = () => {
    setShowAdvanced(false);
    setJobName("");
    setSelectedJobType("csv_cleaning");
    setTrainingMode("preset");
    setSelectedPreset("tabular_classifier");
    setCustomModelFile(null);
    setSelectedFile(null);
    setIsDraggingFile(false);
    setSplitCount(10);
    setPoolMode("public_pool");
    setCustomPoolId("");
    setComputeMode("any");
    setJobPassword("");
    setCsvRules(DEFAULT_CSV_RULES);
    setTextRules(DEFAULT_TEXT_RULES);
    setTrainingParams(DEFAULT_TRAINING_PARAMS);
    setIsSubmitting(false);
    setUploadStage("idle");
    setUploadProgress(0);
    setUploadBytes({ loaded: 0, total: 0 });
    setUploadError(null);
    if (fileInputRef.current) {
      fileInputRef.current.value = "";
    }
    if (modelFileInputRef.current) {
      modelFileInputRef.current.value = "";
    }
  };

  const handleCloseSubmitModal = () => {
    if (uploadXhrRef.current) {
      uploadXhrRef.current.abort();
      uploadXhrRef.current = null;
    }
    setShowSubmitModal(false);
    resetModalState();
  };

  const handleSelectWorkload = (nextType: WorkloadType) => {
    setSelectedJobType(nextType);
    setUploadError(null);
    if (nextType === "model_training") {
      setComputeMode("gpu_only");
    } else {
      setComputeMode("any");
    }
  };

  const applySelectedDatasetFile = (file: File | null) => {
    setSelectedFile(file);
    setUploadError(null);
    if (!file) return;
    const lower = file.name.toLowerCase();
    if (selectedJobType === "model_training") {
      if (trainingMode === "preset") {
        if (
          lower.endsWith(".csv") &&
          (selectedPreset === "text_classifier" || selectedPreset === "image_classifier")
        ) {
          setSelectedPreset("tabular_classifier");
        } else if (
          (lower.endsWith(".jsonl") || lower.endsWith(".ndjson") || lower.endsWith(".txt")) &&
          selectedPreset !== "text_classifier"
        ) {
          setSelectedPreset("text_classifier");
        } else if (lower.endsWith(".zip") && selectedPreset !== "image_classifier") {
          setSelectedPreset("image_classifier");
        }
      }
    } else if (lower.endsWith(".jsonl") || lower.endsWith(".ndjson") || lower.endsWith(".txt")) {
      setSelectedJobType("text_cleaning");
    } else if (lower.endsWith(".csv")) {
      setSelectedJobType("csv_cleaning");
    }
  };

  const resolvedPoolId =
    poolMode === "custom" ? customPoolId.trim() : poolMode;

  const handleCreateJob = async (e: React.FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    setUploadError(null);

    const trimmedJobName = jobName.trim();
    if (!trimmedJobName) {
      setUploadError("Please enter a Job Alias before deploying.");
      return;
    }

    if (!selectedFile) {
      setUploadError("Please select or drag and drop a dataset file.");
      return;
    }

    if (poolMode === "custom" && !resolvedPoolId) {
      setShowAdvanced(true);
      setUploadError("Please enter a custom target pool identifier.");
      return;
    }

    const trimmedPassword = jobPassword.trim();
    if (selectedJobType === "model_training" && trainingMode === "custom") {
      if (resolvedPoolId.toLowerCase() === "public_pool" && !trimmedPassword) {
        setShowAdvanced(true);
        setUploadError(
          "Custom model.py requires a Private Pool or an Access Password in Advanced Settings."
        );
        return;
      }
      if (!customModelFile) {
        setUploadError("Please select a custom model.py file to upload.");
        return;
      }
    }

    const clampedSplit = Number.isFinite(splitCount)
      ? Math.max(1, Math.min(100, Math.round(splitCount)))
      : 10;

    const rulesPayload =
      selectedJobType === "model_training"
        ? {
            training_mode: trainingMode,
            preset: trainingMode === "preset" ? selectedPreset : null,
            target_column: trainingParams.target_column.trim() || null,
            text_field: trainingParams.text_field.trim() || null,
            label_field: trainingParams.label_field.trim() || null,
            rounds: Number.isFinite(trainingParams.rounds)
              ? Math.max(1, Math.min(50, Math.round(trainingParams.rounds)))
              : 5,
            local_epochs: Number.isFinite(trainingParams.local_epochs)
              ? Math.max(1, Math.min(20, Math.round(trainingParams.local_epochs)))
              : 2,
            batch_size: Number.isFinite(trainingParams.batch_size)
              ? Math.max(4, Math.min(256, Math.round(trainingParams.batch_size)))
              : 32,
            learning_rate:
              Number.isFinite(trainingParams.learning_rate) &&
              trainingParams.learning_rate > 0
                ? trainingParams.learning_rate
                : 0.001,
            val_split_ratio: 0.15,
          }
        : selectedJobType === "text_cleaning"
          ? {
              strip_html: textRules.strip_html,
              remove_boilerplate: textRules.remove_boilerplate,
              normalize_unicode: textRules.normalize_unicode,
              quality_filter: textRules.quality_filter,
              redact_pii: textRules.redact_pii,
              scrub_pii: textRules.redact_pii,
              deduplicate: textRules.deduplicate,
              min_words: Number.isFinite(textRules.min_words)
                ? Math.max(1, Math.min(500, Math.round(textRules.min_words)))
                : 30,
              text_field: textRules.text_field.trim() || null,
            }
          : selectedJobType === "csv_cleaning"
            ? {
                deduplicate: csvRules.deduplicate,
                standardize_nulls: csvRules.standardize_nulls,
                redact_pii: csvRules.redact_pii,
                standardize_dates: csvRules.standardize_dates,
                clean_headers: csvRules.clean_headers,
              }
            : {};

    const formData = new FormData();
    formData.set("job_name", trimmedJobName);
    formData.set("job_type", selectedJobType);
    formData.set("pool_id", resolvedPoolId || "public_pool");
    formData.set("split_count", String(clampedSplit));
    formData.set("compute_mode", computeMode);
    formData.set("rules_json", JSON.stringify(rulesPayload));
    formData.set("file", selectedFile);

    if (selectedJobType === "model_training" && trainingMode === "custom" && customModelFile) {
      formData.set("model_file", customModelFile);
    }

    formData.delete("password");
    formData.delete("job_access_password");
    if (trimmedPassword) {
      formData.set("password", trimmedPassword);
    }

    setIsSubmitting(true);
    setUploadProgress(0);
    setUploadStage("uploading");
    setUploadBytes({ loaded: 0, total: selectedFile.size });

    try {
      const data = await new Promise<{ job_id?: string; access_token?: string }>(
        (resolve, reject) => {
          const xhr = new XMLHttpRequest();
          uploadXhrRef.current = xhr;
          xhr.open("POST", apiUrl("/api/v1/jobs/upload_and_submit"));
          for (const [headerKey, headerVal] of Object.entries(getAuthHeaders())) {
            xhr.setRequestHeader(headerKey, headerVal);
          }

          xhr.upload.onprogress = (evt) => {
            if (evt.lengthComputable && evt.total > 0) {
              const pct = Math.min(100, Math.round((evt.loaded / evt.total) * 100));
              setUploadProgress(pct);
              setUploadBytes({ loaded: evt.loaded, total: evt.total });
              if (pct >= 100) {
                setUploadStage("partitioning");
              }
            }
          };

          xhr.upload.onload = () => {
            setUploadProgress(100);
            setUploadStage("partitioning");
          };

          xhr.onload = () => {
            uploadXhrRef.current = null;
            let parsed: { job_id?: string; access_token?: string; detail?: unknown } = {};
            try {
              parsed = JSON.parse(xhr.responseText || "{}") as {
                job_id?: string;
                access_token?: string;
                detail?: unknown;
              };
            } catch {
              parsed = {};
            }
            if (xhr.status >= 200 && xhr.status < 300) {
              resolve(parsed);
            } else {
              reject(
                new Error(
                  formatApiErrorDetail(
                    parsed.detail,
                    `Failed to submit job (HTTP ${xhr.status}).`
                  )
                )
              );
            }
          };

          xhr.onerror = () => {
            uploadXhrRef.current = null;
            reject(
              new Error(
                API_BASE_URL
                  ? `Failed to submit job. Verify the orchestrator API (${API_BASE_URL}) is reachable.`
                  : "Failed to submit job. Verify the orchestrator API is reachable."
              )
            );
          };

          xhr.onabort = () => {
            uploadXhrRef.current = null;
            reject(new Error("UPLOAD_ABORTED"));
          };

          xhr.send(formData);
        }
      );

      if (data.job_id && data.access_token) {
        setJobAccessToken(data.job_id, data.access_token);
      }

      setShowSubmitModal(false);
      resetModalState();

      if (data.job_id) {
        router.push(`/orchestrator/job/${data.job_id}`);
      }
    } catch (err) {
      setIsSubmitting(false);
      setUploadStage("idle");
      setUploadProgress(0);
      if (err instanceof Error && err.message !== "UPLOAD_ABORTED") {
        setUploadError(err.message);
      }
    }
  };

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
    (j) => j.status === "processing" || j.status === "partitioning"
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
        if (job.status !== "processing" && job.status !== "partitioning") return false;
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
      {/* Compact Deploy Modal */}
      {showSubmitModal && (
        <div className="fixed inset-0 z-[100] flex items-center justify-center bg-black/75 backdrop-blur-sm p-3 sm:p-4">
          <div className="bg-surface border border-border-base w-full max-w-2xl max-h-[90vh] flex flex-col rounded-[16px] shadow-2xl overflow-hidden">
            {/* Modal Header */}
            <div className="border-b border-border-base px-5 sm:px-6 py-4 flex justify-between items-center bg-surface-container shrink-0">
              <div className="flex items-center gap-3 min-w-0">
                <div className="w-9 h-9 rounded-[10px] bg-primary/10 border border-primary/30 flex items-center justify-center text-primary shrink-0">
                  <TerminalIcon className="text-[18px]" />
                </div>
                <div className="min-w-0">
                  <h2 className="micro-label font-bold text-foreground">
                    Deploy Compute Workload
                  </h2>
                  <p className="font-sans text-xs text-secondary mt-0.5 truncate">
                    Select a workload, drop your dataset, and dispatch to the worker grid
                  </p>
                </div>
              </div>
              <button
                type="button"
                onClick={handleCloseSubmitModal}
                className="text-secondary hover:text-foreground p-1.5 rounded-[8px] hover:bg-surface transition-colors inline-flex items-center justify-center cursor-pointer"
                aria-label="Close modal"
              >
                <XIcon className="text-[18px]" />
              </button>
            </div>

            <form
              onSubmit={handleCreateJob}
              noValidate
              className="p-5 sm:p-6 space-y-4 overflow-y-auto custom-scrollbar flex-1"
            >
              {/* 1. Job Alias */}
              <div>
                <label
                  htmlFor="deploy-job-name"
                  className="micro-label text-secondary block mb-1.5"
                >
                  Job Alias
                </label>
                <input
                  id="deploy-job-name"
                  name="job_name"
                  type="text"
                  autoComplete="off"
                  value={jobName}
                  onChange={(e) => {
                    setJobName(e.target.value);
                    if (uploadError) setUploadError(null);
                  }}
                  placeholder="Customer Churn Cleaning"
                  className="w-full h-10 bg-surface border border-border-base px-3 text-sm font-sans text-foreground focus:outline-none focus:border-primary focus:ring-1 focus:ring-primary rounded-[8px] transition-all placeholder:text-secondary/50"
                />
              </div>

              {/* 2. 4 Workload Cards */}
              <div>
                <span className="micro-label text-secondary block mb-1.5">
                  Workload Strategy
                </span>
                <div className="grid grid-cols-2 lg:grid-cols-4 gap-2.5">
                  {WORKLOAD_CARDS.map((card) => {
                    const isSelected = selectedJobType === card.id;
                    return (
                      <button
                        key={card.id}
                        type="button"
                        onClick={() => handleSelectWorkload(card.id)}
                        className={`text-left p-3 rounded-[10px] border transition-all cursor-pointer flex flex-col justify-between gap-2 min-h-[104px] ${
                          isSelected
                            ? "bg-primary/10 border-primary ring-1 ring-primary/50"
                            : "bg-surface-container/60 border-border-base hover:border-border-hover hover:bg-surface-container"
                        }`}
                      >
                        <div className="flex items-center justify-between gap-1.5">
                          <span
                            className={`w-7 h-7 rounded-[7px] border flex items-center justify-center shrink-0 ${
                              isSelected
                                ? "bg-primary text-on-primary border-primary"
                                : "bg-surface text-secondary border-border-base"
                            }`}
                          >
                            {renderWorkloadIcon(card.id, "text-[15px]")}
                          </span>
                          <span className="font-mono text-[9px] px-1.5 py-0.5 rounded bg-surface border border-border-base text-secondary truncate">
                            {card.tag}
                          </span>
                        </div>
                        <div className="min-w-0">
                          <div
                            className={`font-sans font-semibold text-xs truncate ${
                              isSelected ? "text-primary" : "text-foreground"
                            }`}
                          >
                            {card.title}
                          </div>
                          <p className="font-sans text-[10px] text-secondary leading-snug line-clamp-2 mt-0.5">
                            {card.description}
                          </p>
                        </div>
                      </button>
                    );
                  })}
                </div>
              </div>

              {/* 3. Training Quick Config (only when model_training is selected) */}
              {selectedJobType === "model_training" && (
                <div className="p-3.5 bg-surface-container/60 rounded-[12px] border border-border-base space-y-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="micro-label text-primary font-bold">
                      Model Training Mode
                    </span>
                    <div className="flex items-center gap-1 bg-surface p-0.5 rounded-[8px] border border-border-base">
                      <button
                        type="button"
                        onClick={() => {
                          setTrainingMode("preset");
                          setUploadError(null);
                        }}
                        className={`px-2.5 py-1 text-[11px] font-mono rounded-[6px] transition-all cursor-pointer ${
                          trainingMode === "preset"
                            ? "bg-primary text-on-primary font-bold"
                            : "text-secondary hover:text-foreground"
                        }`}
                      >
                        Built-in Presets
                      </button>
                      <button
                        type="button"
                        onClick={() => {
                          setTrainingMode("custom");
                          setUploadError(null);
                        }}
                        className={`px-2.5 py-1 text-[11px] font-mono rounded-[6px] transition-all cursor-pointer ${
                          trainingMode === "custom"
                            ? "bg-primary text-on-primary font-bold"
                            : "text-secondary hover:text-foreground"
                        }`}
                      >
                        Custom model.py
                      </button>
                    </div>
                  </div>

                  {trainingMode === "preset" ? (
                    <div>
                      <label className="micro-label text-secondary text-[10px] block mb-1">
                        Neural Network Preset
                      </label>
                      <StyledSelect
                        value={selectedPreset}
                        onChange={(val) => setSelectedPreset(val as TrainingPreset)}
                        options={[
                          {
                            value: "tabular_classifier",
                            label: "Tabular Classifier (MLP)",
                            badge: ".CSV",
                            description: "Multi-layer perceptron for categorical CSV targets",
                          },
                          {
                            value: "tabular_regressor",
                            label: "Tabular Regressor (MLP)",
                            badge: ".CSV",
                            description: "Multi-layer perceptron for numeric CSV targets",
                          },
                          {
                            value: "text_classifier",
                            label: "Text Classifier (CNN)",
                            badge: ".JSONL / .TXT",
                            description: "Token embedding network for labeled text classification",
                          },
                          {
                            value: "image_classifier",
                            label: "Image Classifier (CNN)",
                            badge: ".ZIP",
                            description: "Convolutional network for class-folder image archives",
                          },
                        ]}
                      />
                    </div>
                  ) : (
                    <div className="space-y-2.5">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="font-sans text-xs text-secondary">
                          Upload a PyTorch script implementing{" "}
                          <code className="font-mono text-foreground">build_model</code> and{" "}
                          <code className="font-mono text-foreground">train_shard</code>.
                        </span>
                        <a
                          href={apiUrl("/api/v1/training/starter_model.py")}
                          download="model.py"
                          className="px-2.5 py-1 text-[11px] font-mono bg-surface border border-border-base hover:border-primary text-primary rounded-[6px] inline-flex items-center gap-1.5 transition-colors shrink-0"
                        >
                          <DownloadIcon className="text-[13px]" />
                          <span>Download Starter model.py</span>
                        </a>
                      </div>

                      <div
                        onClick={() => modelFileInputRef.current?.click()}
                        className="border border-dashed border-border-base hover:border-primary/60 bg-surface hover:bg-surface-container/50 transition-all rounded-[10px] px-3.5 py-2.5 cursor-pointer flex items-center justify-between gap-3"
                      >
                        <input
                          ref={modelFileInputRef}
                          type="file"
                          accept=".py"
                          onChange={(e) => {
                            setCustomModelFile(e.target.files?.[0] || null);
                            setUploadError(null);
                          }}
                          className="hidden"
                        />
                        <div className="flex items-center gap-2.5 min-w-0">
                          <TerminalIcon className="text-[16px] text-primary shrink-0" />
                          <span className="font-mono text-xs text-foreground truncate">
                            {customModelFile
                              ? customModelFile.name
                              : "Click to select custom model.py script"}
                          </span>
                        </div>
                        <span className="text-[10px] font-mono text-secondary tabular-nums shrink-0">
                          {customModelFile
                            ? `${(customModelFile.size / 1024).toFixed(1)} KB`
                            : ".PY"}
                        </span>
                      </div>

                      <p className="text-[11px] font-mono text-secondary">
                        AST-sandboxed execution. Requires a Private Pool or Access Password in
                        Advanced Settings.
                      </p>
                    </div>
                  )}
                </div>
              )}

              {/* 4. Working Drag-and-Drop Dataset Upload */}
              <div>
                <label className="micro-label text-secondary block mb-1.5">
                  {selectedJobType === "model_training"
                    ? "Training Dataset (.CSV, .JSONL, .TXT, or .ZIP)"
                    : selectedJobType === "text_cleaning"
                      ? "Payload Corpus (.JSONL, .NDJSON, .TXT, or .ZIP)"
                      : selectedJobType === "image"
                        ? "Image Archive (.ZIP)"
                        : "Payload Dataset (.CSV or .ZIP)"}
                </label>
                <div
                  role="button"
                  tabIndex={0}
                  onClick={() => fileInputRef.current?.click()}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") {
                      e.preventDefault();
                      fileInputRef.current?.click();
                    }
                  }}
                  onDragOver={(e) => {
                    e.preventDefault();
                    e.stopPropagation();
                    setIsDraggingFile(true);
                  }}
                  onDragLeave={(e) => {
                    e.preventDefault();
                    e.stopPropagation();
                    setIsDraggingFile(false);
                  }}
                  onDrop={(e) => {
                    e.preventDefault();
                    e.stopPropagation();
                    setIsDraggingFile(false);
                    const dropped = e.dataTransfer.files?.[0];
                    if (dropped) {
                      applySelectedDatasetFile(dropped);
                    }
                  }}
                  className={`border border-dashed transition-all rounded-[12px] p-4 text-center cursor-pointer group ${
                    isDraggingFile
                      ? "border-primary bg-primary/10 ring-1 ring-primary/40"
                      : "border-border-base hover:border-primary/60 bg-surface-container/40 hover:bg-surface-container/70"
                  }`}
                >
                  <input
                    ref={fileInputRef}
                    name="file"
                    type="file"
                    accept=".csv,.jsonl,.ndjson,.txt,.zip"
                    onChange={(e) => {
                      applySelectedDatasetFile(e.target.files?.[0] || null);
                    }}
                    className="hidden"
                  />
                  {selectedFile ? (
                    <div className="flex items-center justify-between gap-3 px-1">
                      <div className="flex items-center gap-2.5 text-left min-w-0">
                        <div className="w-8 h-8 rounded-[8px] bg-primary/10 border border-primary/30 flex items-center justify-center shrink-0 text-primary">
                          <FileTextIcon className="text-[17px]" />
                        </div>
                        <div className="min-w-0">
                          <span className="font-mono text-xs text-foreground font-medium truncate block">
                            {selectedFile.name}
                          </span>
                          <span className="text-[11px] font-mono text-secondary tabular-nums block">
                            {(selectedFile.size / (1024 * 1024)).toFixed(2)} MB
                          </span>
                        </div>
                      </div>
                      <div className="flex items-center gap-2 shrink-0">
                        <span className="ide-chip border-primary/40 text-primary text-[10px]">
                          Ready
                        </span>
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation();
                            setSelectedFile(null);
                            if (fileInputRef.current) {
                              fileInputRef.current.value = "";
                            }
                          }}
                          className="p-1 rounded-[6px] text-secondary hover:text-error-crimson hover:bg-error-crimson/10 transition-colors cursor-pointer"
                          aria-label="Remove selected file"
                        >
                          <XIcon className="text-[14px]" />
                        </button>
                      </div>
                    </div>
                  ) : (
                    <div className="flex flex-col items-center justify-center gap-1.5 py-1">
                      <UploadCloudIcon
                        className={`text-[24px] transition-colors ${
                          isDraggingFile
                            ? "text-primary"
                            : "text-secondary group-hover:text-primary"
                        }`}
                      />
                      <span className="font-sans text-xs text-foreground group-hover:text-primary transition-colors font-medium">
                        {isDraggingFile
                          ? "Drop dataset file to stage upload"
                          : "Click to browse or drag and drop dataset file"}
                      </span>
                      <span className="font-mono text-[10px] text-secondary">
                        Supported: .csv, .jsonl, .ndjson, .txt, .zip (up to 2 GB)
                      </span>
                    </div>
                  )}
                </div>
              </div>

              {/* 5. Collapsible Advanced Settings (collapsed by default) */}
              <div className="border border-border-base rounded-[12px] overflow-hidden bg-surface-container/30">
                <button
                  type="button"
                  aria-expanded={showAdvanced}
                  onClick={() => setShowAdvanced((prev) => !prev)}
                  className="w-full px-4 py-2.5 flex items-center justify-between gap-2 text-left bg-surface-container/60 hover:bg-surface-container transition-colors cursor-pointer"
                >
                  <div className="flex items-center gap-2 min-w-0 flex-wrap">
                    <SlidersIcon className="text-[15px] text-primary shrink-0" />
                    <span className="micro-label font-bold text-foreground">
                      Advanced Settings
                    </span>
                    <div className="hidden sm:flex items-center gap-1.5 ml-1">
                      <span className="ide-chip text-[10px] tabular-nums">
                        {splitCount} partitions
                      </span>
                      <span className="ide-chip text-[10px]">
                        {resolvedPoolId || "public_pool"}
                      </span>
                      <span className="ide-chip text-[10px]">{computeMode}</span>
                      {jobPassword.trim() && (
                        <span className="ide-chip text-[10px] border-primary/40 text-primary">
                          Protected
                        </span>
                      )}
                    </div>
                  </div>
                  <ChevronDownIcon
                    className={`text-[16px] text-secondary transition-transform duration-150 shrink-0 ${
                      showAdvanced ? "rotate-180 text-primary" : ""
                    }`}
                  />
                </button>

                {showAdvanced && (
                  <div className="p-4 border-t border-border-base space-y-4 bg-surface">
                    {/* Partitions, Pool, Compute Mode */}
                    <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                      <div>
                        <label
                          htmlFor="deploy-split-count"
                          className="micro-label text-secondary text-[10px] block mb-1"
                        >
                          Split Count (1-100)
                        </label>
                        <input
                          id="deploy-split-count"
                          type="number"
                          min={1}
                          max={100}
                          value={splitCount}
                          onChange={(e) => {
                            const val = Number(e.target.value);
                            setSplitCount(Number.isFinite(val) ? val : 10);
                          }}
                          className="w-full h-10 bg-surface border border-border-base px-3 text-xs font-mono text-foreground tabular-nums focus:outline-none focus:border-primary focus:ring-1 focus:ring-primary rounded-[8px]"
                        />
                      </div>

                      <div>
                        <label className="micro-label text-secondary text-[10px] block mb-1">
                          Target Worker Pool
                        </label>
                        <StyledSelect
                          value={poolMode}
                          onChange={(val) => setPoolMode(val as PoolMode)}
                          options={[
                            {
                              value: "public_pool",
                              label: "public_pool",
                              description: "Open volunteer compute grid",
                            },
                            {
                              value: "private_cluster_01",
                              label: "private_cluster_01",
                              description: "Dedicated cluster pool",
                            },
                            {
                              value: "custom",
                              label: "Custom pool...",
                              description: "Specify custom pool identifier",
                            },
                          ]}
                        />
                      </div>

                      <div>
                        <label className="micro-label text-secondary text-[10px] block mb-1">
                          Compute Acceleration
                        </label>
                        <StyledSelect
                          value={computeMode}
                          onChange={(val) => setComputeMode(val as ComputeMode)}
                          options={[
                            {
                              value: "any",
                              label: "Any (Hybrid)",
                              description: "Dispatch to fastest available node",
                            },
                            {
                              value: "gpu_only",
                              label: "GPU Only (CUDA)",
                              description: "Require NVIDIA CUDA-enabled workers",
                            },
                            {
                              value: "cpu_only",
                              label: "CPU Only",
                              description: "Route strictly to CPU worker processes",
                            },
                          ]}
                        />
                      </div>
                    </div>

                    {poolMode === "custom" && (
                      <div>
                        <label
                          htmlFor="deploy-custom-pool"
                          className="micro-label text-secondary text-[10px] block mb-1"
                        >
                          Custom Target Pool ID
                        </label>
                        <input
                          id="deploy-custom-pool"
                          type="text"
                          autoComplete="off"
                          value={customPoolId}
                          onChange={(e) => setCustomPoolId(e.target.value)}
                          placeholder="e.g. lab_gpu_pool_02"
                          className="w-full h-9 bg-surface border border-border-base px-3 text-xs font-mono text-foreground focus:outline-none focus:border-primary focus:ring-1 focus:ring-primary rounded-[8px] placeholder:text-secondary/50"
                        />
                      </div>
                    )}

                    {/* CSV Cleaning Rules */}
                    {selectedJobType === "csv_cleaning" && (
                      <div className="space-y-2">
                        <span className="micro-label text-primary text-[10px] font-bold block">
                          CSV Cleaning Rules
                        </span>
                        <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                          {(
                            [
                              [
                                "deduplicate",
                                "Deduplicate Rows",
                                "Streaming hash deduplication across partitions",
                              ],
                              [
                                "standardize_nulls",
                                "Standardize Nulls",
                                "Normalize sentinel nulls (NA, N/A, null) to empty",
                              ],
                              [
                                "redact_pii",
                                "Redact PII",
                                "Mask emails, phone numbers, and card patterns",
                              ],
                              [
                                "standardize_dates",
                                "Standardize Dates",
                                "Normalize mixed date strings to ISO-8601",
                              ],
                              [
                                "clean_headers",
                                "Clean Headers",
                                "Normalize column headers to snake_case",
                              ],
                            ] as const
                          ).map(([key, label, desc]) => (
                            <label
                              key={key}
                              className="flex items-start gap-2.5 p-2.5 rounded-[8px] bg-surface-container/50 border border-border-base/80 hover:border-primary/50 transition-colors cursor-pointer"
                            >
                              <input
                                type="checkbox"
                                checked={csvRules[key]}
                                onChange={(e) =>
                                  setCsvRules((prev) => ({
                                    ...prev,
                                    [key]: e.target.checked,
                                  }))
                                }
                                className="mt-0.5 accent-primary h-4 w-4 rounded cursor-pointer shrink-0"
                              />
                              <div className="min-w-0">
                                <span className="font-sans font-medium text-xs text-foreground block">
                                  {label}
                                </span>
                                <span className="font-sans text-[10px] text-secondary leading-tight block">
                                  {desc}
                                </span>
                              </div>
                            </label>
                          ))}
                        </div>
                      </div>
                    )}

                    {/* Text Cleaning Rules */}
                    {selectedJobType === "text_cleaning" && (
                      <div className="space-y-2.5">
                        <span className="micro-label text-primary text-[10px] font-bold block">
                          Text / Corpus Cleaning Rules
                        </span>
                        <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                          {(
                            [
                              [
                                "strip_html",
                                "Strip HTML & Scripts",
                                "Remove markup, script/style tags, decode entities",
                              ],
                              [
                                "remove_boilerplate",
                                "Remove Boilerplate",
                                "Filter cookie banners, nav bars, footer notices",
                              ],
                              [
                                "normalize_unicode",
                                "Normalize Unicode (NFC)",
                                "Repair mojibake and strip control characters",
                              ],
                              [
                                "quality_filter",
                                "Heuristic Quality Filter",
                                "Drop short fragments and repetition loops",
                              ],
                              [
                                "redact_pii",
                                "Scrub PII & Secrets",
                                "Redact emails, phones, IPs, JWTs, API keys",
                              ],
                              [
                                "deduplicate",
                                "Deduplicate Corpus",
                                "Eliminate duplicate docs within and across shards",
                              ],
                            ] as const
                          ).map(([key, label, desc]) => (
                            <label
                              key={key}
                              className="flex items-start gap-2.5 p-2.5 rounded-[8px] bg-surface-container/50 border border-border-base/80 hover:border-primary/50 transition-colors cursor-pointer"
                            >
                              <input
                                type="checkbox"
                                checked={textRules[key]}
                                onChange={(e) =>
                                  setTextRules((prev) => ({
                                    ...prev,
                                    [key]: e.target.checked,
                                  }))
                                }
                                className="mt-0.5 accent-primary h-4 w-4 rounded cursor-pointer shrink-0"
                              />
                              <div className="min-w-0">
                                <span className="font-sans font-medium text-xs text-foreground block">
                                  {label}
                                </span>
                                <span className="font-sans text-[10px] text-secondary leading-tight block">
                                  {desc}
                                </span>
                              </div>
                            </label>
                          ))}
                        </div>

                        <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                          <div>
                            <label
                              htmlFor="deploy-text-min-words"
                              className="micro-label text-secondary text-[10px] block mb-1"
                            >
                              Min Word Threshold
                            </label>
                            <input
                              id="deploy-text-min-words"
                              type="number"
                              min={1}
                              max={500}
                              value={textRules.min_words}
                              onChange={(e) =>
                                setTextRules((prev) => ({
                                  ...prev,
                                  min_words: Number(e.target.value) || 30,
                                }))
                              }
                              className="w-full h-9 bg-surface border border-border-base px-2.5 text-xs font-mono text-foreground tabular-nums focus:outline-none focus:border-primary focus:ring-1 focus:ring-primary rounded-[8px]"
                            />
                          </div>
                          <div>
                            <label
                              htmlFor="deploy-text-field"
                              className="micro-label text-secondary text-[10px] block mb-1"
                            >
                              JSONL Text Field (Optional)
                            </label>
                            <input
                              id="deploy-text-field"
                              type="text"
                              autoComplete="off"
                              value={textRules.text_field}
                              onChange={(e) =>
                                setTextRules((prev) => ({
                                  ...prev,
                                  text_field: e.target.value,
                                }))
                              }
                              placeholder="Auto-detect (text, content...)"
                              className="w-full h-9 bg-surface border border-border-base px-2.5 text-xs font-mono text-foreground focus:outline-none focus:border-primary focus:ring-1 focus:ring-primary rounded-[8px] placeholder:text-secondary/50"
                            />
                          </div>
                        </div>
                      </div>
                    )}

                    {/* Model Training Hyperparameters */}
                    {selectedJobType === "model_training" && (
                      <div className="space-y-2.5">
                        <span className="micro-label text-primary text-[10px] font-bold block">
                          FedAvg Hyperparameters &amp; Schema Fields
                        </span>
                        <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5">
                          <div>
                            <label
                              htmlFor="train-rounds"
                              className="micro-label text-secondary text-[10px] block mb-1"
                            >
                              Rounds
                            </label>
                            <input
                              id="train-rounds"
                              type="number"
                              min={1}
                              max={50}
                              value={trainingParams.rounds}
                              onChange={(e) =>
                                setTrainingParams((prev) => ({
                                  ...prev,
                                  rounds: Number(e.target.value) || 5,
                                }))
                              }
                              className="w-full h-9 bg-surface border border-border-base px-2.5 text-xs font-mono text-foreground tabular-nums focus:outline-none focus:border-primary focus:ring-1 focus:ring-primary rounded-[8px]"
                            />
                          </div>
                          <div>
                            <label
                              htmlFor="train-epochs"
                              className="micro-label text-secondary text-[10px] block mb-1"
                            >
                              Local Epochs
                            </label>
                            <input
                              id="train-epochs"
                              type="number"
                              min={1}
                              max={20}
                              value={trainingParams.local_epochs}
                              onChange={(e) =>
                                setTrainingParams((prev) => ({
                                  ...prev,
                                  local_epochs: Number(e.target.value) || 2,
                                }))
                              }
                              className="w-full h-9 bg-surface border border-border-base px-2.5 text-xs font-mono text-foreground tabular-nums focus:outline-none focus:border-primary focus:ring-1 focus:ring-primary rounded-[8px]"
                            />
                          </div>
                          <div>
                            <label
                              htmlFor="train-batch"
                              className="micro-label text-secondary text-[10px] block mb-1"
                            >
                              Batch Size
                            </label>
                            <input
                              id="train-batch"
                              type="number"
                              min={4}
                              max={256}
                              value={trainingParams.batch_size}
                              onChange={(e) =>
                                setTrainingParams((prev) => ({
                                  ...prev,
                                  batch_size: Number(e.target.value) || 32,
                                }))
                              }
                              className="w-full h-9 bg-surface border border-border-base px-2.5 text-xs font-mono text-foreground tabular-nums focus:outline-none focus:border-primary focus:ring-1 focus:ring-primary rounded-[8px]"
                            />
                          </div>
                          <div>
                            <label
                              htmlFor="train-lr"
                              className="micro-label text-secondary text-[10px] block mb-1"
                            >
                              Learning Rate
                            </label>
                            <input
                              id="train-lr"
                              type="number"
                              step={0.0001}
                              min={0.00001}
                              value={trainingParams.learning_rate}
                              onChange={(e) =>
                                setTrainingParams((prev) => ({
                                  ...prev,
                                  learning_rate: Number(e.target.value) || 0.001,
                                }))
                              }
                              className="w-full h-9 bg-surface border border-border-base px-2.5 text-xs font-mono text-foreground tabular-nums focus:outline-none focus:border-primary focus:ring-1 focus:ring-primary rounded-[8px]"
                            />
                          </div>
                        </div>

                        <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5">
                          <div>
                            <label
                              htmlFor="train-target-col"
                              className="micro-label text-secondary text-[10px] block mb-1"
                            >
                              Target Column
                            </label>
                            <input
                              id="train-target-col"
                              type="text"
                              autoComplete="off"
                              value={trainingParams.target_column}
                              onChange={(e) =>
                                setTrainingParams((prev) => ({
                                  ...prev,
                                  target_column: e.target.value,
                                }))
                              }
                              placeholder="Last CSV column"
                              className="w-full h-9 bg-surface border border-border-base px-2.5 text-xs font-mono text-foreground focus:outline-none focus:border-primary focus:ring-1 focus:ring-primary rounded-[8px] placeholder:text-secondary/50"
                            />
                          </div>
                          <div>
                            <label
                              htmlFor="train-text-field"
                              className="micro-label text-secondary text-[10px] block mb-1"
                            >
                              Text Field
                            </label>
                            <input
                              id="train-text-field"
                              type="text"
                              autoComplete="off"
                              value={trainingParams.text_field}
                              onChange={(e) =>
                                setTrainingParams((prev) => ({
                                  ...prev,
                                  text_field: e.target.value,
                                }))
                              }
                              placeholder="text"
                              className="w-full h-9 bg-surface border border-border-base px-2.5 text-xs font-mono text-foreground focus:outline-none focus:border-primary focus:ring-1 focus:ring-primary rounded-[8px] placeholder:text-secondary/50"
                            />
                          </div>
                          <div>
                            <label
                              htmlFor="train-label-field"
                              className="micro-label text-secondary text-[10px] block mb-1"
                            >
                              Label Field
                            </label>
                            <input
                              id="train-label-field"
                              type="text"
                              autoComplete="off"
                              value={trainingParams.label_field}
                              onChange={(e) =>
                                setTrainingParams((prev) => ({
                                  ...prev,
                                  label_field: e.target.value,
                                }))
                              }
                              placeholder="label"
                              className="w-full h-9 bg-surface border border-border-base px-2.5 text-xs font-mono text-foreground focus:outline-none focus:border-primary focus:ring-1 focus:ring-primary rounded-[8px] placeholder:text-secondary/50"
                            />
                          </div>
                        </div>
                      </div>
                    )}

                    {/* Optional Job Password (anti-autofill) */}
                    <div>
                      <label
                        htmlFor="deploy-job-access-password"
                        className="micro-label text-secondary text-[10px] block mb-1"
                      >
                        Optional Job Password
                      </label>
                      <div className="relative">
                        <LockIcon className="absolute left-3 top-1/2 -translate-y-1/2 text-[14px] text-secondary pointer-events-none" />
                        <input
                          id="deploy-job-access-password"
                          name="job_access_password"
                          type="password"
                          autoComplete="new-password"
                          value={jobPassword}
                          onChange={(e) => setJobPassword(e.target.value)}
                          placeholder="Leave blank for open access"
                          className="w-full h-9 bg-surface border border-border-base pl-8 pr-3 text-xs font-sans text-foreground focus:outline-none focus:border-primary focus:ring-1 focus:ring-primary rounded-[8px] placeholder:text-secondary/50"
                        />
                      </div>
                    </div>
                  </div>
                )}
              </div>

              {/* Upload Progress Bar */}
              {isSubmitting && (
                <div className="p-3 bg-surface-container/70 border border-border-base rounded-[10px] space-y-2">
                  <div className="flex items-center justify-between gap-2 text-[11px] font-mono">
                    <span className="text-foreground font-medium flex items-center gap-1.5 min-w-0 truncate">
                      <RefreshIcon className="text-[14px] text-primary animate-spin shrink-0" />
                      <span className="truncate">
                        {uploadStage === "partitioning"
                          ? "Upload complete. Slicing and queueing tasks..."
                          : `Uploading dataset...${
                              uploadBytes.total > 0
                                ? ` (${(uploadBytes.loaded / (1024 * 1024)).toFixed(1)} / ${(
                                    uploadBytes.total /
                                    (1024 * 1024)
                                  ).toFixed(1)} MB)`
                                : ""
                            }`}
                      </span>
                    </span>
                    <span className="text-primary font-bold tabular-nums shrink-0">
                      {uploadProgress}%
                    </span>
                  </div>
                  <div className="w-full h-2 bg-bg-subtle rounded-full overflow-hidden border border-border-base/60">
                    <div
                      className={`h-full bg-primary rounded-full transition-all duration-150 ${
                        uploadStage === "partitioning" ? "animate-pulse" : ""
                      }`}
                      style={{ width: `${uploadProgress}%` }}
                    />
                  </div>
                </div>
              )}

              {uploadError && (
                <div className="p-2.5 bg-error-crimson/10 border border-error-crimson/30 rounded-[8px] text-xs font-mono text-error-crimson flex items-start gap-2">
                  <AlertCircleIcon className="text-[15px] shrink-0 mt-0.5" />
                  <span>{uploadError}</span>
                </div>
              )}

              {/* Modal Footer */}
              <div className="pt-3 border-t border-border-base flex items-center justify-between gap-3 shrink-0">
                <div className="text-[11px] font-mono text-secondary hidden sm:flex items-center gap-1.5">
                  <span className="active-dot" />
                  <span>Grid Ready</span>
                </div>
                <div className="flex items-center gap-2.5 ml-auto">
                  <button
                    type="button"
                    onClick={handleCloseSubmitModal}
                    className="px-4 py-2 text-xs micro-label text-secondary hover:text-foreground hover:bg-surface-container transition-all rounded-[8px] cursor-pointer"
                  >
                    Cancel
                  </button>
                  <button
                    disabled={isSubmitting}
                    type="submit"
                    className="btn-interactive px-5 py-2 text-xs micro-label bg-primary text-on-primary font-bold rounded-[8px] border border-primary inline-flex items-center gap-2 shadow-sm disabled:opacity-50 cursor-pointer"
                  >
                    {isSubmitting ? (
                      <>
                        <RefreshIcon className="text-[14px] animate-spin" />
                        <span className="tabular-nums">
                          {uploadStage === "partitioning"
                            ? "Dispatching"
                            : `Uploading ${uploadProgress}%`}
                        </span>
                      </>
                    ) : (
                      <>
                        <span>Deploy to Grid</span>
                        <ArrowRightIcon className="text-[14px]" />
                      </>
                    )}
                  </button>
                </div>
              </div>
            </form>
          </div>
        </div>
      )}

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
          onClick={() => setShowSubmitModal(true)}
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
                          onClick={() => setShowSubmitModal(true)}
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
                          <span>{String(job.status || "unknown").toUpperCase()}</span>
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
