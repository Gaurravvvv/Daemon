"use client";

import { Suspense, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { setStoredRole, useIsClient } from "@/lib/auth-role";
import { StudioHeader } from "@/components/studio-header";
import {
  AlertCircleIcon,
  ArrowLeftIcon,
  ArrowRightIcon,
  CpuIcon,
  DaemonMarkIcon,
  DashboardIcon,
  LockIcon,
} from "@/components/icons";

function RoleSelectInner({
  initialRole,
}: {
  initialRole: "none" | "orchestrator";
}) {
  const router = useRouter();
  const isClient = useIsClient();

  const [selectedRole, setSelectedRole] = useState<"none" | "orchestrator">(
    initialRole
  );
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");

  const handleOrchestratorLogin = (e: React.FormEvent) => {
    e.preventDefault();
    if (username.trim() === "admin" && password === "admin") {
      setStoredRole("orchestrator");
      router.push("/orchestrator");
    } else {
      setError("Invalid credentials. Default is admin / admin");
    }
  };

  const handleWorkerConnect = () => {
    setStoredRole("worker");
    router.push("/worker");
  };

  if (!isClient) {
    return null;
  }

  return (
    <div className="min-h-screen bg-background text-foreground flex flex-col">
      <StudioHeader variant="landing" />

      <main className="flex-1 flex items-center justify-center p-4 sm:p-6">
        <div className="w-full max-w-md studio-card shadow-xl p-6 sm:p-8 space-y-6">
          <div className="flex flex-col items-center text-center space-y-2.5">
            <div className="w-12 h-12 rounded-[12px] bg-primary/10 border border-primary/30 text-primary flex items-center justify-center">
              <DaemonMarkIcon className="text-[24px]" />
            </div>
            <span className="ide-chip text-[10px] border-primary/30 text-primary">
              DAEMON STUDIO GATEWAY
            </span>
            <h1 className="text-xl sm:text-2xl font-bold title-tight text-foreground">
              Cluster Access Gateway
            </h1>
            <p className="text-xs text-secondary max-w-xs leading-relaxed">
              Sign in as an Orchestrator to submit and monitor workloads, or
              connect directly as a compute Worker Node.
            </p>
          </div>

          {selectedRole === "none" ? (
            <div className="space-y-3">
              <button
                type="button"
                onClick={() => {
                  setError("");
                  setSelectedRole("orchestrator");
                }}
                className="card-interactive w-full p-4 border border-border-base hover:border-primary bg-surface-container rounded-[12px] flex items-center gap-3.5 text-left group cursor-pointer"
              >
                <span className="w-10 h-10 rounded-[10px] bg-surface border border-border-base flex items-center justify-center shrink-0 text-secondary group-hover:text-primary group-hover:border-primary/40 transition-colors">
                  <DashboardIcon className="text-[19px]" />
                </span>
                <div className="flex-1 min-w-0">
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-semibold text-sm text-foreground group-hover:text-primary transition-colors">
                      Orchestrator
                    </span>
                    <span className="ide-chip text-[10px]">MASTER</span>
                  </div>
                  <p className="text-xs text-secondary mt-0.5 truncate">
                    Submit tasks, inspect metrics &amp; download artifacts
                  </p>
                </div>
              </button>

              <button
                type="button"
                onClick={handleWorkerConnect}
                className="card-interactive w-full p-4 border border-border-base hover:border-success-emerald bg-surface-container rounded-[12px] flex items-center gap-3.5 text-left group cursor-pointer"
              >
                <span className="w-10 h-10 rounded-[10px] bg-surface border border-border-base flex items-center justify-center shrink-0 text-secondary group-hover:text-success-emerald group-hover:border-success-emerald/40 transition-colors">
                  <CpuIcon className="text-[19px]" />
                </span>
                <div className="flex-1 min-w-0">
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-semibold text-sm text-foreground group-hover:text-success-emerald transition-colors">
                      Worker Node
                    </span>
                    <span className="ide-chip text-[10px] text-success-emerald border-success-emerald/30">
                      COMPUTE
                    </span>
                  </div>
                  <p className="text-xs text-secondary mt-0.5 truncate">
                    Attach idle GPU or CPU compute power to a pool
                  </p>
                </div>
              </button>
            </div>
          ) : (
            <form onSubmit={handleOrchestratorLogin} className="space-y-4">
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => {
                    setError("");
                    setSelectedRole("none");
                  }}
                  className="text-secondary hover:text-primary p-1.5 rounded-[6px] hover:bg-surface-container transition-colors inline-flex items-center justify-center cursor-pointer"
                  title="Back to Role Selection"
                >
                  <ArrowLeftIcon className="text-[16px]" />
                </button>
                <span className="micro-label text-primary font-bold">
                  Orchestrator Authentication
                </span>
              </div>

              {error && (
                <div className="flex items-start gap-2 bg-error-crimson/10 border border-error-crimson/40 text-error-crimson text-xs p-3 rounded-[8px] font-mono leading-relaxed">
                  <AlertCircleIcon className="text-[15px] mt-0.5 shrink-0" />
                  <span>{error}</span>
                </div>
              )}

              <div>
                <label className="micro-label text-secondary block mb-1.5">
                  Username
                </label>
                <input
                  type="text"
                  value={username}
                  onChange={(e) => setUsername(e.target.value)}
                  className="w-full h-10 bg-surface-container border border-border-base rounded-[8px] px-3 font-mono text-xs sm:text-sm text-foreground focus:outline-none focus:border-primary focus:ring-1 focus:ring-primary transition-all placeholder:text-secondary/50"
                  placeholder="admin"
                  autoComplete="username"
                  autoFocus
                />
              </div>

              <div>
                <label className="micro-label text-secondary block mb-1.5">
                  Password
                </label>
                <input
                  type="password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  className="w-full h-10 bg-surface-container border border-border-base rounded-[8px] px-3 font-mono text-xs sm:text-sm text-foreground focus:outline-none focus:border-primary focus:ring-1 focus:ring-primary transition-all placeholder:text-secondary/50"
                  placeholder="admin"
                  autoComplete="current-password"
                />
              </div>

              <button
                type="submit"
                className="btn-interactive w-full h-10 bg-primary text-on-primary text-xs font-semibold rounded-[8px] border border-primary shadow-sm hover:opacity-95 flex items-center justify-center gap-2 cursor-pointer"
              >
                <LockIcon className="text-[15px]" />
                <span>Sign In to Orchestrator</span>
                <ArrowRightIcon className="text-[14px]" />
              </button>
            </form>
          )}

          <div className="pt-4 border-t border-border-base flex items-center justify-center">
            <Link
              href="/"
              className="inline-flex items-center gap-1.5 text-xs text-secondary hover:text-foreground transition-colors"
            >
              <ArrowLeftIcon className="text-[13px]" />
              <span>Return to Home</span>
            </Link>
          </div>
        </div>
      </main>
    </div>
  );
}

function RoleSelectWithParams() {
  const searchParams = useSearchParams();
  const initialRole =
    searchParams.get("role") === "orchestrator" ? "orchestrator" : "none";
  return <RoleSelectInner key={initialRole} initialRole={initialRole} />;
}

export default function RoleSelectPage() {
  return (
    <Suspense
      fallback={
        <div className="min-h-screen bg-background flex items-center justify-center p-4">
          <div className="ide-chip border-primary/30 text-primary">
            LOADING GATEWAY...
          </div>
        </div>
      }
    >
      <RoleSelectWithParams />
    </Suspense>
  );
}
