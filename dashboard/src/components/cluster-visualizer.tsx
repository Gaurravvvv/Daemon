"use client";

import { useEffect, useRef, useState } from "react";
import { useTheme } from "next-themes";
import type { ClusterVisNode } from "@/lib/demo-cluster";
import { CpuIcon, ServerIcon } from "@/components/icons";

interface ClusterVisualizerProps {
  jobName: string;
  progressPct: number;
  nodes: ClusterVisNode[];
  visibleCount: number;
}

interface SimNodeState {
  data: ClusterVisNode;
  x: number;
  y: number;
  vx: number;
  vy: number;
  joinedAt: number;
  phase: number;
  screenRadius: number;
}

interface PacketParticle {
  nodeIndex: number;
  progress: number;
  speed: number;
  outbound: boolean;
}

interface HoverTelemetry {
  node: ClusterVisNode;
  left: number;
  top: number;
}

interface Palette {
  bg: string;
  gridLine: string;
  amber: string;
  amberGlow: string;
  amberSoft: string;
  emerald: string;
  indigo: string;
  crimson: string;
  surface: string;
  border: string;
  textPrimary: string;
  textMuted: string;
}

function getPalette(isDark: boolean): Palette {
  if (isDark) {
    return {
      bg: "#0C0C0B",
      gridLine: "rgba(255, 255, 255, 0.04)",
      amber: "#F59E0B",
      amberGlow: "rgba(245, 158, 11, 0.42)",
      amberSoft: "rgba(245, 158, 11, 0.16)",
      emerald: "#10B981",
      indigo: "#818CF8",
      crimson: "#F87171",
      surface: "#181816",
      border: "rgba(255, 255, 255, 0.12)",
      textPrimary: "#F4F4F0",
      textMuted: "#A1A19A",
    };
  }
  return {
    bg: "#F7F5F0",
    gridLine: "rgba(24, 24, 27, 0.05)",
    amber: "#D97706",
    amberGlow: "rgba(217, 119, 6, 0.32)",
    amberSoft: "rgba(217, 119, 6, 0.13)",
    emerald: "#059669",
    indigo: "#4F46E5",
    crimson: "#DC2626",
    surface: "#FFFFFF",
    border: "rgba(24, 24, 27, 0.14)",
    textPrimary: "#18181B",
    textMuted: "#52525B",
  };
}

function easeOutBack(t: number): number {
  const clamped = Math.max(0, Math.min(1, t));
  const c1 = 1.70158;
  const c3 = c1 + 1;
  return Math.max(
    0,
    1 + c3 * Math.pow(clamped - 1, 3) + c1 * Math.pow(clamped - 1, 2)
  );
}

function getNodeColor(node: ClusterVisNode, p: Palette): string {
  if (node.state === "offline") return p.crimson;
  if (node.has_gpu) {
    return node.state === "computing" ? p.amber : p.emerald;
  }
  return p.indigo;
}

function drawHexagon(
  ctx: CanvasRenderingContext2D,
  x: number,
  y: number,
  r: number
) {
  ctx.beginPath();
  for (let i = 0; i < 6; i++) {
    const a = (Math.PI / 3) * i - Math.PI / 6;
    const px = x + Math.cos(a) * r;
    const py = y + Math.sin(a) * r;
    if (i === 0) ctx.moveTo(px, py);
    else ctx.lineTo(px, py);
  }
  ctx.closePath();
}

export function ClusterVisualizer({
  jobName,
  progressPct,
  nodes,
  visibleCount,
}: ClusterVisualizerProps) {
  const { resolvedTheme } = useTheme();
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const containerRef = useRef<HTMLDivElement>(null);

  const [hovered, setHovered] = useState<HoverTelemetry | null>(null);

  const isDarkRef = useRef<boolean>(resolvedTheme !== "light");
  const progressRef = useRef<number>(progressPct);
  const hoveredIdRef = useRef<string | null>(null);
  const pointerRef = useRef<{ x: number; y: number; active: boolean }>({
    x: 0,
    y: 0,
    active: false,
  });
  const simNodesRef = useRef<SimNodeState[]>([]);
  const packetsRef = useRef<PacketParticle[]>([]);
  const sizeRef = useRef<{ w: number; h: number }>({ w: 900, h: 520 });

  useEffect(() => {
    isDarkRef.current = resolvedTheme !== "light";
  }, [resolvedTheme]);

  useEffect(() => {
    progressRef.current = progressPct;
  }, [progressPct]);

  // Reconcile active slice of nodes into physics state without resetting settled nodes
  useEffect(() => {
    const activeNodes = nodes.slice(0, Math.max(0, visibleCount));
    const existingMap = new Map<string, SimNodeState>();
    for (const sn of simNodesRef.current) {
      existingMap.set(sn.data.worker_id, sn);
    }

    const { w, h } = sizeRef.current;
    const cx = w / 2;
    const cy = h / 2;
    const now = performance.now();

    const nextSimNodes: SimNodeState[] = activeNodes.map((node, idx) => {
      const prev = existingMap.get(node.worker_id);
      if (prev) {
        prev.data = node;
        return prev;
      }

      const startAngle = ((idx * 2.399963) % (Math.PI * 2)) + now * 0.0002;
      return {
        data: node,
        x: cx + Math.cos(startAngle) * 28,
        y: cy + Math.sin(startAngle) * 28,
        vx: Math.cos(startAngle) * 1.5,
        vy: Math.sin(startAngle) * 1.5,
        joinedAt: now,
        phase: (idx * 0.75) % (Math.PI * 2),
        screenRadius: node.has_gpu ? 11.5 : 9,
      };
    });

    simNodesRef.current = nextSimNodes;

    const desiredPackets = Math.min(48, Math.max(8, nextSimNodes.length * 2));
    const currentPackets = packetsRef.current.filter(
      (pkt) => pkt.nodeIndex < nextSimNodes.length
    );
    while (currentPackets.length < desiredPackets && nextSimNodes.length > 0) {
      const idx = currentPackets.length % nextSimNodes.length;
      currentPackets.push({
        nodeIndex: idx,
        progress: (currentPackets.length * 0.17) % 1,
        speed: 0.0045 + (idx % 5) * 0.0012,
        outbound: currentPackets.length % 2 === 0,
      });
    }
    packetsRef.current = currentPackets;
  }, [nodes, visibleCount]);

  // 60 FPS Force Constellation Canvas loop
  useEffect(() => {
    const canvas = canvasRef.current;
    const container = containerRef.current;
    if (!canvas || !container) return;

    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    const resize = () => {
      const rect = container.getBoundingClientRect();
      const w = Math.max(320, Math.floor(rect.width));
      const h = Math.max(380, Math.floor(rect.height));
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      canvas.width = w * dpr;
      canvas.height = h * dpr;
      canvas.style.width = `${w}px`;
      canvas.style.height = `${h}px`;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      sizeRef.current = { w, h };
    };

    resize();
    const ro = new ResizeObserver(resize);
    ro.observe(container);

    const reducedMotion =
      typeof window !== "undefined" &&
      window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;

    let rafId = 0;

    const renderFrame = (now: number) => {
      const { w, h } = sizeRef.current;
      const cx = w / 2;
      const cy = h / 2;
      const minDim = Math.min(w, h);
      const p = getPalette(isDarkRef.current);
      const simNodes = simNodesRef.current;
      const hoveredId = hoveredIdRef.current;
      const ptr = pointerRef.current;
      const count = simNodes.length;

      // 1. Background + Radial Core Glow + Blueprint Grid
      ctx.fillStyle = p.bg;
      ctx.fillRect(0, 0, w, h);

      const radialGlow = ctx.createRadialGradient(
        cx,
        cy,
        10,
        cx,
        cy,
        Math.max(w, h) * 0.58
      );
      radialGlow.addColorStop(0, p.amberSoft);
      radialGlow.addColorStop(0.55, "rgba(129, 140, 248, 0.04)");
      radialGlow.addColorStop(1, "rgba(0, 0, 0, 0)");
      ctx.fillStyle = radialGlow;
      ctx.fillRect(0, 0, w, h);

      ctx.strokeStyle = p.gridLine;
      ctx.lineWidth = 1;
      const step = 52;
      for (let gx = cx % step; gx < w; gx += step) {
        ctx.beginPath();
        ctx.moveTo(gx, 0);
        ctx.lineTo(gx, h);
        ctx.stroke();
      }
      for (let gy = cy % step; gy < h; gy += step) {
        ctx.beginPath();
        ctx.moveTo(0, gy);
        ctx.lineTo(w, gy);
        ctx.stroke();
      }

      // 2. Damped Spring-Physics Simulation (GPU inner constellation + CPU outer constellation)
      if (reducedMotion) {
        simNodes.forEach((sn, idx) => {
          const preferredR = sn.data.has_gpu ? minDim * 0.25 : minDim * 0.39;
          const a = (idx / Math.max(1, count)) * Math.PI * 2;
          sn.x = cx + Math.cos(a) * preferredR;
          sn.y = cy + Math.sin(a) * preferredR;
          sn.screenRadius = sn.data.has_gpu ? 11.5 : 9;
        });
      } else {
        for (let i = 0; i < count; i++) {
          const a = simNodes[i];
          const preferredR = a.data.has_gpu ? minDim * 0.25 : minDim * 0.39;
          const dxC = a.x - cx;
          const dyC = a.y - cy;
          const distC = Math.max(1, Math.hypot(dxC, dyC));

          // Radial spring toward GPU/CPU shell
          const springF = (preferredR - distC) * 0.012;
          a.vx += (dxC / distC) * springF;
          a.vy += (dyC / distC) * springF;

          // Gentle orbital swirl
          a.vx += (-dyC / distC) * 0.06;
          a.vy += (dxC / distC) * 0.06;

          // Pairwise repulsion so nodes settle cleanly without overlapping
          for (let j = i + 1; j < count; j++) {
            const b = simNodes[j];
            const rx = b.x - a.x;
            const ry = b.y - a.y;
            const dSq = rx * rx + ry * ry;
            const minSep = 74;
            if (dSq > 0.5 && dSq < minSep * minSep) {
              const d = Math.sqrt(dSq);
              const push = ((minSep - d) / minSep) * 0.42;
              const ux = rx / d;
              const uy = ry / d;
              a.vx -= ux * push;
              a.vy -= uy * push;
              b.vx += ux * push;
              b.vy += uy * push;
            }
          }

          // Subtle magnetic drift near cursor
          if (ptr.active) {
            const mx = ptr.x - a.x;
            const my = ptr.y - a.y;
            const md = Math.hypot(mx, my);
            if (md > 18 && md < 120 && hoveredId !== a.data.worker_id) {
              a.vx += (mx / md) * 0.025;
              a.vy += (my / md) * 0.025;
            }
          }

          a.vx *= 0.86;
          a.vy *= 0.86;
          a.x = Math.max(46, Math.min(w - 46, a.x + a.vx));
          a.y = Math.max(46, Math.min(h - 46, a.y + a.vy));
          a.screenRadius = a.data.has_gpu ? 11.5 : 9;
        }
      }

      // 3. Faint Peer Constellation Filaments
      for (let i = 0; i < count; i++) {
        for (let j = i + 1; j < count; j++) {
          const a = simNodes[i];
          const b = simNodes[j];
          const d = Math.hypot(a.x - b.x, a.y - b.y);
          if (d < minDim * 0.34) {
            const isRelated =
              hoveredId === a.data.worker_id || hoveredId === b.data.worker_id;
            const alpha = hoveredId ? (isRelated ? 0.45 : 0.05) : 0.14;
            ctx.strokeStyle = isRelated
              ? p.amber
              : isDarkRef.current
                ? `rgba(244, 244, 240, ${alpha})`
                : `rgba(24, 24, 27, ${alpha})`;
            ctx.lineWidth = isRelated ? 1.4 : 0.9;
            ctx.beginPath();
            ctx.moveTo(a.x, a.y);
            ctx.lineTo(b.x, b.y);
            ctx.stroke();
          }
        }
      }

      // 4. Primary Curved Orchestrator -> Node Tethers
      for (let i = 0; i < count; i++) {
        const sn = simNodes[i];
        const color = getNodeColor(sn.data, p);
        const isHovered = hoveredId === sn.data.worker_id;
        const dimOthers = Boolean(hoveredId && !isHovered);
        const spawnElapsed = Math.max(0, Math.min(1, (now - sn.joinedAt) / 650));

        const midX = (cx + sn.x) / 2;
        const midY = (cy + sn.y) / 2 + Math.sin(i * 1.4) * 18;

        ctx.save();
        ctx.globalAlpha =
          (dimOthers ? 0.14 : isHovered ? 0.95 : 0.48) * spawnElapsed;
        ctx.strokeStyle = isHovered ? color : sn.data.has_gpu ? p.amber : p.indigo;
        ctx.lineWidth = isHovered ? 2.4 : sn.data.has_gpu ? 1.35 : 0.95;
        ctx.beginPath();
        ctx.moveTo(cx, cy);
        ctx.quadraticCurveTo(midX, midY, sn.x, sn.y);
        ctx.stroke();
        ctx.restore();
      }

      // 5. Animated Data Comet Packets
      if (!reducedMotion) {
        for (const pkt of packetsRef.current) {
          const sn = simNodes[pkt.nodeIndex];
          if (!sn) continue;
          const isHovered = hoveredId === sn.data.worker_id;
          pkt.progress += pkt.speed * (isHovered ? 1.7 : 1);
          if (pkt.progress > 1) {
            pkt.progress = 0;
            pkt.outbound = !pkt.outbound;
          }

          if (sn.data.state === "offline" || sn.data.state === "idle") continue;

          const t = pkt.outbound ? pkt.progress : 1 - pkt.progress;
          const midX = (cx + sn.x) / 2;
          const midY = (cy + sn.y) / 2 + Math.sin(pkt.nodeIndex * 1.4) * 18;

          const inv = 1 - t;
          const px = inv * inv * cx + 2 * inv * t * midX + t * t * sn.x;
          const py = inv * inv * cy + 2 * inv * t * midY + t * t * sn.y;

          const color = getNodeColor(sn.data, p);
          ctx.save();
          ctx.globalAlpha = hoveredId && !isHovered ? 0.16 : 0.95;
          ctx.fillStyle = color;
          ctx.shadowColor = color;
          ctx.shadowBlur = 10;
          ctx.beginPath();
          ctx.arc(px, py, isHovered ? 3.5 : 2.3, 0, Math.PI * 2);
          ctx.fill();
          ctx.restore();
        }
      }

      // 6. Central Orchestrator Hub
      const hubPulse = reducedMotion ? 0 : (Math.sin(now * 0.003) + 1) * 0.5;
      const hubR = 26;

      ctx.save();
      const hubGlow = ctx.createRadialGradient(cx, cy, 4, cx, cy, 64);
      hubGlow.addColorStop(0, p.amberGlow);
      hubGlow.addColorStop(1, "rgba(245, 158, 11, 0)");
      ctx.fillStyle = hubGlow;
      ctx.beginPath();
      ctx.arc(cx, cy, 64, 0, Math.PI * 2);
      ctx.fill();

      const progressAngle =
        -Math.PI / 2 +
        (Math.max(0, Math.min(100, progressRef.current)) / 100) * Math.PI * 2;
      ctx.strokeStyle = p.border;
      ctx.lineWidth = 3;
      ctx.beginPath();
      ctx.arc(cx, cy, hubR + 8, 0, Math.PI * 2);
      ctx.stroke();

      ctx.strokeStyle = p.amber;
      ctx.lineWidth = 3.2;
      ctx.lineCap = "round";
      ctx.beginPath();
      ctx.arc(cx, cy, hubR + 8, -Math.PI / 2, progressAngle);
      ctx.stroke();

      drawHexagon(ctx, cx, cy, hubR);
      ctx.fillStyle = p.surface;
      ctx.fill();
      ctx.strokeStyle = p.amber;
      ctx.lineWidth = 2.2;
      ctx.stroke();

      drawHexagon(ctx, cx, cy, 10 + hubPulse * 2);
      ctx.fillStyle = p.amberSoft;
      ctx.fill();
      ctx.strokeStyle = p.amber;
      ctx.lineWidth = 1.4;
      ctx.stroke();

      ctx.fillStyle = p.textPrimary;
      ctx.font = "700 9px ui-monospace, SFMono-Regular, monospace";
      ctx.textAlign = "center";
      ctx.fillText("ORCHESTRATOR", cx, cy + hubR + 22);
      ctx.restore();

      // 7. Worker Nodes
      for (const sn of simNodes) {
        const spawnElapsed = Math.max(0, Math.min(1, (now - sn.joinedAt) / 600));
        const scaleIn = easeOutBack(spawnElapsed);
        const color = getNodeColor(sn.data, p);
        const isHovered = hoveredId === sn.data.worker_id;
        const r = Math.max(
          1.5,
          sn.screenRadius * scaleIn * (isHovered ? 1.28 : 1)
        );

        if (spawnElapsed < 1 && !reducedMotion) {
          ctx.save();
          ctx.globalAlpha = Math.max(0, (1 - spawnElapsed) * 0.7);
          ctx.strokeStyle = color;
          ctx.lineWidth = 2;
          ctx.beginPath();
          ctx.arc(sn.x, sn.y, Math.max(2, r + spawnElapsed * 28), 0, Math.PI * 2);
          ctx.stroke();
          ctx.restore();
        }

        if (sn.data.state === "computing" || isHovered) {
          const halo = Math.max(
            2,
            isHovered
              ? r + 11
              : r + 5 + Math.sin(now * 0.004 + sn.phase) * 2.5
          );
          ctx.save();
          ctx.globalAlpha = isHovered ? 0.55 : 0.25;
          ctx.strokeStyle = color;
          ctx.lineWidth = isHovered ? 2 : 1.2;
          ctx.beginPath();
          ctx.arc(sn.x, sn.y, halo, 0, Math.PI * 2);
          ctx.stroke();
          ctx.restore();
        }

        ctx.save();
        if (hoveredId && !isHovered) {
          ctx.globalAlpha = 0.52;
        }
        ctx.shadowColor = isHovered ? color : "rgba(0,0,0,0.35)";
        ctx.shadowBlur = isHovered ? 16 : 6;

        if (sn.data.has_gpu) {
          drawHexagon(ctx, sn.x, sn.y, r);
        } else {
          ctx.beginPath();
          ctx.arc(sn.x, sn.y, r, 0, Math.PI * 2);
        }
        ctx.fillStyle = p.surface;
        ctx.fill();
        ctx.lineWidth = isHovered ? 2.5 : 1.8;
        ctx.strokeStyle = color;
        ctx.stroke();

        ctx.shadowBlur = 0;
        ctx.fillStyle = color;
        ctx.beginPath();
        ctx.arc(sn.x, sn.y, Math.max(2.5, r * 0.34), 0, Math.PI * 2);
        ctx.fill();

        if (isHovered || count <= 12) {
          ctx.fillStyle = isHovered ? p.textPrimary : p.textMuted;
          ctx.font = `${isHovered ? "700" : "500"} 9px ui-monospace, SFMono-Regular, monospace`;
          ctx.textAlign = "center";
          ctx.fillText(sn.data.worker_id, sn.x, sn.y + r + 13);
        }
        ctx.restore();
      }

      if (!reducedMotion) {
        rafId = requestAnimationFrame(renderFrame);
      }
    };

    rafId = requestAnimationFrame(renderFrame);
    return () => {
      cancelAnimationFrame(rafId);
      ro.disconnect();
    };
  }, [resolvedTheme]);

  const handlePointerMove = (e: React.PointerEvent<HTMLCanvasElement>) => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const rect = canvas.getBoundingClientRect();
    const mx = e.clientX - rect.left;
    const my = e.clientY - rect.top;

    pointerRef.current.x = mx;
    pointerRef.current.y = my;
    pointerRef.current.active = true;

    let closest: SimNodeState | null = null;
    let bestDist = 28;
    for (const sn of simNodesRef.current) {
      const d = Math.hypot(sn.x - mx, sn.y - my);
      const hitLimit = Math.max(22, sn.screenRadius + 14);
      if (d <= hitLimit && d < bestDist) {
        bestDist = d;
        closest = sn;
      }
    }

    if (closest) {
      hoveredIdRef.current = closest.data.worker_id;
      const w = rect.width || 900;
      const h = rect.height || 520;
      const left =
        closest.x > w * 0.62
          ? Math.max(12, closest.x - 278)
          : Math.min(w - 272, closest.x + 20);
      const top =
        closest.y > h * 0.65
          ? Math.max(12, closest.y - 165)
          : Math.max(12, closest.y - 24);
      setHovered({
        node: closest.data,
        left,
        top,
      });
    } else if (hoveredIdRef.current !== null) {
      hoveredIdRef.current = null;
      setHovered(null);
    }
  };

  const handlePointerLeave = () => {
    pointerRef.current.active = false;
    hoveredIdRef.current = null;
    setHovered(null);
  };

  return (
    <div
      ref={containerRef}
      className="relative w-full h-full min-h-[480px] studio-card overflow-hidden select-none shadow-md"
    >
      <canvas
        ref={canvasRef}
        onPointerMove={handlePointerMove}
        onPointerLeave={handlePointerLeave}
        className={`block w-full h-full ${hovered ? "cursor-pointer" : "cursor-crosshair"}`}
      />

      {/* Top-Left Live Mesh Overlay Badge */}
      <div className="pointer-events-none absolute top-3.5 left-3.5 flex flex-wrap items-center gap-2 z-10">
        <span className="ide-chip bg-surface/90 backdrop-blur-sm border-primary/40 text-primary text-[10px] font-bold">
          <span className="active-dot" />
          <span className="tabular-nums">
            {Math.min(visibleCount, nodes.length)} / {nodes.length} NODES ATTACHED
          </span>
        </span>
        <span className="ide-chip bg-surface/90 backdrop-blur-sm text-[10px] text-secondary hidden sm:inline-flex">
          {jobName}
        </span>
      </div>

      {/* Bottom-Left Legend */}
      <div className="pointer-events-none absolute bottom-3.5 left-3.5 flex flex-wrap items-center gap-3 px-3 py-1.5 rounded-[8px] border border-border-base bg-surface/90 backdrop-blur-sm text-[10px] font-mono text-secondary z-10">
        <span className="inline-flex items-center gap-1.5">
          <span className="w-2.5 h-2.5 rounded-full bg-primary inline-block" />
          <span>GPU Active</span>
        </span>
        <span className="inline-flex items-center gap-1.5">
          <span className="w-2.5 h-2.5 rounded-full bg-success-emerald inline-block" />
          <span>GPU Ready</span>
        </span>
        <span className="inline-flex items-center gap-1.5">
          <span className="w-2.5 h-2.5 rounded-full bg-accent-indigo inline-block" />
          <span>CPU Relay</span>
        </span>
        <span className="hidden md:inline text-secondary/75">
          &middot; Slide cursor over any node for live hardware telemetry
        </span>
      </div>

      {/* Empty State for Real Jobs With Zero Workers Yet */}
      {nodes.length === 0 && (
        <div className="pointer-events-none absolute inset-0 flex items-center justify-center z-10 p-4">
          <div className="studio-card bg-surface/95 backdrop-blur-sm p-5 max-w-sm text-center space-y-2 border-border-base">
            <ServerIcon className="text-2xl text-primary mx-auto" />
            <p className="font-sans font-semibold text-sm text-foreground">
              Awaiting Worker Nodes
            </p>
            <p className="font-sans text-xs text-secondary leading-relaxed">
              No workers have attached to this task yet. Start a worker node or
              click <strong>+ Simulate Node</strong> above to preview how nodes
              join the cluster.
            </p>
          </div>
        </div>
      )}

      {/* Rich Floating Hover Telemetry HUD */}
      {hovered && (
        <div
          style={{ left: hovered.left, top: hovered.top }}
          className="pointer-events-none absolute z-20 w-[260px] rounded-[12px] border border-primary/50 bg-surface/95 backdrop-blur-md shadow-2xl p-3.5 space-y-2.5 transition-[left,top] duration-75"
        >
          <div className="flex items-center justify-between gap-2 border-b border-border-base pb-2">
            <div className="flex items-center gap-2 min-w-0">
              {hovered.node.has_gpu ? (
                <CpuIcon className="text-[15px] text-primary shrink-0" />
              ) : (
                <ServerIcon className="text-[15px] text-accent-indigo shrink-0" />
              )}
              <span className="font-mono text-xs font-bold text-foreground truncate">
                {hovered.node.worker_id}
              </span>
            </div>
            <span
              className={`ide-chip text-[9px] shrink-0 ${
                hovered.node.state === "computing"
                  ? "border-primary/40 text-primary bg-primary/10"
                  : hovered.node.state === "online"
                    ? "border-success-emerald/40 text-success-emerald bg-success-emerald/10"
                    : hovered.node.state === "offline"
                      ? "border-error-crimson/40 text-error-crimson bg-error-crimson/10"
                      : "text-secondary"
              }`}
            >
              {hovered.node.state.toUpperCase()}
            </span>
          </div>

          <div className="space-y-1.5 text-[11px]">
            <div className="flex items-center justify-between gap-2">
              <span className="text-secondary">Hardware</span>
              <span className="font-mono font-semibold text-foreground truncate max-w-[165px] text-right">
                {hovered.node.hardware_label}
              </span>
            </div>
            {hovered.node.has_gpu && hovered.node.vram_gb > 0 && (
              <div className="flex items-center justify-between gap-2">
                <span className="text-secondary">VRAM</span>
                <span className="font-mono text-primary font-semibold tabular-nums">
                  {hovered.node.vram_gb} GB CUDA
                </span>
              </div>
            )}
            <div className="flex items-center justify-between gap-2">
              <span className="text-secondary">Chunks Done</span>
              <span className="font-mono text-foreground font-semibold tabular-nums">
                {hovered.node.chunks_completed} shards
              </span>
            </div>
            <div className="flex items-center justify-between gap-2">
              <span className="text-secondary">Compute Time</span>
              <span className="font-mono text-foreground tabular-nums">
                {hovered.node.compute_time_s}s{" "}
                {hovered.node.chunks_completed > 0
                  ? `(${hovered.node.avg_chunk_s}s/chunk)`
                  : ""}
              </span>
            </div>
            <div className="flex items-center justify-between gap-2">
              <span className="text-secondary">Pool / Ping</span>
              <span className="font-mono text-secondary truncate max-w-[165px] text-right">
                {hovered.node.pool_id} &middot; {hovered.node.last_heartbeat}
              </span>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
