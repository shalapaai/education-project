"""Вход в веб-интерфейс (D5-11): студент и преподаватель по логину и паролю.

- Пароль хранится только хешем scrypt с солью (hashlib, без внешних зависимостей).
- Сессия — случайный токен в cookie fa_auth (HttpOnly, SameSite=Lax), в базе — его SHA-256.
  Выход удаляет сессию из базы.
- Студент регистрируется сам. Преподаватель — только с кодом приглашения TEACHER_CODE
  из .env; без кода регистрация преподавателей закрыта.
- Студент прошлой версии веба был анонимным (cookie fa_session). При регистрации его
  история не теряется: учётная запись получает тот же псевдоним.
- Подбор пароля: после MAX_FAILED ошибок подряд по логину вход закрыт на LOCK_SECONDS.
- Логин в попытки и выгрузку не попадает: там, как и раньше, только псевдоним user_key.
- ФИО и группа (D5-12): указываются при регистрации, меняются в профиле. По группе
  студенту показываются вопросы, которые преподаватель ей адресовал.
"""
import asyncio
import hashlib
import hmac
import re
import secrets
import time
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Cookie, Depends, HTTPException, Response
from pydantic import BaseModel, Field

from api.runtime import Runtime, RuntimeDep
from storage import Account, AccountExists

AUTH_COOKIE = "fa_auth"
ANON_COOKIE = "fa_session"  # анонимная сессия веба до D5-11
SESSION_DAYS = 30
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{32,64}$")
LOGIN_RE = re.compile(r"^[A-Za-z0-9._-]{3,32}$")
MIN_PASSWORD, MAX_PASSWORD = 8, 128
MIN_NAME, MAX_NAME = 2, 100
MAX_FAILED = 5
LOCK_SECONDS = 5 * 60
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2**14, 8, 1  # ~16 МБ памяти и ~50 мс на проверку

Role = Literal["student", "teacher"]

router = APIRouter(prefix="/api/web/auth", tags=["вход"])


# --------------------------------------------------------------------------- пароли


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P,
                            dklen=32)
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt, digest = stored.split("$")
        if algo != "scrypt":
            return False
        computed = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=int(n),
                                  r=int(r), p=int(p), dklen=len(digest) // 2)
    except ValueError:
        return False
    return hmac.compare_digest(computed.hex(), digest)


# чтобы ответ на неизвестный логин шёл столько же, сколько на неверный пароль
_DUMMY_HASH = hash_password(secrets.token_hex(8))


# --------------------------------------------------------------------------- модели


class Me(BaseModel):
    login: str
    role: Role
    full_name: str
    group_id: int | None
    group: str | None  # название группы студента

    @classmethod
    def of(cls, a: Account) -> "Me":
        return cls(login=a.login, role=a.role, full_name=a.full_name, group_id=a.group_id,
                   group=a.group)


class GroupOption(BaseModel):
    id: int
    name: str


class Credentials(BaseModel):
    login: str = Field(max_length=64)
    password: str = Field(max_length=MAX_PASSWORD)


class Profile(BaseModel):
    full_name: str = Field(default="", max_length=MAX_NAME)
    group_id: int | None = None  # только у студента


class Registration(Credentials, Profile):
    role: Role = "student"
    teacher_code: str = Field(default="", max_length=128)


# --------------------------------------------------------------------------- сессия


def current_account(
    rt: RuntimeDep, fa_auth: Annotated[str | None, Cookie()] = None
) -> Account:
    """Вошедший пользователь; без входа — 401 (страница покажет форму входа)."""
    db = rt.storage()
    account = db.session_account(fa_auth) if fa_auth and TOKEN_RE.match(fa_auth) else None
    if account is None:
        raise HTTPException(401, "Войдите, чтобы продолжить")
    return account


AccountDep = Annotated[Account, Depends(current_account)]


def current_user(account: AccountDep) -> str:
    """user_key вошедшего — им подписаны попытки и наборы самопроверки."""
    return account.user_key


UserDep = Annotated[str, Depends(current_user)]


def current_teacher(account: AccountDep) -> Account:
    if account.role != "teacher":
        raise HTTPException(403, "Раздел только для преподавателя")
    return account


TeacherDep = Annotated[Account, Depends(current_teacher)]


def _start_session(rt: Runtime, response: Response, account: Account) -> Me:
    token = secrets.token_urlsafe(32)
    expires = datetime.now(UTC) + timedelta(days=SESSION_DAYS)
    rt.storage().create_session(account.account_id, token,
                                expires.isoformat(timespec="seconds"))
    response.set_cookie(AUTH_COOKIE, token, max_age=SESSION_DAYS * 24 * 3600, httponly=True,
                        samesite="lax", path="/")
    return Me.of(account)


def _clean_profile(rt: Runtime, role: str, body: Profile) -> tuple[str, int | None]:
    """ФИО и группа из формы; ошибки — 422 с понятным текстом."""
    name = " ".join(body.full_name.split())
    if len(name) < MIN_NAME:
        raise HTTPException(422, "Укажите имя и фамилию — так вас увидит преподаватель")
    if role != "student":
        return name, None
    groups = rt.storage().groups()
    if body.group_id is None:
        if groups:
            raise HTTPException(422, "Выберите свою группу")
        return name, None
    if body.group_id not in {g.group_id for g in groups}:
        raise HTTPException(422, "Такой группы нет — выберите из списка")
    return name, body.group_id


def _locked(rt: Runtime, login: str) -> bool:
    now = time.monotonic()
    recent = [t for t in rt.failed_logins.get(login, []) if now - t < LOCK_SECONDS]
    rt.failed_logins[login] = recent
    return len(recent) >= MAX_FAILED


# --------------------------------------------------------------------------- запросы


@router.get("/me", response_model=Me, responses={401: {"description": "Не выполнен вход"}})
async def me(account: AccountDep) -> Me:
    return Me.of(account)


@router.put("/me", response_model=Me, responses={422: {"description": "Нет ФИО или группы"}})
async def update_me(body: Profile, rt: RuntimeDep, account: AccountDep) -> Me:
    """Профиль: ФИО и группа студента (D5-12)."""
    name, group_id = _clean_profile(rt, account.role, body)
    return Me.of(rt.storage().update_profile(account.account_id, name, group_id))


@router.get("/groups", response_model=list[GroupOption])
async def groups(rt: RuntimeDep) -> list[GroupOption]:
    """Учебные группы — для выбора при регистрации (без входа)."""
    return [GroupOption(id=g.group_id, name=g.name) for g in rt.storage().groups()]


@router.post("/register", response_model=Me, status_code=201,
             responses={403: {"description": "Неверный код преподавателя"},
                        409: {"description": "Логин занят"},
                        422: {"description": "Логин или пароль не подходят"}})
async def register(
    body: Registration, rt: RuntimeDep, response: Response,
    fa_session: Annotated[str | None, Cookie()] = None,
) -> Me:
    db = rt.storage()
    login = body.login.strip()
    if not LOGIN_RE.match(login):
        raise HTTPException(422, "Логин — от 3 до 32 символов: латинские буквы, цифры, точка, "
                                 "дефис или подчёркивание")
    if len(body.password) < MIN_PASSWORD:
        raise HTTPException(422, f"Пароль — не короче {MIN_PASSWORD} символов")
    if body.role == "teacher":
        if not rt.teacher_code:
            raise HTTPException(403, "Регистрация преподавателей закрыта: администратор не "
                                     "задал код приглашения (TEACHER_CODE)")
        if not secrets.compare_digest(body.teacher_code.strip().encode(),
                                      rt.teacher_code.encode()):
            raise HTTPException(403, "Неверный код преподавателя")
    full_name, group_id = _clean_profile(rt, body.role, body)
    # анонимный студент прошлой версии веба продолжает свою историю
    old_key = None
    if body.role == "student" and fa_session and TOKEN_RE.match(fa_session):
        key = db.web_user_key(fa_session)
        old_key = key if db.has_web_user(key) else None
    password_hash = await asyncio.to_thread(hash_password, body.password)
    try:
        account = db.create_account(login, password_hash, body.role, user_key=old_key,
                                    full_name=full_name, group_id=group_id)
    except AccountExists as err:
        raise HTTPException(409, "Такой логин уже занят — выберите другой или войдите") from err
    if fa_session:
        response.delete_cookie(ANON_COOKIE, path="/")
    return _start_session(rt, response, account)


@router.post("/login", response_model=Me,
             responses={401: {"description": "Неверный логин или пароль"},
                        429: {"description": "Слишком много неудачных попыток"}})
async def login(body: Credentials, rt: RuntimeDep, response: Response) -> Me:
    db = rt.storage()
    name = body.login.strip().lower()
    if _locked(rt, name):
        raise HTTPException(429, "Слишком много неудачных попыток — подождите 5 минут")
    found = db.account_by_login(name)
    ok = await asyncio.to_thread(verify_password, body.password,
                                 found[1] if found else _DUMMY_HASH)
    if found is None or not ok:
        rt.failed_logins.setdefault(name, []).append(time.monotonic())
        raise HTTPException(401, "Неверный логин или пароль")
    rt.failed_logins.pop(name, None)
    return _start_session(rt, response, found[0])


@router.post("/logout", status_code=204, response_class=Response)
async def logout(rt: RuntimeDep, fa_auth: Annotated[str | None, Cookie()] = None) -> Response:
    if fa_auth and TOKEN_RE.match(fa_auth):
        rt.storage().delete_session(fa_auth)
    response = Response(status_code=204)
    response.delete_cookie(AUTH_COOKIE, path="/")
    return response
