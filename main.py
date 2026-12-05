# Backward-compatible entrypoint: uvicorn main:app
from anet_switcher.main import app

__all__ = ["app"]
