"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { getDocsUrl } from "@/lib/api";
import { setStoredRole, useIsClient, useStoredRole } from "@/lib/auth-role";
import { HeroBackground } from "@/components/hero-background";
import { Reveal } from "@/components/reveal";
import { StudioHeader } from "@/components/studio-header";
import {
  ArrowRightIcon,
  BookOpenIcon,
  BrainIcon,
  CheckIcon,
  CpuIcon,
  DaemonMarkIcon,
  DatabaseIcon,
  FileTextIcon,
  ImageIcon,
  LayersIcon,
  ServerIcon,
  ShieldCheckIcon,
  TerminalIcon,
} from "@/components/icons";

const WORKLOAD_CARDS = [
  {
    id: "csv_cleaning",
    title: "CSV Dataset Cleaning",
    badge: "STRUCTURED",
    icon: DatabaseIcon,
    accentClass: "text-primary bg-primary/10 border-primary/25",
    summary:
      "Row-aligned streaming partitions with cross-chunk deduplication, sentinel null standardization, PII redaction, and ISO-8601 normalization.",
    deliverables: "cleaned_master.csv + cleaning_audit_summary.json",
  },
  {
    id: "text_cleaning",
    title: "Text / JSONL Corpus Cleaning",
    badge: "LLM PREP",
    icon: FileTextIcon,
    accentClass:
      "text-accent-indigo bg-accent-indigo/10 border-accent-indigo/25",
    summary:
      "Document-aware JSONL partitioning with HTML and boilerplate stripping, Unicode NFC normalization, quality filters, and SHA-256 deduplication.",
    deliverables: "cleaned_corpus.jsonl + Dirty-vs-Clean Preview",
  },
  {
    id: "model_training",
    title: "Distributed GPU Model Training",
    badge: "PYTORCH FEDAVG",
    icon: BrainIcon,
    accentClass:
      "text-success-emerald bg-success-emerald/10 border-success-emerald/25",
    summary:
      "Multi-round synchronous PyTorch FedAvg across heterogeneous CUDA nodes with 4 built-in presets, AST-sandboxed custom model.py, and OOM batch halving.",
    deliverables: "model.pt / trained_weights.pt + training_report.json",
  },
  {
    id: "image",
    title: "GPU Image Processing",
    badge: "CUDA / CUPY",
    icon: ImageIcon,
    accentClass: "text-primary bg-primary/10 border-primary/25",
    summary:
      "Distributed CUDA/CuPy Sobel edge detection and adaptive contrast enhancement across image archives with ZIP-slip validation and NumPy CPU fallback.",
    deliverables: "edges/ + enhanced/ PNG archive + MANIFEST.json",
  },
];

const WORKFLOW_STEPS = [
  {
    step: "01",
    title: "Partition & Stage",
    component: "CSVSplitter / TextSplitter / TrainingSplitter / TaskSplitter",
    description:
      "Uploaded datasets are validated, streamed into aligned shards, staged into MinIO object storage, and indexed with per-shard presigned URLs.",
  },
  {
    step: "02",
    title: "Distributed Execution",
    component: "RabbitMQ + MinIO Presigned URLs",
    description:
      "Volunteer and private cluster nodes (daemon-worker and daemon-worker-train) claim tasks via Redis leases and execute isolated compute pipelines.",
  },
  {
    step: "03",
    title: "Stitch & Verify",
    component: "StateAggregator & FedAvgCoordinator",
    description:
      "Master aggregators verify shard integrity, merge global model weights or deduplicated datasets, and compile signed ZIP and JSON audit bundles.",
  },
];

export default function StudioLandingPage() {
  const router = useRouter();
  const isClient = useIsClient();
  const storedRole = useStoredRole();

  const handleLaunchOrchestrator = () => {
    if (isClient && storedRole === "orchestrator") {
      router.push("/orchestrator");
      return;
    }
    router.push("/role-select?role=orchestrator");
  };

  const handleJoinAsWorker = () => {
    setStoredRole("worker");
    router.push("/worker");
  };

  if (!isClient) {
    return null;
  }

  return (
    <div className="min-h-screen bg-background text-foreground flex flex-col">
      <StudioHeader variant="landing" />

      <main className="flex-1">
        {/* Hero Section */}
        <section className="relative overflow-hidden border-b border-border-base bg-bg-subtle/60">
          <HeroBackground />
          <div className="relative z-10 max-w-[1280px] mx-auto px-4 lg:px-6 py-14 sm:py-20 grid grid-cols-1 lg:grid-cols-12 gap-10 items-center">
            <div className="lg:col-span-7 space-y-6">
              <div className="inline-flex items-center gap-2 px-3 py-1 rounded-full border border-primary/30 bg-primary/10 text-primary text-xs font-mono">
                <span className="w-1.5 h-1.5 rounded-full bg-primary" />
                <span>Heterogeneous Distributed Compute Studio</span>
              </div>

              <h1 className="text-3xl sm:text-5xl font-bold title-tight text-foreground leading-[1.1]">
                Distributed AI &amp; Data Compute, Orchestrated.
              </h1>

              <p className="text-sm sm:text-base text-secondary leading-relaxed max-w-2xl">
                DaeMon partitions massive tabular datasets, LLM JSONL corpora,
                PyTorch FedAvg training rounds, and CUDA image batches across
                volunteer or private GPU/CPU nodes with verifiable audit
                deliverables.
              </p>

              <div className="flex flex-wrap items-center gap-3 pt-1">
                <button
                  type="button"
                  onClick={handleLaunchOrchestrator}
                  className="btn-interactive h-11 px-5 rounded-[10px] bg-primary text-on-primary text-sm font-semibold inline-flex items-center gap-2 shadow-sm cursor-pointer"
                >
                  <span>Launch Orchestrator</span>
                  <ArrowRightIcon className="text-[16px]" />
                </button>

                <button
                  type="button"
                  onClick={handleJoinAsWorker}
                  className="btn-interactive h-11 px-5 rounded-[10px] border border-border-base bg-surface hover:border-border-hover text-foreground text-sm font-semibold inline-flex items-center gap-2 cursor-pointer"
                >
                  <CpuIcon className="text-[16px] text-success-emerald" />
                  <span>Join as Worker</span>
                </button>
              </div>

              <div className="flex flex-wrap items-center gap-x-6 gap-y-2 pt-2 text-xs text-secondary">
                <span className="inline-flex items-center gap-1.5">
                  <CheckIcon className="text-[14px] text-success-emerald" />
                  Presigned MinIO Shard Transfers
                </span>
                <span className="inline-flex items-center gap-1.5">
                  <CheckIcon className="text-[14px] text-success-emerald" />
                  AST-Sandboxed Custom PyTorch
                </span>
                <span className="inline-flex items-center gap-1.5">
                  <CheckIcon className="text-[14px] text-success-emerald" />
                  Multi-Pool Tailscale &amp; LAN Ready
                </span>
              </div>
            </div>

            {/* Studio Architecture Preview Card */}
            <div className="lg:col-span-5">
              <div className="studio-card p-5 shadow-xl space-y-4">
                <div className="flex items-center justify-between pb-3 border-b border-border-base">
                  <div className="flex items-center gap-2">
                    <TerminalIcon className="text-[15px] text-primary" />
                    <span className="text-xs font-mono font-semibold text-foreground">
                      CLUSTER PIPELINE TOPOLOGY
                    </span>
                  </div>
                  <span className="ide-chip text-[10px] border-success-emerald/30 text-success-emerald">
                    <span className="active-dot" />
                    ONLINE
                  </span>
                </div>

                <div className="space-y-2.5">
                  <div className="p-3 rounded-[10px] bg-surface-container border border-border-base flex items-center justify-between gap-3">
                    <div className="flex items-center gap-2.5 min-w-0">
                      <LayersIcon className="text-[16px] text-primary shrink-0" />
                      <div className="min-w-0">
                        <p className="text-xs font-semibold text-foreground truncate">
                          Control Plane &amp; Splitters
                        </p>
                        <p className="text-[11px] text-secondary font-mono truncate">
                          FastAPI + MongoDB + Redis + MinIO
                        </p>
                      </div>
                    </div>
                    <span className="ide-chip text-[10px] shrink-0">STAGE</span>
                  </div>

                  <div className="p-3 rounded-[10px] bg-surface-container border border-border-base flex items-center justify-between gap-3">
                    <div className="flex items-center gap-2.5 min-w-0">
                      <ServerIcon className="text-[16px] text-accent-indigo shrink-0" />
                      <div className="min-w-0">
                        <p className="text-xs font-semibold text-foreground truncate">
                          Worker Compute Pools
                        </p>
                        <p className="text-[11px] text-secondary font-mono truncate">
                          daemon-worker &bull; daemon-worker-train
                        </p>
                      </div>
                    </div>
                    <span className="ide-chip text-[10px] shrink-0">GPU / CPU</span>
                  </div>

                  <div className="p-3 rounded-[10px] bg-surface-container border border-border-base flex items-center justify-between gap-3">
                    <div className="flex items-center gap-2.5 min-w-0">
                      <ShieldCheckIcon className="text-[16px] text-success-emerald shrink-0" />
                      <div className="min-w-0">
                        <p className="text-xs font-semibold text-foreground truncate">
                          StateAggregator &amp; FedAvg
                        </p>
                        <p className="text-[11px] text-secondary font-mono truncate">
                          Signed ZIP + JSON Audit Reports
                        </p>
                      </div>
                    </div>
                    <span className="ide-chip text-[10px] shrink-0">VERIFY</span>
                  </div>
                </div>

                <div className="pt-2 border-t border-border-base">
                  <p className="micro-label text-secondary mb-2">
                    Active Workload Capabilities
                  </p>
                  <div className="flex flex-wrap gap-1.5">
                    <span className="ide-chip text-[11px]">csv_cleaning</span>
                    <span className="ide-chip text-[11px]">text_cleaning</span>
                    <span className="ide-chip text-[11px]">model_training</span>
                    <span className="ide-chip text-[11px]">image</span>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </section>

        {/* 4 Workloads Showcase Grid */}
        <section
          id="workloads"
          className="max-w-[1280px] mx-auto px-4 lg:px-6 py-16"
        >
          <Reveal>
            <div className="max-w-2xl mb-10 space-y-2">
              <p className="micro-label text-primary">Supported Pipelines</p>
              <h2 className="text-2xl sm:text-3xl font-bold title-tight text-foreground">
                Four Focused AI &amp; Data Workloads
              </h2>
              <p className="text-sm text-secondary">
                Every pipeline is partitioned for horizontal throughput, executed
                with bounded memory and timeouts, and stitched into
                reproducible deliverables.
              </p>
            </div>
          </Reveal>

          <div className="grid grid-cols-1 md:grid-cols-2 gap-5">
            {WORKLOAD_CARDS.map((card, index) => {
              const Icon = card.icon;
              return (
                <Reveal key={card.id} delayMs={index * 60}>
                  <article className="studio-card card-interactive p-6 h-full flex flex-col justify-between gap-4">
                    <div className="space-y-3">
                      <div className="flex items-center justify-between gap-3">
                        <span
                          className={`w-10 h-10 rounded-[10px] border flex items-center justify-center ${card.accentClass}`}
                        >
                          <Icon className="text-[19px]" />
                        </span>
                        <span className="ide-chip text-[10px] text-secondary">
                          {card.badge}
                        </span>
                      </div>

                      <div>
                        <h3 className="text-base font-semibold text-foreground">
                          {card.title}
                        </h3>
                        <p className="text-xs sm:text-sm text-secondary leading-relaxed mt-1.5">
                          {card.summary}
                        </p>
                      </div>
                    </div>

                    <div className="pt-3 border-t border-border-base flex items-center justify-between gap-2 text-[11px]">
                      <span className="font-mono text-secondary truncate">
                        {card.deliverables}
                      </span>
                      <span className="font-mono text-primary shrink-0">
                        {card.id}
                      </span>
                    </div>
                  </article>
                </Reveal>
              );
            })}
          </div>
        </section>

        {/* System Architecture & 3-Step Workflow */}
        <section
          id="architecture"
          className="border-t border-border-base bg-bg-subtle/50 py-16"
        >
          <div className="max-w-[1280px] mx-auto px-4 lg:px-6 space-y-12">
            <Reveal>
              <div className="grid grid-cols-1 lg:grid-cols-12 gap-8 items-start">
                <div className="lg:col-span-5 space-y-3">
                  <p className="micro-label text-primary">System Architecture</p>
                  <h2 className="text-2xl sm:text-3xl font-bold title-tight text-foreground">
                    Zero-Copy Shard Routing Across CPU &amp; GPU Pools
                  </h2>
                  <p className="text-sm text-secondary leading-relaxed">
                    Control-plane coordination stays lightweight while worker
                    nodes stream partitions directly from MinIO via time-bound
                    presigned URLs. Redis leases protect against stale workers
                    and duplicate processing.
                  </p>
                </div>

                <div className="lg:col-span-7 grid grid-cols-1 sm:grid-cols-3 gap-4">
                  <div className="studio-card p-4 space-y-1.5">
                    <p className="micro-label text-secondary">Queue &amp; Leases</p>
                    <p className="text-lg font-bold tabular-nums text-foreground">
                      RabbitMQ + Redis
                    </p>
                    <p className="text-xs text-secondary">
                      Topic-routed shard queues with atomic worker heartbeats.
                    </p>
                  </div>
                  <div className="studio-card p-4 space-y-1.5">
                    <p className="micro-label text-secondary">Object Storage</p>
                    <p className="text-lg font-bold tabular-nums text-foreground">
                      MinIO S3
                    </p>
                    <p className="text-xs text-secondary">
                      Streaming chunk downloads and presigned worker uploads.
                    </p>
                  </div>
                  <div className="studio-card p-4 space-y-1.5">
                    <p className="micro-label text-secondary">Model Sync</p>
                    <p className="text-lg font-bold tabular-nums text-foreground">
                      PyTorch FedAvg
                    </p>
                    <p className="text-xs text-secondary">
                      Sample-weighted checkpoint averaging with round eval.
                    </p>
                  </div>
                </div>
              </div>
            </Reveal>

            <div id="workflow" className="pt-4">
              <Reveal>
                <div className="mb-6">
                  <p className="micro-label text-primary">Execution Lifecycle</p>
                  <h2 className="text-xl sm:text-2xl font-bold title-tight text-foreground mt-1">
                    Three-Step Distributed Workflow
                  </h2>
                </div>
              </Reveal>

              <div className="grid grid-cols-1 md:grid-cols-3 gap-5">
                {WORKFLOW_STEPS.map((item, idx) => (
                  <Reveal key={item.step} delayMs={idx * 70}>
                    <div className="studio-card p-6 h-full flex flex-col gap-3">
                      <div className="flex items-center justify-between">
                        <span className="font-mono text-xs font-bold text-primary bg-primary/10 border border-primary/25 px-2.5 py-1 rounded-[6px] tabular-nums">
                          STEP {item.step}
                        </span>
                      </div>
                      <h3 className="text-base font-semibold text-foreground">
                        {item.title}
                      </h3>
                      <p className="text-xs font-mono text-accent-indigo">
                        {item.component}
                      </p>
                      <p className="text-xs sm:text-sm text-secondary leading-relaxed">
                        {item.description}
                      </p>
                    </div>
                  </Reveal>
                ))}
              </div>
            </div>
          </div>
        </section>
      </main>

      {/* Studio Footer */}
      <footer className="border-t border-border-base bg-surface py-6">
        <div className="max-w-[1280px] mx-auto px-4 lg:px-6 flex flex-col sm:flex-row items-center justify-between gap-4 text-xs text-secondary">
          <div className="flex items-center gap-2">
            <DaemonMarkIcon className="text-[15px] text-primary" />
            <span className="font-semibold text-foreground">DaeMon Studio</span>
            <span className="text-border-hover">&bull;</span>
            <span>Distributed AI &amp; Data Compute</span>
          </div>

          <div className="flex items-center gap-5">
            <Link
              href="/role-select"
              className="hover:text-foreground transition-colors"
            >
              Role Gateway
            </Link>
            <a
              href={getDocsUrl()}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex items-center gap-1.5 hover:text-primary transition-colors"
            >
              <BookOpenIcon className="text-[13px]" />
              <span>API Docs</span>
            </a>
          </div>
        </div>
      </footer>
    </div>
  );
}
