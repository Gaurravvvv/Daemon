import { useSyncExternalStore } from "react";

export type StudioRole = "orchestrator" | "worker";

const ROLE_STORAGE_KEY = "daemon_role";
const ROLE_CHANGE_EVENT = "daemon-role-change";

export function getStoredRole(): StudioRole | null {
  if (typeof window === "undefined") {
    return null;
  }
  try {
    const raw = window.localStorage.getItem(ROLE_STORAGE_KEY);
    if (raw === "orchestrator" || raw === "worker") {
      return raw;
    }
    return null;
  } catch {
    return null;
  }
}

export function setStoredRole(role: StudioRole | null): void {
  if (typeof window === "undefined") {
    return;
  }
  try {
    if (role === "orchestrator" || role === "worker") {
      window.localStorage.setItem(ROLE_STORAGE_KEY, role);
    } else {
      window.localStorage.removeItem(ROLE_STORAGE_KEY);
    }
    window.dispatchEvent(new Event(ROLE_CHANGE_EVENT));
  } catch {
    /* ignore storage errors in restricted environments */
  }
}

function subscribeToRole(callback: () => void): () => void {
  if (typeof window === "undefined") {
    return () => {};
  }
  const onStorage = (e: StorageEvent) => {
    if (e.key === null || e.key === ROLE_STORAGE_KEY) {
      callback();
    }
  };
  const onRoleChange = () => callback();
  window.addEventListener("storage", onStorage);
  window.addEventListener(ROLE_CHANGE_EVENT, onRoleChange);
  return () => {
    window.removeEventListener("storage", onStorage);
    window.removeEventListener(ROLE_CHANGE_EVENT, onRoleChange);
  };
}

export function useStoredRole(): StudioRole | null {
  return useSyncExternalStore(
    subscribeToRole,
    getStoredRole,
    () => null
  );
}

const emptySubscribe = () => () => {};

export function useIsClient(): boolean {
  return useSyncExternalStore(
    emptySubscribe,
    () => true,
    () => false
  );
}
