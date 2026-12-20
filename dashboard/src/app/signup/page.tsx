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

function SignupInner() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const isClient = useIsClient();
  const { token, user } = useAuthSession();

  const redirectParam = searchParams.get("redirect");
  const initialRole: StudioRole =
    redirectParam?.startsWith("/worker") ? "worker" : "orchestrator";

  const [step, setStep] = useState<"form" | "otp">("form");
  const [firstName, setFirstName] = useState("");
  const [lastName, setLastName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [defaultRole, setDefaultRole] = useState<StudioRole>(initialRole);

  const [maskedEmail, setMaskedEmail] = useState("");
  const [otpCode, setOtpCode] = useState("");
  const [resendCooldown, setResendCooldown] = useState(0);
  const [deliveryNotice, setDeliveryNotice] = useState<string | null>(null);

  const [error, setError] = useState<string | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);

  useEffect(() => {
    if (isClient && token && user) {
      const dest = isSafeStudioRedirect(redirectParam)
        ? redirectParam
        : user.default_role === "worker"
          ? "/worker"
          : "/orchestrator";
      router.replace(dest);
    }
  }, [isClient, token, user, redirectParam, router]);

  useEffect(() => {
    if (resendCooldown <= 0) return;
    const timer = setTimeout(() => {
      setResendCooldown((prev) => Math.max(0, prev - 1));
    }, 1000);
    return () => clearTimeout(timer);
  }, [resendCooldown]);

  const handleSignupSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);

    if (!firstName.trim() || !lastName.trim()) {
      setError("Please enter both your first and last name.");
      return;
    }
    if (!email.trim()) {
      setError("Please enter a valid email address.");
      return;
    }
    const pwIssue = validatePasswordStrength(password);
    if (pwIssue) {
      setError(pwIssue);
      return;
    }
    if (password !== confirmPassword) {
      setError("Password and Confirm Password do not match.");
      return;
    }

    setIsSubmitting(true);
    try {
      const res = await apiFetch("/api/v1/auth/signup", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          first_name: firstName.trim(),
          last_name: lastName.trim(),
          email: email.trim(),
          password,
          confirm_password: confirmPassword,
          default_role: defaultRole,
        }),
      });

      let body: {
        masked_email?: string;
        resend_cooldown?: number;
        delivery?: string;
        detail?: unknown;
      } = {};
      try {
        body = (await res.json()) as {
          masked_email?: string;
          resend_cooldown?: number;
          delivery?: string;
          detail?: unknown;
        };
      } catch {
        body = {};
      }

      if (!res.ok) {
        setError(
          formatApiErrorDetail(body.detail, `Signup failed (HTTP ${res.status}).`)
        );
        return;
      }

      setMaskedEmail(body.masked_email || email.trim());
      setResendCooldown(body.resend_cooldown ?? 60);
      setDeliveryNotice(
        body.delivery === "dev_console"
          ? "SMTP is unconfigured locally — check the Orchestrator backend terminal for your 6-digit OTP."
          : `We sent a 6-digit verification code to ${body.masked_email || email.trim()}.`
      );
      setStep("otp");
    } catch {
      setError("Unable to reach DaeMon authentication service. Please try again.");
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleVerifyOtp = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);

    const cleanedOtp = otpCode.trim();
    if (!/^\d{6}$/.test(cleanedOtp)) {
      setError("Please enter the 6-digit numeric verification code.");
      return;
    }

    setIsSubmitting(true);
    try {
      const res = await apiFetch("/api/v1/auth/verify-otp", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          email: email.trim(),
          otp: cleanedOtp,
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
          formatApiErrorDetail(
            body.detail,
            `Verification failed (HTTP ${res.status}).`
          )
        );
        return;
      }

      const targetRole: StudioRole = redirectParam?.startsWith("/worker")
        ? "worker"
        : redirectParam?.startsWith("/orchestrator")
          ? "orchestrator"
          : defaultRole;
      setAuthSession(body.access_token, body.user, targetRole);
      router.push(
        isSafeStudioRedirect(redirectParam)
          ? redirectParam
          : targetRole === "worker"
            ? "/worker"
            : "/orchestrator"
      );
    } catch {
      setError("Network error while verifying OTP code.");
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleResendOtp = async () => {
    if (resendCooldown > 0 || isSubmitting) return;
    setError(null);
    setIsSubmitting(true);
    try {
      const res = await apiFetch("/api/v1/auth/resend-otp", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email: email.trim() }),
      });

      let body: { resend_cooldown?: number; delivery?: string; detail?: unknown } =
        {};
      try {
        body = (await res.json()) as {
          resend_cooldown?: number;
          delivery?: string;
          detail?: unknown;
        };
      } catch {
        body = {};
      }

      if (!res.ok) {
        setError(
          formatApiErrorDetail(body.detail, `Resend failed (HTTP ${res.status}).`)
        );
        return;
      }

      setResendCooldown(body.resend_cooldown ?? 60);
      setDeliveryNotice(
        body.delivery === "dev_console"
          ? "Fresh OTP logged in Orchestrator terminal."
          : `Sent a fresh 6-digit verification code to ${maskedEmail}.`
      );
    } catch {
      setError("Failed to resend verification code.");
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleGoogleSignup = () => {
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
      `/api/v1/auth/google/login?role=${encodeURIComponent(defaultRole)}`
    );
  };

  if (!isClient) {
    return null;
  }

  const loginHref = redirectParam
    ? `/login?redirect=${encodeURIComponent(redirectParam)}`
    : "/login";

  return (
    <div className="min-h-screen bg-background text-foreground flex flex-col">
      <StudioHeader variant="landing" />

      <main className="flex-1 flex items-center justify-center p-4 sm:p-6">
        <div className="w-full max-w-md studio-card shadow-2xl p-6 sm:p-8 space-y-5">
          <div className="text-center space-y-2">
            <div className="w-11 h-11 rounded-[12px] bg-primary/10 border border-primary/30 text-primary flex items-center justify-center mx-auto">
              {step === "otp" ? (
                <KeyIcon className="text-[20px]" />
              ) : (
                <DaemonMarkIcon className="text-[22px]" />
              )}
            </div>
            <h1 className="text-xl sm:text-2xl font-bold title-tight text-foreground">
              {step === "otp"
                ? "Verify your email address"
                : "Create your DaeMon account"}
            </h1>
            <p className="text-xs text-secondary leading-relaxed">
              {step === "otp"
                ? deliveryNotice
                : "Sign up with Google instantly (no password needed) or register with email OTP verification."}
            </p>
          </div>

          {error && (
            <div className="p-3 rounded-[10px] border border-error-crimson/35 bg-error-crimson/10 text-xs font-mono text-error-crimson flex items-start gap-2">
              <AlertCircleIcon className="text-[15px] shrink-0 mt-0.5" />
              <span>{error}</span>
            </div>
          )}

          {step === "form" ? (
            <>
              <button
                type="button"
                onClick={handleGoogleSignup}
                className="btn-interactive w-full h-11 rounded-[10px] border border-border-base hover:border-border-hover bg-surface-container hover:bg-surface-container-highest text-foreground text-xs sm:text-sm font-semibold inline-flex items-center justify-center gap-2.5 transition-colors cursor-pointer"
              >
                <GoogleMarkIcon className="text-[18px]" />
                <span>Continue with Google</span>
              </button>

              <div className="relative flex items-center py-0.5">
                <div className="flex-grow border-t border-border-base" />
                <span className="px-3 text-[11px] font-mono uppercase tracking-wider text-secondary">
                  or sign up with email
                </span>
                <div className="flex-grow border-t border-border-base" />
              </div>

              <form onSubmit={handleSignupSubmit} className="space-y-3.5">
                <div className="grid grid-cols-2 gap-3">
                  <div>
                    <label
                      htmlFor="signup-first-name"
                      className="block micro-label text-secondary mb-1"
                    >
                      First Name
                    </label>
                    <input
                      id="signup-first-name"
                      type="text"
                      required
                      autoComplete="given-name"
                      value={firstName}
                      onChange={(e) => setFirstName(e.target.value)}
                      placeholder="Gaurav"
                      className="w-full h-10 bg-surface border border-border-base px-3 text-sm font-sans text-foreground rounded-[8px] focus:outline-none focus:border-primary focus:ring-1 focus:ring-primary placeholder:text-secondary/50"
                    />
                  </div>
                  <div>
                    <label
                      htmlFor="signup-last-name"
                      className="block micro-label text-secondary mb-1"
                    >
                      Last Name
                    </label>
                    <input
                      id="signup-last-name"
                      type="text"
                      required
                      autoComplete="family-name"
                      value={lastName}
                      onChange={(e) => setLastName(e.target.value)}
                      placeholder="Vibhandik"
                      className="w-full h-10 bg-surface border border-border-base px-3 text-sm font-sans text-foreground rounded-[8px] focus:outline-none focus:border-primary focus:ring-1 focus:ring-primary placeholder:text-secondary/50"
                    />
                  </div>
                </div>

                <div>
                  <label
                    htmlFor="signup-email"
                    className="block micro-label text-secondary mb-1"
                  >
                    Email Address
                  </label>
                  <input
                    id="signup-email"
                    type="email"
                    required
                    autoComplete="email"
                    value={email}
                    onChange={(e) => setEmail(e.target.value)}
                    placeholder="you@example.com"
                    className="w-full h-10 bg-surface border border-border-base px-3 text-sm font-sans text-foreground rounded-[8px] focus:outline-none focus:border-primary focus:ring-1 focus:ring-primary placeholder:text-secondary/50"
                  />
                </div>

                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                  <div>
                    <label
                      htmlFor="signup-password"
                      className="block micro-label text-secondary mb-1"
                    >
                      Password
                    </label>
                    <div className="relative">
                      <LockIcon className="absolute left-3 top-1/2 -translate-y-1/2 text-[14px] text-secondary pointer-events-none" />
                      <input
                        id="signup-password"
                        type="password"
                        required
                        minLength={8}
                        autoComplete="new-password"
                        value={password}
                        onChange={(e) => setPassword(e.target.value)}
                        placeholder="Min 8 characters"
                        className="w-full h-10 bg-surface border border-border-base pl-9 pr-3 text-sm font-sans text-foreground rounded-[8px] focus:outline-none focus:border-primary focus:ring-1 focus:ring-primary placeholder:text-secondary/50"
                      />
                    </div>
                  </div>
                  <div>
                    <label
                      htmlFor="signup-confirm-password"
                      className="block micro-label text-secondary mb-1"
                    >
                      Confirm Password
                    </label>
                    <div className="relative">
                      <LockIcon className="absolute left-3 top-1/2 -translate-y-1/2 text-[14px] text-secondary pointer-events-none" />
                      <input
                        id="signup-confirm-password"
                        type="password"
                        required
                        minLength={8}
                        autoComplete="new-password"
                        value={confirmPassword}
                        onChange={(e) => setConfirmPassword(e.target.value)}
                        placeholder="Confirm password"
                        className="w-full h-10 bg-surface border border-border-base pl-9 pr-3 text-sm font-sans text-foreground rounded-[8px] focus:outline-none focus:border-primary focus:ring-1 focus:ring-primary placeholder:text-secondary/50"
                      />
                    </div>
                  </div>
                </div>

                <p className="text-[11px] text-secondary leading-snug">
                  {PASSWORD_REQUIREMENTS_HINT}
                </p>

                <div>
                  <span className="block micro-label text-secondary mb-1">
                    Default Starting Workspace (Switchable Anytime)
                  </span>
                  <div className="grid grid-cols-2 gap-2 bg-surface-container p-1 rounded-[9px] border border-border-base">
                    <button
                      type="button"
                      onClick={() => setDefaultRole("orchestrator")}
                      className={`h-8 rounded-[6px] text-xs font-medium transition-all cursor-pointer ${
                        defaultRole === "orchestrator"
                          ? "bg-primary text-on-primary font-semibold shadow-xs"
                          : "text-secondary hover:text-foreground"
                      }`}
                    >
                      Orchestrator
                    </button>
                    <button
                      type="button"
                      onClick={() => setDefaultRole("worker")}
                      className={`h-8 rounded-[6px] text-xs font-medium transition-all cursor-pointer ${
                        defaultRole === "worker"
                          ? "bg-primary text-on-primary font-semibold shadow-xs"
                          : "text-secondary hover:text-foreground"
                      }`}
                    >
                      Worker Node
                    </button>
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
                      <span>Sending verification code...</span>
                    </>
                  ) : (
                    <>
                      <span>Continue &amp; Send Email OTP</span>
                      <ArrowRightIcon className="text-[15px]" />
                    </>
                  )}
                </button>
              </form>
            </>
          ) : (
            <form onSubmit={handleVerifyOtp} className="space-y-4">
              <div>
                <label
                  htmlFor="signup-otp-input"
                  className="block micro-label text-secondary mb-1.5 text-center"
                >
                  Enter 6-Digit Verification OTP
                </label>
                <input
                  id="signup-otp-input"
                  type="text"
                  inputMode="numeric"
                  maxLength={6}
                  autoFocus
                  required
                  value={otpCode}
                  onChange={(e) => {
                    setOtpCode(e.target.value.replace(/\D/g, "").slice(0, 6));
                    if (error) setError(null);
                  }}
                  placeholder="000000"
                  className="w-full h-12 bg-surface border border-primary/50 px-3 text-center text-xl font-mono font-bold tracking-[0.45em] text-primary rounded-[10px] focus:outline-none focus:border-primary focus:ring-1 focus:ring-primary tabular-nums"
                />
              </div>

              <button
                type="submit"
                disabled={isSubmitting || otpCode.length !== 6}
                className="btn-interactive w-full h-11 rounded-[10px] bg-primary text-on-primary text-xs sm:text-sm font-semibold inline-flex items-center justify-center gap-2 shadow-sm disabled:opacity-50 cursor-pointer"
              >
                {isSubmitting ? (
                  <>
                    <RefreshIcon className="text-[15px] animate-spin" />
                    <span>Verifying...</span>
                  </>
                ) : (
                  <>
                    <CheckIcon className="text-[15px]" />
                    <span>Verify &amp; Create Account</span>
                  </>
                )}
              </button>

              <div className="flex items-center justify-between gap-2 text-xs pt-1">
                <button
                  type="button"
                  onClick={() => {
                    setStep("form");
                    setOtpCode("");
                    setError(null);
                  }}
                  className="text-secondary hover:text-foreground inline-flex items-center gap-1 cursor-pointer"
                >
                  <ArrowLeftIcon className="text-[13px]" />
                  <span>Edit details</span>
                </button>

                <button
                  type="button"
                  disabled={resendCooldown > 0 || isSubmitting}
                  onClick={handleResendOtp}
                  className="font-mono text-primary disabled:text-secondary/60 hover:underline disabled:no-underline cursor-pointer disabled:cursor-not-allowed tabular-nums"
                >
                  {resendCooldown > 0
                    ? `Resend in ${resendCooldown}s`
                    : "Resend Code"}
                </button>
              </div>
            </form>
          )}

          <div className="pt-4 border-t border-border-base text-center">
            <p className="text-xs text-secondary">
              Already have an account?{" "}
              <Link
                href={loginHref}
                className="font-semibold text-primary hover:underline"
              >
                Sign in
              </Link>
            </p>
          </div>
        </div>
      </main>
    </div>
  );
}

export default function SignupPage() {
  return (
    <Suspense
      fallback={
        <div className="min-h-screen bg-background flex items-center justify-center font-mono text-xs text-secondary">
          Loading sign up...
        </div>
      }
    >
      <SignupInner />
    </Suspense>
  );
}
