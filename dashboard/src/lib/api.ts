import { getStoredAuthToken } from "@/lib/auth-role";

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

export async function apiFetch(
  path: string,
  init: RequestInit & { jobId?: string } = {}
): Promise<Response> {
  const { jobId, headers: callerHeaders, ...restInit } = init;
  const mergedHeaders = new Headers(getAuthHeaders(jobId));
  if (callerHeaders) {
    const explicitHeaders = new Headers(callerHeaders);
    explicitHeaders.forEach((value, key) => {
      mergedHeaders.set(key, value);
    });
  }
  return fetch(apiUrl(path), {
    ...restInit,
    headers: mergedHeaders,
  });
}

export function buildDownloadUrl(
  jobId: string,
  endpoint: "download" | "report.json"
): string {
  const baseUrl = apiUrl(`/api/v1/jobs/${jobId}/${endpoint}`);
  const jobToken = getJobAccessToken(jobId);
  if (jobToken) {
    return `${baseUrl}?access_token=${encodeURIComponent(jobToken)}`;
  }
  return baseUrl;
}
