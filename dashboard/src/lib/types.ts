export type JobStatus =
  | "partitioning"
  | "processing"
  | "stitching"
  | "completed"
  | "halted"
  | "failed"
  | (string & {});

export type WorkloadType =
  | "csv_cleaning"
  | "text_cleaning"
  | "model_training"
  | "image";

export interface RoundMetric {
  round: number;
  train_loss?: number | null;
  train_accuracy?: number | null;
  val_loss?: number | null;
  val_accuracy?: number | null;
  val_rmse?: number | null;
  samples?: number;
  shards_succeeded?: number;
  avg_shard_time_s?: number | null;
  devices?: string[];
  completed_at?: string;
}

export interface PreviewSample {
  doc_id: string;
  status: "retained" | "dropped";
  drop_reason?: string | null;
  dirty_snippet: string;
  clean_snippet: string;
  dirty_chars?: number;
  clean_chars?: number;
  estimated_tokens?: number;
}

export interface AuditSummary {
  job_id?: string;
  job_name?: string;
  dataset_type?: string;
  total_input_rows?: number;
  total_clean_rows?: number;
  retention_rate_pct?: number;
  total_duplicates_removed?: number;
  total_null_cells_sanitized?: number;
  total_pii_entities_masked?: number;
  total_corrupt_rows_dropped?: number;
  total_cleaning_time_seconds?: number;
  aggregate_cluster_throughput_rows_per_sec?: number;
  total_columns?: number;
  columns?: string[];
  total_documents_ingested?: number;
  documents_retained?: number;
  low_quality_docs_dropped?: number;
  drop_reasons?: Record<string, number>;
  html_tags_stripped?: number;
  boilerplate_lines_removed?: number;
  total_input_characters?: number;
  total_retained_characters?: number;
  total_characters_removed?: number;
  estimated_token_count?: number;
  aggregate_cluster_throughput_docs_per_sec?: number;
  preview_samples?: PreviewSample[];
  effective_speedup?: number | null;
  gpus_used?: string[];
  round_history?: RoundMetric[];
  total_rounds?: number;
  rounds_completed?: number;
  training_mode?: string;
  preset?: string;
  total_compute_time_seconds?: number;
  total_systems_used?: number;
  workers_participated?: string[];
  worker_chunks?: Record<string, number>;
  worker_times_seconds?: Record<string, number>;
  wall_time_seconds?: number | null;
  final_metrics?: RoundMetric;
}

export interface JobSummary {
  _id?: string;
  job_id: string;
  job_name: string;
  job_type: string;
  pool_id: string;
  compute_mode?: string;
  status: JobStatus;
  progress?: number;
  total_chunks?: number;
  completed_chunks?: number;
  failed_chunks?: number;
  requires_password?: boolean;
  created_at?: string;
  completed_at?: string;
  wall_time_seconds?: number;
  total_systems_used?: number;
  workers_participated?: string[];
  worker_chunks?: Record<string, number>;
  worker_times?: Record<string, number>;
  worker_times_seconds?: Record<string, number>;
  gpus_used?: string[];
  training_mode?: string;
  preset?: string;
  total_rounds?: number;
  current_round?: number;
  round_history?: RoundMetric[];
}

export interface ChunkDetail {
  chunk_index?: number;
  worker_id?: string | null;
  status?: string;
  device?: string;
  execution_time_s?: number;
  round?: number;
}

export interface JobDetail extends JobSummary {
  raw_data_url?: string;
  rules?: Record<string, unknown>;
  audit_summary?: AuditSummary;
  chunk_details?: ChunkDetail[];
  preview_samples?: PreviewSample[];
}

export interface EventLog {
  _id?: string;
  timestamp: string;
  source: string;
  level: string;
  message: string;
  worker_id?: string;
}

export interface WorkerNode {
  _id?: string;
  worker_id: string;
  pool_id: string;
  capabilities?: string[];
  status?: string;
  is_live?: boolean;
  system_info?: {
    has_gpu?: boolean;
    gpu_name?: string;
    vram_gb?: number;
    platform?: string;
  };
  last_heartbeat?: string;
}

export interface WorkerNetworkInfo {
  master_ip?: string;
  tailscale_ip?: string | null;
  lan_ip?: string | null;
  env?: string;
  worker_rabbitmq_url?: string | null;
  worker_auth_token?: string | null;
  cloud_mode?: boolean;
}

interface ValidationErrorItem {
  loc?: Array<string | number>;
  msg?: string;
  type?: string;
}

export function formatApiErrorDetail(
  detail: unknown,
  fallback = "Request failed"
): string {
  if (typeof detail === "string") {
    const trimmed = detail.trim();
    return trimmed || fallback;
  }
  if (Array.isArray(detail)) {
    const parts = detail
      .map((item) => {
        if (typeof item === "string") return item.trim();
        if (item && typeof item === "object") {
          const entry = item as ValidationErrorItem;
          const locStr = Array.isArray(entry.loc)
            ? entry.loc
                .filter((seg) => seg !== "body")
                .map(String)
                .join(".")
            : "";
          const msg = typeof entry.msg === "string" ? entry.msg.trim() : "";
          if (locStr && msg) return `${locStr}: ${msg}`;
          if (msg) return msg;
        }
        return "";
      })
      .filter(Boolean);
    return parts.length > 0 ? parts.join("; ") : fallback;
  }
  if (detail && typeof detail === "object" && "message" in detail) {
    const msg = (detail as { message?: unknown }).message;
    if (typeof msg === "string" && msg.trim()) {
      return msg.trim();
    }
  }
  return fallback;
}

export function formatWorkloadLabel(jobType?: string): string {
  const normalized = (jobType ?? "").toLowerCase().trim();
  if (
    normalized === "csv_cleaning" ||
    normalized === "csv" ||
    normalized === "structured" ||
    normalized === "tabular" ||
    normalized === "data_cleaning"
  ) {
    return "CSV Cleaning";
  }
  if (
    normalized === "text_cleaning" ||
    normalized === "text" ||
    normalized === "jsonl" ||
    normalized === "ndjson" ||
    normalized === "unstructured" ||
    normalized === "corpus" ||
    normalized === "llm_prep"
  ) {
    return "Text Cleaning";
  }
  if (
    normalized === "model_training" ||
    normalized === "training" ||
    normalized === "train" ||
    normalized === "ml_training" ||
    normalized === "nn_training" ||
    normalized === "fedavg" ||
    normalized === "pytorch"
  ) {
    return "Model Training";
  }
  if (normalized === "image" || normalized === "image_processing") {
    return "Image Processing";
  }
  return jobType?.trim() || "Workload";
}

export function formatComputeModeLabel(mode?: string): string {
  if (mode === "gpu_only") return "GPU Only (CUDA)";
  return "CPU Only";
}

export function normalizeWorkloadCategory(
  jobType?: string
): "csv" | "text" | "training" | "image" {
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
