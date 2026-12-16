from __future__ import annotations

from typing import Any


class DomainError(Exception):
    status_code = 400
    code = "domain_error"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        status_code: int | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        if code:
            self.code = code
        if status_code:
            self.status_code = status_code
        self.details = details or {}


class DomainValidationError(DomainError):
    status_code = 422
    code = "validation_error"


class DomainNotFoundError(DomainError):
    status_code = 404
    code = "not_found"


class DomainConflictError(DomainError):
    status_code = 409
    code = "conflict"


class DomainForbiddenError(DomainError):
    status_code = 403
    code = "forbidden"


class LedgerUnbalancedError(DomainValidationError):
    code = "ledger_unbalanced"


class RefundLimitError(DomainConflictError):
    code = "refund_limit_exceeded"


class IdempotencyConflictError(DomainConflictError):
    code = "idempotency_conflict"


class InvalidTransitionError(DomainConflictError):
    code = "invalid_state_transition"


class ApprovalInvalidError(DomainConflictError):
    code = "approval_invalid"
