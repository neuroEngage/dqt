import "@testing-library/jest-dom/vitest";
import { afterAll, afterEach, beforeAll } from "vitest";
import { server } from "./mocks/server";
import { resetMockState } from "./mocks/handlers";
import { setCsrfToken } from "../api/client";

beforeAll(() => {
  server.listen();
});

afterEach(() => {
  server.resetHandlers();
  resetMockState();
  setCsrfToken(null);
  if (typeof window !== "undefined" && window.localStorage) {
    window.localStorage.clear();
  }
  if (typeof window !== "undefined" && window.sessionStorage) {
    window.sessionStorage.clear();
  }
});

afterAll(() => {
  server.close();
});
