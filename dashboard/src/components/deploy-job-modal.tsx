"use client";

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { useRouter } from "next/navigation";
import { StyledSelect } from "@/components/styled-select";
import {
  API_BASE_URL,
  apiUrl,
  getAuthHeaders,
  isLoopbackApiBase,
  setJobAccessToken,
} from "@/lib/api";
import { formatApiErrorDetail, type WorkloadType } from "@/lib/types";
import {
  AlertCircleIcon,
  ArrowRightIcon,
  BrainIcon,
  ChevronDownIcon,
  DatabaseIcon,
  DownloadIcon,
  FileTextIcon,
  ImageIcon,
  LockIcon,
  RefreshIcon,
  SlidersIcon,
  TerminalIcon,
  UploadCloudIcon,
  XIcon,
} from "@/components/icons";

type PoolMode = "public_pool" | "private_cluster_01" | "custom";
type ComputeMode = "gpu_only" | "cpu_only";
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

const ALLOWED_DATASET_EXTENSIONS = [".csv", ".jsonl", ".ndjson", ".txt", ".zip"];
const MAX_CLOUD_UPLOAD_BYTES = 250 * 1024 * 1024;
const MAX_MODEL_FILE_BYTES = 1024 * 1024;
const UPLOAD_TIMEOUT_MS = 180_000;

interface DeployModalContextValue {
  isOpen: boolean;
  openDeployModal: () => void;
  closeDeployModal: () => void;
}

const DeployModalContext = createContext<DeployModalContextValue>({
  isOpen: false,
  openDeployModal: () => {},
  closeDeployModal: () => {},
});

export function useDeployModal() {
  return useContext(DeployModalContext);
}

export function DeployModalProvider({ children }: { children: ReactNode }) {
  const router = useRouter();

  const [isOpen, setIsOpen] = useState(false);
  const [showAdvanced, setShowAdvanced] = useState(false);
  const [jobName, setJobName] = useState("");
  const [selectedJobType, setSelectedJobType] =
    useState<WorkloadType>("csv_cleaning");
  const [trainingMode, setTrainingMode] = useState<"preset" | "custom">(
    "preset"
  );
  const [selectedPreset, setSelectedPreset] =
    useState<TrainingPreset>("tabular_classifier");
  const [customModelFile, setCustomModelFile] = useState<File | null>(null);
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [isDraggingFile, setIsDraggingFile] = useState(false);

  const [splitCount, setSplitCount] = useState<number>(10);
  const [poolMode, setPoolMode] = useState<PoolMode>("public_pool");
  const [customPoolId, setCustomPoolId] = useState<string>("");
  const [computeMode, setComputeMode] = useState<ComputeMode>("cpu_only");
  const [jobPassword, setJobPassword] = useState<string>("");
  const [csvRules, setCsvRules] = useState<CsvRulesState>(DEFAULT_CSV_RULES);
  const [textRules, setTextRules] =
    useState<TextRulesState>(DEFAULT_TEXT_RULES);
  const [trainingParams, setTrainingParams] = useState<TrainingParamsState>(
    DEFAULT_TRAINING_PARAMS
  );

  const [isSubmitting, setIsSubmitting] = useState(false);
  const [uploadProgress, setUploadProgress] = useState(0);
  const [uploadBytes, setUploadBytes] = useState<{
    loaded: number;
    total: number;
  }>({
    loaded: 0,
    total: 0,
  });
  const [uploadStage, setUploadStage] = useState<
    "idle" | "uploading" | "partitioning"
  >("idle");
  const [uploadError, setUploadError] = useState<string | null>(null);
  const [coldStartHint, setColdStartHint] = useState<string | null>(null);

  const fileInputRef = useRef<HTMLInputElement>(null);
  const modelFileInputRef = useRef<HTMLInputElement>(null);
  const uploadXhrRef = useRef<XMLHttpRequest | null>(null);
  const uploadErrorRef = useRef<HTMLDivElement>(null);
  const coldStartTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    if (uploadError && uploadErrorRef.current) {
      uploadErrorRef.current.scrollIntoView({
        behavior: "smooth",
        block: "nearest",
      });
    }
  }, [uploadError]);

  const clearColdStartTimer = useCallback(() => {
    if (coldStartTimerRef.current !== null) {
      clearTimeout(coldStartTimerRef.current);
      coldStartTimerRef.current = null;
    }
    setColdStartHint(null);
  }, []);

  const resetModalState = useCallback(() => {
    clearColdStartTimer();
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
    setComputeMode("cpu_only");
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
  }, [clearColdStartTimer]);

  const openDeployModal = useCallback(() => {
    setIsOpen(true);
  }, []);

  const closeDeployModal = useCallback(() => {
    if (uploadXhrRef.current) {
      uploadXhrRef.current.abort();
      uploadXhrRef.current = null;
    }
    setIsOpen(false);
    resetModalState();
  }, [resetModalState]);

  const handleSelectWorkload = (nextType: WorkloadType) => {
    setSelectedJobType(nextType);
    setUploadError(null);
    if (nextType === "model_training" || nextType === "image") {
      setComputeMode("gpu_only");
    } else {
      setComputeMode("cpu_only");
    }
  };

  const applySelectedDatasetFile = (file: File | null) => {
    setUploadError(null);
    if (!file) {
      setSelectedFile(null);
      return;
    }

    const lower = file.name.toLowerCase();
    const hasAllowedExtension = ALLOWED_DATASET_EXTENSIONS.some((ext) =>
      lower.endsWith(ext)
    );
    if (!hasAllowedExtension) {
      setSelectedFile(null);
      if (fileInputRef.current) {
        fileInputRef.current.value = "";
      }
      setUploadError(
        "Unsupported file format. Please upload a .csv, .jsonl, .ndjson, .txt, or .zip file."
      );
      return;
    }

    if (file.size === 0) {
      setSelectedFile(null);
      if (fileInputRef.current) {
        fileInputRef.current.value = "";
      }
      setUploadError("Selected file is empty.");
      return;
    }

    if (!isLoopbackApiBase() && file.size > MAX_CLOUD_UPLOAD_BYTES) {
      const sizeMb = (file.size / (1024 * 1024)).toFixed(1);
      setSelectedFile(null);
      if (fileInputRef.current) {
        fileInputRef.current.value = "";
      }
      setUploadError(
        `File exceeds the 250 MB cloud upload limit (selected ${sizeMb} MB).`
      );
      return;
    }

    setSelectedFile(file);
    if (selectedJobType === "model_training") {
      if (trainingMode === "preset") {
        if (
          lower.endsWith(".csv") &&
          (selectedPreset === "text_classifier" ||
            selectedPreset === "image_classifier")
        ) {
          setSelectedPreset("tabular_classifier");
        } else if (
          (lower.endsWith(".jsonl") ||
            lower.endsWith(".ndjson") ||
            lower.endsWith(".txt")) &&
          selectedPreset !== "text_classifier"
        ) {
          setSelectedPreset("text_classifier");
        } else if (
          lower.endsWith(".zip") &&
          selectedPreset !== "image_classifier"
        ) {
          setSelectedPreset("image_classifier");
        }
      }
    } else if (
      lower.endsWith(".jsonl") ||
      lower.endsWith(".ndjson") ||
      lower.endsWith(".txt")
    ) {
      setSelectedJobType("text_cleaning");
      setComputeMode("cpu_only");
    } else if (lower.endsWith(".csv")) {
      setSelectedJobType("csv_cleaning");
      setComputeMode("cpu_only");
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

    if (selectedFile.size === 0) {
      setUploadError("Selected file is empty.");
      return;
    }

    if (!isLoopbackApiBase() && selectedFile.size > MAX_CLOUD_UPLOAD_BYTES) {
      const sizeMb = (selectedFile.size / (1024 * 1024)).toFixed(1);
      setUploadError(
        `File exceeds the 250 MB cloud upload limit (selected ${sizeMb} MB).`
      );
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
      if (!customModelFile.name.toLowerCase().endsWith(".py")) {
        setUploadError("Custom model script must be a .py file.");
        return;
      }
      if (customModelFile.size === 0) {
        setUploadError("Custom model.py file is empty.");
        return;
      }
      if (customModelFile.size > MAX_MODEL_FILE_BYTES) {
        setUploadError("Custom model.py must be 1 MB or smaller.");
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
              ? Math.max(
                  1,
                  Math.min(20, Math.round(trainingParams.local_epochs))
                )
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

    if (
      selectedJobType === "model_training" &&
      trainingMode === "custom" &&
      customModelFile
    ) {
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
    clearColdStartTimer();
    coldStartTimerRef.current = setTimeout(() => {
      setColdStartHint(
        "Waking up cloud orchestrator (Render Free instances can take 20-40s on cold start)..."
      );
    }, 5000);

    try {
      const data = await new Promise<{ job_id?: string; access_token?: string }>(
        (resolve, reject) => {
          const xhr = new XMLHttpRequest();
          uploadXhrRef.current = xhr;
          xhr.open("POST", apiUrl("/api/v1/jobs/upload_and_submit"));
          xhr.timeout = UPLOAD_TIMEOUT_MS;
          for (const [headerKey, headerVal] of Object.entries(
            getAuthHeaders()
          )) {
            xhr.setRequestHeader(headerKey, headerVal);
          }

          xhr.upload.onprogress = (evt) => {
            if (evt.lengthComputable && evt.total > 0) {
              const pct = Math.min(
                100,
                Math.round((evt.loaded / evt.total) * 100)
              );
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
            clearColdStartTimer();
            let parsed: {
              job_id?: string;
              access_token?: string;
              detail?: unknown;
            } = {};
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
            } else if (
              (xhr.status === 502 || xhr.status === 503 || xhr.status === 504) &&
              !parsed.detail
            ) {
              reject(
                new Error(
                  `Orchestrator service is waking up or temporarily unavailable (HTTP ${xhr.status}). Please retry in a few seconds.`
                )
              );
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

          xhr.ontimeout = () => {
            uploadXhrRef.current = null;
            clearColdStartTimer();
            reject(
              new Error(
                "Upload timed out after 180s. If the cloud orchestrator was cold-starting, please retry."
              )
            );
          };

          xhr.onerror = () => {
            uploadXhrRef.current = null;
            clearColdStartTimer();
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
            clearColdStartTimer();
            reject(new Error("UPLOAD_ABORTED"));
          };

          xhr.send(formData);
        }
      );

      if (data.job_id && data.access_token) {
        setJobAccessToken(data.job_id, data.access_token);
      }

      setIsOpen(false);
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

  return (
    <DeployModalContext.Provider
      value={{ isOpen, openDeployModal, closeDeployModal }}
    >
      {children}

      {isOpen && (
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
                    Select a workload, drop your dataset, and dispatch to the
                    worker grid
                  </p>
                </div>
              </div>
              <button
                type="button"
                onClick={closeDeployModal}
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
                        onChange={(val) =>
                          setSelectedPreset(val as TrainingPreset)
                        }
                        options={[
                          {
                            value: "tabular_classifier",
                            label: "Tabular Classifier (MLP)",
                            badge: ".CSV",
                            description:
                              "Multi-layer perceptron for categorical CSV targets",
                          },
                          {
                            value: "tabular_regressor",
                            label: "Tabular Regressor (MLP)",
                            badge: ".CSV",
                            description:
                              "Multi-layer perceptron for numeric CSV targets",
                          },
                          {
                            value: "text_classifier",
                            label: "Text Classifier (CNN)",
                            badge: ".JSONL / .TXT",
                            description:
                              "Token embedding network for labeled text classification",
                          },
                          {
                            value: "image_classifier",
                            label: "Image Classifier (CNN)",
                            badge: ".ZIP",
                            description:
                              "Convolutional network for class-folder image archives",
                          },
                        ]}
                      />
                    </div>
                  ) : (
                    <div className="space-y-2.5">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="font-sans text-xs text-secondary">
                          Upload a PyTorch script implementing{" "}
                          <code className="font-mono text-foreground">
                            build_model
                          </code>{" "}
                          and{" "}
                          <code className="font-mono text-foreground">
                            train_shard
                          </code>
                          .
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
                        AST-sandboxed execution. Requires a Private Pool or
                        Access Password in Advanced Settings.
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
                        Supported: .csv, .jsonl, .ndjson, .txt, .zip
                        {!isLoopbackApiBase() ? " (max 250 MB)" : " (up to 2 GB)"}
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
                      <span className="ide-chip text-[10px]">
                        {computeMode === "gpu_only" ? "GPU Only" : "CPU Only"}
                      </span>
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
                    {/* Partitions, Pool, Compute Target */}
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
                        <span className="micro-label text-secondary text-[10px] block mb-1">
                          Compute Target (Enforced)
                        </span>
                        <div className="h-10 bg-surface-container border border-border-base px-3 rounded-[8px] flex items-center justify-between gap-2 text-xs font-mono">
                          <span
                            className={
                              computeMode === "gpu_only"
                                ? "text-primary font-semibold"
                                : "text-foreground font-semibold"
                            }
                          >
                            {computeMode === "gpu_only"
                              ? "GPU Only (CUDA)"
                              : "CPU Only"}
                          </span>
                          <span className="text-[10px] text-secondary truncate">
                            {computeMode === "gpu_only"
                              ? "daemon-worker-train"
                              : "daemon-worker"}
                          </span>
                        </div>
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
                                  learning_rate:
                                    Number(e.target.value) || 0.001,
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
                                ? ` (${(
                                    uploadBytes.loaded /
                                    (1024 * 1024)
                                  ).toFixed(1)} / ${(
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
                  {coldStartHint && (
                    <p className="text-[11px] font-mono text-secondary">
                      {coldStartHint}
                    </p>
                  )}
                </div>
              )}

              {uploadError && (
                <div
                  ref={uploadErrorRef}
                  className="p-2.5 bg-error-crimson/10 border border-error-crimson/30 rounded-[8px] text-xs font-mono text-error-crimson flex items-start gap-2"
                >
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
                    onClick={closeDeployModal}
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
    </DeployModalContext.Provider>
  );
}
