"""Compatibility entry point re-exporting FastAPI app from interfaces.api.main."""

from invoice_auditor.interfaces.api.main import app, create_app

__all__ = ["app", "create_app"]
