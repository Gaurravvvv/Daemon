"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { apiFetch } from "@/lib/api";
import {
  PASSWORD_REQUIREMENTS_HINT,
  clearAuthSession,
  setStoredRole,
  type StudioRole,
  updateStoredAuthUser,
  useAuthSession,
  validatePasswordStrength,
} from "@/lib/auth-role";
import { formatApiErrorDetail } from "@/lib/types";
import {
  AlertCircleIcon,
  ArrowRightIcon,
  CheckIcon,
  CpuIcon,
  DashboardIcon,
  GoogleMarkIcon,
  KeyIcon,
  LayersIcon,
  LockIcon,
  LogOutIcon,
  ShieldCheckIcon,
  UserIcon,
} from "@/components/icons";

export default function ProfilePage() {
  const router = useRouter();
  const { user, role } = useAuthSession();

  const [firstName, setFirstName] = useState(user?.first_name ?? "");
  const [lastName, setLastName] = useState(user?.last_name ?? "");
  const [defaultRole, setDefaultRole] = useState<StudioRole>(
    user?.default_role ?? "orchestrator"
  );
  const [defaultPoolId, setDefaultPoolId] = useState(
    user?.default_pool_id ?? "public_pool"
  );
  const [jobsCreated, setJobsCreated] = useState<number>(0);

  const [profileSaving, setProfileSaving] = useState(false);
  const [profileMessage, setProfileMessage] = useState<string | null>(null);
  const [profileError, setProfileError] = useState<string | null>(null);

  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [passwordSaving, setPasswordSaving] = useState(false);
  const [passwordMessage, setPasswordMessage] = useState<string | null>(null);
  const [passwordError, setPasswordError] = useState<string | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();

    const loadProfile = async () => {
      try {
        const res = await apiFetch("/api/v1/auth/me", {
          signal: controller.signal,
        });
        if (cancelled) return;
        if (!res.ok) {
          let detail: unknown = null;
          try {
            const errBody = (await res.json()) as { detail?: unknown };
            detail = errBody?.detail;
          } catch {
            detail = null;
          }
          setLoadError(
            formatApiErrorDetail(
              detail,
              `Failed to refresh account profile (HTTP ${res.status}).`
            )
          );
          return;
        }
        const data = (await res.json()) as {
          user?: typeof user;
          jobs_created?: number;
        };
        if (cancelled || !data.user) return;
        setLoadError(null);
        updateStoredAuthUser(data.user);
        setFirstName(data.user.first_name);
        setLastName(data.user.last_name);
        setDefaultRole(data.user.default_role);
        setDefaultPoolId(data.user.default_pool_id);
        setJobsCreated(
          typeof data.jobs_created === "number" ? data.jobs_created : 0
        );
      } catch (err) {
        if (!cancelled && !(err instanceof DOMException && err.name === "AbortError")) {
          setLoadError("Unable to reach orchestrator API to refresh account profile.");
        }
      }
    };

    loadProfile();
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, []);

  if (!user) {
    return null;
  }

  const activeRole = role || user.default_role || "orchestrator";
  const initials =
    `${user.first_name?.[0] || ""}${user.last_name?.[0] || ""}`.toUpperCase() ||
    "U";

  const handleSaveProfile = async (e: React.FormEvent) => {
    e.preventDefault();
    setProfileMessage(null);
    setProfileError(null);

    if (!firstName.trim() || !lastName.trim() || !defaultPoolId.trim()) {
      setProfileError("First name, last name, and default pool ID are required.");
      return;
    }

    setProfileSaving(true);
    try {
      const res = await apiFetch("/api/v1/auth/profile", {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          first_name: firstName.trim(),
          last_name: lastName.trim(),
          default_role: defaultRole,
          default_pool_id: defaultPoolId.trim(),
        }),
      });
      const data = (await res.json().catch(() => ({}))) as {
        user?: typeof user;
        access_token?: string;
        detail?: unknown;
      };
      if (!res.ok) {
        setProfileError(
          formatApiErrorDetail(data.detail, "Unable to update profile.")
        );
        return;
      }
      if (data.user) {
        updateStoredAuthUser(data.user, data.access_token);
      }
      setProfileMessage("Profile preferences saved.");
    } catch {
      setProfileError("Network error while saving profile preferences.");
    } finally {
      setProfileSaving(false);
    }
  };

  const handleSavePassword = async (e: React.FormEvent) => {
    e.preventDefault();
    setPasswordMessage(null);
    setPasswordError(null);

    if (user.has_password && !currentPassword) {
      setPasswordError("Please enter your current password.");
      return;
    }
    const pwIssue = validatePasswordStrength(newPassword);
    if (pwIssue) {
      setPasswordError(pwIssue);
      return;
    }
    if (newPassword !== confirmPassword) {
      setPasswordError("New passwords do not match.");
      return;
    }

    setPasswordSaving(true);
    try {
      const res = await apiFetch("/api/v1/auth/password", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          current_password: user.has_password ? currentPassword : null,
          new_password: newPassword,
          confirm_password: confirmPassword,
        }),
      });
      const data = (await res.json().catch(() => ({}))) as {
        user?: typeof user;
        detail?: unknown;
      };
      if (!res.ok) {
        setPasswordError(
          formatApiErrorDetail(data.detail, "Unable to update password.")
        );
        return;
      }
      if (data.user) {
        updateStoredAuthUser(data.user);
      }
      setCurrentPassword("");
      setNewPassword("");
      setConfirmPassword("");
      setPasswordMessage(
        user.has_password
          ? "Password updated successfully."
          : "Password set. You can now sign in with email or Google."
      );
    } catch {
      setPasswordError("Network error while updating password.");
    } finally {
      setPasswordSaving(false);
    }
  };

  const handleSwitchWorkspace = (target: StudioRole) => {
    setStoredRole(target);
    router.push(target === "orchestrator" ? "/orchestrator" : "/worker");
  };

  const handleSignOut = () => {
    clearAuthSession();
  };

  return (
    <div className="space-y-6 pb-8">
      {/* Page Header */}
      <div className="flex flex-col sm:flex-row sm:items-end justify-between gap-3 border-b border-border-base pb-4">
        <div className="space-y-1">
          <div className="flex items-center gap-2.5">
            <h1 className="text-2xl sm:text-3xl font-bold title-tight text-foreground">
              Profile &amp; Account Studio
            </h1>
            <span className="ide-chip text-[10px] border-primary/40 text-primary">
              ACCOUNT SETTINGS
            </span>
          </div>
          <p className="text-xs sm:text-sm text-secondary">
            Manage identity preferences, switch between Orchestrator and Worker
            consoles, and configure sign-in credentials.
          </p>
        </div>

        <button
          type="button"
          onClick={handleSignOut}
          className="h-9 px-3.5 rounded-[8px] border border-error-crimson/35 bg-error-crimson/10 hover:bg-error-crimson/15 text-xs font-semibold text-error-crimson inline-flex items-center gap-2 transition-colors cursor-pointer shrink-0"
        >
          <LogOutIcon className="text-[14px]" />
          <span>Sign Out</span>
        </button>
      </div>

      {/* Identity Overview Banner */}
      {loadError && (
        <div className="p-3 bg-error-crimson/10 border border-error-crimson/30 rounded-[10px] text-xs font-mono text-error-crimson flex items-center gap-2">
          <AlertCircleIcon className="text-[15px] shrink-0" />
          <span>{loadError}</span>
        </div>
      )}

      <div className="studio-card p-5 flex flex-col lg:flex-row lg:items-center justify-between gap-5">
        <div className="flex items-center gap-4 min-w-0">
          <div className="w-14 h-14 rounded-full bg-primary/15 border border-primary/40 text-primary font-mono text-lg font-bold flex items-center justify-center shrink-0">
            {initials}
          </div>
          <div className="min-w-0 space-y-1">
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="text-lg font-bold text-foreground truncate">
                {user.first_name} {user.last_name}
              </h2>
              {user.email_verified && (
                <span className="ide-chip text-[10px] border-success-emerald/35 text-success-emerald">
                  <ShieldCheckIcon className="text-[11px]" />
                  VERIFIED
                </span>
              )}
            </div>
            <p className="text-xs font-mono text-secondary truncate">
              {user.email}
            </p>
            <div className="flex flex-wrap items-center gap-2 pt-1">
              {user.auth_providers.includes("google") && (
                <span className="ide-chip text-[10px] border-border-base text-foreground">
                  <GoogleMarkIcon className="text-[11px]" />
                  GOOGLE OAUTH
                </span>
              )}
              {(user.auth_providers.includes("local") || user.has_password) && (
                <span className="ide-chip text-[10px] border-border-base text-foreground">
                  <KeyIcon className="text-[11px] text-primary" />
                  EMAIL &amp; PASSWORD
                </span>
              )}
              <span className="ide-chip text-[10px] border-primary/30 text-primary">
                <LayersIcon className="text-[11px]" />
                {jobsCreated} JOBS LAUNCHED
              </span>
            </div>
          </div>
        </div>

        {/* Seamless Workspace Role Switcher */}
        <div className="flex flex-col sm:flex-row items-stretch sm:items-center gap-2.5 shrink-0">
          <button
            type="button"
            onClick={() => handleSwitchWorkspace("orchestrator")}
            className={`h-10 px-4 rounded-[10px] border text-xs font-semibold inline-flex items-center justify-center gap-2 transition-colors cursor-pointer ${
              activeRole === "orchestrator"
                ? "border-primary bg-primary text-on-primary shadow-sm"
                : "border-border-base bg-surface-container hover:border-primary/50 text-foreground"
            }`}
          >
            <DashboardIcon className="text-[15px]" />
            <span>Open Orchestrator</span>
            <ArrowRightIcon className="text-[13px]" />
          </button>

          <button
            type="button"
            onClick={() => handleSwitchWorkspace("worker")}
            className={`h-10 px-4 rounded-[10px] border text-xs font-semibold inline-flex items-center justify-center gap-2 transition-colors cursor-pointer ${
              activeRole === "worker"
                ? "border-success-emerald bg-success-emerald/15 text-success-emerald"
                : "border-border-base bg-surface-container hover:border-success-emerald/50 text-foreground"
            }`}
          >
            <CpuIcon className="text-[15px]" />
            <span>Open Worker Pool</span>
            <ArrowRightIcon className="text-[13px]" />
          </button>
        </div>
      </div>

      {/* Main Settings Grid */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
        {/* Profile Details Form */}
        <form
          onSubmit={handleSaveProfile}
          className="lg:col-span-7 studio-card p-5 sm:p-6 space-y-5"
        >
          <div className="flex items-center justify-between border-b border-border-base pb-3">
            <div className="flex items-center gap-2">
              <UserIcon className="text-[17px] text-primary" />
              <h3 className="text-sm font-semibold text-foreground">
                Personal &amp; Workspace Preferences
              </h3>
            </div>
            <span className="text-[11px] font-mono text-secondary">
              ID: {user.user_id}
            </span>
          </div>

          {profileMessage && (
            <div className="flex items-start gap-2 bg-success-emerald/10 border border-success-emerald/35 text-success-emerald text-xs p-3 rounded-[8px]">
              <CheckIcon className="text-[14px] mt-0.5 shrink-0" />
              <span>{profileMessage}</span>
            </div>
          )}

          {profileError && (
            <div className="flex items-start gap-2 bg-error-crimson/10 border border-error-crimson/35 text-error-crimson text-xs p-3 rounded-[8px]">
              <AlertCircleIcon className="text-[14px] mt-0.5 shrink-0" />
              <span>{profileError}</span>
            </div>
          )}

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            <div>
              <label className="micro-label text-secondary block mb-1.5">
                First Name
              </label>
              <input
                type="text"
                value={firstName}
                onChange={(e) => setFirstName(e.target.value)}
                required
                className="w-full h-10 bg-surface-container border border-border-base rounded-[8px] px-3 text-sm text-foreground focus:outline-none focus:border-primary focus:ring-1 focus:ring-primary transition-all"
              />
            </div>

            <div>
              <label className="micro-label text-secondary block mb-1.5">
                Last Name
              </label>
              <input
                type="text"
                value={lastName}
                onChange={(e) => setLastName(e.target.value)}
                required
                className="w-full h-10 bg-surface-container border border-border-base rounded-[8px] px-3 text-sm text-foreground focus:outline-none focus:border-primary focus:ring-1 focus:ring-primary transition-all"
              />
            </div>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            <div>
              <label className="micro-label text-secondary block mb-1.5">
                Default Workspace Role
              </label>
              <div className="grid grid-cols-2 gap-2">
                <button
                  type="button"
                  onClick={() => setDefaultRole("orchestrator")}
                  className={`h-10 rounded-[8px] border text-xs font-medium inline-flex items-center justify-center gap-1.5 transition-colors cursor-pointer ${
                    defaultRole === "orchestrator"
                      ? "border-primary bg-primary/10 text-primary"
                      : "border-border-base bg-surface-container text-secondary hover:text-foreground"
                  }`}
                >
                  <DashboardIcon className="text-[14px]" />
                  <span>Orchestrator</span>
                </button>
                <button
                  type="button"
                  onClick={() => setDefaultRole("worker")}
                  className={`h-10 rounded-[8px] border text-xs font-medium inline-flex items-center justify-center gap-1.5 transition-colors cursor-pointer ${
                    defaultRole === "worker"
                      ? "border-success-emerald bg-success-emerald/10 text-success-emerald"
                      : "border-border-base bg-surface-container text-secondary hover:text-foreground"
                  }`}
                >
                  <CpuIcon className="text-[14px]" />
                  <span>Worker</span>
                </button>
              </div>
            </div>

            <div>
              <label className="micro-label text-secondary block mb-1.5">
                Preferred Compute Pool ID
              </label>
              <input
                type="text"
                value={defaultPoolId}
                onChange={(e) => setDefaultPoolId(e.target.value)}
                required
                placeholder="public_pool"
                className="w-full h-10 bg-surface-container border border-border-base rounded-[8px] px-3 font-mono text-xs sm:text-sm text-foreground focus:outline-none focus:border-primary focus:ring-1 focus:ring-primary transition-all"
              />
            </div>
          </div>

          <div className="pt-2 flex justify-end">
            <button
              type="submit"
              disabled={profileSaving}
              className="btn-interactive h-9 px-4 rounded-[8px] bg-primary text-on-primary text-xs font-semibold inline-flex items-center gap-2 cursor-pointer disabled:opacity-60"
            >
              <span>{profileSaving ? "Saving..." : "Save Profile Changes"}</span>
            </button>
          </div>
        </form>

        {/* Password & Security Card */}
        <form
          onSubmit={handleSavePassword}
          className="lg:col-span-5 studio-card p-5 sm:p-6 space-y-5"
        >
          <div className="flex items-center justify-between border-b border-border-base pb-3">
            <div className="flex items-center gap-2">
              <LockIcon className="text-[17px] text-primary" />
              <h3 className="text-sm font-semibold text-foreground">
                {user.has_password ? "Change Password" : "Set Local Password"}
              </h3>
            </div>
            <span className="ide-chip text-[10px] border-border-base text-secondary">
              {user.has_password ? "PASSWORD SET" : "OAUTH ONLY"}
            </span>
          </div>

          {!user.has_password && (
            <p className="text-xs text-secondary leading-relaxed bg-surface-container/70 border border-border-base rounded-[8px] p-3">
              You registered via Google OAuth without a password. Set a password
              below if you also want to sign in with email and password.
            </p>
          )}

          {passwordMessage && (
            <div className="flex items-start gap-2 bg-success-emerald/10 border border-success-emerald/35 text-success-emerald text-xs p-3 rounded-[8px]">
              <CheckIcon className="text-[14px] mt-0.5 shrink-0" />
              <span>{passwordMessage}</span>
            </div>
          )}

          {passwordError && (
            <div className="flex items-start gap-2 bg-error-crimson/10 border border-error-crimson/35 text-error-crimson text-xs p-3 rounded-[8px]">
              <AlertCircleIcon className="text-[14px] mt-0.5 shrink-0" />
              <span>{passwordError}</span>
            </div>
          )}

          {user.has_password && (
            <div>
              <label className="micro-label text-secondary block mb-1.5">
                Current Password
              </label>
              <input
                type="password"
                value={currentPassword}
                onChange={(e) => setCurrentPassword(e.target.value)}
                autoComplete="current-password"
                required
                className="w-full h-10 bg-surface-container border border-border-base rounded-[8px] px-3 text-sm text-foreground focus:outline-none focus:border-primary focus:ring-1 focus:ring-primary transition-all"
              />
            </div>
          )}

          <div>
            <label className="micro-label text-secondary block mb-1.5">
              New Password (min 8 chars)
            </label>
            <input
              type="password"
              value={newPassword}
              onChange={(e) => setNewPassword(e.target.value)}
              autoComplete="new-password"
              minLength={8}
              required
              className="w-full h-10 bg-surface-container border border-border-base rounded-[8px] px-3 text-sm text-foreground focus:outline-none focus:border-primary focus:ring-1 focus:ring-primary transition-all"
            />
            <p className="text-[11px] text-secondary mt-1.5 leading-snug">
              {PASSWORD_REQUIREMENTS_HINT}
            </p>
          </div>

          <div>
            <label className="micro-label text-secondary block mb-1.5">
              Confirm New Password
            </label>
            <input
              type="password"
              value={confirmPassword}
              onChange={(e) => setConfirmPassword(e.target.value)}
              autoComplete="new-password"
              minLength={8}
              required
              className="w-full h-10 bg-surface-container border border-border-base rounded-[8px] px-3 text-sm text-foreground focus:outline-none focus:border-primary focus:ring-1 focus:ring-primary transition-all"
            />
          </div>

          <div className="pt-2 flex justify-end">
            <button
              type="submit"
              disabled={passwordSaving}
              className="btn-interactive h-9 px-4 rounded-[8px] border border-primary/50 bg-primary/15 hover:bg-primary hover:text-on-primary text-primary text-xs font-semibold inline-flex items-center gap-2 transition-colors cursor-pointer disabled:opacity-60"
            >
              <span>
                {passwordSaving
                  ? "Updating..."
                  : user.has_password
                    ? "Update Password"
                    : "Set Password"}
              </span>
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
