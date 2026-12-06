"""Pure password policy validation."""

from __future__ import annotations

from dq.platform.errors import validation_error

MIN_PASSWORD_LENGTH = 12

COMMON_PASSWORDS: frozenset[str] = frozenset(
    {
        "password1234",
        "password12345",
        "password123456",
        "passwordpassword",
        "123456789012",
        "1234567890123",
        "qwerty123456",
        "qwertyuiop12",
        "letmein12345",
        "admin1234567",
        "administrator",
        "welcome12345",
        "iloveyou1234",
        "changeme1234",
        "monkey123456",
        "dragon123456",
        "master123456",
        "111111111111",
        "000000000000",
        "abcdefghijkl",
        "trustno12345",
        "correcthorse",
    }
)


def validate_password_policy(password: str) -> None:
    """Validate password length and reject common weak passwords.

    Raises ``AppError(VALIDATION_ERROR)`` without echoing the password.
    """
    if len(password) < MIN_PASSWORD_LENGTH:
        raise validation_error(
            f"Password must be at least {MIN_PASSWORD_LENGTH} characters long",
            {"min_length": MIN_PASSWORD_LENGTH},
        )
    if not password.strip():
        raise validation_error("Password cannot be blank")
    if password.lower() in COMMON_PASSWORDS:
        raise validation_error("Password is too common; choose a stronger password")
