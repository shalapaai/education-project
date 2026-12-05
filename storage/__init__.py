"""Хранилище (D3-1). Ядро о нём не знает: сохраняют интерфейсы (бот, будущий веб)."""
from storage.db import (
    LectureInfo,
    ResolvedReview,
    ReviewItem,
    SavedAttempt,
    Storage,
    load_secret,
)

__all__ = ["LectureInfo", "ResolvedReview", "ReviewItem", "SavedAttempt", "Storage",
           "load_secret"]
