import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { delay, http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";
import { renderApp } from "./renderWithProviders";
import { LONG_CONNECTION_NAME } from "./mocks/handlers";
import { server } from "./mocks/server";

describe("ConnectPage", () => {
  it("renders PostgreSQL form with labels, Soon chips, and truncates long saved connection names with title", async () => {
    renderApp({ initialEntries: ["/connect"] });

    expect(
      await screen.findByLabelText(/connection name/i),
    ).toBeInTheDocument();
    expect(screen.getByLabelText(/^host$/i)).toBeInTheDocument();
    expect(screen.getByLabelText(/^port$/i)).toBeInTheDocument();
    expect(screen.getByLabelText(/^database$/i)).toBeInTheDocument();
    expect(screen.getByLabelText(/^username$/i)).toBeInTheDocument();
    expect(screen.getByLabelText(/^password$/i)).toBeInTheDocument();

    // Soon chips
    expect(screen.getByText("MySQL")).toBeInTheDocument();
    expect(screen.getByText("SQL Server")).toBeInTheDocument();
    expect(screen.getAllByText("Soon")).toHaveLength(2);

    // Long name truncated with title attribute
    const longNameEl = await screen.findByTitle(LONG_CONNECTION_NAME);
    expect(longNameEl).toBeInTheDocument();
    expect(longNameEl).toHaveClass("truncate");
  });

  it("protects Save and Test against double-submit", async () => {
    let createCalls = 0;
    server.use(
      http.post("/api/v1/sources/connections", async () => {
        createCalls += 1;
        await delay(80);
        return HttpResponse.json(
          {
            id: "conn_new",
            workspace_id: "ws_1",
            name: "Staging PG",
            kind: "postgresql",
            environment: "staging",
            host: "pg-staging.internal",
            port: 5432,
            database: "analytics",
            username: "dq_readonly",
            require_ssl: true,
            verify_cert: true,
            statement_timeout_ms: 30000,
            idle_timeout_ms: 60000,
            application_name: "dq-workbench",
            block_write_privileges: false,
          },
          { status: 201 },
        );
      }),
    );

    const user = userEvent.setup();
    renderApp({ initialEntries: ["/connect"] });

    await user.type(await screen.findByLabelText(/connection name/i), "Staging PG");
    await user.type(screen.getByLabelText(/^host$/i), "pg-staging.internal");
    await user.type(screen.getByLabelText(/^database$/i), "analytics");
    await user.type(screen.getByLabelText(/^username$/i), "dq_readonly");

    const saveBtn = screen.getByRole("button", { name: /save connection/i });
    await user.dblClick(saveBtn);

    await waitFor(() => {
      expect(screen.getByText(/saved connection "staging pg"/i)).toBeInTheDocument();
    });
    expect(createCalls).toBe(1);
  });

  it("tests connection and uploads a file", async () => {
    const user = userEvent.setup();
    renderApp({ initialEntries: ["/connect"] });

    const testBtns = await screen.findAllByRole("button", { name: /^test$/i });
    await user.click(testBtns[0]);

    expect(await screen.findByText(/connection verified/i)).toBeInTheDocument();
    expect(screen.getByText(/PostgreSQL 16\.4/i)).toBeInTheDocument();

    // File upload
    const fileInput = screen.getByLabelText(/data file/i);
    const file = new File(["id,name\n1,Alice\n"], "customers.csv", {
      type: "text/csv",
    });
    await user.upload(fileInput, file);
    await user.click(screen.getByRole("button", { name: /upload file/i }));

    expect(
      await screen.findByText(/150 rows · 6 columns · csv/i),
    ).toBeInTheDocument();
  });
});
