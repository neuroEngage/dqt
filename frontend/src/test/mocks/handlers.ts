import { http, HttpResponse } from "msw";
import type { components } from "../../api/schema";

type Principal = components["schemas"]["Principal"];
type WorkspaceSummary = components["schemas"]["WorkspaceSummary"];
type ConnectionView = components["schemas"]["ConnectionView"];
type TableInfo = components["schemas"]["TableInfo"];
type ColumnInfo = components["schemas"]["ColumnInfo"];

export const MOCK_WORKSPACES: WorkspaceSummary[] = [
  { workspace_id: "ws_1", name: "Core Analytics", slug: "core-analytics" },
  { workspace_id: "ws_2", name: "Finance Staging", slug: "finance-staging" },
];

export const LONG_CONNECTION_NAME =
  "Very_Long_Production_Analytics_PostgreSQL_Warehouse_Connection_Name_Exceeding_Container";

export const MOCK_TABLES: TableInfo[] = Array.from({ length: 25 }, (_, i) => ({
  schema_name: i < 15 ? "public" : "analytics",
  name:
    i === 0
      ? "customers_with_an_extremely_long_table_name_that_should_truncate_cleanly"
      : `table_${String(i + 1).padStart(2, "0")}`,
  row_estimate: (i + 1) * 1000,
  column_count: 5 + (i % 4),
  size_bytes: (i + 1) * 65536,
}));

export const MOCK_COLUMNS: Record<string, ColumnInfo[]> = {
  "public.customers_with_an_extremely_long_table_name_that_should_truncate_cleanly":
    [
      {
        name: "customer_id",
        data_type: "uuid",
        nullable: false,
        is_pk: true,
        is_fk: false,
        is_unique: true,
        references: null,
      },
      {
        name: "organization_account_identifier_long_column_name",
        data_type: "bigint",
        nullable: false,
        is_pk: false,
        is_fk: true,
        is_unique: false,
        references: "public.organizations.id",
      },
      {
        name: "email",
        data_type: "text",
        nullable: true,
        is_pk: false,
        is_fk: false,
        is_unique: true,
        references: null,
      },
    ],
};

interface MockState {
  authenticated: boolean;
  workspaceId: string;
  connections: ConnectionView[];
}

let state: MockState = createInitialState();

function createInitialState(): MockState {
  return {
    authenticated: true,
    workspaceId: "ws_1",
    connections: [
      {
        id: "conn_1",
        workspace_id: "ws_1",
        name: LONG_CONNECTION_NAME,
        kind: "postgresql",
        environment: "production",
        host: "pg-prod.internal",
        port: 5432,
        database: "warehouse",
        username: "dq_readonly",
        require_ssl: true,
        verify_cert: true,
        statement_timeout_ms: 30000,
        idle_timeout_ms: 60000,
        application_name: "dq-workbench",
        block_write_privileges: true,
      },
    ],
  };
}

export function resetMockState(overrides?: Partial<MockState>): void {
  state = { ...createInitialState(), ...overrides };
}

function currentPrincipal(): Principal {
  return {
    user_id: "usr_1",
    email: "analyst@example.com",
    is_admin: false,
    workspace_id: state.workspaceId,
    roles: ["analyst"],
  };
}

export const handlers = [
  http.get("/api/v1/auth/me", () => {
    if (!state.authenticated) {
      return HttpResponse.json(
        { code: "UNAUTHENTICATED", message: "Not authenticated" },
        { status: 401 },
      );
    }
    return HttpResponse.json(currentPrincipal());
  }),

  http.post("/api/v1/auth/login", async ({ request }) => {
    const body = (await request.json()) as { email: string; password: string };
    if (body.password === "wrong-password") {
      return HttpResponse.json(
        { code: "AUTH_FAILED", message: "Invalid credentials" },
        { status: 401 },
      );
    }
    state.authenticated = true;
    return HttpResponse.json({
      principal: currentPrincipal(),
      csrf_token: "csrf_test_token_123",
    });
  }),

  http.post("/api/v1/auth/logout", () => {
    state.authenticated = false;
    return new HttpResponse(null, { status: 204 });
  }),

  http.get("/api/v1/workspaces", () => {
    if (!state.authenticated) {
      return HttpResponse.json(
        { code: "UNAUTHENTICATED", message: "Not authenticated" },
        { status: 401 },
      );
    }
    return HttpResponse.json(MOCK_WORKSPACES);
  }),

  http.post("/api/v1/workspaces/switch", async ({ request }) => {
    const body = (await request.json()) as { workspace_id: string };
    state.workspaceId = body.workspace_id;
    return HttpResponse.json(currentPrincipal());
  }),

  http.get("/api/v1/sources/connections", ({ request }) => {
    const url = new URL(request.url);
    const offset = Number(url.searchParams.get("offset") ?? "0");
    const limit = Number(url.searchParams.get("limit") ?? "50");
    return HttpResponse.json({
      items: state.connections.slice(offset, offset + limit),
      total: state.connections.length,
      offset,
      limit,
    });
  }),

  http.post("/api/v1/sources/connections", async ({ request }) => {
    const body = (await request.json()) as Record<string, unknown>;
    const created: ConnectionView = {
      id: `conn_${state.connections.length + 1}`,
      workspace_id: state.workspaceId,
      name: String(body.name ?? "New Connection"),
      kind: "postgresql",
      environment: (body.environment as ConnectionView["environment"]) ?? "development",
      host: String(body.host ?? "localhost"),
      port: Number(body.port ?? 5432),
      database: String(body.database ?? "postgres"),
      username: String(body.username ?? "dq_readonly"),
      require_ssl: Boolean(body.require_ssl ?? true),
      verify_cert: Boolean(body.verify_cert ?? true),
      statement_timeout_ms: 30000,
      idle_timeout_ms: 60000,
      application_name: "dq-workbench",
      block_write_privileges: false,
    };
    state.connections.push(created);
    return HttpResponse.json(created, { status: 201 });
  }),

  http.post("/api/v1/sources/connections/:connectionId/test", () => {
    return HttpResponse.json({
      ok: true,
      server_version: "PostgreSQL 16.4",
      latency_ms: 14,
      ssl_in_use: true,
      has_write_privileges: false,
      error_code: null,
      error_message: null,
    });
  }),

  http.post("/api/v1/sources/connections/:connectionId/catalog/refresh", () => {
    return HttpResponse.json({ refreshed: true });
  }),

  http.get(
    "/api/v1/sources/connections/:connectionId/catalog/tables",
    ({ request }) => {
      const url = new URL(request.url);
      const search = (url.searchParams.get("search") ?? "").toLowerCase();
      const schema = url.searchParams.get("schema") ?? "";
      const offset = Number(url.searchParams.get("offset") ?? "0");
      const limit = Number(url.searchParams.get("limit") ?? "20");

      const filtered = MOCK_TABLES.filter((t) => {
        if (schema && t.schema_name !== schema) return false;
        if (search && !t.name.toLowerCase().includes(search)) return false;
        return true;
      });

      return HttpResponse.json({
        items: filtered.slice(offset, offset + limit),
        total: filtered.length,
        offset,
        limit,
      });
    },
  ),

  http.get(
    "/api/v1/sources/connections/:connectionId/catalog/tables/:schemaName/:tableName/columns",
    ({ params }) => {
      const key = `${params.schemaName}.${params.tableName}`;
      const cols = MOCK_COLUMNS[key] ?? [
        {
          name: "id",
          data_type: "integer",
          nullable: false,
          is_pk: true,
          is_fk: false,
          is_unique: true,
          references: null,
        },
      ];
      return HttpResponse.json(cols);
    },
  ),

  http.post("/api/v1/sources/uploads", () => {
    return HttpResponse.json({
      id: "up_1",
      workspace_id: state.workspaceId,
      filename: "customers.csv",
      content_hash: "abc123",
      format: "csv",
      size_bytes: 2048,
      row_count: 150,
      column_count: 6,
      reused: false,
    });
  }),

  http.get("/api/v1/jobs/:jobId", ({ params }) => {
    return HttpResponse.json({
      job_id: String(params.jobId),
      kind: "profile_dataset",
      status: "running",
      progress_pct: 45,
      current_step: 4,
      total_steps: 10,
      message: "Profiling 4 of 10 columns",
      result_ref: null,
      error_code: null,
    });
  }),
];
