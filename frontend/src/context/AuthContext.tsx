import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
} from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useLocation, useNavigate } from "react-router-dom";
import { apiClient, setCsrfToken, setOnUnauthorized, unwrap } from "../api/client";
import type { components } from "../api/schema";

export type Principal = components["schemas"]["Principal"];
export type LoginResponse = components["schemas"]["LoginResponse"];
export type WorkspaceSummary = components["schemas"]["WorkspaceSummary"];

interface AuthContextValue {
  principal: Principal | null;
  isLoading: boolean;
  isAuthenticated: boolean;
  login: (email: string, password: string) => Promise<Principal>;
  logout: () => Promise<void>;
  switchWorkspace: (workspaceId: string) => Promise<Principal>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const location = useLocation();

  const meQuery = useQuery({
    queryKey: ["auth", "me"],
    queryFn: () => unwrap(apiClient.GET("/api/v1/auth/me")),
    retry: false,
    staleTime: 60_000,
  });

  useEffect(() => {
    setOnUnauthorized(() => {
      setCsrfToken(null);
      queryClient.setQueryData(["auth", "me"], null);
      if (location.pathname !== "/login") {
        navigate("/login", { replace: true, state: { from: location } });
      }
    });
    return () => setOnUnauthorized(null);
  }, [location, navigate, queryClient]);

  const login = useCallback(
    async (email: string, password: string): Promise<Principal> => {
      const res = await unwrap(
        apiClient.POST("/api/v1/auth/login", {
          body: { email, password },
        }),
      );
      setCsrfToken(res.csrf_token);
      queryClient.setQueryData(["auth", "me"], res.principal);
      await queryClient.invalidateQueries({ queryKey: ["workspaces"] });
      return res.principal;
    },
    [queryClient],
  );

  const logout = useCallback(async () => {
    try {
      await unwrap(apiClient.POST("/api/v1/auth/logout"));
    } finally {
      setCsrfToken(null);
      queryClient.clear();
      navigate("/login", { replace: true });
    }
  }, [navigate, queryClient]);

  const switchWorkspace = useCallback(
    async (workspaceId: string): Promise<Principal> => {
      const updated = await unwrap(
        apiClient.POST("/api/v1/workspaces/switch", {
          body: { workspace_id: workspaceId },
        }),
      );
      queryClient.setQueryData(["auth", "me"], updated);
      await queryClient.invalidateQueries({
        predicate: (q) => q.queryKey[0] !== "auth" && q.queryKey[0] !== "workspaces",
      });
      return updated;
    },
    [queryClient],
  );

  const principal = meQuery.data ?? null;

  return (
    <AuthContext.Provider
      value={{
        principal,
        isLoading: meQuery.isLoading,
        isAuthenticated: Boolean(principal),
        login,
        logout,
        switchWorkspace,
      }}
    >
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error("useAuth must be used within AuthProvider");
  }
  return ctx;
}
