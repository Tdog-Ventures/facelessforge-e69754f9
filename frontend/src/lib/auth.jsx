import React, { createContext, useCallback, useContext, useRef, useState } from "react";
import { api, API, formatApiError } from "./api";

const AuthContext = createContext(null);

export function AuthProvider({ children }) {
  // null = not checked yet, false = unauthenticated, object = user.
  // The session cookie is HttpOnly, so the landing page does not call
  // /users/me. Routes that need the session call loadSession().
  const [user, setUser] = useState(null);
  const started = useRef(false);

  const loadSession = useCallback(() => {
    if (started.current) return;
    started.current = true;
    (async () => {
      try {
        const token = localStorage.getItem("access_token");
        const headers = { Accept: "application/json" };
        if (token) headers.Authorization = `Bearer ${token}`;
        const res = await fetch(`${API}/users/me`, { headers, credentials: "include" });
        if (!res.ok) {
          if (res.status !== 401) {
            console.warn("/api/users/me returned", res.status, "- clearing auth state");
          }
          setUser(false);
          return;
        }
        setUser(await res.json());
      } catch (err) {
        console.error("Auth check failed:", err);
        setUser(false);
      }
    })();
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
    <AuthContext.Provider value={{ user, setUser, login, register, logout, loadSession }}>
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth() {
  return useContext(AuthContext);
}
