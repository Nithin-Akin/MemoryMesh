"use client";

import { createContext, ReactNode, useCallback, useContext, useEffect, useMemo, useState } from "react";
import { apiFetch, clearAccessToken, readAccessToken, saveAccessToken } from "@/lib/api/client";
import { isCurrentUser, isLoginResponse } from "@/lib/api/guards";
import type { CurrentUser, LoginResponse } from "@/lib/api/types";

interface AuthContextValue {
  user: CurrentUser | null;
  ready: boolean;
  authenticated: boolean;
  login: (email: string, password: string, tenantSlug: string) => Promise<void>;
  logout: () => void;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<CurrentUser | null>(null);
  const [ready, setReady] = useState(false);

  const logout = useCallback(() => {
    clearAccessToken();
    setUser(null);
    setReady(true);
  }, []);

  useEffect(() => {
    const onExpired = () => logout();
    window.addEventListener("memorymesh:session-expired", onExpired);
    return () => window.removeEventListener("memorymesh:session-expired", onExpired);
  }, [logout]);

  useEffect(() => {
    if (!readAccessToken()) {
      // Synchronizes the initial client session state from sessionStorage.
      // eslint-disable-next-line react-hooks/set-state-in-effect
      setReady(true);
      return;
    }
    let active = true;
    apiFetch<CurrentUser>("/api/v1/auth/me", {}, { validate: isCurrentUser })
      .then((profile) => { if (active) setUser(profile); })
      .catch(() => { if (active) logout(); })
      .finally(() => { if (active) setReady(true); });
    return () => { active = false; };
  }, [logout]);

  const login = useCallback(async (email: string, password: string, tenantSlug: string) => {
    const result = await apiFetch<LoginResponse>(
      "/api/v1/auth/login",
      { method: "POST", body: JSON.stringify({ email, password, tenant_slug: tenantSlug }) },
      { anonymous: true, validate: isLoginResponse },
    );
    saveAccessToken(result.access_token);
    try {
      const profile = await apiFetch<CurrentUser>("/api/v1/auth/me", {}, { validate: isCurrentUser });
      setUser(profile);
      setReady(true);
    } catch (error) {
      clearAccessToken();
      throw error;
    }
  }, []);

  const value = useMemo(() => ({ user, ready, authenticated: Boolean(user), login, logout }), [user, ready, login, logout]);
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const value = useContext(AuthContext);
  if (!value) throw new Error("useAuth must be used inside AuthProvider");
  return value;
}
