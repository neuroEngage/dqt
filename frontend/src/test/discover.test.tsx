import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";
import { renderApp } from "./renderWithProviders";
import { LONG_CONNECTION_NAME } from "./mocks/handlers";
import { server } from "./mocks/server";
import type { ConnectionView } from "../context/WorkbenchContext";

const ACTIVE_CONN: ConnectionView = {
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
};

describe("DiscoverPage", () => {
  it("supports server-side paging, search, schema filter, and column panel", async () => {
    const user = userEvent.setup();
    renderApp({
      initialEntries: ["/discover"],
      initialConnection: ACTIVE_CONN,
    });

    // Page 1 shows 1-20 of 25
    expect(await screen.findByText(/showing 1–20 of 25/i)).toBeInTheDocument();

    // Long table name truncated with title
    const longTable = screen.getByTitle(
      "customers_with_an_extremely_long_table_name_that_should_truncate_cleanly",
    );
    expect(longTable).toHaveClass("truncate");

    // Click table to load column panel
    await user.click(longTable);
    expect(await screen.findByText("customer_id")).toBeInTheDocument();
    expect(screen.getByText("PK")).toBeInTheDocument();
    expect(screen.getByText("FK")).toBeInTheDocument();
    expect(
      screen.getByTitle("public.organizations.id"),
    ).toBeInTheDocument();

    // Next page
    await user.click(screen.getByRole("button", { name: /next/i }));
    expect(await screen.findByText(/showing 21–25 of 25/i)).toBeInTheDocument();

    // Previous page
    await user.click(screen.getByRole("button", { name: /previous/i }));
    expect(await screen.findByText(/showing 1–20 of 25/i)).toBeInTheDocument();

    // Search filter
    const searchInput = screen.getByLabelText(/search tables/i);
    await user.type(searchInput, "table_22");
    expect(await screen.findByText("table_22")).toBeInTheDocument();
    expect(screen.getByText(/showing 1–1 of 1/i)).toBeInTheDocument();
  });

  it("shows error with retry and recovers when retried", async () => {
    let attempts = 0;
    server.use(
      http.get(
        "/api/v1/sources/connections/:connectionId/catalog/tables",
        () => {
          attempts += 1;
          if (attempts === 1) {
            return HttpResponse.json(
              { code: "QUERY_TIMEOUT", message: "timeout" },
              { status: 504 },
            );
          }
          return HttpResponse.json({
            items: [
              {
                schema_name: "public",
                name: "recovered_table",
                row_estimate: 42,
                column_count: 3,
                size_bytes: 1024,
              },
            ],
            total: 1,
            offset: 0,
            limit: 20,
          });
        },
      ),
    );

    const user = userEvent.setup();
    renderApp({
      initialEntries: ["/discover"],
      initialConnection: ACTIVE_CONN,
    });

    const retryBtn = await screen.findByRole("button", { name: /retry/i });
    expect(screen.getByRole("alert")).toHaveTextContent(/statement timeout/i);

    await user.click(retryBtn);
    await waitFor(() => {
      expect(screen.getByText("recovered_table")).toBeInTheDocument();
    });
  });
});
