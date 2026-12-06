export const ERROR_MESSAGES: Record<string, string> = {
  SSL_CERT_VERIFY_FAILED:
    "SSL certificate verification failed. Check the server certificate or CA bundle.",
  AUTH_FAILED: "Authentication failed. Please check your credentials and try again.",
  HOST_UNREACHABLE:
    "Could not reach the database host. Verify the hostname, port, and network access.",
  CONNECTION_TIMEOUT:
    "The connection timed out. The server may be unreachable or overloaded.",
  DATABASE_NOT_FOUND:
    "The specified database was not found on the server.",
  SOURCE_NOT_READ_ONLY:
    "The database user has write privileges. A read-only user is required by workspace policy.",
  FILE_TOO_LARGE:
    "The uploaded file exceeds the maximum allowed size.",
  FILE_ENCODING_UNSUPPORTED:
    "The file encoding is not supported. Please save as UTF-8 and retry.",
  FILE_PARSE_FAILED:
    "Could not parse the uploaded file. Check the delimiter, headers, and file format.",
  UNSUPPORTED_FORMAT:
    "This file format is not supported. Use CSV, TSV, Excel, JSON, NDJSON, or Parquet.",
  SQL_NOT_ALLOWED:
    "Only single read-only SELECT queries are permitted.",
  QUERY_TIMEOUT:
    "The query exceeded the statement timeout and was cancelled.",
  VALIDATION_ERROR:
    "Some fields are invalid. Please review your input and try again.",
  NOT_FOUND: "The requested resource was not found.",
  CONFLICT:
    "This action conflicts with the current state of the resource. Refresh and try again.",
  UNAUTHENTICATED: "Your session has expired. Please sign in again.",
  FORBIDDEN: "You do not have permission to perform this action.",
  MAKER_CHECKER_VIOLATION:
    "You cannot approve or apply a fix that you proposed yourself.",
  INVALID_STATE_TRANSITION:
    "This action is not allowed in the current workflow state.",
  JOB_CANCELLED: "The background job was cancelled.",
  INTERNAL: "An internal server error occurred. Please try again later.",
};

export const GENERIC_ERROR_MESSAGE =
  "An unexpected error occurred. Please try again.";

export function getErrorMessage(code?: string | null): string {
  if (!code) return GENERIC_ERROR_MESSAGE;
  return ERROR_MESSAGES[code] ?? GENERIC_ERROR_MESSAGE;
}

export interface ApiErrorEnvelope {
  code?: string;
  message?: string;
  details?: Record<string, unknown>;
  request_id?: string | null;
}

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly details: Record<string, unknown>;
  readonly requestId: string | null;
  readonly userMessage: string;

  constructor(
    status: number,
    code: string,
    serverMessage?: string,
    details: Record<string, unknown> = {},
    requestId: string | null = null,
  ) {
    const mapped = getErrorMessage(code);
    super(serverMessage || mapped);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.details = details;
    this.requestId = requestId;
    this.userMessage =
      code === "VALIDATION_ERROR" && serverMessage ? serverMessage : mapped;
  }
}

export function parseApiError(
  status: number,
  body: unknown,
): ApiError {
  if (body && typeof body === "object") {
    const env = body as ApiErrorEnvelope;
    const code =
      typeof env.code === "string" && env.code.length > 0
        ? env.code
        : status === 401
          ? "UNAUTHENTICATED"
          : status === 403
            ? "FORBIDDEN"
            : status === 404
              ? "NOT_FOUND"
              : "UNKNOWN_ERROR";
    return new ApiError(
      status,
      code,
      typeof env.message === "string" ? env.message : undefined,
      env.details && typeof env.details === "object" ? env.details : {},
      typeof env.request_id === "string" ? env.request_id : null,
    );
  }
  const fallbackCode =
    status === 401
      ? "UNAUTHENTICATED"
      : status === 403
        ? "FORBIDDEN"
        : status === 404
          ? "NOT_FOUND"
          : "UNKNOWN_ERROR";
  return new ApiError(status, fallbackCode);
}
