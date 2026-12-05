"""Общие помощники тестов."""
from types import SimpleNamespace


class FakeClient:
    """Отдаёт заранее заданные ответы по очереди и запоминает запросы."""

    def __init__(self, *contents: str) -> None:
        self.contents = list(contents)
        self.calls: list[dict] = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    async def _create(self, **kwargs):
        self.calls.append(kwargs)
        msg = SimpleNamespace(content=self.contents.pop(0))
        return SimpleNamespace(
            choices=[SimpleNamespace(message=msg, finish_reason="stop")], usage=None)
