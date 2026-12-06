import { describe, expect, it } from "vitest";
import {
  ERROR_MESSAGES,
  GENERIC_ERROR_MESSAGE,
  getErrorMessage,
  parseApiError,
} from "../api/errorMessages";

describe("errorMessages", () => {
  it("maps every known ErrorCode to a user-friendly message", () => {
    for (const [code, msg] of Object.entries(ERROR_MESSAGES)) {
      expect(getErrorMessage(code)).toBe(msg);
      expect(msg.length).toBeGreaterThan(10);
    }
  });

  it("falls back to a safe generic message for unknown error codes", () => {
    expect(getErrorMessage("TOTALLY_UNKNOWN_CODE_999")).toBe(
      GENERIC_ERROR_MESSAGE,
    );
    expect(getErrorMessage(null)).toBe(GENERIC_ERROR_MESSAGE);
    expect(getErrorMessage(undefined)).toBe(GENERIC_ERROR_MESSAGE);
  });

  it("parses structured API error envelopes and non-object bodies safely", () => {
    const known = parseApiError(502, {
      code: "SSL_CERT_VERIFY_FAILED",
      message: "raw ssl detail",
      request_id: "req_123",
    });
    expect(known.status).toBe(502);
    expect(known.code).toBe("SSL_CERT_VERIFY_FAILED");
    expect(known.userMessage).toBe(ERROR_MESSAGES.SSL_CERT_VERIFY_FAILED);
    expect(known.requestId).toBe("req_123");

    const unknown = parseApiError(500, { code: "MYSTERY_ERROR" });
    expect(unknown.userMessage).toBe(GENERIC_ERROR_MESSAGE);

    const empty = parseApiError(500, null);
    expect(empty.userMessage).toBe(GENERIC_ERROR_MESSAGE);
  });
});
