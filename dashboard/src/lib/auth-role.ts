import { useSyncExternalStore } from "react";

export type StudioRole = "orchestrator" | "worker";

export interface AuthUser {
  user_id: string;
  first_name: string;
  last_name: string;
  email: string;
  email_verified: boolean;
  auth_providers: string[];
  has_password: boolean;
  default_role: StudioRole;
  default_pool_id: string;
  avatar_url?: string | null;
  created_at?: string | null;
}

export interface AuthSession {
  token: string | null;
  user: AuthUser | null;
  role: StudioRole | null;
}

const ROLE_STORAGE_KEY = "daemon_role";
const JWT_STORAGE_KEY = "daemon_jwt_token";
const USER_STORAGE_KEY = "daemon_auth_user";
const AUTH_CHANGE_EVENT = "daemon-auth-change";

const EMPTY_SESSION: AuthSession = { token: null, user: null, role: null };
let cachedRawTuple = "";
let cachedSession: AuthSession = EMPTY_SESSION;

function readSessionSnapshot(): AuthSession {
  if (typeof window === "undefined") {
    return EMPTY_SESSION;
  }
  try {
    const rawToken = window.localStorage.getItem(JWT_STORAGE_KEY) || "";
    const rawUser = window.localStorage.getItem(USER_STORAGE_KEY) || "";
    const rawRole = window.localStorage.getItem(ROLE_STORAGE_KEY) || "";
    const tupleKey = `${rawToken}\u0000${rawUser}\u0000${rawRole}`;
    if (tupleKey === cachedRawTuple) {
      return cachedSession;
    }

    const token = rawToken.trim() || null;
    let user: AuthUser | null = null;
    if (rawUser.trim()) {
      try {
        user = JSON.parse(rawUser) as AuthUser;
      } catch {
        user = null;
      }
    }
    const role: StudioRole | null =
      rawRole === "orchestrator" || rawRole === "worker" ? rawRole : null;

    cachedRawTuple = tupleKey;
    cachedSession = { token, user, role };
    return cachedSession;
  } catch {
    return EMPTY_SESSION;
  }
}

function emitAuthChange(): void {
  if (typeof window !== "undefined") {
    window.dispatchEvent(new Event(AUTH_CHANGE_EVENT));
  }
}

export function getStoredAuthToken(): string | null {
  return readSessionSnapshot().token;
}

export function getStoredAuthUser(): AuthUser | null {
  return readSessionSnapshot().user;
}

export function getStoredRole(): StudioRole | null {
  return readSessionSnapshot().role;
}

export function setStoredRole(role: StudioRole | null): void {
  if (typeof window === "undefined") return;
  try {
    if (role === "orchestrator" || role === "worker") {
      window.localStorage.setItem(ROLE_STORAGE_KEY, role);
    } else {
      window.localStorage.removeItem(ROLE_STORAGE_KEY);
    }
    emitAuthChange();
  } catch {
    /* ignore storage restrictions */
  }
}

export function setAuthSession(
  token: string,
  user: AuthUser,
  role?: StudioRole
): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(JWT_STORAGE_KEY, token.trim());
    window.localStorage.setItem(USER_STORAGE_KEY, JSON.stringify(user));
    const resolvedRole: StudioRole =
      role ||
      (user.default_role === "worker" ? "worker" : "orchestrator");
    window.localStorage.setItem(ROLE_STORAGE_KEY, resolvedRole);
    emitAuthChange();
  } catch {
    /* ignore storage restrictions */
  }
}

export function updateStoredAuthUser(user: AuthUser, token?: string): void {
  if (typeof window === "undefined") return;
  try {
    if (token && token.trim()) {
      window.localStorage.setItem(JWT_STORAGE_KEY, token.trim());
    }
    window.localStorage.setItem(USER_STORAGE_KEY, JSON.stringify(user));
    emitAuthChange();
  } catch {
    /* ignore storage restrictions */
  }
}

export function clearAuthSession(): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.removeItem(JWT_STORAGE_KEY);
    window.localStorage.removeItem(USER_STORAGE_KEY);
    window.localStorage.removeItem(ROLE_STORAGE_KEY);
    emitAuthChange();
  } catch {
    /* ignore storage restrictions */
  }
}

function subscribeToAuth(callback: () => void): () => void {
  if (typeof window === "undefined") {
    return () => {};
  }
  const onStorage = (e: StorageEvent) => {
    if (
      e.key === null ||
      e.key === ROLE_STORAGE_KEY ||
      e.key === JWT_STORAGE_KEY ||
      e.key === USER_STORAGE_KEY
    ) {
      callback();
    }
  };
  const onAuthEvent = () => callback();
  window.addEventListener("storage", onStorage);
  window.addEventListener(AUTH_CHANGE_EVENT, onAuthEvent);
  return () => {
    window.removeEventListener("storage", onStorage);
    window.removeEventListener(AUTH_CHANGE_EVENT, onAuthEvent);
  };
}

export function useAuthSession(): AuthSession {
  return useSyncExternalStore(
    subscribeToAuth,
    readSessionSnapshot,
    () => EMPTY_SESSION
  );
}

export function useStoredRole(): StudioRole | null {
  return useAuthSession().role;
}

const emptySubscribe = () => () => {};

export function useIsClient(): boolean {
  return useSyncExternalStore(
    emptySubscribe,
    () => true,
    () => false
  );
}

export const PASSWORD_REQUIREMENTS_HINT =
  "Min 8 characters with uppercase, lowercase, number, and symbol (e.g. !@#$%).";

export function validatePasswordStrength(password: string): string | null {
  if (password.length < 8) {
    return "Password must be at least 8 characters long.";
  }
  if (/[\x00-\x1F\x7F]/.test(password)) {
    return "Password cannot contain control characters.";
  }
  if (!/[A-Z]/.test(password)) {
    return "Password must include at least one uppercase letter (A-Z).";
  }
  if (!/[a-z]/.test(password)) {
    return "Password must include at least one lowercase letter (a-z).";
  }
  if (!/[0-9]/.test(password)) {
    return "Password must include at least one number (0-9).";
  }
  if (!/[^A-Za-z0-9\s]/.test(password)) {
    return "Password must include at least one symbol (e.g. !@#$%).";
  }
  return null;
}
