import type { JobDetail, WorkerNode } from "@/lib/types";

export interface ClusterVisNode {
  worker_id: string;
  pool_id: string;
  has_gpu: boolean;
  hardware_label: string;
  vram_gb: number;
  state: "computing" | "online" | "idle" | "offline";
  chunks_completed: number;
  compute_time_s: number;
  avg_chunk_s: number;
  capabilities: string[];
  last_heartbeat: string;
  region?: string;
}

export const DEMO_CLUSTER_JOB_ID = "demo-cluster-20n";

const DEMO_GPU_PROFILES: Array<{
  id: string;
  gpu: string;
  vram: number;
  chunks: number;
  time: number;
  region: string;
}> = [
  { id: "NODE-A91F01", gpu: "NVIDIA GeForce RTX 4090", vram: 24, chunks: 9, time: 18.4, region: "Tailscale · Node 01" },
  { id: "NODE-B44E02", gpu: "NVIDIA GeForce RTX 4080", vram: 16, chunks: 7, time: 19.6, region: "LAN · Node 02" },
  { id: "NODE-C73D03", gpu: "NVIDIA A10G Tensor Core", vram: 24, chunks: 8, time: 17.9, region: "Cloud · Node 03" },
  { id: "NODE-D18A04", gpu: "NVIDIA L4 Ada Lovelace", vram: 24, chunks: 7, time: 20.3, region: "Cloud · Node 04" },
  { id: "NODE-E62C05", gpu: "NVIDIA GeForce RTX 4070 Ti", vram: 12, chunks: 6, time: 21.8, region: "Tailscale · Node 05" },
  { id: "NODE-F09B06", gpu: "NVIDIA GeForce RTX 4060", vram: 8, chunks: 5, time: 24.5, region: "Tailscale · Node 06" },
  { id: "NODE-G55A07", gpu: "NVIDIA GeForce RTX 4050", vram: 6, chunks: 4, time: 23.2, region: "LAN · Node 07" },
  { id: "NODE-H30E08", gpu: "NVIDIA GeForce RTX 3090", vram: 24, chunks: 7, time: 21.0, region: "Tailscale · Node 08" },
  { id: "NODE-J84C09", gpu: "NVIDIA Tesla T4", vram: 16, chunks: 4, time: 25.6, region: "Cloud · Node 09" },
  { id: "NODE-K21F10", gpu: "NVIDIA GeForce RTX 3080", vram: 10, chunks: 5, time: 20.7, region: "LAN · Node 10" },
  { id: "NODE-L67D11", gpu: "NVIDIA GeForce RTX 4070", vram: 12, chunks: 5, time: 21.1, region: "Tailscale · Node 11" },
  { id: "NODE-M93B12", gpu: "NVIDIA GeForce RTX 2050", vram: 4, chunks: 3, time: 26.8, region: "LAN · Node 12" },
];

const DEMO_CPU_PROFILES: Array<{
  id: string;
  cpu: string;
  chunks: number;
  time: number;
  region: string;
}> = [
  { id: "NODE-N12C13", cpu: "AMD EPYC 7763 · 32c", chunks: 2, time: 11.4, region: "Coordinator Edge" },
  { id: "NODE-P48E14", cpu: "Intel Xeon Gold · 24c", chunks: 2, time: 12.6, region: "LAN · Relay 14" },
  { id: "NODE-Q76A15", cpu: "AMD Ryzen 9 7950X · 16c", chunks: 2, time: 10.2, region: "Tailscale · Edge 15" },
  { id: "NODE-R39D16", cpu: "Intel Core i9-14900K", chunks: 1, time: 6.4, region: "LAN · Edge 16" },
  { id: "NODE-S81F17", cpu: "Apple M3 Max · Telemetry", chunks: 1, time: 7.1, region: "Tailscale · Node 17" },
  { id: "NODE-T54B18", cpu: "AMD EPYC 9354 · 32c", chunks: 1, time: 5.9, region: "Cloud · Node 18" },
  { id: "NODE-U07C19", cpu: "Intel Core i7-13700H", chunks: 1, time: 8.3, region: "Tailscale · Node 19" },
  { id: "NODE-V64E20", cpu: "AMD Ryzen 7 7840HS", chunks: 0, time: 0.0, region: "LAN · Standby 20" },
];

export const DEMO_CLUSTER_NODES: ClusterVisNode[] = [
  ...DEMO_GPU_PROFILES.map((item, idx) => ({
    worker_id: item.id,
    pool_id: "showcase_cluster_20",
    has_gpu: true,
    hardware_label: item.gpu,
    vram_gb: item.vram,
    state: (idx < 10 ? "computing" : "online") as ClusterVisNode["state"],
    chunks_completed: item.chunks,
    compute_time_s: item.time,
    avg_chunk_s: Number((item.time / Math.max(1, item.chunks)).toFixed(2)),
    capabilities: ["model_training", "image", "gpu"],
    last_heartbeat: "2s ago (simulated)",
    region: item.region,
  })),
  ...DEMO_CPU_PROFILES.map((item, idx) => ({
    worker_id: item.id,
    pool_id: "showcase_cluster_20",
    has_gpu: false,
    hardware_label: item.cpu,
    vram_gb: 0,
    state: (idx === DEMO_CPU_PROFILES.length - 1 ? "idle" : "online") as ClusterVisNode["state"],
    chunks_completed: item.chunks,
    compute_time_s: item.time,
    avg_chunk_s: item.chunks > 0 ? Number((item.time / item.chunks).toFixed(2)) : 0,
    capabilities: ["csv_cleaning", "text_cleaning"],
    last_heartbeat: `${2 + (idx % 4)}s ago (simulated)`,
    region: item.region,
  })),
];

export const DEMO_CLUSTER_JOB: JobDetail & { is_demo: true } = {
  job_id: DEMO_CLUSTER_JOB_ID,
  job_name: "Showcase: 20-Node Distributed ResNet Cluster",
  job_type: "model_training",
  pool_id: "showcase_cluster_20",
  compute_mode: "gpu_only",
  status: "processing",
  progress: 78,
  total_chunks: 100,
  completed_chunks: 78,
  failed_chunks: 0,
  requires_password: false,
  total_systems_used: DEMO_CLUSTER_NODES.length,
  workers_participated: DEMO_CLUSTER_NODES.map((n) => n.worker_id),
  created_at: "2026-12-19T05:30:00.000Z",
  is_demo: true,
};

export function createSimulatedExtraNode(index: number): ClusterVisNode {
  const suffix = String(21 + index).padStart(2, "0");
  const isGpu = index % 3 !== 2;
  const gpuNames = [
    ["NVIDIA GeForce RTX 4090", 24],
    ["NVIDIA A100-SXM4", 40],
    ["NVIDIA GeForce RTX 4070 Super", 12],
    ["NVIDIA L40S", 48],
  ] as const;
  const picked = gpuNames[index % gpuNames.length];
  return {
    worker_id: `NODE-SIM${suffix}X`,
    pool_id: "showcase_cluster_20",
    has_gpu: isGpu,
    hardware_label: isGpu ? picked[0] : `AMD EPYC Edge Node #${suffix}`,
    vram_gb: isGpu ? picked[1] : 0,
    state: isGpu ? "computing" : "online",
    chunks_completed: isGpu ? 2 + (index % 5) : 1,
    compute_time_s: Number((4.5 + (index % 6) * 2.1).toFixed(1)),
    avg_chunk_s: Number((1.9 + (index % 4) * 0.4).toFixed(2)),
    capabilities: isGpu
      ? ["model_training", "image", "gpu"]
      : ["csv_cleaning", "text_cleaning"],
    last_heartbeat: "just joined (simulated)",
    region: "Dynamic Join · Live",
  };
}

export function buildRealTaskClusterNodes(
  job: JobDetail | null,
  workers: WorkerNode[]
): ClusterVisNode[] {
  if (!job) return [];
  const poolId = job.pool_id || "public_pool";
  const workerById = new Map<string, WorkerNode>();
  for (const w of workers) {
    workerById.set(w.worker_id, w);
  }

  const rawChunks = job.worker_chunks ?? {};
  const rawTimes = job.worker_times_seconds ?? job.worker_times ?? {};

  const seenIds = new Set<string>();
  const orderedIds: string[] = [];

  for (const wid of job.workers_participated ?? []) {
    if (wid && !seenIds.has(wid)) {
      seenIds.add(wid);
      orderedIds.push(wid);
    }
  }
  for (const w of workers) {
    if (
      w.is_live !== false &&
      (w.pool_id || "public_pool") === poolId &&
      !seenIds.has(w.worker_id)
    ) {
      seenIds.add(w.worker_id);
      orderedIds.push(w.worker_id);
    }
  }

  return orderedIds.map((wid) => {
    const reg = workerById.get(wid);
    const safeKey = wid.replace(/[.$]/g, "_");
    const chunks = Number(rawChunks[safeKey] ?? rawChunks[wid] ?? 0);
    const timeVal = Number(rawTimes[safeKey] ?? rawTimes[wid] ?? 0);
    const hasGpu = Boolean(reg?.system_info?.has_gpu);
    const hardwareLabel = reg?.system_info?.gpu_name && reg.system_info.gpu_name !== "None"
      ? reg.system_info.gpu_name
      : hasGpu
        ? "CUDA GPU Node"
        : reg?.system_info?.platform
          ? `CPU Worker (${reg.system_info.platform})`
          : "Worker Node";
    const isLive = reg ? reg.is_live !== false : job.status === "processing";
    const state: ClusterVisNode["state"] = !isLive
      ? "offline"
      : job.status === "processing"
        ? "computing"
        : "online";

    return {
      worker_id: wid,
      pool_id: reg?.pool_id || poolId,
      has_gpu: hasGpu,
      hardware_label: hardwareLabel,
      vram_gb: Number(reg?.system_info?.vram_gb ?? 0),
      state,
      chunks_completed: chunks,
      compute_time_s: Number(timeVal.toFixed(2)),
      avg_chunk_s: chunks > 0 ? Number((timeVal / chunks).toFixed(2)) : 0,
      capabilities: reg?.capabilities ?? [],
      last_heartbeat: reg?.last_heartbeat
        ? new Date(reg.last_heartbeat).toLocaleTimeString()
        : job.status === "completed"
          ? "Completed"
          : "Active",
    };
  });
}
