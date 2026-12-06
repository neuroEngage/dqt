import React from "react";
import {
  AlertCircle,
  Ban,
  FileQuestion,
  Inbox,
  Loader2,
  RefreshCw,
} from "lucide-react";
import { Link } from "react-router-dom";
import { ApiError, GENERIC_ERROR_MESSAGE } from "../api/errorMessages";

export function TruncatedText({
  text,
  className = "",
}: {
  text: string;
  className?: string;
}) {
  return (
    <span className={`block truncate ${className}`} title={text}>
      {text}
    </span>
  );
}

export function LoadingState({
  label = "Loading...",
  progressPct,
}: {
  label?: string;
  progressPct?: number;
}) {
  const clamped =
    typeof progressPct === "number"
      ? Math.max(0, Math.min(100, Math.round(progressPct)))
      : undefined;

  return (
    <div
      className="flex flex-col items-center justify-center rounded-lg border border-slate-200 bg-white p-8 text-center"
      role="status"
      aria-live="polite"
    >
      <Loader2
        className="h-6 w-6 animate-spin text-blue-600 mb-3"
        aria-hidden="true"
      />
      <p className="text-sm font-medium text-slate-700">{label}</p>
      {clamped !== undefined && (
        <div className="mt-3 w-full max-w-xs">
          <div
            role="progressbar"
            aria-valuenow={clamped}
            aria-valuemin={0}
            aria-valuemax={100}
            aria-label={label}
            className="h-2 w-full overflow-hidden rounded-full bg-slate-200"
          >
            <div
              className="h-full bg-blue-600 transition-all duration-200"
              style={{ width: `${clamped}%` }}
            />
          </div>
          <p className="mt-1 text-xs text-slate-500">{clamped}%</p>
        </div>
      )}
    </div>
  );
}

export function EmptyState({
  title,
  description,
  action,
}: {
  title: string;
  description?: string;
  action?: React.ReactNode;
}) {
  return (
    <div className="flex flex-col items-center justify-center rounded-lg border border-dashed border-slate-300 bg-white p-8 text-center">
      <Inbox className="h-8 w-8 text-slate-400 mb-3" aria-hidden="true" />
      <h3 className="text-sm font-semibold text-slate-900">{title}</h3>
      {description && (
        <p className="mt-1 max-w-md text-sm text-slate-600">{description}</p>
      )}
      {action && <div className="mt-4">{action}</div>}
    </div>
  );
}

export function ForbiddenScreen({
  message = "You do not have permission to view this resource.",
}: {
  message?: string;
}) {
  return (
    <div
      role="alert"
      className="flex flex-col items-center justify-center rounded-lg border border-red-200 bg-red-50 p-10 text-center"
    >
      <Ban className="h-10 w-10 text-red-600 mb-3" aria-hidden="true" />
      <h2 className="text-lg font-semibold text-slate-900">
        403 — Access Denied
      </h2>
      <p className="mt-1 max-w-md text-sm text-slate-700">{message}</p>
      <Link
        to="/connect"
        className="mt-5 inline-flex items-center rounded-md bg-slate-900 px-4 py-2 text-sm font-medium text-white hover:bg-slate-800"
      >
        Back to Connect
      </Link>
    </div>
  );
}

export function NotFoundScreen({
  title = "404 — Page Not Found",
  message = "The requested page or resource could not be found.",
}: {
  title?: string;
  message?: string;
}) {
  return (
    <div
      role="alert"
      className="flex flex-col items-center justify-center rounded-lg border border-slate-200 bg-white p-10 text-center"
    >
      <FileQuestion
        className="h-10 w-10 text-slate-400 mb-3"
        aria-hidden="true"
      />
      <h2 className="text-lg font-semibold text-slate-900">{title}</h2>
      <p className="mt-1 max-w-md text-sm text-slate-600">{message}</p>
      <Link
        to="/connect"
        className="mt-5 inline-flex items-center rounded-md bg-blue-600 px-4 py-2 text-sm font-medium text-white hover:bg-blue-700"
      >
        Go to Connect
      </Link>
    </div>
  );
}

export function ErrorState({
  error,
  onRetry,
}: {
  error: unknown;
  onRetry?: () => void;
}) {
  if (error instanceof ApiError) {
    if (error.status === 403) {
      return <ForbiddenScreen message={error.userMessage} />;
    }
    if (error.status === 404) {
      return <NotFoundScreen title="404 — Not Found" message={error.userMessage} />;
    }
  }

  const message =
    error instanceof ApiError
      ? error.userMessage
      : error instanceof Error && error.message
        ? error.message
        : GENERIC_ERROR_MESSAGE;

  return (
    <div
      role="alert"
      className="flex flex-col items-center justify-center rounded-lg border border-red-200 bg-red-50 p-6 text-center"
    >
      <AlertCircle className="h-6 w-6 text-red-600 mb-2" aria-hidden="true" />
      <p className="text-sm font-medium text-red-900">{message}</p>
      {onRetry && (
        <button
          type="button"
          onClick={onRetry}
          className="mt-4 inline-flex items-center gap-1.5 rounded-md border border-red-300 bg-white px-3 py-1.5 text-sm font-medium text-red-800 hover:bg-red-100"
        >
          <RefreshCw className="h-4 w-4" aria-hidden="true" />
          Retry
        </button>
      )}
    </div>
  );
}
