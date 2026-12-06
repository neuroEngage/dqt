import React from "react";
import { NavLink, Outlet } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import {
  Activity,
  CheckCircle2,
  Database,
  FileBarChart2,
  GitCompare,
  LogOut,
  Search,
  ShieldCheck,
  Table2,
  Wrench,
} from "lucide-react";
import { apiClient, unwrap } from "../api/client";
import { useAuth } from "../context/AuthContext";
import { useWorkbench } from "../context/WorkbenchContext";
import { useToast } from "../context/ToastContext";
import { ApiError } from "../api/errorMessages";
import { TruncatedText } from "./States";

const WORKFLOW_STEPS = [
  { to: "/connect", label: "Connect", icon: Database },
  { to: "/discover", label: "Discover", icon: Table2 },
  { to: "/profile", label: "Profile", icon: Activity },
  { to: "/assess", label: "Assess", icon: ShieldCheck },
  { to: "/investigate", label: "Investigate", icon: Search },
  { to: "/fix", label: "Fix", icon: Wrench },
  { to: "/compare", label: "Compare", icon: GitCompare },
  { to: "/report", label: "Report", icon: FileBarChart2 },
] as const;

const ENV_BADGE_CLASSES: Record<string, string> = {
  production: "bg-red-100 text-red-800 border-red-200",
  staging: "bg-amber-100 text-amber-800 border-amber-200",
  development: "bg-green-100 text-green-800 border-green-200",
};

export function AppShell() {
  const { principal, logout, switchWorkspace } = useAuth();
  const { activeConnection } = useWorkbench();
  const toast = useToast();

  const workspacesQuery = useQuery({
    queryKey: ["workspaces"],
    queryFn: () => unwrap(apiClient.GET("/api/v1/workspaces")),
    staleTime: 60_000,
  });

  const handleWorkspaceChange = async (
    e: React.ChangeEvent<HTMLSelectElement>,
  ) => {
    const nextId = e.target.value;
    if (!nextId || nextId === principal?.workspace_id) return;
    try {
      await switchWorkspace(nextId);
      toast.success("Switched workspace");
    } catch (err) {
      toast.error(
        err instanceof ApiError
          ? err.userMessage
          : "Failed to switch workspace",
      );
    }
  };

  const env = activeConnection?.environment ?? "development";
  const envBadge =
    ENV_BADGE_CLASSES[env] ?? "bg-slate-100 text-slate-700 border-slate-200";

  return (
    <div className="min-h-screen flex bg-slate-50 text-slate-900">
      <aside
        aria-label="Workflow navigation"
        className="w-60 shrink-0 border-r border-slate-200 bg-white flex flex-col"
      >
        <div className="h-14 flex items-center gap-2 px-4 border-b border-slate-200">
          <CheckCircle2
            className="h-5 w-5 text-blue-600 shrink-0"
            aria-hidden="true"
          />
          <span className="font-semibold text-sm tracking-tight text-slate-900 truncate">
            DQ Workbench
          </span>
        </div>

        <nav className="flex-1 p-3 space-y-1">
          <p className="px-2.5 pb-1 text-xs font-semibold uppercase tracking-wider text-slate-400">
            Workflow
          </p>
          {WORKFLOW_STEPS.map(({ to, label, icon: Icon }, idx) => (
            <NavLink
              key={to}
              to={to}
              className={({ isActive }) =>
                `flex items-center gap-2.5 rounded-md px-2.5 py-2 text-sm font-medium transition-colors ${
                  isActive
                    ? "bg-blue-50 text-blue-700"
                    : "text-slate-700 hover:bg-slate-100 hover:text-slate-900"
                }`
              }
            >
              <span className="text-xs font-mono text-slate-400 w-4 text-right">
                {idx + 1}.
              </span>
              <Icon className="h-4 w-4 shrink-0" aria-hidden="true" />
              <span className="truncate">{label}</span>
            </NavLink>
          ))}
        </nav>
      </aside>

      <div className="flex-1 min-w-0 flex flex-col">
        <header className="h-14 border-b border-slate-200 bg-white px-6 flex items-center justify-between gap-4">
          <div className="flex items-center gap-3 min-w-0">
            {activeConnection ? (
              <>
                <div className="flex items-center gap-2 min-w-0 max-w-xs">
                  <Database
                    className="h-4 w-4 text-slate-500 shrink-0"
                    aria-hidden="true"
                  />
                  <TruncatedText
                    text={activeConnection.name}
                    className="text-sm font-medium text-slate-800"
                  />
                </div>
                <span
                  className={`inline-flex items-center rounded-full border px-2.5 py-0.5 text-xs font-medium capitalize shrink-0 ${envBadge}`}
                >
                  {activeConnection.environment}
                </span>
              </>
            ) : (
              <span className="text-sm text-slate-500">
                No active connection
              </span>
            )}
          </div>

          <div className="flex items-center gap-4 shrink-0">
            <div className="flex items-center gap-2">
              <label
                htmlFor="workspace-switcher"
                className="text-xs font-medium text-slate-600"
              >
                Workspace
              </label>
              <select
                id="workspace-switcher"
                value={principal?.workspace_id ?? ""}
                onChange={handleWorkspaceChange}
                disabled={workspacesQuery.isLoading}
                className="rounded-md border border-slate-300 bg-white px-2.5 py-1 text-sm text-slate-800 max-w-[180px] truncate"
              >
                {(workspacesQuery.data ?? []).map((ws) => (
                  <option key={ws.workspace_id} value={ws.workspace_id}>
                    {ws.name}
                  </option>
                ))}
                {!workspacesQuery.data?.length && principal?.workspace_id && (
                  <option value={principal.workspace_id}>
                    {principal.workspace_id}
                  </option>
                )}
              </select>
            </div>

            {principal && (
              <div className="flex items-center gap-3 border-l border-slate-200 pl-4">
                <div className="max-w-[160px]">
                  <TruncatedText
                    text={principal.email}
                    className="text-xs font-medium text-slate-700"
                  />
                </div>
                <button
                  type="button"
                  onClick={() => void logout()}
                  className="inline-flex items-center gap-1 rounded-md border border-slate-300 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50"
                >
                  <LogOut className="h-3.5 w-3.5" aria-hidden="true" />
                  Sign out
                </button>
              </div>
            )}
          </div>
        </header>

        <main className="flex-1 p-6 min-w-0">
          <Outlet />
        </main>
      </div>
    </div>
  );
}
