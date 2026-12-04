"""Domain-specific exception hierarchy."""


class DomainError(Exception):
    """Base exception for all domain and compliance invariant failures."""


class SchemaValidationError(DomainError):
    """Raised when external configuration or input CSV/JSON fails schema validation."""


class UnauthorizedLedgerWriteError(DomainError):
    """Raised when any caller other than the ComplianceGate attempts to write to the Ledger."""


class AuditTamperError(DomainError):
    """Raised when hash-chain verification detects tampering or corruption in the AuditLog."""
