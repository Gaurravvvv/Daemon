"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useTheme } from "next-themes";
import { apiUrl } from "@/lib/api";
import {
  clearAuthSession,
  setStoredRole,
  useAuthSession,
  useIsClient,
} from "@/lib/auth-role";
import {
  ArrowRightIcon,
  CheckIcon,
  ChevronDownIcon,
  CpuIcon,
  DaemonMarkIcon,
  DashboardIcon,
  GoogleMarkIcon,
  LogOutIcon,
  MoonIcon,
  ShieldCheckIcon,
  SlidersIcon,
  SunIcon,
  UserIcon,
} from "@/components/icons";

interface StudioHeaderProps {
  variant?: "landing" | "console";
  onOpenMobileInfo?: () => void;
}

export function StudioHeader({
  variant = "landing",
  onOpenMobileInfo,
}: StudioHeaderProps) {
  const router = useRouter();
  const pathname = usePathname();
  const { resolvedTheme, setTheme } = useTheme();
  const isClient = useIsClient();
  const { token, user, role: storedRole } = useAuthSession();

  const [menuOpen, setMenuOpen] = useState(false);

  const menuContainerRef = useRef<HTMLDivElement>(null);

  const isOrchestratorRoute = pathname?.startsWith("/orchestrator") ?? false;
  const isWorkerRoute = pathname?.startsWith("/worker") ?? false;
  const isProfileRoute = pathname?.startsWith("/profile") ?? false;
  const isConsoleRoute =
    isOrchestratorRoute || isWorkerRoute || isProfileRoute;

  useEffect(() => {
    if (!menuOpen) return;

    const handleOutsideClick = (e: MouseEvent) => {
      if (
        menuContainerRef.current &&
        !menuContainerRef.current.contains(e.target as Node)
      ) {
        setMenuOpen(false);
      }
    };

    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setMenuOpen(false);
      }
    };

    document.addEventListener("mousedown", handleOutsideClick);
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("mousedown", handleOutsideClick);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [menuOpen]);

  const isAuthenticated = isClient && Boolean(token && user);
  const activeRole = isAuthenticated
    ? storedRole || user?.default_role || "orchestrator"
    : null;
  const isDark = isClient ? resolvedTheme !== "light" : true;

  const userInitials = user
    ? `${user.first_name?.[0] || ""}${user.last_name?.[0] || ""}`.toUpperCase() ||
      "U"
    : "";

  const toggleTheme = () => {
    setTheme(isDark ? "light" : "dark");
  };

  const closeMenu = () => {
    setMenuOpen(false);
  };

  const handleSelectOrchestrator = () => {
    setStoredRole("orchestrator");
    closeMenu();
    router.push("/orchestrator");
  };

  const handleSelectWorker = () => {
    setStoredRole("worker");
    closeMenu();
    router.push("/worker");
  };

  const handleSignOut = () => {
    clearAuthSession();
    closeMenu();
    if (isConsoleRoute) {
      router.replace("/login");
    }
  };

  const roleBadgeLabel = !isAuthenticated
    ? "Sign In"
    : user?.first_name || "Account";

  return (
    <header className="h-14 w-full shrink-0 border-b border-border-base bg-surface/95 backdrop-blur-sm sticky top-0 z-40">
      <div className="h-full max-w-[1280px] mx-auto px-4 lg:px-6 flex items-center justify-between gap-3">
        {/* Left Navigation / Breadcrumb */}
        {variant === "landing" ? (
          <div className="flex items-center gap-6 min-w-0">
            <Link
              href="/"
              className="flex items-center gap-2.5 text-foreground hover:opacity-90 transition-opacity shrink-0"
            >
              <span className="w-8 h-8 rounded-[8px] bg-primary/15 border border-primary/30 text-primary flex items-center justify-center">
                <DaemonMarkIcon className="text-[17px]" />
              </span>
              <span className="font-semibold text-sm tracking-tight text-foreground">
                DaeMon Studio
              </span>
              <span className="ide-chip text-[10px] text-primary border-primary/30 hidden sm:inline-flex">
                v2.5
              </span>
            </Link>

            <nav className="hidden md:flex items-center gap-5 text-xs font-medium text-secondary">
              <a
                href="#workloads"
                className="hover:text-foreground transition-colors"
              >
                Workloads
              </a>
              <a
                href="#architecture"
                className="hover:text-foreground transition-colors"
              >
                Architecture
              </a>
              <a
                href="#workflow"
                className="hover:text-foreground transition-colors"
              >
                Workflow
              </a>
            </nav>
          </div>
        ) : (
          <div className="flex items-center gap-2.5 min-w-0">
            {onOpenMobileInfo && (
              <button
                type="button"
                onClick={onOpenMobileInfo}
                className="md:hidden p-1.5 rounded-[6px] border border-border-base text-secondary hover:text-foreground"
                title="Console Info"
              >
                <SlidersIcon className="text-[15px]" />
              </button>
            )}
            <Link
              href="/"
              className="text-xs font-medium text-secondary hover:text-foreground transition-colors shrink-0"
            >
              Workspace
            </Link>
            <span className="text-border-hover text-xs shrink-0">/</span>
            <span className="ide-chip text-primary border-primary/30 truncate">
              {isOrchestratorRoute
                ? "Orchestrator Master Plane"
                : isProfileRoute
                  ? "Account Studio"
                  : "Volunteer Worker Pool"}
            </span>
          </div>
        )}

        {/* Right Controls: Theme Toggle + CRM Profile / Sign In Switcher */}
        <div className="flex items-center gap-2.5 shrink-0">
          {isClient && (
            <button
              type="button"
              onClick={toggleTheme}
              className="w-8 h-8 rounded-[8px] border border-border-base bg-surface-container/60 hover:border-border-hover text-secondary hover:text-foreground flex items-center justify-center transition-colors cursor-pointer"
              title={isDark ? "Switch to Light Mode" : "Switch to Dark Mode"}
              aria-label={isDark ? "Switch to Light Mode" : "Switch to Dark Mode"}
            >
              {isDark ? (
                <SunIcon className="text-[15px]" />
              ) : (
                <MoonIcon className="text-[15px]" />
              )}
            </button>
          )}

          <div ref={menuContainerRef} className="relative">
            <button
              type="button"
              onClick={() => {
                setMenuOpen((prev) => !prev);
              }}
              aria-haspopup="dialog"
              aria-expanded={menuOpen}
              className={`h-8 px-2.5 rounded-[8px] border text-xs font-medium inline-flex items-center gap-2 transition-colors cursor-pointer ${
                menuOpen
                  ? "border-primary bg-primary/10 text-foreground"
                  : "border-border-base bg-surface-container hover:border-border-hover text-foreground"
              }`}
            >
              {isAuthenticated ? (
                <span className="w-5 h-5 rounded-full bg-primary/15 border border-primary/40 text-primary font-mono text-[10px] font-bold flex items-center justify-center shrink-0">
                  {userInitials}
                </span>
              ) : (
                <UserIcon className="text-[14px] text-primary" />
              )}
              <span className="max-w-[110px] truncate">{roleBadgeLabel}</span>
              {activeRole && (
                <span
                  className={`hidden sm:inline-flex items-center gap-1 text-[10px] font-mono px-1.5 py-0.5 rounded bg-surface border border-border-base ${
                    activeRole === "orchestrator"
                      ? "text-primary"
                      : "text-success-emerald"
                  }`}
                >
                  <span
                    className={`w-1.5 h-1.5 rounded-full ${
                      activeRole === "orchestrator"
                        ? "bg-primary"
                        : "bg-success-emerald"
                    }`}
                  />
                  {activeRole === "orchestrator" ? "ORCH" : "WORKER"}
                </span>
              )}
              <ChevronDownIcon
                className={`text-[13px] text-secondary transition-transform duration-150 ${
                  menuOpen ? "rotate-180" : ""
                }`}
              />
            </button>

            {menuOpen && (
              <div
                role="dialog"
                aria-label="Workspace Account Menu"
                className="absolute right-0 mt-2 w-80 max-w-[calc(100vw-2rem)] bg-surface border border-border-base rounded-[14px] shadow-2xl p-3 z-50"
              >
                {isAuthenticated && user ? (
                  <>
                    <div className="flex items-start justify-between gap-2 px-1 pb-2.5 mb-2.5 border-b border-border-base">
                      <div className="min-w-0">
                        <p className="text-xs font-semibold text-foreground truncate">
                          {user.first_name} {user.last_name}
                        </p>
                        <p className="text-[11px] font-mono text-secondary truncate">
                          {user.email}
                        </p>
                      </div>
                      {user.email_verified && (
                        <span className="ide-chip text-[10px] border-success-emerald/30 text-success-emerald shrink-0">
                          <ShieldCheckIcon className="text-[11px]" />
                          VERIFIED
                        </span>
                      )}
                    </div>

                    {/* Seamless Role Switcher */}
                    <div className="space-y-2">
                      <button
                        type="button"
                        onClick={handleSelectOrchestrator}
                        className={`w-full p-2.5 rounded-[10px] border flex items-start gap-2.5 text-left transition-colors cursor-pointer ${
                          activeRole === "orchestrator"
                            ? "border-primary/50 bg-primary/5"
                            : "border-border-base bg-surface-container/60 hover:border-border-hover"
                        }`}
                      >
                        <span className="w-8 h-8 rounded-[8px] bg-surface border border-border-base flex items-center justify-center text-primary shrink-0 mt-0.5">
                          <DashboardIcon className="text-[15px]" />
                        </span>
                        <div className="flex-1 min-w-0">
                          <div className="flex items-center justify-between gap-2">
                            <span className="text-xs font-semibold text-foreground">
                              Orchestrator
                            </span>
                            <span className="text-[10px] font-mono text-primary inline-flex items-center gap-1">
                              {activeRole === "orchestrator" ? (
                                <>
                                  <CheckIcon className="text-[11px]" />
                                  ACTIVE
                                </>
                              ) : (
                                <>
                                  SWITCH
                                  <ArrowRightIcon className="text-[11px]" />
                                </>
                              )}
                            </span>
                          </div>
                          <p className="text-[11px] text-secondary leading-snug mt-0.5">
                            Submit workloads, inspect metrics &amp; download artifacts
                          </p>
                        </div>
                      </button>

                      <button
                        type="button"
                        onClick={handleSelectWorker}
                        className={`w-full p-2.5 rounded-[10px] border flex items-start gap-2.5 text-left transition-colors cursor-pointer ${
                          activeRole === "worker"
                            ? "border-success-emerald/50 bg-success-emerald/5"
                            : "border-border-base bg-surface-container/60 hover:border-border-hover"
                        }`}
                      >
                        <span className="w-8 h-8 rounded-[8px] bg-surface border border-border-base flex items-center justify-center text-success-emerald shrink-0 mt-0.5">
                          <CpuIcon className="text-[15px]" />
                        </span>
                        <div className="flex-1 min-w-0">
                          <div className="flex items-center justify-between gap-2">
                            <span className="text-xs font-semibold text-foreground">
                              Worker Node
                            </span>
                            <span className="text-[10px] font-mono text-success-emerald inline-flex items-center gap-1">
                              {activeRole === "worker" ? (
                                <>
                                  <CheckIcon className="text-[11px]" />
                                  ACTIVE
                                </>
                              ) : (
                                <>
                                  SWITCH
                                  <ArrowRightIcon className="text-[11px]" />
                                </>
                              )}
                            </span>
                          </div>
                          <p className="text-[11px] text-secondary leading-snug mt-0.5">
                            Attach GPU/CPU compute nodes to active pools
                          </p>
                        </div>
                      </button>

                      <Link
                        href="/profile"
                        onClick={closeMenu}
                        className={`w-full px-2.5 py-2 rounded-[8px] border flex items-center justify-between text-xs font-medium transition-colors ${
                          isProfileRoute
                            ? "border-primary/50 bg-primary/5 text-primary"
                            : "border-border-base bg-surface-container/40 hover:border-border-hover text-foreground"
                        }`}
                      >
                        <span className="inline-flex items-center gap-2">
                          <UserIcon className="text-[14px] text-primary" />
                          <span>Profile &amp; Account Settings</span>
                        </span>
                        <ArrowRightIcon className="text-[13px] text-secondary" />
                      </Link>
                    </div>
                  </>
                ) : (
                  <>
                    <div className="px-1 pb-2.5 mb-2.5 border-b border-border-base">
                      <p className="text-xs font-semibold text-foreground">
                        DaeMon Studio Account
                      </p>
                      <p className="text-[11px] text-secondary mt-0.5">
                        Sign in to manage jobs or join a compute pool
                      </p>
                    </div>

                    <div className="space-y-2">
                      <Link
                        href="/login"
                        onClick={closeMenu}
                        className="btn-interactive w-full h-9 rounded-[8px] bg-primary text-on-primary text-xs font-semibold flex items-center justify-center gap-2"
                      >
                        <span>Sign In</span>
                        <ArrowRightIcon className="text-[13px]" />
                      </Link>

                      <Link
                        href="/signup"
                        onClick={closeMenu}
                        className="w-full h-9 rounded-[8px] border border-border-base bg-surface-container hover:border-primary/50 text-xs font-medium text-foreground flex items-center justify-center transition-colors"
                      >
                        Create Account
                      </Link>

                      <button
                        type="button"
                        onClick={() => {
                          closeMenu();
                          try {
                            window.sessionStorage.removeItem(
                              "daemon_oauth_redirect"
                            );
                          } catch {
                            /* ignore storage restrictions */
                          }
                          window.location.href = apiUrl(
                            "/api/v1/auth/google/login"
                          );
                        }}
                        className="w-full h-9 rounded-[8px] border border-border-base bg-surface hover:border-border-hover text-xs font-medium text-foreground flex items-center justify-center gap-2 transition-colors cursor-pointer"
                      >
                        <GoogleMarkIcon className="text-[15px]" />
                        <span>Continue with Google</span>
                      </button>
                    </div>
                  </>
                )}

                {/* Footer Actions */}
                <div className="mt-3 pt-2.5 border-t border-border-base flex items-center justify-between gap-2">
                  <button
                    type="button"
                    onClick={toggleTheme}
                    className="h-7 px-2.5 rounded-[6px] border border-border-base bg-surface-container hover:border-border-hover text-[11px] font-medium text-secondary hover:text-foreground inline-flex items-center gap-1.5 transition-colors cursor-pointer"
                  >
                    {isDark ? (
                      <>
                        <SunIcon className="text-[13px]" />
                        <span>Light Mode</span>
                      </>
                    ) : (
                      <>
                        <MoonIcon className="text-[13px]" />
                        <span>Dark Mode</span>
                      </>
                    )}
                  </button>

                  {isAuthenticated ? (
                    <button
                      type="button"
                      onClick={handleSignOut}
                      className="h-7 px-2.5 rounded-[6px] border border-error-crimson/30 bg-error-crimson/10 hover:bg-error-crimson/15 text-[11px] font-medium text-error-crimson inline-flex items-center gap-1.5 transition-colors cursor-pointer"
                    >
                      <LogOutIcon className="text-[13px]" />
                      <span>Sign Out</span>
                    </button>
                  ) : (
                    <Link
                      href="/role-select"
                      onClick={closeMenu}
                      className="text-[11px] font-medium text-secondary hover:text-primary transition-colors"
                    >
                      Access Gateway
                    </Link>
                  )}
                </div>
              </div>
            )}
          </div>
        </div>
      </div>
    </header>
  );
}
