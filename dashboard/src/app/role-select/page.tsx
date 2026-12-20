"use client";

import { Suspense } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { apiUrl } from "@/lib/api";
import { setStoredRole, useAuthSession, useIsClient } from "@/lib/auth-role";
import { StudioHeader } from "@/components/studio-header";
import {
  ArrowLeftIcon,
  ArrowRightIcon,
  CpuIcon,
  DaemonMarkIcon,
  DashboardIcon,
  GoogleMarkIcon,
} from "@/components/icons";

function RoleSelectInner({
  intendedRole,
}: {
  intendedRole: "orchestrator" | "worker" | null;
}) {
  const router = useRouter();
  const isClient = useIsClient();
  const { token, user } = useAuthSession();

  const handleOrchestratorSelect = () => {
    if (token && user) {
      setStoredRole("orchestrator");
      router.push("/orchestrator");
    } else {
      router.push("/login?redirect=/orchestrator");
    }
  };

  const handleWorkerConnect = () => {
    if (token && user) {
      setStoredRole("worker");
      router.push("/worker");
    } else {
      router.push("/login?redirect=/worker");
    }
  };

  if (!isClient) {
    return null;
  }

  const isAuthenticated = Boolean(token && user);
  const redirectTarget =
    intendedRole === "worker" ? "/worker" : "/orchestrator";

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
              {isAuthenticated
                ? "Select Workspace Role"
                : "Cluster Access Gateway"}
            </h1>
            <p className="text-xs text-secondary max-w-xs leading-relaxed">
              {isAuthenticated
                ? `Signed in as ${user?.first_name} ${user?.last_name}. Choose whether to enter the Orchestrator Console or join a Worker Pool.`
                : "Sign in or create an account to launch distributed compute jobs or attach worker nodes."}
            </p>
          </div>

          <div className="space-y-3">
            <button
              type="button"
              onClick={handleOrchestratorSelect}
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

          {!isAuthenticated && (
            <div className="space-y-2.5 pt-2 border-t border-border-base">
              <div className="grid grid-cols-2 gap-2.5">
                <Link
                  href={`/login?redirect=${encodeURIComponent(redirectTarget)}`}
                  className="btn-interactive h-9 bg-primary text-on-primary text-xs font-semibold rounded-[8px] flex items-center justify-center gap-1.5"
                >
                  <span>Sign In</span>
                  <ArrowRightIcon className="text-[13px]" />
                </Link>
                <Link
                  href={`/signup?redirect=${encodeURIComponent(redirectTarget)}`}
                  className="h-9 bg-surface-container border border-border-base hover:border-primary/50 text-xs font-medium text-foreground rounded-[8px] flex items-center justify-center transition-colors"
                >
                  Create Account
                </Link>
              </div>

              <button
                type="button"
                onClick={() => {
                  try {
                    if (intendedRole) {
                      window.sessionStorage.setItem(
                        "daemon_oauth_redirect",
                        redirectTarget
                      );
                    } else {
                      window.sessionStorage.removeItem("daemon_oauth_redirect");
                    }
                  } catch {
                    /* ignore sessionStorage restrictions */
                  }
                  const roleQuery = intendedRole
                    ? `?role=${encodeURIComponent(intendedRole)}`
                    : "";
                  window.location.href = apiUrl(
                    `/api/v1/auth/google/login${roleQuery}`
                  );
                }}
                className="w-full h-9 rounded-[8px] border border-border-base bg-surface hover:border-border-hover text-xs font-medium text-foreground flex items-center justify-center gap-2 transition-colors cursor-pointer"
              >
                <GoogleMarkIcon className="text-[15px]" />
                <span>Continue with Google</span>
              </button>
            </div>
          )}

          <div className="pt-3 border-t border-border-base flex items-center justify-between text-xs">
            <Link
              href="/"
              className="inline-flex items-center gap-1.5 text-secondary hover:text-foreground transition-colors"
            >
              <ArrowLeftIcon className="text-[13px]" />
              <span>Return to Home</span>
            </Link>
            {isAuthenticated && (
              <Link
                href="/profile"
                className="text-primary hover:underline font-medium"
              >
                Profile Settings
              </Link>
            )}
          </div>
        </div>
      </main>
    </div>
  );
}

function RoleSelectWithParams() {
  const searchParams = useSearchParams();
  const roleParam = searchParams.get("role");
  const intendedRole =
    roleParam === "orchestrator"
      ? "orchestrator"
      : roleParam === "worker"
        ? "worker"
        : null;
  return <RoleSelectInner intendedRole={intendedRole} />;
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
