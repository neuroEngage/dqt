"""Shared enumerations."""

from enum import StrEnum


class Dimension(StrEnum):
    COMPLETENESS = "completeness"
    VALIDITY = "validity"
    UNIQUENESS = "uniqueness"
    CONSISTENCY = "consistency"
    ACCURACY = "accuracy"
    TIMELINESS = "timeliness"


class Severity(StrEnum):
    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class CheckStatus(StrEnum):
    PASSED = "passed"
    WARNING = "warning"
    FAILED = "failed"


class IssueStatus(StrEnum):
    OPEN = "open"
    IN_REVIEW = "in_review"
    RESOLVED = "resolved"
    ACCEPTED_AS_VALID = "accepted_as_valid"


class FixState(StrEnum):
    DRAFT = "draft"
    PROPOSED = "proposed"
    APPROVED = "approved"
    REJECTED = "rejected"
    APPLIED = "applied"
    REVERTED = "reverted"


class SourceKind(StrEnum):
    POSTGRESQL = "postgresql"
    FILE = "file"  # MySQL and SQL Server are a later phase


class Environment(StrEnum):
    PRODUCTION = "production"
    STAGING = "staging"
    DEVELOPMENT = "development"


class Role(StrEnum):
    ADMIN = "admin"
    SOURCE_MANAGER = "source_manager"
    ANALYST = "analyst"
    DATA_STEWARD = "data_steward"  # the approver
    VIEWER = "viewer"


class Permission(StrEnum):
    CONNECTION_MANAGE = "connection:manage"
    DATASET_REGISTER = "dataset:register"
    DATASET_READ = "dataset:read"
    PROFILE_RUN = "profile:run"
    ASSESS_RUN = "assess:run"
    ISSUE_DISPOSITION = "issue:disposition"
    QUERY_RUN = "query:run"
    FIX_PROPOSE = "fix:propose"
    FIX_APPROVE = "fix:approve"
    FIX_REVERT = "fix:revert"
    COMPARE_RUN = "compare:run"
    REPORT_READ = "report:read"
    REPORT_GENERATE = "report:generate"
    REPORT_EXPORT_ROWS = "report:export_rows"
    MEMBER_MANAGE = "member:manage"
    AUDIT_READ = "audit:read"


class SemanticType(StrEnum):
    EMAIL = "email"
    PHONE = "phone"
    DATE = "date"
    ID = "id"
    UUID = "uuid"
    CURRENCY = "currency"
    URL = "url"
    POSTAL_CODE = "postal_code"
    COUNTRY_CODE = "country_code"
    NUMBER = "number"
    TEXT = "text"
    UNKNOWN = "unknown"


class PredicateOp(StrEnum):
    """Operators of the rule AST. See ARCHITECTURE.md section 5 for null semantics."""

    NOT_NULL = "not_null"
    NOT_BLANK = "not_blank"
    NOT_PLACEHOLDER = "not_placeholder"
    MATCHES_REGEX = "matches_regex"
    IN_SET = "in_set"
    BETWEEN = "between"
    LENGTH_BETWEEN = "length_between"
    UNIQUE = "unique"
    NO_DUPLICATE_ROWS = "no_duplicate_rows"
    FK_EXISTS = "fk_exists"
    COLUMN_ORDER = "column_order"  # column <= args["other"]
    NOT_FUTURE = "not_future"
    WITHIN_AGE = "within_age"  # timeliness: not older than args["max_days"]
    CASE_CONSISTENT = "case_consistent"
    NOT_OUTLIER_IQR = "not_outlier_iqr"
    NOT_OUTLIER_ZSCORE = "not_outlier_zscore"
    AND = "and"
    OR = "or"
    NOT = "not"


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class ErrorCode(StrEnum):
    """Stable codes returned by the API; the frontend maps each to a message."""

    SSL_CERT_VERIFY_FAILED = "SSL_CERT_VERIFY_FAILED"
    AUTH_FAILED = "AUTH_FAILED"
    HOST_UNREACHABLE = "HOST_UNREACHABLE"
    CONNECTION_TIMEOUT = "CONNECTION_TIMEOUT"
    DATABASE_NOT_FOUND = "DATABASE_NOT_FOUND"
    SOURCE_NOT_READ_ONLY = "SOURCE_NOT_READ_ONLY"
    FILE_TOO_LARGE = "FILE_TOO_LARGE"
    FILE_ENCODING_UNSUPPORTED = "FILE_ENCODING_UNSUPPORTED"
    FILE_PARSE_FAILED = "FILE_PARSE_FAILED"
    UNSUPPORTED_FORMAT = "UNSUPPORTED_FORMAT"
    SQL_NOT_ALLOWED = "SQL_NOT_ALLOWED"
    QUERY_TIMEOUT = "QUERY_TIMEOUT"
    VALIDATION_ERROR = "VALIDATION_ERROR"
    NOT_FOUND = "NOT_FOUND"
    CONFLICT = "CONFLICT"
    UNAUTHENTICATED = "UNAUTHENTICATED"
    FORBIDDEN = "FORBIDDEN"
    MAKER_CHECKER_VIOLATION = "MAKER_CHECKER_VIOLATION"
    INVALID_STATE_TRANSITION = "INVALID_STATE_TRANSITION"
    JOB_CANCELLED = "JOB_CANCELLED"
    INTERNAL = "INTERNAL"
