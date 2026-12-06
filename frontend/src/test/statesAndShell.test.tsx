import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";
import { renderApp } from "./renderWithProviders";
import { server } from "./mocks/server";
import { useJobPolling } from "../hooks/useJobPolling";
import { LoadingState } from "../components/States";

function PollingHarness({ jobId }: { jobId: string | null }) {
  const { job, error } = useJobPolling(jobId, 50);
  if (error) return <div role="alert">{error.message}</div>;
  if (!job) return <LoadingState label="Starting job..." />;
  return <LoadingState label={job.message} progressPct={job.progress_pct} />;
}

describe("States, Shell, 403/404, and Polling", () => {
  it("renders 403 screen when API returns FORBIDDEN", async () => {
    server.use(
      http.get("/api/v1/sources/connections", () =>
        HttpResponse.json(
          { code: "FORBIDDEN", message: "Missing connection:manage" },
          { status: 403 },
        ),
      ),
    );

    renderApp({ initialEntries: ["/connect"] });
    expect(
      await screen.findByText(/403 — access denied/i),
    ).toBeInTheDocument();
  });

  it("renders 404 screen on unknown routes", async () => {
    renderApp({ initialEntries: ["/does-not-exist"] });
    expect(
      await screen.findByText(/404 — page not found/i),
    ).toBeInTheDocument();
  });

  it("renders 8 workflow steps in sidebar and switches workspace with CSRF header", async () => {
    let receivedCsrf: string | null = null;
    server.use(
      http.post("/api/v1/workspaces/switch", async ({ request }) => {
        receivedCsrf = request.headers.get("x-csrf-token");
        const body = (await request.json()) as { workspace_id: string };
        return HttpResponse.json({
          user_id: "usr_1",
          email: "analyst@example.com",
          is_admin: false,
          workspace_id: body.workspace_id,
          roles: ["analyst"],
        });
      }),
    );

    document.cookie = "dq_csrf=cookie_csrf_xyz";
    const user = userEvent.setup();
    renderApp({ initialEntries: ["/connect"] });

    for (const step of [
      "Connect",
      "Discover",
      "Profile",
      "Assess",
      "Investigate",
      "Fix",
      "Compare",
      "Report",
    ]) {
      expect(
        await screen.findByRole("link", { name: new RegExp(step, "i") }),
      ).toBeInTheDocument();
    }

    const switcher = await screen.findByLabelText(/workspace/i);
    await waitFor(() => {
      expect(screen.getByRole("option", { name: "Finance Staging" })).toBeInTheDocument();
    });
    await user.selectOptions(switcher, "ws_2");

    await waitFor(() => {
      expect(receivedCsrf).toBe("cookie_csrf_xyz");
    });
  });

  it("stops job polling immediately when component unmounts", async () => {
    let pollCount = 0;
    server.use(
      http.get("/api/v1/jobs/:jobId", ({ params }) => {
        pollCount += 1;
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
    );

    const { unmount } = render(<PollingHarness jobId="job_42" />);

    expect(
      await screen.findByRole("progressbar"),
    ).toHaveAttribute("aria-valuenow", "45");

    const countAtUnmount = pollCount;
    unmount();

    await new Promise((r) => setTimeout(r, 180));
    expect(pollCount).toBe(countAtUnmount);
  });
});
