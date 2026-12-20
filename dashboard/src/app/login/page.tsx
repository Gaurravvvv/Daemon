"use client";

import { Suspense, useEffect, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { apiFetch, apiUrl } from "@/lib/api";
import {
  type AuthUser,
  PASSWORD_REQUIREMENTS_HINT,
  type StudioRole,
  setAuthSession,
  useAuthSession,
  useIsClient,
  validatePasswordStrength,
} from "@/lib/auth-role";
import { formatApiErrorDetail } from "@/lib/types";
import { StudioHeader } from "@/components/studio-header";
import {
  AlertCircleIcon,
  ArrowLeftIcon,
  ArrowRightIcon,
  CheckIcon,
  DaemonMarkIcon,
  GoogleMarkIcon,
  KeyIcon,
  LockIcon,
  RefreshIcon,
} from "@/components/icons";

function isSafeStudioRedirect(raw: string | null): raw is string {
  return Boolean(
    raw &&
      !raw.startsWith("//") &&
      (raw.startsWith("/orchestrator") ||
        raw.startsWith("/worker") ||
        raw.startsWith("/profile"))
  );
}

function resolveSafeRedirect(
  rawRedirect: string | null,
  fallbackRole: StudioRole
): { path: string; role: StudioRole } {
  if (isSafeStudioRedirect(rawRedirect)) {
    if (rawRedirect.startsWith("/worker")) {
      return { path: rawRedirect, role: "worker" };
    }
    if (rawRedirect.startsWith("/orchestrator")) {
      return { path: rawRedirect, role: "orchestrator" };
    }
    return { path: rawRedirect, role: fallbackRole };
  }
  return {
    path: fallbackRole === "worker" ? "/worker" : "/orchestrator",
    role: fallbackRole,
  };
}

function LoginInner() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const isClient = useIsClient();
  const { token, user } = useAuthSession();

  const redirectParam = searchParams.get("redirect");
  const oauthErrorParam = searchParams.get("error");
  const intendedRole: StudioRole =
    redirectParam?.startsWith("/worker") ? "worker" : "orchestrator";

  const [mode, setMode] = useState<"login" | "forgot_email" | "forgot_otp">(
    "login"
  );
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [resetOtp, setResetOtp] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmNewPassword, setConfirmNewPassword] = useState("");
  const [resendCooldown, setResendCooldown] = useState(0);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(oauthErrorParam);
  const [isSubmitting, setIsSubmitting] = useState(false);

  useEffect(() => {
    if (resendCooldown <= 0) return;
    const timer = setTimeout(() => {
      setResendCooldown((prev) => Math.max(0, prev - 1));
    }, 1000);
    return () => clearTimeout(timer);
  }, [resendCooldown]);

  useEffect(() => {
    if (isClient && token && user) {
      const target = resolveSafeRedirect(
        redirectParam,
        user.default_role === "worker" ? "worker" : "orchestrator"
      );
      router.replace(target.path);
    }
  }, [isClient, token, user, redirectParam, router]);

  const handleEmailLogin = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);

    if (!email.trim() || !password) {
      setError("Please enter both your email address and password.");
      return;
    }

    setIsSubmitting(true);
    try {
      const res = await apiFetch("/api/v1/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          email: email.trim(),
          password,
        }),
      });

      let body: {
        access_token?: string;
        user?: AuthUser;
        detail?: unknown;
      } = {};
      try {
        body = (await res.json()) as {
          access_token?: string;
          user?: AuthUser;
          detail?: unknown;
        };
      } catch {
        body = {};
      }

      if (!res.ok || !body.access_token || !body.user) {
        setError(
          formatApiErrorDetail(body.detail, `Sign in failed (HTTP ${res.status}).`)
        );
        return;
      }

      const preferredRole: StudioRole = redirectParam
        ? intendedRole
        : body.user.default_role === "worker"
          ? "worker"
          : "orchestrator";
      const target = resolveSafeRedirect(redirectParam, preferredRole);

      setAuthSession(body.access_token, body.user, target.role);
      router.push(target.path);
    } catch {
      setError("Unable to reach DaeMon authentication service. Please try again.");
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleGoogleLogin = () => {
    try {
      if (isSafeStudioRedirect(redirectParam)) {
        window.sessionStorage.setItem("daemon_oauth_redirect", redirectParam);
      } else {
        window.sessionStorage.removeItem("daemon_oauth_redirect");
      }
    } catch {
      /* ignore sessionStorage restrictions */
    }
    window.location.href = apiUrl(
      `/api/v1/auth/google/login?role=${encodeURIComponent(intendedRole)}`
    );
  };

  const handleRequestResetOtp = async (e?: React.FormEvent) => {
    if (e) e.preventDefault();
    setError(null);
    setNotice(null);

    if (!email.trim()) {
      setError("Please enter your account email address.");
      return;
    }

    setIsSubmitting(true);
    try {
      const res = await apiFetch("/api/v1/auth/forgot-password", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email: email.trim() }),
      });
      const body = (await res.json().catch(() => ({}))) as {
        message?: string;
        resend_cooldown?: number;
        detail?: unknown;
      };
      if (!res.ok) {
        setError(
          formatApiErrorDetail(
            body.detail,
            `Unable to send reset code (HTTP ${res.status}).`
          )
        );
        return;
      }
      setNotice(
        body.message ||
          "If an account exists for that email, we sent a 6-digit reset code."
      );
      setResendCooldown(body.resend_cooldown ?? 60);
      setMode("forgot_otp");
    } catch {
      setError("Unable to reach DaeMon authentication service.");
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleConfirmResetPassword = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setNotice(null);

    const cleanedOtp = resetOtp.trim();
    if (!/^\d{6}$/.test(cleanedOtp)) {
      setError("Please enter the 6-digit numeric reset code.");
      return;
    }
    const pwIssue = validatePasswordStrength(newPassword);
    if (pwIssue) {
      setError(pwIssue);
      return;
    }
    if (newPassword !== confirmNewPassword) {
      setError("New password and confirmation do not match.");
      return;
    }

    setIsSubmitting(true);
    try {
      const res = await apiFetch("/api/v1/auth/reset-password", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          email: email.trim(),
          otp: cleanedOtp,
          new_password: newPassword,
          confirm_password: confirmNewPassword,
        }),
      });
      const body = (await res.json().catch(() => ({}))) as {
        message?: string;
        detail?: unknown;
      };
      if (!res.ok) {
        setError(
          formatApiErrorDetail(
            body.detail,
            `Password reset failed (HTTP ${res.status}).`
          )
        );
        return;
      }
      setPassword("");
      setResetOtp("");
      setNewPassword("");
      setConfirmNewPassword("");
      setNotice(
        body.message || "Your password has been updated. Sign in below."
      );
      setMode("login");
    } catch {
      setError("Network error while resetting password.");
    } finally {
      setIsSubmitting(false);
    }
  };

  if (!isClient) {
    return null;
  }

  const signupHref = redirectParam
    ? `/signup?redirect=${encodeURIComponent(redirectParam)}`
    : "/signup";

  return (
    <div className="min-h-screen bg-background text-foreground flex flex-col">
      <StudioHeader variant="landing" />

      <main className="flex-1 flex items-center justify-center p-4 sm:p-6">
        <div className="w-full max-w-md studio-card shadow-2xl p-6 sm:p-8 space-y-6">
          <div className="text-center space-y-2">
            <div className="w-11 h-11 rounded-[12px] bg-primary/10 border border-primary/30 text-primary flex items-center justify-center mx-auto">
              {mode === "login" ? (
                <DaemonMarkIcon className="text-[22px]" />
              ) : (
                <KeyIcon className="text-[20px]" />
              )}
            </div>
            <h1 className="text-xl sm:text-2xl font-bold title-tight text-foreground">
              {mode === "login"
                ? "Sign in to DaeMon Studio"
                : mode === "forgot_email"
                  ? "Reset your password"
                  : "Enter reset code & password"}
            </h1>
            <p className="text-xs text-secondary leading-relaxed">
              {mode === "login"
                ? "One account unlocks both Orchestrator and Worker consoles. You can switch roles anytime after signing in."
                : mode === "forgot_email"
                  ? "Enter your registered email to receive a 6-digit reset OTP. Google-only accounts can also use this to set a local password."
                  : "Enter the 6-digit verification code from your email and choose a new password."}
            </p>
          </div>

          {notice && (
            <div className="p-3 rounded-[10px] border border-success-emerald/35 bg-success-emerald/10 text-xs text-success-emerald flex items-start gap-2">
              <CheckIcon className="text-[15px] shrink-0 mt-0.5" />
              <span>{notice}</span>
            </div>
          )}

          {error && (
            <div className="p-3 rounded-[10px] border border-error-crimson/35 bg-error-crimson/10 text-xs font-mono text-error-crimson flex items-start gap-2">
              <AlertCircleIcon className="text-[15px] shrink-0 mt-0.5" />
              <span>{error}</span>
            </div>
          )}

          {mode === "login" ? (
            <>
              {/* Google OAuth Button */}
              <button
                type="button"
                onClick={handleGoogleLogin}
                className="btn-interactive w-full h-11 rounded-[10px] border border-border-base hover:border-border-hover bg-surface-container hover:bg-surface-container-highest text-foreground text-xs sm:text-sm font-semibold inline-flex items-center justify-center gap-2.5 transition-colors cursor-pointer"
              >
                <GoogleMarkIcon className="text-[18px]" />
                <span>Continue with Google</span>
              </button>

              <div className="relative flex items-center py-0.5">
                <div className="flex-grow border-t border-border-base" />
                <span className="px-3 text-[11px] font-mono uppercase tracking-wider text-secondary">
                  or sign in with email
                </span>
                <div className="flex-grow border-t border-border-base" />
              </div>

              {/* Email + Password JWT Sign In */}
              <form onSubmit={handleEmailLogin} className="space-y-4">
                <div className="space-y-1.5">
                  <label
                    htmlFor="login-email"
                    className="block micro-label text-secondary"
                  >
                    Email Address
                  </label>
                  <input
                    id="login-email"
                    type="email"
                    required
                    autoComplete="email"
                    value={email}
                    onChange={(e) => {
                      setEmail(e.target.value);
                      if (error) setError(null);
                    }}
                    placeholder="you@example.com"
                    className="w-full h-10 bg-surface border border-border-base px-3 text-sm font-sans text-foreground rounded-[8px] focus:outline-none focus:border-primary focus:ring-1 focus:ring-primary transition-all placeholder:text-secondary/50"
                  />
                </div>

                <div className="space-y-1.5">
                  <div className="flex items-center justify-between gap-2">
                    <label
                      htmlFor="login-password"
                      className="block micro-label text-secondary"
                    >
                      Password
                    </label>
                    <button
                      type="button"
                      onClick={() => {
                        setError(null);
                        setNotice(null);
                        setMode("forgot_email");
                      }}
                      className="text-[11px] font-medium text-primary hover:underline cursor-pointer"
                    >
                      Forgot password?
                    </button>
                  </div>
                  <div className="relative">
                    <LockIcon className="absolute left-3 top-1/2 -translate-y-1/2 text-[14px] text-secondary pointer-events-none" />
                    <input
                      id="login-password"
                      type="password"
                      required
                      autoComplete="current-password"
                      value={password}
                      onChange={(e) => {
                        setPassword(e.target.value);
                        if (error) setError(null);
                      }}
                      placeholder="Enter your password"
                      className="w-full h-10 bg-surface border border-border-base pl-9 pr-3 text-sm font-sans text-foreground rounded-[8px] focus:outline-none focus:border-primary focus:ring-1 focus:ring-primary transition-all placeholder:text-secondary/50"
                    />
                  </div>
                </div>

                <button
                  type="submit"
                  disabled={isSubmitting}
                  className="btn-interactive w-full h-11 rounded-[10px] bg-primary text-on-primary text-xs sm:text-sm font-semibold inline-flex items-center justify-center gap-2 shadow-sm disabled:opacity-50 cursor-pointer"
                >
                  {isSubmitting ? (
                    <>
                      <RefreshIcon className="text-[15px] animate-spin" />
                      <span>Signing in...</span>
                    </>
                  ) : (
                    <>
                      <span>Sign In</span>
                      <ArrowRightIcon className="text-[15px]" />
                    </>
                  )}
                </button>
              </form>
            </>
          ) : mode === "forgot_email" ? (
            <form onSubmit={handleRequestResetOtp} className="space-y-4">
              <div className="space-y-1.5">
                <label
                  htmlFor="forgot-email"
                  className="block micro-label text-secondary"
                >
                  Account Email Address
                </label>
                <input
                  id="forgot-email"
                  type="email"
                  required
                  autoFocus
                  autoComplete="email"
                  value={email}
                  onChange={(e) => {
                    setEmail(e.target.value);
                    if (error) setError(null);
                  }}
                  placeholder="you@example.com"
                  className="w-full h-10 bg-surface border border-border-base px-3 text-sm font-sans text-foreground rounded-[8px] focus:outline-none focus:border-primary focus:ring-1 focus:ring-primary transition-all placeholder:text-secondary/50"
                />
              </div>

              <button
                type="submit"
                disabled={isSubmitting}
                className="btn-interactive w-full h-11 rounded-[10px] bg-primary text-on-primary text-xs sm:text-sm font-semibold inline-flex items-center justify-center gap-2 shadow-sm disabled:opacity-50 cursor-pointer"
              >
                {isSubmitting ? (
                  <>
                    <RefreshIcon className="text-[15px] animate-spin" />
                    <span>Sending Reset Code...</span>
                  </>
                ) : (
                  <>
                    <span>Send 6-Digit Reset Code</span>
                    <ArrowRightIcon className="text-[15px]" />
                  </>
                )}
              </button>

              <button
                type="button"
                onClick={() => {
                  setError(null);
                  setNotice(null);
                  setMode("login");
                }}
                className="w-full text-xs text-secondary hover:text-foreground inline-flex items-center justify-center gap-1.5 pt-1 cursor-pointer"
              >
                <ArrowLeftIcon className="text-[13px]" />
                <span>Back to Sign In</span>
              </button>
            </form>
          ) : (
            <form onSubmit={handleConfirmResetPassword} className="space-y-4">
              <div>
                <label
                  htmlFor="reset-otp-input"
                  className="block micro-label text-secondary mb-1.5 text-center"
                >
                  6-Digit Reset Code
                </label>
                <input
                  id="reset-otp-input"
                  type="text"
                  inputMode="numeric"
                  maxLength={6}
                  autoFocus
                  required
                  value={resetOtp}
                  onChange={(e) => {
                    setResetOtp(e.target.value.replace(/\D/g, "").slice(0, 6));
                    if (error) setError(null);
                  }}
                  placeholder="000000"
                  className="w-full h-12 bg-surface border border-primary/50 px-3 text-center text-xl font-mono font-bold tracking-[0.45em] text-primary rounded-[10px] focus:outline-none focus:border-primary focus:ring-1 focus:ring-primary tabular-nums"
                />
              </div>

              <div className="space-y-1.5">
                <label
                  htmlFor="reset-new-password"
                  className="block micro-label text-secondary"
                >
                  New Password (min 8 chars)
                </label>
                <input
                  id="reset-new-password"
                  type="password"
                  minLength={8}
                  required
                  autoComplete="new-password"
                  value={newPassword}
                  onChange={(e) => {
                    setNewPassword(e.target.value);
                    if (error) setError(null);
                  }}
                  placeholder="Enter new password"
                  className="w-full h-10 bg-surface border border-border-base px-3 text-sm font-sans text-foreground rounded-[8px] focus:outline-none focus:border-primary focus:ring-1 focus:ring-primary"
                />
                <p className="text-[11px] text-secondary leading-snug">
                  {PASSWORD_REQUIREMENTS_HINT}
                </p>
              </div>

              <div className="space-y-1.5">
                <label
                  htmlFor="reset-confirm-password"
                  className="block micro-label text-secondary"
                >
                  Confirm New Password
                </label>
                <input
                  id="reset-confirm-password"
                  type="password"
                  minLength={8}
                  required
                  autoComplete="new-password"
                  value={confirmNewPassword}
                  onChange={(e) => {
                    setConfirmNewPassword(e.target.value);
                    if (error) setError(null);
                  }}
                  placeholder="Confirm new password"
                  className="w-full h-10 bg-surface border border-border-base px-3 text-sm font-sans text-foreground rounded-[8px] focus:outline-none focus:border-primary focus:ring-1 focus:ring-primary"
                />
              </div>

              <button
                type="submit"
                disabled={isSubmitting || resetOtp.length !== 6}
                className="btn-interactive w-full h-11 rounded-[10px] bg-primary text-on-primary text-xs sm:text-sm font-semibold inline-flex items-center justify-center gap-2 shadow-sm disabled:opacity-50 cursor-pointer"
              >
                {isSubmitting ? (
                  <>
                    <RefreshIcon className="text-[15px] animate-spin" />
                    <span>Updating password...</span>
                  </>
                ) : (
                  <>
                    <CheckIcon className="text-[15px]" />
                    <span>Update Password</span>
                  </>
                )}
              </button>

              <div className="flex items-center justify-between gap-2 text-xs pt-1">
                <button
                  type="button"
                  onClick={() => {
                    setError(null);
                    setNotice(null);
                    setMode("login");
                  }}
                  className="text-secondary hover:text-foreground inline-flex items-center gap-1 cursor-pointer"
                >
                  <ArrowLeftIcon className="text-[13px]" />
                  <span>Back to Sign In</span>
                </button>

                <button
                  type="button"
                  disabled={resendCooldown > 0 || isSubmitting}
                  onClick={() => void handleRequestResetOtp()}
                  className="font-mono text-primary disabled:text-secondary/60 hover:underline disabled:no-underline cursor-pointer disabled:cursor-not-allowed tabular-nums"
                >
                  {resendCooldown > 0
                    ? `Resend in ${resendCooldown}s`
                    : "Resend Code"}
                </button>
              </div>
            </form>
          )}

          <div className="pt-4 border-t border-border-base text-center space-y-2.5">
            <p className="text-xs text-secondary">
              Don&apos;t have an account?{" "}
              <Link
                href={signupHref}
                className="font-semibold text-primary hover:underline"
              >
                Sign up
              </Link>
            </p>
            <Link
              href="/"
              className="inline-flex items-center gap-1.5 text-xs text-secondary hover:text-foreground transition-colors"
            >
              <ArrowLeftIcon className="text-[13px]" />
              <span>Back to Studio Home</span>
            </Link>
          </div>
        </div>
      </main>
    </div>
  );
}

export default function LoginPage() {
  return (
    <Suspense
      fallback={
        <div className="min-h-screen bg-background flex items-center justify-center font-mono text-xs text-secondary">
          Loading sign in...
        </div>
      }
    >
      <LoginInner />
    </Suspense>
  );
}
