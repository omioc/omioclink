"""第三方主账号专用管理入口；所有子账号查询都从当前 Cookie 主体限定归属。"""

import json
import re
import secrets
import time
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import parse_qs, urlsplit

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import HTMLResponse
from pydantic import ConfigDict, Field, field_validator
from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError

from app.api.admin import AdminDep, _user_response
from app.api.deps import HubDep, LoginLimitsDep, SessionDep, SettingsDep
from app.api.external_auth import Start, start
from app.core.errors import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    UnauthorizedError,
    ValidationError,
)
from app.core.i18n import MESSAGES, get_current_locale, t
from app.core.security import BCRYPT_MAX_BYTES
from app.db.models import (
    ExternalIdentity,
    ExternalLogin,
    ExternalWebSession,
    IdentityProvider,
    SubAccount,
    User,
)
from app.services import accounts, external_auth

router = APIRouter()
WEB = Path(__file__).resolve().parents[1] / "web"
COOKIE = "omioclink_accounts"


@router.get("/admin/users/{parent_id}/subaccounts")
async def admin_children(
    parent_id: int,
    session: SessionDep,
    hub: HubDep,
    _: AdminDep,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=100),
) -> dict[str, Any]:
    users = await session.scalars(
        select(User)
        .join(SubAccount, SubAccount.user_id == User.id)
        .where(SubAccount.parent_id == parent_id)
        .order_by(User.id)
        .offset(offset)
        .limit(limit)
    )
    count = await session.scalar(
        select(func.count()).select_from(SubAccount).where(SubAccount.parent_id == parent_id)
    )
    return {
        "items": [
            _user_response(user, hub).model_dump(by_alias=True, mode="json") for user in users
        ],
        "total": count,
    }


async def browser_owner(
    request: Request, session: SessionDep
) -> tuple[User, IdentityProvider, ExternalWebSession]:
    cookie = request.cookies.get(COOKIE, "")
    web = await session.get(ExternalWebSession, external_auth.digest(cookie)) if cookie else None
    if web is None or web.expires_at <= time.time():
        raise UnauthorizedError(t("sub.login_required"))
    owner = await session.get(User, web.user_id)
    provider_id = await session.scalar(
        select(ExternalIdentity.provider_id).where(ExternalIdentity.user_id == web.user_id)
    )
    if owner is None or owner.disabled or provider_id is None:
        raise UnauthorizedError(t("sub.login_required"))
    provider = await external_auth.enabled_provider(session, provider_id)
    if request.method not in {"GET", "HEAD"} and not secrets.compare_digest(
        request.headers.get("x-csrf-token", "").encode(), web.csrf.encode()
    ):
        raise ForbiddenError(t("sub.csrf"))
    return owner, provider, web


async def lock_owner(
    owner: tuple[User, IdentityProvider, ExternalWebSession], session: SessionDep
) -> tuple[User, IdentityProvider, ExternalWebSession]:
    # 在途操作可能等待管理员事务，取得写锁后必须重读权限和 Cookie，不能沿用旧授权。
    user, provider, web = owner
    locked = await session.execute(
        update(User).where(User.id == user.id).values(id=User.id),
        execution_options={"synchronize_session": False},
    )
    if not locked.rowcount:  # type: ignore[attr-defined]
        raise UnauthorizedError(t("sub.login_required"))
    fresh_user = await session.get(User, user.id, populate_existing=True)
    fresh_web = await session.get(ExternalWebSession, web.token_hash, populate_existing=True)
    if (
        fresh_user is None
        or fresh_user.disabled
        or fresh_web is None
        or fresh_web.expires_at <= time.time()
    ):
        raise UnauthorizedError(t("sub.login_required"))
    await session.refresh(provider)
    await external_auth.enabled_provider(session, provider.id)
    require_permission(provider)
    return fresh_user, provider, fresh_web


Owner = Annotated[tuple[User, IdentityProvider, ExternalWebSession], Depends(browser_owner)]


def child_response(user: User, hub: HubDep) -> dict[str, Any]:
    return {
        "id": user.id,
        "username": user.username,
        "displayName": user.display_name,
        "disabled": user.disabled,
        "online": hub.state.is_user_online(user.id),
        "createdAt": user.created_at.isoformat() if user.created_at else None,
    }


async def get_child(session: SessionDep, parent_id: int, child_id: int) -> User:
    child = await session.scalar(
        select(User)
        .join(SubAccount, SubAccount.user_id == User.id)
        .where(SubAccount.parent_id == parent_id, SubAccount.user_id == child_id)
    )
    if child is None:
        raise NotFoundError(t("sub.not_found"))
    return child


def require_permission(provider: IdentityProvider) -> None:
    if not provider.subaccounts_enabled:
        raise ForbiddenError(t("sub.not_authorized"), code="subaccounts_disabled")


def check_password(password: str, minimum: int) -> None:
    if len(password) < minimum or len(password.encode()) > BCRYPT_MAX_BYTES:
        raise ValidationError(t("sub.password_rules", minimum=minimum))


class CreateChild(external_auth.ExternalAuthModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    username: str = Field(min_length=3, max_length=32)
    password: str = Field(min_length=1, max_length=72)
    display_name: str = Field(default="", alias="displayName", max_length=48)

    @field_validator("username")
    @classmethod
    def username_format(cls, value: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9_\-]{3,32}", value):
            raise ValueError(t("sub.username_hint"))
        return value


class UpdateChild(external_auth.ExternalAuthModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    display_name: str | None = Field(default=None, alias="displayName", min_length=1, max_length=48)
    password: str | None = Field(default=None, min_length=1, max_length=72)
    disabled: bool | None = Field(default=None, strict=True)


@router.get("/accounts", response_class=HTMLResponse)
async def page(request: Request, settings: SettingsDep) -> HTMLResponse:
    nonce = secrets.token_urlsafe(24)
    api = request.scope.get("root_path", "") + settings.api_prefix
    # 回调可通过公开反代前缀访问；相对 API 地址跟随当前页面，根入口则使用配置前缀。
    if request.url.path.endswith(settings.api_prefix + "/accounts"):
        api = request.url.path.removesuffix("/accounts")
    config = {
        "api": api,
        "messages": {key[4:]: value for key, value in MESSAGES.items() if key.startswith("sub.")},
    }
    source = (WEB / "subaccounts.html").read_text("utf-8")
    source = source.replace(
        "__CONFIG__", json.dumps(config, ensure_ascii=False).replace("<", "\\u003c")
    )
    source = source.replace("__SCRIPT__", (WEB / "subaccounts.js").read_text("utf-8"))
    source = source.replace("__NONCE__", nonce)
    source = source.replace('lang="zh"', 'lang="' + get_current_locale() + '"', 1)
    return HTMLResponse(
        source,
        headers={
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": (
                f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
                "img-src https: http: data:; connect-src 'self'; frame-src http://127.0.0.1:*; "
                "base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
            ),
        },
    )


@router.get("/accounts/providers")
async def providers(session: SessionDep, response: Response) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    return {"items": await external_auth.public_providers(session)}


@router.post("/accounts/login/{provider_id}")
async def login(
    provider_id: str,
    request: Request,
    response: Response,
    session: SessionDep,
    limits: LoginLimitsDep,
) -> dict[str, str]:
    if request.headers.get("x-omioclink-request") != "1":
        raise ForbiddenError(t("sub.csrf"))
    result = await start(provider_id, Start(purpose="web"), request, response, session, limits)
    return {"authorizationUrl": result["authorizationUrl"]}


@router.get("/accounts/session")
async def status(
    owner: Owner, session: SessionDep, response: Response, settings: SettingsDep
) -> dict[str, Any]:
    user, provider, web = owner
    response.headers["Cache-Control"] = "no-store"
    count = await session.scalar(
        select(func.count()).select_from(SubAccount).where(SubAccount.parent_id == user.id)
    )
    flow_id = parse_qs(urlsplit(web.client_return).query).get("session", [""])[0]
    ready = await session.scalar(
        select(ExternalLogin.id).where(
            ExternalLogin.id == flow_id,
            ExternalLogin.user_id == user.id,
            ExternalLogin.phase == "ready",
            ExternalLogin.expires_at > time.time(),
            ExternalLogin.purpose == "client",
        )
    )
    return {
        "username": user.display_name,
        "provider": external_auth.config(provider).name,
        "enabled": provider.subaccounts_enabled,
        "limit": provider.subaccount_limit,
        "count": count,
        "csrf": web.csrf,
        "passwordMinimum": settings.password_min_length,
        "clientReturn": web.client_return if ready and web.client_expires_at > time.time() else "",
    }


@router.post("/accounts/logout", status_code=204)
async def logout(owner: Owner, session: SessionDep) -> Response:
    await session.delete(owner[2])
    response = Response(status_code=204, headers={"Cache-Control": "no-store"})
    response.delete_cookie(COOKIE)
    return response


@router.get("/accounts/subaccounts")
async def list_children(
    owner: Owner,
    session: SessionDep,
    hub: HubDep,
    response: Response,
    query: str = Query(default="", max_length=64),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=100),
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    statement = (
        select(User)
        .join(SubAccount, SubAccount.user_id == User.id)
        .where(SubAccount.parent_id == owner[0].id)
    )
    if query.strip():
        pattern = "%" + query.strip() + "%"
        statement = statement.where(
            or_(User.username.ilike(pattern), User.display_name.ilike(pattern))
        )
    count = await session.scalar(select(func.count()).select_from(statement.subquery()))
    users = await session.scalars(statement.order_by(User.id).offset(offset).limit(limit))
    return {"items": [child_response(user, hub) for user in users], "total": count}


@router.post("/accounts/subaccounts", status_code=201)
async def create_child(
    payload: CreateChild, owner: Owner, session: SessionDep, settings: SettingsDep, hub: HubDep
) -> dict[str, Any]:
    user, provider, _ = await lock_owner(owner, session)
    check_password(payload.password, settings.password_min_length)
    count = await session.scalar(
        select(func.count()).select_from(SubAccount).where(SubAccount.parent_id == user.id)
    )
    if (count or 0) >= provider.subaccount_limit:
        raise ForbiddenError(t("sub.limit_reached"), code="subaccount_limit")
    try:
        async with session.begin_nested():
            child = await accounts.create_user(
                session,
                username=payload.username,
                password=payload.password,
                display_name=payload.display_name or payload.username,
            )
            session.add(SubAccount(user_id=child.id, parent_id=user.id))
            await session.flush()
    except IntegrityError as exc:
        raise ConflictError(t("sub.username_taken"), code="username_taken") from exc
    return child_response(child, hub)


@router.patch("/accounts/subaccounts/{child_id}")
async def update_child(
    child_id: int,
    payload: UpdateChild,
    owner: Owner,
    session: SessionDep,
    settings: SettingsDep,
    hub: HubDep,
) -> dict[str, Any]:
    user, _, _ = await lock_owner(owner, session)
    child = await get_child(session, user.id, child_id)
    # 管理员禁用与主账号启用必须串行检查，避免在途请求覆盖管理员刚作出的禁用。
    locked = await session.execute(
        update(User).where(User.id == child.id).values(id=User.id),
        execution_options={"synchronize_session": False},
    )
    if not locked.rowcount:  # type: ignore[attr-defined]
        raise NotFoundError(t("sub.not_found"))
    await session.refresh(child)
    relation = await session.get(SubAccount, child.id, populate_existing=True)
    if payload.disabled is False and relation and relation.admin_disabled:
        raise ForbiddenError(t("sub.admin_disabled"))
    if payload.display_name is not None:
        child.display_name = payload.display_name
    if payload.password is not None:
        check_password(payload.password, settings.password_min_length)
        await accounts.change_password(session, child, payload.password)
    if payload.disabled is not None:
        child.disabled = payload.disabled
    await session.flush()
    if payload.password is not None or payload.disabled:
        await hub.kick_user(
            child.id, reason="account_disabled" if child.disabled else "token_revoked"
        )
    return child_response(child, hub)


@router.delete("/accounts/subaccounts/{child_id}", status_code=204)
async def delete_child(child_id: int, owner: Owner, session: SessionDep, hub: HubDep) -> Response:
    user, _, _ = await lock_owner(owner, session)
    child = await get_child(session, user.id, child_id)
    for room in list(hub.state.live_rooms()):
        if room.owner_id == child.id:
            await hub.close_room(room.room_id, reason="owner_deleted")
    await hub.kick_user(child.id, reason="account_deleted")
    await accounts.delete_user(session, child)
    return Response(status_code=204)
