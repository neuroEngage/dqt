import React, { useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  CheckCircle2,
  Database,
  Loader2,
  Play,
  Save,
  Upload,
  AlertTriangle,
} from "lucide-react";
import { apiClient, getCsrfToken, unwrap } from "../api/client";
import { ApiError, GENERIC_ERROR_MESSAGE, parseApiError } from "../api/errorMessages";
import type { components } from "../api/schema";
import { useWorkbench, type ConnectionView } from "../context/WorkbenchContext";
import { useToast } from "../context/ToastContext";
import {
  EmptyState,
  ErrorState,
  LoadingState,
  TruncatedText,
} from "../components/States";

type Environment = components["schemas"]["Environment"];
type ConnectionTestResult = components["schemas"]["ConnectionTestResult"];
type UploadView = components["schemas"]["UploadView"];

interface FormState {
  name: string;
  environment: Environment;
  host: string;
  port: string;
  database: string;
  username: string;
  password: string;
  requireSsl: boolean;
  verifyCert: boolean;
}

const INITIAL_FORM: FormState = {
  name: "",
  environment: "development",
  host: "",
  port: "5432",
  database: "",
  username: "",
  password: "",
  requireSsl: true,
  verifyCert: true,
};

export function ConnectPage() {
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const { activeConnection, setActiveConnection } = useWorkbench();
  const toast = useToast();

  const [form, setForm] = useState<FormState>(INITIAL_FORM);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [savedFormId, setSavedFormId] = useState<string | null>(null);
  const [testResult, setTestResult] = useState<ConnectionTestResult | null>(
    null,
  );
  const [isSaving, setIsSaving] = useState(false);
  const [isTesting, setIsTesting] = useState(false);
  const [testingId, setTestingId] = useState<string | null>(null);
  const actionInFlightRef = useRef(false);

  // File upload state
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [delimiter, setDelimiter] = useState("");
  const [headerRow, setHeaderRow] = useState("1");
  const [isUploading, setIsUploading] = useState(false);
  const [uploadResult, setUploadResult] = useState<UploadView | null>(null);
  const uploadInFlightRef = useRef(false);

  const connectionsQuery = useQuery({
    queryKey: ["sources", "connections"],
    queryFn: () =>
      unwrap(
        apiClient.GET("/api/v1/sources/connections", {
          params: { query: { offset: 0, limit: 50 } },
        }),
      ),
  });

  const validateForm = (): boolean => {
    const errors: Record<string, string> = {};
    if (!form.name.trim()) errors.name = "Connection name is required.";
    if (!form.host.trim()) errors.host = "Host is required.";
    const portNum = Number(form.port);
    if (!Number.isInteger(portNum) || portNum < 1 || portNum > 65535) {
      errors.port = "Port must be between 1 and 65535.";
    }
    if (!form.database.trim()) errors.database = "Database name is required.";
    if (!form.username.trim()) errors.username = "Username is required.";
    setFieldErrors(errors);
    return Object.keys(errors).length === 0;
  };

  const createConnectionFromForm = async (): Promise<ConnectionView> => {
    const created = await unwrap(
      apiClient.POST("/api/v1/sources/connections", {
        body: {
          name: form.name.trim(),
          kind: "postgresql",
          environment: form.environment,
          host: form.host.trim(),
          port: Number(form.port),
          database: form.database.trim(),
          username: form.username.trim(),
          password: form.password || null,
          require_ssl: form.requireSsl,
          verify_cert: form.verifyCert,
          application_name: "dq-workbench",
          block_write_privileges: false,
          statement_timeout_ms: 30000,
          idle_timeout_ms: 60000,
        },
      }),
    );
    setSavedFormId(created.id);
    setActiveConnection(created);
    await queryClient.invalidateQueries({
      queryKey: ["sources", "connections"],
    });
    return created;
  };

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    if (actionInFlightRef.current) return;
    if (!validateForm()) return;

    actionInFlightRef.current = true;
    setIsSaving(true);
    setTestResult(null);
    try {
      const created = await createConnectionFromForm();
      toast.success(`Saved connection "${created.name}"`);
    } catch (err) {
      toast.error(
        err instanceof ApiError ? err.userMessage : GENERIC_ERROR_MESSAGE,
      );
    } finally {
      actionInFlightRef.current = false;
      setIsSaving(false);
    }
  };

  const handleTestForm = async () => {
    if (actionInFlightRef.current) return;
    if (!validateForm()) return;

    actionInFlightRef.current = true;
    setIsTesting(true);
    setTestResult(null);
    try {
      const targetId = savedFormId ?? (await createConnectionFromForm()).id;
      const result = await unwrap(
        apiClient.POST("/api/v1/sources/connections/{connection_id}/test", {
          params: { path: { connection_id: targetId } },
        }),
      );
      setTestResult(result);
      if (result.ok) {
        toast.success("Connection test succeeded");
      } else {
        toast.error(result.error_message || "Connection test failed");
      }
    } catch (err) {
      toast.error(
        err instanceof ApiError ? err.userMessage : GENERIC_ERROR_MESSAGE,
      );
    } finally {
      actionInFlightRef.current = false;
      setIsTesting(false);
    }
  };

  const handleTestSaved = async (conn: ConnectionView) => {
    if (actionInFlightRef.current) return;
    actionInFlightRef.current = true;
    setTestingId(conn.id);
    try {
      const result = await unwrap(
        apiClient.POST("/api/v1/sources/connections/{connection_id}/test", {
          params: { path: { connection_id: conn.id } },
        }),
      );
      setTestResult(result);
      if (result.ok) {
        toast.success(`"${conn.name}" connected (${result.latency_ms ?? 0} ms)`);
      } else {
        toast.error(result.error_message || `Test failed for "${conn.name}"`);
      }
    } catch (err) {
      toast.error(
        err instanceof ApiError ? err.userMessage : GENERIC_ERROR_MESSAGE,
      );
    } finally {
      actionInFlightRef.current = false;
      setTestingId(null);
    }
  };

  const handleUpload = async (e: React.FormEvent) => {
    e.preventDefault();
    if (uploadInFlightRef.current) return;
    if (!selectedFile) {
      toast.warning("Please choose a file to upload.");
      return;
    }

    uploadInFlightRef.current = true;
    setIsUploading(true);
    try {
      const formData = new FormData();
      formData.append("file", selectedFile);

      const params = new URLSearchParams();
      if (headerRow.trim()) params.set("header_row", headerRow.trim());
      if (delimiter.trim()) params.set("delimiter", delimiter.trim());

      const headers: Record<string, string> = {};
      const csrf = getCsrfToken();
      if (csrf) headers["x-csrf-token"] = csrf;

      const qs = params.toString();
      const response = await fetch(
        `/api/v1/sources/uploads${qs ? `?${qs}` : ""}`,
        {
          method: "POST",
          credentials: "include",
          headers,
          body: formData,
        },
      );
      const body = await response.json().catch(() => null);
      if (!response.ok) {
        throw parseApiError(response.status, body);
      }
      const uploaded = body as UploadView;
      setUploadResult(uploaded);
      toast.success(`Uploaded "${uploaded.filename}" (${uploaded.row_count} rows)`);
    } catch (err) {
      toast.error(
        err instanceof ApiError ? err.userMessage : GENERIC_ERROR_MESSAGE,
      );
    } finally {
      uploadInFlightRef.current = false;
      setIsUploading(false);
    }
  };

  const busy = isSaving || isTesting;

  return (
    <div className="space-y-6 max-w-6xl">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-xl font-semibold text-slate-900">
            Connect Data Source
          </h1>
          <p className="text-sm text-slate-600">
            Configure a read-only PostgreSQL connection or upload a flat file.
          </p>
        </div>

        <div className="flex items-center gap-2" aria-label="Supported connectors">
          <span className="inline-flex items-center gap-1.5 rounded-full bg-blue-50 border border-blue-200 px-3 py-1 text-xs font-medium text-blue-800">
            <Database className="h-3.5 w-3.5" aria-hidden="true" />
            PostgreSQL
          </span>
          <span className="inline-flex items-center gap-1.5 rounded-full bg-slate-100 border border-slate-200 px-3 py-1 text-xs font-medium text-slate-500">
            MySQL
            <span className="rounded bg-amber-100 px-1.5 py-0.5 text-[10px] font-semibold text-amber-800">
              Soon
            </span>
          </span>
          <span className="inline-flex items-center gap-1.5 rounded-full bg-slate-100 border border-slate-200 px-3 py-1 text-xs font-medium text-slate-500">
            SQL Server
            <span className="rounded bg-amber-100 px-1.5 py-0.5 text-[10px] font-semibold text-amber-800">
              Soon
            </span>
          </span>
        </div>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
        {/* PostgreSQL Connection Form */}
        <section
          aria-labelledby="pg-form-heading"
          className="lg:col-span-2 rounded-xl border border-slate-200 bg-white p-5 shadow-sm"
        >
          <h2
            id="pg-form-heading"
            className="text-base font-semibold text-slate-900 mb-4"
          >
            PostgreSQL Connection
          </h2>

          <form onSubmit={handleSave} noValidate className="space-y-4">
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
              <div>
                <label
                  htmlFor="conn-name"
                  className="block text-sm font-medium text-slate-700 mb-1"
                >
                  Connection Name
                </label>
                <input
                  id="conn-name"
                  type="text"
                  value={form.name}
                  onChange={(e) => {
                    setSavedFormId(null);
                    setForm({ ...form, name: e.target.value });
                  }}
                  placeholder="Analytics Warehouse"
                  className="w-full rounded-md border border-slate-300 px-3 py-2 text-sm"
                />
                {fieldErrors.name && (
                  <p className="mt-1 text-xs text-red-600">{fieldErrors.name}</p>
                )}
              </div>

              <div>
                <label
                  htmlFor="conn-env"
                  className="block text-sm font-medium text-slate-700 mb-1"
                >
                  Environment
                </label>
                <select
                  id="conn-env"
                  value={form.environment}
                  onChange={(e) => {
                    setSavedFormId(null);
                    setForm({
                      ...form,
                      environment: e.target.value as Environment,
                    });
                  }}
                  className="w-full rounded-md border border-slate-300 bg-white px-3 py-2 text-sm"
                >
                  <option value="development">development</option>
                  <option value="staging">staging</option>
                  <option value="production">production</option>
                </select>
              </div>
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
              <div className="sm:col-span-2">
                <label
                  htmlFor="conn-host"
                  className="block text-sm font-medium text-slate-700 mb-1"
                >
                  Host
                </label>
                <input
                  id="conn-host"
                  type="text"
                  value={form.host}
                  onChange={(e) => {
                    setSavedFormId(null);
                    setForm({ ...form, host: e.target.value });
                  }}
                  placeholder="db.internal.example.com"
                  className="w-full rounded-md border border-slate-300 px-3 py-2 text-sm"
                />
                {fieldErrors.host && (
                  <p className="mt-1 text-xs text-red-600">{fieldErrors.host}</p>
                )}
              </div>

              <div>
                <label
                  htmlFor="conn-port"
                  className="block text-sm font-medium text-slate-700 mb-1"
                >
                  Port
                </label>
                <input
                  id="conn-port"
                  type="number"
                  value={form.port}
                  onChange={(e) => {
                    setSavedFormId(null);
                    setForm({ ...form, port: e.target.value });
                  }}
                  className="w-full rounded-md border border-slate-300 px-3 py-2 text-sm"
                />
                {fieldErrors.port && (
                  <p className="mt-1 text-xs text-red-600">{fieldErrors.port}</p>
                )}
              </div>
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
              <div>
                <label
                  htmlFor="conn-database"
                  className="block text-sm font-medium text-slate-700 mb-1"
                >
                  Database
                </label>
                <input
                  id="conn-database"
                  type="text"
                  value={form.database}
                  onChange={(e) => {
                    setSavedFormId(null);
                    setForm({ ...form, database: e.target.value });
                  }}
                  placeholder="analytics"
                  className="w-full rounded-md border border-slate-300 px-3 py-2 text-sm"
                />
                {fieldErrors.database && (
                  <p className="mt-1 text-xs text-red-600">
                    {fieldErrors.database}
                  </p>
                )}
              </div>

              <div>
                <label
                  htmlFor="conn-username"
                  className="block text-sm font-medium text-slate-700 mb-1"
                >
                  Username
                </label>
                <input
                  id="conn-username"
                  type="text"
                  value={form.username}
                  onChange={(e) => {
                    setSavedFormId(null);
                    setForm({ ...form, username: e.target.value });
                  }}
                  placeholder="dq_readonly"
                  className="w-full rounded-md border border-slate-300 px-3 py-2 text-sm"
                />
                {fieldErrors.username && (
                  <p className="mt-1 text-xs text-red-600">
                    {fieldErrors.username}
                  </p>
                )}
              </div>

              <div>
                <label
                  htmlFor="conn-password"
                  className="block text-sm font-medium text-slate-700 mb-1"
                >
                  Password
                </label>
                <input
                  id="conn-password"
                  type="password"
                  value={form.password}
                  onChange={(e) => {
                    setSavedFormId(null);
                    setForm({ ...form, password: e.target.value });
                  }}
                  className="w-full rounded-md border border-slate-300 px-3 py-2 text-sm"
                />
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-6 pt-1">
              <label className="inline-flex items-center gap-2 text-sm text-slate-700">
                <input
                  type="checkbox"
                  checked={form.requireSsl}
                  onChange={(e) => {
                    setSavedFormId(null);
                    setForm({ ...form, requireSsl: e.target.checked });
                  }}
                  className="rounded border-slate-300 text-blue-600"
                />
                Require SSL
              </label>

              <label className="inline-flex items-center gap-2 text-sm text-slate-700">
                <input
                  type="checkbox"
                  checked={form.verifyCert}
                  onChange={(e) => {
                    setSavedFormId(null);
                    setForm({ ...form, verifyCert: e.target.checked });
                  }}
                  className="rounded border-slate-300 text-blue-600"
                />
                Verify SSL Certificate
              </label>
            </div>

            {testResult && (
              <div
                role="status"
                className={`rounded-lg border p-3 text-sm ${
                  testResult.ok
                    ? "bg-green-50 border-green-200 text-green-900"
                    : "bg-red-50 border-red-200 text-red-900"
                }`}
              >
                <div className="flex items-center gap-2 font-medium">
                  {testResult.ok ? (
                    <CheckCircle2 className="h-4 w-4 text-green-700" aria-hidden="true" />
                  ) : (
                    <AlertTriangle className="h-4 w-4 text-red-700" aria-hidden="true" />
                  )}
                  <span>
                    {testResult.ok ? "Connection verified" : "Connection failed"}
                  </span>
                </div>
                {testResult.ok ? (
                  <p className="mt-1 text-xs">
                    {testResult.server_version ?? "PostgreSQL"} ·{" "}
                    {testResult.latency_ms ?? 0} ms ·{" "}
                    {testResult.ssl_in_use ? "SSL active" : "No SSL"}
                    {testResult.has_write_privileges &&
                      " · Warning: user holds write privileges"}
                  </p>
                ) : (
                  <p className="mt-1 text-xs">
                    {testResult.error_message ?? "Unable to connect."}
                  </p>
                )}
              </div>
            )}

            <div className="flex items-center gap-3 pt-2">
              <button
                type="button"
                onClick={() => void handleTestForm()}
                disabled={busy}
                className="inline-flex items-center gap-1.5 rounded-md border border-slate-300 bg-white px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
              >
                {isTesting ? (
                  <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                ) : (
                  <Play className="h-4 w-4" aria-hidden="true" />
                )}
                {isTesting ? "Testing..." : "Test Connection"}
              </button>

              <button
                type="submit"
                disabled={busy}
                className="inline-flex items-center gap-1.5 rounded-md bg-blue-600 px-4 py-2 text-sm font-medium text-white hover:bg-blue-700 disabled:opacity-50"
              >
                {isSaving ? (
                  <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                ) : (
                  <Save className="h-4 w-4" aria-hidden="true" />
                )}
                {isSaving ? "Saving..." : "Save Connection"}
              </button>
            </div>
          </form>
        </section>

        {/* File Upload Form */}
        <section
          aria-labelledby="upload-heading"
          className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm"
        >
          <h2
            id="upload-heading"
            className="text-base font-semibold text-slate-900 mb-4"
          >
            Upload File
          </h2>
          <form onSubmit={handleUpload} className="space-y-4">
            <div>
              <label
                htmlFor="file-upload-input"
                className="block text-sm font-medium text-slate-700 mb-1"
              >
                Data File (CSV, TSV, Excel, JSON, Parquet)
              </label>
              <input
                id="file-upload-input"
                type="file"
                onChange={(e) =>
                  setSelectedFile(e.target.files?.[0] ?? null)
                }
                className="block w-full text-sm text-slate-600 file:mr-3 file:rounded-md file:border file:border-slate-300 file:bg-slate-50 file:px-3 file:py-1.5 file:text-xs file:font-medium file:text-slate-700 hover:file:bg-slate-100"
              />
            </div>

            <div className="grid grid-cols-2 gap-3">
              <div>
                <label
                  htmlFor="upload-header-row"
                  className="block text-xs font-medium text-slate-700 mb-1"
                >
                  Header Row
                </label>
                <input
                  id="upload-header-row"
                  type="number"
                  min={1}
                  value={headerRow}
                  onChange={(e) => setHeaderRow(e.target.value)}
                  className="w-full rounded-md border border-slate-300 px-2.5 py-1.5 text-sm"
                />
              </div>
              <div>
                <label
                  htmlFor="upload-delimiter"
                  className="block text-xs font-medium text-slate-700 mb-1"
                >
                  Delimiter (optional)
                </label>
                <input
                  id="upload-delimiter"
                  type="text"
                  maxLength={2}
                  value={delimiter}
                  onChange={(e) => setDelimiter(e.target.value)}
                  placeholder="auto"
                  className="w-full rounded-md border border-slate-300 px-2.5 py-1.5 text-sm"
                />
              </div>
            </div>

            <button
              type="submit"
              disabled={isUploading}
              className="w-full inline-flex items-center justify-center gap-1.5 rounded-md bg-slate-900 px-4 py-2 text-sm font-medium text-white hover:bg-slate-800 disabled:opacity-50"
            >
              {isUploading ? (
                <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
              ) : (
                <Upload className="h-4 w-4" aria-hidden="true" />
              )}
              {isUploading ? "Uploading..." : "Upload File"}
            </button>

            {uploadResult && (
              <div className="rounded-lg border border-green-200 bg-green-50 p-3 text-xs text-green-900">
                <TruncatedText
                  text={uploadResult.filename}
                  className="font-semibold"
                />
                <p className="mt-1">
                  {uploadResult.row_count} rows · {uploadResult.column_count}{" "}
                  columns · {uploadResult.format}
                </p>
              </div>
            )}
          </form>
        </section>
      </div>

      {/* Saved Connections */}
      <section aria-labelledby="saved-connections-heading" className="space-y-3">
        <h2
          id="saved-connections-heading"
          className="text-base font-semibold text-slate-900"
        >
          Saved Connections
        </h2>

        {connectionsQuery.isLoading ? (
          <LoadingState label="Loading saved connections..." />
        ) : connectionsQuery.isError ? (
          <ErrorState
            error={connectionsQuery.error}
            onRetry={() => void connectionsQuery.refetch()}
          />
        ) : !connectionsQuery.data?.items.length ? (
          <EmptyState
            title="No saved connections yet"
            description="Create a PostgreSQL connection above to start discovering tables."
          />
        ) : (
          <div className="overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm">
            <ul className="divide-y divide-slate-200">
              {connectionsQuery.data.items.map((conn) => {
                const isActive = activeConnection?.id === conn.id;
                return (
                  <li
                    key={conn.id}
                    className="flex flex-wrap items-center justify-between gap-4 px-4 py-3 hover:bg-slate-50"
                  >
                    <div className="min-w-0 flex-1 max-w-md">
                      <div className="flex items-center gap-2">
                        <TruncatedText
                          text={conn.name}
                          className="text-sm font-medium text-slate-900"
                        />
                        <span className="rounded-full bg-slate-100 px-2 py-0.5 text-xs font-medium text-slate-700 capitalize shrink-0">
                          {conn.environment}
                        </span>
                        {isActive && (
                          <span className="rounded-full bg-blue-100 px-2 py-0.5 text-xs font-medium text-blue-800 shrink-0">
                            Active
                          </span>
                        )}
                      </div>
                      <p className="text-xs text-slate-500 truncate">
                        {conn.host ?? "file"}:{conn.port ?? 5432}/
                        {conn.database ?? "-"}
                      </p>
                    </div>

                    <div className="flex items-center gap-2 shrink-0">
                      <button
                        type="button"
                        disabled={testingId === conn.id || busy}
                        onClick={() => void handleTestSaved(conn)}
                        className="rounded-md border border-slate-300 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                      >
                        {testingId === conn.id ? "Testing..." : "Test"}
                      </button>
                      <button
                        type="button"
                        onClick={() => {
                          setActiveConnection(conn);
                          navigate("/discover");
                        }}
                        className="rounded-md bg-blue-600 px-2.5 py-1 text-xs font-medium text-white hover:bg-blue-700"
                      >
                        Discover
                      </button>
                    </div>
                  </li>
                );
              })}
            </ul>
          </div>
        )}
      </section>
    </div>
  );
}
