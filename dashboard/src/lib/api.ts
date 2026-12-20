import { clearAuthSession, getStoredAuthToken } from "@/lib/auth-role";
import { formatApiErrorDetail } from "@/lib/types";

const rawApiUrl = process.env.NEXT_PUBLIC_API_URL;

export const API_BASE_URL = (
  rawApiUrl !== undefined ? rawApiUrl : "http://127.0.0.1:8000"
).replace(/\/+$/, "");

const API_TOKEN_STORAGE_KEY = "daemon_api_token";
const JOB_TOKEN_STORAGE_PREFIX = "daemon_job_token_";

export function apiUrl(path: string): string {
  const cleanPath = path.startsWith("/") ? path : `/${path}`;
  return `${API_BASE_URL}${cleanPath}`;
}

export function isLoopbackApiBase(): boolean {
  if (!API_BASE_URL) {
    return false;
  }
  try {
    const hostname = new URL(API_BASE_URL).hostname.toLowerCase();
    return hostname === "127.0.0.1" || hostname === "localhost" || hostname === "::1";
  } catch {
    return false;
  }
}

export function getApiAuthToken(): string | null {
  if (typeof window === "undefined") {
    return null;
  }
  try {
    const val = window.localStorage.getItem(API_TOKEN_STORAGE_KEY);
    return val && val.trim() ? val.trim() : null;
  } catch {
    return null;
  }
}

export function setApiAuthToken(token: string | null): void {
  if (typeof window === "undefined") {
    return;
  }
  try {
    if (token && token.trim()) {
      window.localStorage.setItem(API_TOKEN_STORAGE_KEY, token.trim());
    } else {
      window.localStorage.removeItem(API_TOKEN_STORAGE_KEY);
    }
  } catch {
    /* ignore storage errors in restricted environments */
  }
}

export function getJobAccessToken(jobId: string): string | null {
  if (typeof window === "undefined" || !jobId) {
    return null;
  }
  try {
    const val = window.sessionStorage.getItem(`${JOB_TOKEN_STORAGE_PREFIX}${jobId}`);
    return val && val.trim() ? val.trim() : null;
  } catch {
    return null;
  }
}

export function setJobAccessToken(jobId: string, token: string): void {
  if (typeof window === "undefined" || !jobId) {
    return;
  }
  try {
    if (token && token.trim()) {
      window.sessionStorage.setItem(`${JOB_TOKEN_STORAGE_PREFIX}${jobId}`, token.trim());
    } else {
      window.sessionStorage.removeItem(`${JOB_TOKEN_STORAGE_PREFIX}${jobId}`);
    }
  } catch {
    /* ignore storage errors in restricted environments */
  }
}

export function getAuthHeaders(jobId?: string): Record<string, string> {
  const headers: Record<string, string> = {};
  const jwtToken = getStoredAuthToken();
  if (jwtToken) {
    headers["Authorization"] = `Bearer ${jwtToken}`;
  }
  const apiToken = getApiAuthToken();
  if (apiToken) {
    headers["X-API-Token"] = apiToken;
  }
  if (jobId) {
    const jobToken = getJobAccessToken(jobId);
    if (jobToken) {
      headers["X-Job-Token"] = jobToken;
    }
  }
  return headers;
}

const DEFAULT_API_TIMEOUT_MS = 45_000;

function isExcluded401Path(path: string): boolean {
  const lower = path.toLowerCase();
  return (
    lower.includes("/verify_password") ||
    lower.includes("/auth/login") ||
    lower.includes("/auth/password")
  );
}

export async function apiFetch(
  path: string,
  init: RequestInit & { jobId?: string; timeoutMs?: number } = {}
): Promise<Response> {
  const {
    jobId,
    timeoutMs = DEFAULT_API_TIMEOUT_MS,
    headers: callerHeaders,
    signal: callerSignal,
    ...restInit
  } = init;
  const mergedHeaders = new Headers(getAuthHeaders(jobId));
  if (callerHeaders) {
    const explicitHeaders = new Headers(callerHeaders);
    explicitHeaders.forEach((value, key) => {
      mergedHeaders.set(key, value);
    });
  }

  const hasFiniteTimeout =
    typeof timeoutMs === "number" && Number.isFinite(timeoutMs) && timeoutMs > 0;
  const controller = new AbortController();
  let timeoutHandle: ReturnType<typeof setTimeout> | null = null;
  let onCallerAbort: (() => void) | null = null;

  if (callerSignal) {
    if (callerSignal.aborted) {
      controller.abort(callerSignal.reason);
    } else {
      onCallerAbort = () => controller.abort(callerSignal.reason);
      callerSignal.addEventListener("abort", onCallerAbort, { once: true });
    }
  }

  if (hasFiniteTimeout) {
    timeoutHandle = setTimeout(() => {
      controller.abort(new DOMException("Request timed out", "TimeoutError"));
    }, timeoutMs);
  }

  try {
    const res = await fetch(apiUrl(path), {
      ...restInit,
      headers: mergedHeaders,
      signal: controller.signal,
    });

    if (
      res.status === 401 &&
      mergedHeaders.has("Authorization") &&
      !isExcluded401Path(path)
    ) {
      let isJobAccessChallenge = false;
      if (jobId) {
        try {
          const cloned = (await res.clone().json()) as { detail?: unknown };
          if (
            typeof cloned?.detail === "string" &&
            cloned.detail.toLowerCase().includes("job access")
          ) {
            isJobAccessChallenge = true;
          }
        } catch {
          /* treat unparseable 401 on non-excluded paths as expired JWT */
        }
      }
      if (!isJobAccessChallenge) {
        clearAuthSession();
      }
    }

    return res;
  } finally {
    if (timeoutHandle !== null) {
      clearTimeout(timeoutHandle);
    }
    if (callerSignal && onCallerAbort) {
      callerSignal.removeEventListener("abort", onCallerAbort);
    }
  }
}

export async function downloadArtifact(
  endpointPath: string,
  filename: string,
  jobId?: string
): Promise<void> {
  const isZipDownload = endpointPath.includes("/download");
  const requestPath =
    isZipDownload && !endpointPath.includes("delivery=")
      ? `${endpointPath}${endpointPath.includes("?") ? "&" : "?"}delivery=json`
      : endpointPath;

  const res = await apiFetch(requestPath, {
    jobId,
    timeoutMs: 120_000,
  });

  if (!res.ok) {
    let detail: unknown = null;
    try {
      const errBody = (await res.json()) as { detail?: unknown };
      detail = errBody?.detail ?? errBody;
    } catch {
      detail = null;
    }
    throw new Error(
      formatApiErrorDetail(detail, `Download failed (HTTP ${res.status}).`)
    );
  }

  const contentType = (res.headers.get("content-type") || "").toLowerCase();
  if (isZipDownload && contentType.includes("application/json")) {
    const payload = (await res.json()) as {
      download_url?: string;
      filename?: string;
    };
    if (payload?.download_url) {
      const anchor = document.createElement("a");
      anchor.href = payload.download_url;
      anchor.download = payload.filename || filename;
      anchor.rel = "noopener noreferrer";
      anchor.style.display = "none";
      document.body.appendChild(anchor);
      anchor.click();
      document.body.removeChild(anchor);
      return;
    }
  }

  const blob = await res.blob();
  const objectUrl = URL.createObjectURL(blob);
  try {
    const anchor = document.createElement("a");
    anchor.href = objectUrl;
    anchor.download = filename;
    anchor.style.display = "none";
    document.body.appendChild(anchor);
    anchor.click();
    document.body.removeChild(anchor);
  } finally {
    setTimeout(() => {
      URL.revokeObjectURL(objectUrl);
    }, 1000);
  }
}
