"use client";

import Link from "next/link";
import { useIsClient } from "@/lib/auth-role";
import {
  AlertCircleIcon,
  ArrowLeftIcon,
  DashboardIcon,
} from "@/components/icons";

export default function NotFound() {
  const isClient = useIsClient();

  if (!isClient) {
    return null;
  }

  return (
    <div
      className="min-h-screen flex items-center justify-center bg-background p-4"
      suppressHydrationWarning
    >
      <div className="w-full max-w-md studio-card shadow-xl p-8 text-center relative">
        <div className="w-16 h-16 rounded-[16px] bg-primary/10 border border-primary/30 flex items-center justify-center mx-auto mb-4 text-primary">
          <AlertCircleIcon className="text-[30px]" />
        </div>
        <div className="ide-chip mb-2 border-primary/30 text-primary mx-auto w-fit">
          HTTP_404 // ROUTE_NOT_FOUND
        </div>
        <h1 className="text-2xl font-bold title-tight text-foreground tracking-tight mb-2">
          Node or Route Unreachable
        </h1>
        <p className="font-sans text-xs text-secondary mb-6 leading-relaxed">
          The requested cluster resource or path does not exist on this DaeMon
          Studio instance. Verify the URL or return to the homepage.
        </p>
        <div className="flex flex-col sm:flex-row gap-3 justify-center">
          <Link
            href="/"
            className="w-full py-2.5 px-4 rounded-[10px] bg-primary text-on-primary font-sans font-semibold text-xs transition-opacity hover:opacity-90 flex items-center justify-center gap-2"
          >
            <ArrowLeftIcon className="text-[15px]" />
            Return to Home
          </Link>
          <Link
            href="/orchestrator"
            className="w-full py-2.5 px-4 rounded-[10px] border border-border-base bg-surface-container text-foreground font-sans font-semibold text-xs hover:border-primary transition-colors flex items-center justify-center gap-2"
          >
            <DashboardIcon className="text-[15px]" />
            Orchestrator
          </Link>
        </div>
      </div>
    </div>
  );
}
