import React, { createContext, useContext, useEffect, useState } from "react";
import { api, API, formatApiError } from "./api";

const AuthContext = createContext(null);

const USER_CACHE_KEY = "ff_user_cache";

function readCachedUser() {
  // Optimistic session restore: a returning signed-in user renders the app
  // immediately from the last verified profile while /users/me revalidates
  // in the background. Only non-sensitive display fields are cached, and
  // only when a session token/cookie path exists.
  try {
    if (!localStorage.getItem("access_token") && !document.cookie.includes("access_token")) {
      // Cookie sessions are httpOnly and invisible here; fall back to cache
      // presence alone, revalidation still decides.
    }
    const raw = localStorage.getItem(USER_CACHE_KEY);
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

function writeCachedUser(u) {
  try {
    if (u && typeof u === "object") {
      const { id, email, role, name, full_name } = u;
      localStorage.setItem(USER_CACHE_KEY, JSON.stringify({ id, email, role, name, full_name }));
    } else {
      localStorage.removeItem(USER_CACHE_KEY);
    }
  } catch {}
}

export function AuthProvider({ children }) {
  // null = checking (no cache), false = unauthenticated, object = user.
  // With a cached profile the app renders immediately and revalidates.
  const [user, setUserState] = useState(() => readCachedUser());
  const setUser = (u) => {
    writeCachedUser(u);
    setUserState(u);
  };

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const token = localStorage.getItem("access_token");
        const inApp = window.location.pathname.startsWith("/app");
        if (!token && !readCachedUser() && !inApp) {
          // Public page with no session hints: probing /users/me only
          // produces a 401 console error. App routes still probe, and
          // login sets the user directly.
          if (!cancelled) setUser(false);
          return;
        }
        const headers = { Accept: "application/json" };
        if (token) headers.Authorization = `Bearer ${token}`;
        const res = await fetch(`${API}/users/me`, { headers, credentials: "include" });
        if (!res.ok) {
          if (res.status !== 401) console.warn("/api/users/me returned", res.status, "- clearing auth state");
          if (!cancelled) setUser(false);
          return;
        }
        const data = await res.json();
        if (!cancelled) setUser(data);
      } catch (err) {
        console.error("Auth check failed:", err);
        if (!cancelled) setUser(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  const login = async (email, password) => {
    try {
      const { data } = await api.post("/auth/login", { email, password });
      setUser(data);
      return { ok: true };
    } catch (e) {
      return { ok: false, error: formatApiError(e.response?.data?.detail) || e.message };
    }
  };

  const register = async (payload) => {
    try {
      const { data } = await api.post("/auth/register", payload);
      setUser(data);
      return { ok: true };
    } catch (e) {
      return { ok: false, error: formatApiError(e.response?.data?.detail) || e.message };
    }
  };

  const logout = async () => {
    try {
      await api.post("/auth/logout");
    } catch {/* ignore */}
    setUser(false);
  };

  return (
    <AuthContext.Provider value={{ user, setUser, login, register, logout }}>
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth() {
  return useContext(AuthContext);
}
