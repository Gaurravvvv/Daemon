"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useTheme } from "next-themes";
import { getDocsUrl } from "@/lib/api";
import { setStoredRole, useIsClient, useStoredRole } from "@/lib/auth-role";
import {
  AlertCircleIcon,
  ArrowRightIcon,
  BookOpenIcon,
  ChevronDownIcon,
  CpuIcon,
  DaemonMarkIcon,
  DashboardIcon,
  LockIcon,
  LogOutIcon,
  MoonIcon,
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
  const storedRole = useStoredRole();

  const [menuOpen, setMenuOpen] = useState(false);
  const [showOrchLogin, setShowOrchLogin] = useState(false);
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [authError, setAuthError] = useState("");

  const menuContainerRef = useRef<HTMLDivElement>(null);

  const isOrchestratorRoute = pathname?.startsWith("/orchestrator") ?? false;
  const isConsoleRoute =
    isOrchestratorRoute || (pathname?.startsWith("/worker") ?? false);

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

  const activeRole = isClient ? storedRole : null;
  const isDark = isClient ? resolvedTheme !== "light" : true;

  const toggleTheme = () => {
    setTheme(isDark ? "light" : "dark");
  };

  const closeMenu = () => {
    setMenuOpen(false);
    setShowOrchLogin(false);
    setAuthError("");
  };

  const handleSelectOrchestrator = () => {
    if (activeRole === "orchestrator") {
      closeMenu();
      router.push("/orchestrator");
      return;
    }
    setAuthError("");
    setShowOrchLogin((prev) => !prev);
  };

  const handleOrchestratorSignIn = (e: React.FormEvent) => {
    e.preventDefault();
    if (username.trim() === "admin" && password === "admin") {
      setStoredRole("orchestrator");
      setUsername("");
      setPassword("");
      closeMenu();
      router.push("/orchestrator");
    } else {
      setAuthError("Invalid credentials. Default is admin / admin");
    }
  };

  const handleSelectWorker = () => {
    setStoredRole("worker");
    closeMenu();
    router.push("/worker");
  };

  const handleSignOut = () => {
    setStoredRole(null);
    setUsername("");
    setPassword("");
    closeMenu();
    if (isConsoleRoute) {
      router.push("/");
    }
  };

  const roleBadgeLabel =
    activeRole === "orchestrator"
      ? "Orchestrator"
      : activeRole === "worker"
        ? "Worker"
        : "Sign In";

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
                : "Volunteer Worker Pool"}
            </span>
            {isOrchestratorRoute && (
              <a
                href={getDocsUrl()}
                target="_blank"
                rel="noopener noreferrer"
                className="hidden lg:inline-flex items-center gap-1.5 text-xs text-secondary hover:text-primary px-2 py-1 rounded-[6px] hover:bg-surface-container transition-colors shrink-0"
              >
                <BookOpenIcon className="text-[14px]" />
                <span>API Docs</span>
              </a>
            )}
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
                setAuthError("");
              }}
              aria-haspopup="dialog"
              aria-expanded={menuOpen}
              className={`h-8 px-3 rounded-[8px] border text-xs font-medium inline-flex items-center gap-2 transition-colors cursor-pointer ${
                menuOpen
                  ? "border-primary bg-primary/10 text-foreground"
                  : "border-border-base bg-surface-container hover:border-border-hover text-foreground"
              }`}
            >
              <UserIcon className="text-[14px] text-primary" />
              <span>{roleBadgeLabel}</span>
              {activeRole && (
                <span
                  className={`w-1.5 h-1.5 rounded-full ${
                    activeRole === "orchestrator"
                      ? "bg-primary"
                      : "bg-success-emerald"
                  }`}
                />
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
                aria-label="Workspace Profile Switcher"
                className="absolute right-0 mt-2 w-80 max-w-[calc(100vw-2rem)] bg-surface border border-border-base rounded-[14px] shadow-2xl p-3 z-50"
              >
                <div className="flex items-center justify-between px-1 pb-2.5 mb-2.5 border-b border-border-base">
                  <div>
                    <p className="text-xs font-semibold text-foreground">
                      Studio Access Profile
                    </p>
                    <p className="text-[11px] text-secondary">
                      {activeRole
                        ? `Signed in as ${
                            activeRole === "orchestrator"
                              ? "Orchestrator"
                              : "Worker Node"
                          }`
                        : "Select a workspace role to continue"}
                    </p>
                  </div>
                  {activeRole && (
                    <span className="ide-chip text-[10px] border-success-emerald/30 text-success-emerald">
                      ACTIVE
                    </span>
                  )}
                </div>

                {/* Role Switcher Cards */}
                <div className="space-y-2">
                  <div
                    className={`rounded-[10px] border transition-colors ${
                      activeRole === "orchestrator" || showOrchLogin
                        ? "border-primary/50 bg-primary/5"
                        : "border-border-base bg-surface-container/60 hover:border-border-hover"
                    }`}
                  >
                    <button
                      type="button"
                      onClick={handleSelectOrchestrator}
                      className="w-full p-2.5 flex items-start gap-2.5 text-left cursor-pointer"
                    >
                      <span className="w-8 h-8 rounded-[8px] bg-surface border border-border-base flex items-center justify-center text-primary shrink-0 mt-0.5">
                        <DashboardIcon className="text-[15px]" />
                      </span>
                      <div className="flex-1 min-w-0">
                        <div className="flex items-center justify-between gap-2">
                          <span className="text-xs font-semibold text-foreground">
                            Orchestrator
                          </span>
                          <span className="text-[10px] font-mono text-primary">
                            {activeRole === "orchestrator" ? "OPEN" : "SIGN IN"}
                          </span>
                        </div>
                        <p className="text-[11px] text-secondary leading-snug mt-0.5">
                          Submit workloads, inspect metrics &amp; download artifacts
                        </p>
                      </div>
                    </button>

                    {showOrchLogin && activeRole !== "orchestrator" && (
                      <form
                        onSubmit={handleOrchestratorSignIn}
                        className="px-2.5 pb-2.5 pt-2 border-t border-border-base/80 space-y-2"
                      >
                        {authError && (
                          <div className="flex items-start gap-1.5 text-[11px] text-error-crimson bg-error-crimson/10 border border-error-crimson/30 rounded-[6px] px-2 py-1.5">
                            <AlertCircleIcon className="text-[13px] mt-0.5 shrink-0" />
                            <span>{authError}</span>
                          </div>
                        )}
                        <div className="grid grid-cols-2 gap-2">
                          <div>
                            <label className="block text-[10px] font-mono uppercase text-secondary mb-1">
                              Username
                            </label>
                            <input
                              type="text"
                              value={username}
                              onChange={(e) => setUsername(e.target.value)}
                              placeholder="admin"
                              autoComplete="username"
                              className="w-full h-8 px-2.5 rounded-[6px] bg-surface border border-border-base text-xs font-mono text-foreground focus:outline-none focus:border-primary"
                              autoFocus
                            />
                          </div>
                          <div>
                            <label className="block text-[10px] font-mono uppercase text-secondary mb-1">
                              Password
                            </label>
                            <input
                              type="password"
                              value={password}
                              onChange={(e) => setPassword(e.target.value)}
                              placeholder="admin"
                              autoComplete="current-password"
                              className="w-full h-8 px-2.5 rounded-[6px] bg-surface border border-border-base text-xs font-mono text-foreground focus:outline-none focus:border-primary"
                            />
                          </div>
                        </div>
                        <button
                          type="submit"
                          className="w-full h-8 rounded-[6px] bg-primary text-on-primary text-xs font-semibold inline-flex items-center justify-center gap-1.5 hover:opacity-95 transition-opacity cursor-pointer"
                        >
                          <LockIcon className="text-[13px]" />
                          <span>Enter Orchestrator</span>
                        </button>
                      </form>
                    )}
                  </div>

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
                          CONNECT
                          <ArrowRightIcon className="text-[11px]" />
                        </span>
                      </div>
                      <p className="text-[11px] text-secondary leading-snug mt-0.5">
                        Attach GPU/CPU compute nodes to active pools
                      </p>
                    </div>
                  </button>
                </div>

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

                  {activeRole ? (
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
                      Role Gateway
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
