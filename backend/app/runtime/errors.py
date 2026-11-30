from __future__ import annotations

from app.runtime.models import ErrorCategory


class RuntimeErrorBase(Exception):
    def __init__(self, message: str, category: ErrorCategory = ErrorCategory.INTERNAL):
        super().__init__(message)
        self.message = message
        self.category = category


class RuntimeValidationError(RuntimeErrorBase):
    def __init__(self, message: str, category: ErrorCategory = ErrorCategory.VALIDATION):
        super().__init__(message, category)


class RuntimeNotFoundError(RuntimeErrorBase):
    def __init__(self, message: str = "run not found or already reclaimed"):
        super().__init__(message, ErrorCategory.VALIDATION)


class RuntimeConflictError(RuntimeErrorBase):
    def __init__(self, message: str):
        super().__init__(message, ErrorCategory.VALIDATION)


class CapabilityError(RuntimeValidationError):
    def __init__(self, message: str):
        super().__init__(message, ErrorCategory.CAPABILITY)


class NotSupportedError(RuntimeValidationError):
    def __init__(self, message: str):
        super().__init__(message, ErrorCategory.NOT_SUPPORTED)
