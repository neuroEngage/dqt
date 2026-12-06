import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it, vi } from "vitest";
import { renderApp } from "./renderWithProviders";
import { resetMockState } from "./mocks/handlers";
import { server } from "./mocks/server";

describe("LoginPage & Auth flow", () => {
  it("validates email and password fields before submitting", async () => {
    resetMockState({ authenticated: false });
    const user = userEvent.setup();
    renderApp({ initialEntries: ["/login"] });

    await screen.findByLabelText(/email/i);
    await user.click(screen.getByRole("button", { name: /sign in/i }));

    expect(screen.getByText(/email is required/i)).toBeInTheDocument();
    expect(screen.getByText(/password is required/i)).toBeInTheDocument();
  });

  it("logs in via cookie session, stores no tokens in localStorage, and redirects back to original route", async () => {
    resetMockState({ authenticated: false });
    const setItemSpy = vi.spyOn(Storage.prototype, "setItem");
    const user = userEvent.setup();

    // User visits /profile while unauthenticated -> redirected to /login
    renderApp({ initialEntries: ["/profile"] });

    const emailInput = await screen.findByLabelText(/email/i);
    const passwordInput = screen.getByLabelText(/password/i);

    await user.type(emailInput, "analyst@example.com");
    await user.type(passwordInput, "super-secret-passphrase");
    await user.click(screen.getByRole("button", { name: /sign in/i }));

    // Redirected back to /profile after login
    expect(
      await screen.findByRole("heading", { name: "Profile" }),
    ).toBeInTheDocument();
    expect(screen.getByText(/coming next/i)).toBeInTheDocument();

    // No tokens in localStorage or sessionStorage
    expect(setItemSpy).not.toHaveBeenCalled();
    expect(window.localStorage?.length ?? 0).toBe(0);
    expect(window.sessionStorage?.length ?? 0).toBe(0);
    setItemSpy.mockRestore();
  });

  it("redirects to login on mid-session 401 and shows error on bad credentials", async () => {
    const user = userEvent.setup();
    server.use(
      http.get("/api/v1/sources/connections", () =>
        HttpResponse.json({ code: "UNAUTHENTICATED" }, { status: 401 }),
      ),
    );

    renderApp({ initialEntries: ["/connect"] });

    // 401 from /sources/connections triggers redirect to /login
    const emailInput = await screen.findByLabelText(/email/i);
    const passwordInput = screen.getByLabelText(/password/i);

    await user.type(emailInput, "analyst@example.com");
    await user.type(passwordInput, "wrong-password");
    await user.click(screen.getByRole("button", { name: /sign in/i }));

    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent(
        /authentication failed/i,
      );
    });
  });
});
