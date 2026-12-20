"use client";

import { Suspense, useEffect, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { apiFetch } from "@/lib/api";
import {
  type AuthUser,
  type StudioRole,
  setAuthSession,
} from "@/lib/auth-role";
import { formatApiErrorDetail } from "@/lib/types";
import {
  AlertCircleIcon,
  ArrowLeftIcon,
  DaemonMarkIcon,
  RefreshIcon,
} from "@/components/icons";

function GoogleCallbackInner() {
  const router = useRouter();
  const searchParams = useSearchParams();

  const code = searchParams.get("code");
  const roleParam = searchParams.get("role");
  const errorParam = searchParams.get("error");

  const [errorMessage, setErrorMessage] = useState<string | null>(errorParam);

  useEffect(() => {
    if (errorParam || !code) return;
    let cancelled = false;

    const exchangeCode = async () => {
      try {
        const res = await apiFetch("/api/v1/auth/google/exchange", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ code }),
        });

        let body: {
          access_token?: string;
          user?: AuthUser;
          role?: string;
          detail?: unknown;
        } = {};
        try {
          body = (await res.json()) as {
            access_token?: string;
            user?: AuthUser;
            role?: string;
            detail?: unknown;
          };
        } catch {
          body = {};
        }

        if (cancelled) return;
        if (!res.ok || !body.access_token || !body.user) {
          setErrorMessage(
            formatApiErrorDetail(
              body.detail,
              "Unable to complete Google sign-in."
            )
          );
          return;
        }

        let savedRedirect: string | null = null;
        try {
          savedRedirect = window.sessionStorage.getItem("daemon_oauth_redirect");
          window.sessionStorage.removeItem("daemon_oauth_redirect");
        } catch {
          savedRedirect = null;
        }

        const isSafeRedirect = Boolean(
          savedRedirect &&
            !savedRedirect.startsWith("//") &&
            (savedRedirect.startsWith("/orchestrator") ||
              savedRedirect.startsWith("/worker") ||
              savedRedirect.startsWith("/profile"))
        );

        let resolvedRole: StudioRole =
          roleParam === "worker" || body.role === "worker"
            ? "worker"
            : "orchestrator";
        if (isSafeRedirect && savedRedirect?.startsWith("/worker")) {
          resolvedRole = "worker";
        } else if (isSafeRedirect && savedRedirect?.startsWith("/orchestrator")) {
          resolvedRole = "orchestrator";
        }

        setAuthSession(body.access_token, body.user, resolvedRole);
        router.replace(
          isSafeRedirect && savedRedirect
            ? savedRedirect
            : resolvedRole === "worker"
              ? "/worker"
              : "/orchestrator"
        );
      } catch {
        if (!cancelled) {
          setErrorMessage("Network error completing Google sign-in.");
        }
      }
    };

    exchangeCode();
    return () => {
      cancelled = true;
    };
  }, [code, errorParam, roleParam, router]);

  const effectiveError =
    errorMessage || (!code ? "Missing OAuth exchange code." : null);

  return (
    <div className="min-h-screen bg-background text-foreground flex items-center justify-center p-4">
      <div className="w-full max-w-md studio-card shadow-2xl p-6 sm:p-8 text-center space-y-4">
        <div className="w-12 h-12 rounded-[12px] bg-primary/10 border border-primary/30 text-primary flex items-center justify-center mx-auto">
          {effectiveError ? (
            <AlertCircleIcon className="text-[24px] text-error-crimson" />
          ) : (
            <DaemonMarkIcon className="text-[24px]" />
          )}
        </div>

        {effectiveError ? (
          <>
            <h1 className="text-lg font-bold text-foreground">
              Google Sign-In Failed
            </h1>
            <p className="text-xs font-mono text-error-crimson bg-error-crimson/10 border border-error-crimson/30 rounded-[8px] p-3">
              {effectiveError}
            </p>
            <Link
              href="/login"
              className="btn-interactive w-full h-10 rounded-[10px] bg-primary text-on-primary text-xs font-semibold inline-flex items-center justify-center gap-2"
            >
              <ArrowLeftIcon className="text-[14px]" />
              <span>Return to Sign In</span>
            </Link>
          </>
        ) : (
          <>
            <h1 className="text-lg font-bold text-foreground">
              Completing Google Sign-In...
            </h1>
            <p className="text-xs text-secondary inline-flex items-center gap-2 justify-center">
              <RefreshIcon className="text-[14px] text-primary animate-spin" />
              <span>Issuing your DaeMon Studio session token</span>
            </p>
          </>
        )}
      </div>
    </div>
  );
}

export default function GoogleCallbackPage() {
  return (
    <Suspense
      fallback={
        <div className="min-h-screen bg-background flex items-center justify-center font-mono text-xs text-secondary">
          Completing authentication...
        </div>
      }
    >
      <GoogleCallbackInner />
    </Suspense>
  );
}
