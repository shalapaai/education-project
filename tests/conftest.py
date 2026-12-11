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


PASSWORD = "password123"


def register(c, login: str = "student1", role: str = "student", code: str = "",
             group_id: int | None = None, full_name: str = "Тест Тестов"):
    """Регистрация в вебе (D5-11, ФИО и группа — D5-12); клиент получает cookie входа."""
    r = c.post("/api/web/auth/register", json={
        "login": login, "password": PASSWORD, "role": role, "teacher_code": code,
        "full_name": full_name, "group_id": group_id})
    assert r.status_code == 201, r.text
    return r


def authed_client(app, login: str = "student1", role: str = "student", code: str = "",
                  group_id: int | None = None):
    """TestClient, который при входе в with сразу регистрируется."""
    from fastapi.testclient import TestClient

    class Authed(TestClient):
        def __enter__(self):
            super().__enter__()
            register(self, login, role, code, group_id)
            return self

    return Authed(app)
