"""Domain errors raised by the service layer; the API maps them to HTTP responses and
the Celery tasks log them.

The classes are the Zollo Platform ones (zollo_platform.errors); TabulaError is the base.
"""
from __future__ import annotations

from zollo_platform.errors import AppError as TabulaError
from zollo_platform.errors import Conflict, Forbidden, Invalid, NotFound, TooLarge

__all__ = ["Conflict", "Forbidden", "Invalid", "NotFound", "TabulaError", "TooLarge"]
