"""Хранилище (D3-1). Ядро о нём не знает: сохраняют интерфейсы (бот, будущий веб)."""
from storage.db import SavedAttempt, Storage, load_secret

__all__ = ["SavedAttempt", "Storage", "load_secret"]
