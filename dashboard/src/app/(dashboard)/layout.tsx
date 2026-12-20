"use client";

import { useEffect, useSyncExternalStore } from "react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { apiFetch } from "@/lib/api";
import {
  clearAuthSession,
  setStoredRole,
  updateStoredAuthUser,
  useAuthSession,
  useIsClient,
} from "@/lib/auth-role";
import { StudioHeader } from "@/components/studio-header";
import {
  DeployModalProvider,
  useDeployModal,
} from "@/components/deploy-job-modal";
import {
  ArrowLeftIcon,
  CpuIcon,
  DaemonMarkIcon,
  DashboardIcon,
  LogOutIcon,
  MonitorIcon,
  PlusIcon,
  ServerIcon,
  UserIcon,
} from "@/components/icons";

function subscribeDesktopViewport(callback: () => void): () => void {
  if (
    typeof window === "undefined" ||
    typeof window.matchMedia !== "function"
  ) {
    return () => {};
  }
  const mq = window.matchMedia("(min-width: 768px)");
  mq.addEventListener("change", callback);
  return () => mq.removeEventListener("change", callback);
}

function getDesktopViewportSnapshot(): boolean {
  if (
    typeof window === "undefined" ||
    typeof window.matchMedia !== "function"
  ) {
    return false;
  }
  return window.matchMedia("(min-width: 768px)").matches;
}

function DashboardShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const { openDeployModal } = useDeployModal();
  const { token, user, role: storedRole } = useAuthSession();
  const isDesktopViewport = useSyncExternalStore(
    subscribeDesktopViewport,
    getDesktopViewportSnapshot,
    () => false
  );

  const isOrchestratorRoute = pathname?.startsWith("/orchestrator") ?? false;
  const isWorkerRoute = pathname?.startsWith("/worker") ?? false;
  const isProfileRoute = pathname?.startsWith("/profile") ?? false;
  const isNodesRoute = pathname?.startsWith("/orchestrator/nodes") ?? false;
  const isJobsRoute = isOrchestratorRoute && !isNodesRoute;

  const activeRole = isOrchestratorRoute
    ? "orchestrator"
    : isWorkerRoute
      ? "worker"
      : storedRole || user?.default_role || "orchestrator";
  const isOrchestratorMode = activeRole === "orchestrator";

  useEffect(() => {
    if (!token || !user) {
      const target = pathname || "/orchestrator";
      router.replace(`/login?redirect=${encodeURIComponent(target)}`);
      return;
    }

    let cancelled = false;
    const verifySession = async () => {
      try {
        const res = await apiFetch("/api/v1/auth/me");
        if (cancelled) return;
        if (res.status === 401) {
          clearAuthSession();
          router.replace(
            `/login?redirect=${encodeURIComponent(pathname || "/orchestrator")}`
          );
          return;
        }
        if (res.ok) {
          const data = (await res.json()) as { user?: typeof user };
          if (!cancelled && data.user) {
            updateStoredAuthUser(data.user);
          }
        }
      } catch {
        // Keep active session if orchestrator is momentarily restarting
      }
    };

    verifySession();
    return () => {
      cancelled = true;
    };
  }, [token, user, pathname, router]);

  if (!token || !user) {
    return (
      <div className="min-h-screen bg-background flex items-center justify-center p-4">
        <div className="ide-chip border-primary/30 text-primary">
          VERIFYING STUDIO SESSION...
        </div>
      </div>
    );
  }

  const handleSwitchRole = () => {
    if (isOrchestratorMode) {
      setStoredRole("worker");
      router.push("/worker");
    } else {
      setStoredRole("orchestrator");
      router.push("/orchestrator");
    }
  };

  const handleSignOut = () => {
    clearAuthSession();
    router.replace("/login");
  };

  if (!isDesktopViewport) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-background p-6">
        <div className="w-full max-w-sm studio-card shadow-xl p-6 text-center space-y-4">
          <div className="w-12 h-12 rounded-[12px] bg-primary/10 border border-primary/30 text-primary flex items-center justify-center mx-auto">
            <MonitorIcon className="text-[24px]" />
          </div>
          <div className="space-y-1.5">
            <h1 className="text-lg font-bold title-tight text-foreground">
              Desktop Console Required
            </h1>
            <p className="text-xs sm:text-sm text-secondary leading-relaxed">
              Please use a laptop or desktop computer to access the compute
              console.
            </p>
          </div>
          <Link
            href="/"
            className="btn-interactive w-full h-10 rounded-[10px] bg-primary text-on-primary text-xs font-semibold inline-flex items-center justify-center gap-2"
          >
            <ArrowLeftIcon className="text-[14px]" />
            <span>Return to Home</span>
          </Link>
        </div>
      </div>
    );
  }

  return (
    <>
      {/* Desktop Split-Screen Studio Shell (>= 768px) */}
      <div
        className="flex h-screen max-h-screen overflow-hidden bg-background"
        suppressHydrationWarning
      >
        <aside className="w-16 shrink-0 border-r border-border-base bg-surface flex flex-col items-center py-4 gap-3 z-40">
          <Link
            href="/"
            className="w-10 h-10 rounded-[10px] border border-border-base hover:border-primary bg-surface-container text-primary flex items-center justify-center transition-colors"
            title="DaeMon Studio Home"
          >
            <DaemonMarkIcon className="text-[19px]" />
          </Link>

          <div className="w-8 h-[1px] bg-border-base" />

          <nav className="flex flex-col gap-2.5 flex-1">
            {isOrchestratorMode ? (
              <>
                <button
                  type="button"
                  onClick={openDeployModal}
                  className="w-10 h-10 rounded-[10px] border border-primary/40 bg-primary/15 text-primary hover:bg-primary hover:text-on-primary hover:border-primary shadow-sm flex items-center justify-center transition-all cursor-pointer"
                  title="Quick Deploy Workload"
                  aria-label="Quick Deploy Workload"
                >
                  <PlusIcon className="text-[18px]" />
                </button>

                <Link
                  href="/orchestrator"
                  className={`w-10 h-10 rounded-[10px] border flex items-center justify-center transition-all ${
                    isJobsRoute
                      ? "bg-primary text-on-primary border-primary shadow-sm"
                      : "border-transparent text-secondary hover:text-primary hover:border-border-base hover:bg-surface-container"
                  }`}
                  title="Orchestrator Jobs"
                >
                  <DashboardIcon className="text-[18px]" />
                </Link>

                <Link
                  href="/orchestrator/nodes"
                  className={`w-10 h-10 rounded-[10px] border flex items-center justify-center transition-all ${
                    isNodesRoute
                      ? "bg-primary text-on-primary border-primary shadow-sm"
                      : "border-transparent text-secondary hover:text-primary hover:border-border-base hover:bg-surface-container"
                  }`}
                  title="Cluster Nodes Topology"
                >
                  <ServerIcon className="text-[18px]" />
                </Link>
              </>
            ) : (
              <Link
                href="/worker"
                className={`w-10 h-10 rounded-[10px] border flex items-center justify-center transition-opacity ${
                  isWorkerRoute
                    ? "bg-primary text-on-primary border-primary shadow-sm"
                    : "border-transparent text-secondary hover:text-primary hover:border-border-base hover:bg-surface-container"
                }`}
                title="Volunteer Worker Pool"
              >
                <CpuIcon className="text-[18px]" />
              </Link>
            )}

            <div className="w-6 h-[1px] bg-border-base mx-auto my-0.5" />

            <button
              type="button"
              onClick={handleSwitchRole}
              className="w-10 h-10 rounded-[10px] border border-transparent text-secondary hover:text-primary hover:border-border-base hover:bg-surface-container flex items-center justify-center transition-colors cursor-pointer"
              title={
                isOrchestratorMode
                  ? "Switch to Worker Pool View"
                  : "Switch to Orchestrator View"
              }
              aria-label={
                isOrchestratorMode
                  ? "Switch to Worker Pool View"
                  : "Switch to Orchestrator View"
              }
            >
              {isOrchestratorMode ? (
                <CpuIcon className="text-[18px]" />
              ) : (
                <DashboardIcon className="text-[18px]" />
              )}
            </button>

            <Link
              href="/profile"
              className={`w-10 h-10 rounded-[10px] border flex items-center justify-center transition-all ${
                isProfileRoute
                  ? "bg-primary text-on-primary border-primary shadow-sm"
                  : "border-transparent text-secondary hover:text-primary hover:border-border-base hover:bg-surface-container"
              }`}
              title="Profile & Account Settings"
              aria-label="Profile & Account Settings"
            >
              <UserIcon className="text-[18px]" />
            </Link>
          </nav>

          <button
            type="button"
            onClick={handleSignOut}
            className="mt-auto w-10 h-10 rounded-[10px] border border-transparent text-secondary hover:text-error-crimson hover:bg-error-crimson/10 hover:border-error-crimson/30 flex items-center justify-center transition-colors cursor-pointer"
            title="Sign Out"
            aria-label="Sign Out"
          >
            <LogOutIcon className="text-[18px]" />
          </button>
        </aside>

        <div className="flex-1 flex flex-col h-screen min-w-0 overflow-hidden">
          <StudioHeader variant="console" />

          <main className="flex-1 min-h-0 overflow-y-auto p-4 lg:p-6 custom-scrollbar flex flex-col">
            <div className="max-w-[1280px] w-full mx-auto space-y-5 flex-1 flex flex-col min-h-0 min-w-0">
              {children}
            </div>
          </main>

          <footer className="h-7 border-t border-border-base bg-bg-subtle flex items-center justify-between px-4 shrink-0 text-[11px] text-secondary">
            <div className="flex items-center gap-3 min-w-0 truncate">
              <span className="font-mono">Heartbeat: 5s</span>
              <span className="text-border-hover">&bull;</span>
              <span className="truncate">
                {isProfileRoute
                  ? "Account Studio"
                  : isOrchestratorMode
                    ? "Orchestrator Control"
                    : "Worker Donor"}
              </span>
            </div>
            <span className="font-mono shrink-0">DaeMon Studio</span>
          </footer>
        </div>
      </div>
    </>
  );
}

export default function DashboardLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  const isClient = useIsClient();

  if (!isClient) {
    return null;
  }

  return (
    <DeployModalProvider>
      <DashboardShell>{children}</DashboardShell>
    </DeployModalProvider>
  );
}
