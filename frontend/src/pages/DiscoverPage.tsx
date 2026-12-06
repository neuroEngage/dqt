import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ChevronLeft,
  ChevronRight,
  KeyRound,
  Link2,
  RefreshCw,
  Search,
  Table2,
} from "lucide-react";
import { apiClient, unwrap } from "../api/client";
import { ApiError, GENERIC_ERROR_MESSAGE } from "../api/errorMessages";
import type { components } from "../api/schema";
import { useWorkbench } from "../context/WorkbenchContext";
import { useToast } from "../context/ToastContext";
import {
  EmptyState,
  ErrorState,
  LoadingState,
  TruncatedText,
} from "../components/States";

type TableInfo = components["schemas"]["TableInfo"];

const PAGE_LIMIT = 20;

export function DiscoverPage() {
  const { activeConnection } = useWorkbench();
  const queryClient = useQueryClient();
  const toast = useToast();

  const [search, setSearch] = useState("");
  const [schemaFilter, setSchemaFilter] = useState("");
  const [offset, setOffset] = useState(0);
  const [selectedTable, setSelectedTable] = useState<TableInfo | null>(null);
  const [isRefreshing, setIsRefreshing] = useState(false);

  const connectionId = activeConnection?.id ?? "";

  const tablesQuery = useQuery({
    queryKey: [
      "sources",
      "catalog",
      connectionId,
      { search, schema: schemaFilter, offset },
    ],
    enabled: Boolean(connectionId),
    queryFn: () =>
      unwrap(
        apiClient.GET(
          "/api/v1/sources/connections/{connection_id}/catalog/tables",
          {
            params: {
              path: { connection_id: connectionId },
              query: {
                search: search.trim() || undefined,
                schema: schemaFilter || undefined,
                offset,
                limit: PAGE_LIMIT,
              },
            },
          },
        ),
      ),
  });

  const columnsQuery = useQuery({
    queryKey: [
      "sources",
      "columns",
      connectionId,
      selectedTable?.schema_name,
      selectedTable?.name,
    ],
    enabled: Boolean(connectionId && selectedTable),
    queryFn: () =>
      unwrap(
        apiClient.GET(
          "/api/v1/sources/connections/{connection_id}/catalog/tables/{schema_name}/{table_name}/columns",
          {
            params: {
              path: {
                connection_id: connectionId,
                schema_name: selectedTable!.schema_name,
                table_name: selectedTable!.name,
              },
            },
          },
        ),
      ),
  });

  const schemas = useMemo(() => {
    const items = tablesQuery.data?.items ?? [];
    const set = new Set<string>();
    for (const item of items) {
      set.add(item.schema_name);
    }
    if (schemaFilter) set.add(schemaFilter);
    return Array.from(set).sort();
  }, [tablesQuery.data?.items, schemaFilter]);

  const handleRefresh = async () => {
    if (!connectionId || isRefreshing) return;
    setIsRefreshing(true);
    try {
      await unwrap(
        apiClient.POST(
          "/api/v1/sources/connections/{connection_id}/catalog/refresh",
          {
            params: { path: { connection_id: connectionId } },
          },
        ),
      );
      await queryClient.invalidateQueries({
        queryKey: ["sources", "catalog", connectionId],
      });
      toast.success("Catalog refreshed");
    } catch (err) {
      toast.error(
        err instanceof ApiError ? err.userMessage : GENERIC_ERROR_MESSAGE,
      );
    } finally {
      setIsRefreshing(false);
    }
  };

  if (!activeConnection) {
    return (
      <div className="max-w-2xl mx-auto mt-8">
        <EmptyState
          title="No active connection selected"
          description="Select or create a connection on the Connect page before discovering tables."
          action={
            <Link
              to="/connect"
              className="inline-flex items-center rounded-md bg-blue-600 px-4 py-2 text-sm font-medium text-white hover:bg-blue-700"
            >
              Go to Connect
            </Link>
          }
        />
      </div>
    );
  }

  const total = tablesQuery.data?.total ?? 0;
  const items = tablesQuery.data?.items ?? [];
  const hasPrev = offset > 0;
  const hasNext = offset + PAGE_LIMIT < total;

  return (
    <div className="space-y-5 max-w-6xl">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div className="min-w-0">
          <h1 className="text-xl font-semibold text-slate-900">
            Discover Catalog
          </h1>
          <p className="text-sm text-slate-600">
            Browse tables and inspect columns for{" "}
            <span className="font-medium text-slate-800" title={activeConnection.name}>
              {activeConnection.name}
            </span>
          </p>
        </div>

        <button
          type="button"
          onClick={() => void handleRefresh()}
          disabled={isRefreshing}
          className="inline-flex items-center gap-1.5 rounded-md border border-slate-300 bg-white px-3 py-1.5 text-sm font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
        >
          <RefreshCw
            className={`h-4 w-4 ${isRefreshing ? "animate-spin" : ""}`}
            aria-hidden="true"
          />
          {isRefreshing ? "Refreshing..." : "Refresh Catalog"}
        </button>
      </div>

      {/* Filters */}
      <div className="flex flex-wrap items-end gap-4 rounded-xl border border-slate-200 bg-white p-4">
        <div className="flex-1 min-w-[220px]">
          <label
            htmlFor="discover-search"
            className="block text-xs font-medium text-slate-700 mb-1"
          >
            Search tables
          </label>
          <div className="relative">
            <Search
              className="h-4 w-4 text-slate-400 absolute left-3 top-2.5"
              aria-hidden="true"
            />
            <input
              id="discover-search"
              type="search"
              value={search}
              onChange={(e) => {
                setSearch(e.target.value);
                setOffset(0);
              }}
              placeholder="Filter by table name..."
              className="w-full rounded-md border border-slate-300 pl-9 pr-3 py-1.5 text-sm"
            />
          </div>
        </div>

        <div className="w-48">
          <label
            htmlFor="discover-schema"
            className="block text-xs font-medium text-slate-700 mb-1"
          >
            Schema
          </label>
          <select
            id="discover-schema"
            value={schemaFilter}
            onChange={(e) => {
              setSchemaFilter(e.target.value);
              setOffset(0);
            }}
            className="w-full rounded-md border border-slate-300 bg-white px-2.5 py-1.5 text-sm"
          >
            <option value="">All schemas</option>
            {schemas.map((s) => (
              <option key={s} value={s}>
                {s}
              </option>
            ))}
          </select>
        </div>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
        {/* Table List */}
        <section
          aria-labelledby="table-list-heading"
          className="lg:col-span-2 space-y-3"
        >
          <h2 id="table-list-heading" className="sr-only">
            Tables
          </h2>

          {tablesQuery.isLoading ? (
            <LoadingState label="Loading catalog tables..." />
          ) : tablesQuery.isError ? (
            <ErrorState
              error={tablesQuery.error}
              onRetry={() => void tablesQuery.refetch()}
            />
          ) : items.length === 0 ? (
            <EmptyState
              title="No tables found"
              description="Try clearing your search or schema filter, or refresh the catalog."
            />
          ) : (
            <div className="overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm">
              <table className="min-w-full divide-y divide-slate-200 text-sm">
                <thead className="bg-slate-50 text-left text-xs font-semibold text-slate-600">
                  <tr>
                    <th className="px-4 py-2.5">Table</th>
                    <th className="px-4 py-2.5">Schema</th>
                    <th className="px-4 py-2.5 text-right">Rows (est.)</th>
                    <th className="px-4 py-2.5 text-right">Columns</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {items.map((tbl) => {
                    const isSelected =
                      selectedTable?.schema_name === tbl.schema_name &&
                      selectedTable?.name === tbl.name;
                    return (
                      <tr
                        key={`${tbl.schema_name}.${tbl.name}`}
                        className={`cursor-pointer transition-colors ${
                          isSelected ? "bg-blue-50" : "hover:bg-slate-50"
                        }`}
                      >
                        <td className="px-4 py-2.5 max-w-[220px]">
                          <button
                            type="button"
                            onClick={() => setSelectedTable(tbl)}
                            className="flex items-center gap-2 text-left font-medium text-slate-900 w-full min-w-0"
                          >
                            <Table2
                              className="h-4 w-4 text-slate-400 shrink-0"
                              aria-hidden="true"
                            />
                            <TruncatedText text={tbl.name} />
                          </button>
                        </td>
                        <td className="px-4 py-2.5 max-w-[140px] text-slate-600">
                          <TruncatedText text={tbl.schema_name} />
                        </td>
                        <td className="px-4 py-2.5 text-right text-slate-600 tabular-nums">
                          {tbl.row_estimate !== null &&
                          tbl.row_estimate !== undefined &&
                          tbl.row_estimate >= 0
                            ? tbl.row_estimate.toLocaleString()
                            : "Unknown"}
                        </td>
                        <td className="px-4 py-2.5 text-right text-slate-600 tabular-nums">
                          {tbl.column_count ?? "-"}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>

              {/* Pagination */}
              <div className="flex items-center justify-between border-t border-slate-200 bg-slate-50 px-4 py-2.5 text-xs text-slate-600">
                <span>
                  Showing {offset + 1}–{Math.min(offset + items.length, total)}{" "}
                  of {total}
                </span>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    disabled={!hasPrev}
                    onClick={() =>
                      setOffset((prev) => Math.max(0, prev - PAGE_LIMIT))
                    }
                    className="inline-flex items-center gap-1 rounded border border-slate-300 bg-white px-2.5 py-1 font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-40"
                  >
                    <ChevronLeft className="h-3.5 w-3.5" aria-hidden="true" />
                    Previous
                  </button>
                  <button
                    type="button"
                    disabled={!hasNext}
                    onClick={() => setOffset((prev) => prev + PAGE_LIMIT)}
                    className="inline-flex items-center gap-1 rounded border border-slate-300 bg-white px-2.5 py-1 font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-40"
                  >
                    Next
                    <ChevronRight className="h-3.5 w-3.5" aria-hidden="true" />
                  </button>
                </div>
              </div>
            </div>
          )}
        </section>

        {/* Column Panel */}
        <aside
          aria-labelledby="column-panel-heading"
          className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm h-fit"
        >
          <h2
            id="column-panel-heading"
            className="text-sm font-semibold text-slate-900 mb-3"
          >
            Columns
          </h2>

          {!selectedTable ? (
            <EmptyState
              title="Select a table"
              description="Click any table in the list to inspect its columns and keys."
            />
          ) : columnsQuery.isLoading ? (
            <LoadingState label="Loading columns..." />
          ) : columnsQuery.isError ? (
            <ErrorState
              error={columnsQuery.error}
              onRetry={() => void columnsQuery.refetch()}
            />
          ) : !columnsQuery.data?.length ? (
            <EmptyState title="No columns returned" />
          ) : (
            <div className="space-y-3">
              <div className="rounded-md bg-slate-50 px-3 py-2 text-xs text-slate-700">
                <TruncatedText
                  text={`${selectedTable.schema_name}.${selectedTable.name}`}
                  className="font-semibold text-slate-900"
                />
              </div>
              <ul className="divide-y divide-slate-100 max-h-[420px] overflow-y-auto">
                {columnsQuery.data.map((col) => (
                  <li key={col.name} className="py-2 text-xs space-y-1">
                    <div className="flex items-center justify-between gap-2">
                      <div className="min-w-0 flex-1 font-medium text-slate-900">
                        <TruncatedText text={col.name} />
                      </div>
                      <span className="font-mono text-[11px] text-slate-600 shrink-0">
                        {col.data_type}
                      </span>
                    </div>
                    <div className="flex flex-wrap items-center gap-1.5">
                      {col.is_pk && (
                        <span className="inline-flex items-center gap-0.5 rounded bg-amber-100 px-1.5 py-0.5 text-[10px] font-semibold text-amber-800">
                          <KeyRound className="h-2.5 w-2.5" aria-hidden="true" />
                          PK
                        </span>
                      )}
                      {col.is_fk && (
                        <span className="inline-flex items-center gap-0.5 rounded bg-blue-100 px-1.5 py-0.5 text-[10px] font-semibold text-blue-800">
                          <Link2 className="h-2.5 w-2.5" aria-hidden="true" />
                          FK
                        </span>
                      )}
                      {col.is_unique && !col.is_pk && (
                        <span className="rounded bg-green-100 px-1.5 py-0.5 text-[10px] font-semibold text-green-800">
                          UNIQUE
                        </span>
                      )}
                      {!col.nullable && (
                        <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] font-medium text-slate-700">
                          NOT NULL
                        </span>
                      )}
                      {col.references && (
                        <span
                          className="text-[10px] text-slate-500 truncate max-w-[180px]"
                          title={col.references}
                        >
                          → {col.references}
                        </span>
                      )}
                    </div>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </aside>
      </div>
    </div>
  );
}
