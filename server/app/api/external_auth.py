"""第三方登录与管理端身份源配置接口。"""

import json
import secrets
import time
from typing import Any, Literal

from fastapi import APIRouter, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import Field
from sqlalchemy import delete, exists, select, update
from sqlalchemy.exc import IntegrityError

from app.api.admin import AdminDep
from app.api.auth import _issue_token
from app.api.deps import HubDep, LoginLimitsDep, SessionDep, SettingsDep
from app.core.errors import ConflictError, ForbiddenError, UnauthorizedError, ValidationError
from app.core.i18n import get_current_locale, t
from app.core.ratelimit import client_ip
from app.db.models import (
    ExternalAuthSettings,
    ExternalIdentity,
    ExternalLogin,
    ExternalWebSession,
    IdentityProvider,
    SubAccount,
)
from app.schemas import TokenResponse
from app.services import accounts, logins
from app.services import external_auth as service

router = APIRouter(tags=["第三方登录"])
NO_CACHE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


class Toggle(service.ExternalAuthModel):
    enabled: bool


class Start(service.ExternalAuthModel):
    return_uri: str = Field(default="", alias="returnUri", max_length=2048)
    purpose: Literal["client", "web"] = "client"


class Poll(service.ExternalAuthModel):
    completion_code: str = Field(default="", alias="completionCode", max_length=128)
    secret: str = Field(min_length=32, max_length=128)


def admin_provider(p: IdentityProvider) -> dict[str, Any]:
    result = service.config(p).model_dump(by_alias=True, exclude={"client_secret"})
    return {
        **result,
        "id": p.id,
        "hasSecret": bool(p.secret_encrypted),
        "roomLimits": {"privateRooms": p.private_room_limit, "publicRooms": p.public_room_limit},
        "subaccounts": {"enabled": p.subaccounts_enabled, "limit": p.subaccount_limit},
    }


@router.get("/admin/identity-providers")
async def providers(session: SessionDep, _: AdminDep) -> dict[str, Any]:
    rows = (await session.scalars(select(IdentityProvider).order_by(IdentityProvider.id))).all()
    return {
        "enabled": await service.is_enabled(session),
        "items": [admin_provider(p) for p in rows],
    }


@router.put("/admin/identity-providers/settings")
async def settings_toggle(
    payload: Toggle, session: SessionDep, hub: HubDep, _: AdminDep
) -> dict[str, bool]:
    row = await session.get(ExternalAuthSettings, 1)
    if row is None:
        row = ExternalAuthSettings(id=1)
        session.add(row)
    row.enabled = payload.enabled
    # 关闭后再开启也不能复用关闭前尚未完成的会话。
    if not payload.enabled:
        await session.execute(delete(ExternalLogin))
        await session.execute(delete(ExternalWebSession))
        for user_id in await session.scalars(select(SubAccount.user_id)):
            await hub.kick_user(user_id, reason="account_disabled")
    return {"enabled": row.enabled}


async def save_provider(
    p: IdentityProvider, payload: service.ProviderConfig, session: SessionDep, settings: SettingsDep
) -> dict[str, Any]:
    old = service.config(p) if p.config_json else None
    if old and (old.issuer, old.protocol, old.subject_claim, old.userinfo_endpoint) != (
        payload.issuer,
        payload.protocol,
        payload.subject_claim,
        payload.userinfo_endpoint,
    ):
        used = await session.scalar(select(exists().where(ExternalIdentity.provider_id == p.id)))
        if used:
            raise ConflictError(t("external.provider_in_use"), code="provider_in_use")
    if payload.client_secret is not None:
        p.secret_encrypted = (
            service.cipher(settings.jwt_secret).encrypt(payload.client_secret.encode()).decode()
            if payload.client_secret
            else ""
        )
    if payload.token_auth_method != "none" and not p.secret_encrypted:
        raise ValidationError(t("external.secret_required"))
    p.config_json = payload.model_dump_json(exclude={"client_secret"})
    p.revision = (p.revision or 0) + 1
    session.add(p)
    await session.flush()
    await session.execute(delete(ExternalLogin).where(ExternalLogin.provider_id == p.id))
    return admin_provider(p)


@router.post("/admin/identity-providers", status_code=201)
async def create_provider(
    payload: service.ProviderConfig, session: SessionDep, settings: SettingsDep, _: AdminDep
) -> dict[str, Any]:
    p = IdentityProvider(id=secrets.token_hex(12), config_json="", secret_encrypted="", revision=0)
    return await save_provider(p, payload, session, settings)


@router.put("/admin/identity-providers/{provider_id}")
async def update_provider(
    provider_id: str,
    payload: service.ProviderConfig,
    session: SessionDep,
    settings: SettingsDep,
    _: AdminDep,
    hub: HubDep,
) -> dict[str, Any]:
    p = await session.get(IdentityProvider, provider_id)
    if p is None:
        raise ValidationError(t("external.provider_missing"))
    result = await save_provider(p, payload, session, settings)
    if not payload.enabled:
        await session.execute(
            delete(ExternalWebSession).where(
                ExternalWebSession.user_id.in_(
                    select(ExternalIdentity.user_id).where(
                        ExternalIdentity.provider_id == provider_id
                    )
                )
            )
        )
        ids = await session.scalars(
            select(SubAccount.user_id)
            .join(ExternalIdentity, ExternalIdentity.user_id == SubAccount.parent_id)
            .where(ExternalIdentity.provider_id == provider_id)
        )
        for user_id in ids:
            await hub.kick_user(user_id, reason="account_disabled")
    return result


@router.delete("/admin/identity-providers/{provider_id}", status_code=204)
async def delete_provider(provider_id: str, session: SessionDep, _: AdminDep) -> Response:
    used = await session.scalar(select(exists().where(ExternalIdentity.provider_id == provider_id)))
    if used:
        raise ConflictError(t("external.provider_has_users"), code="provider_in_use")
    await session.execute(delete(IdentityProvider).where(IdentityProvider.id == provider_id))
    return Response(status_code=204)


@router.put("/admin/identity-providers/{provider_id}/room-limits")
async def update_room_limits(
    provider_id: str,
    payload: service.ProviderRoomLimits,
    session: SessionDep,
    hub: HubDep,
    _: AdminDep,
) -> dict[str, Any]:
    p = await session.get(IdentityProvider, provider_id)
    if p is None:
        raise ValidationError(t("external.provider_missing"))
    # 建房权限与认证配置分开保存，调整额度不应撤销正在进行的登录。
    p.private_room_limit = payload.private_rooms
    p.public_room_limit = payload.public_rooms
    if payload.subaccounts_enabled is not None:
        p.subaccounts_enabled = payload.subaccounts_enabled
    if payload.subaccount_limit is not None:
        p.subaccount_limit = payload.subaccount_limit
    await session.flush()
    if payload.subaccounts_enabled is False:
        ids = await session.scalars(
            select(SubAccount.user_id)
            .join(ExternalIdentity, ExternalIdentity.user_id == SubAccount.parent_id)
            .where(ExternalIdentity.provider_id == provider_id)
        )
        for user_id in ids:
            await hub.kick_user(user_id, reason="account_disabled")
    return admin_provider(p)


@router.post("/auth/external/{provider_id}/start")
async def start(
    provider_id: str,
    payload: Start,
    request: Request,
    response: Response,
    session: SessionDep,
    limits: LoginLimitsDep,
) -> dict[str, Any]:
    wait = limits.login_ip.hit("external:" + client_ip(request))
    if wait > 0:
        from app.core.errors import TooManyRequestsError

        raise TooManyRequestsError(t("external.rate_limited"), retry_after=wait)
    p = await service.enabled_provider(session, provider_id)
    back = service.return_uri(payload.return_uri) if payload.purpose == "client" else ""
    try:
        c = await service.resolved_config(service.config(p))
    except Exception as exc:
        raise ValidationError(
            t("external.provider_unavailable"), code="provider_unavailable"
        ) from exc
    now = int(time.time())
    await session.execute(delete(ExternalLogin).where(ExternalLogin.expires_at < now))
    state, secret, ticket = (secrets.token_urlsafe(32) for _ in range(3))
    flow = ExternalLogin(
        id=secrets.token_urlsafe(24),
        provider_id=p.id,
        revision=p.revision,
        state_hash=service.digest(state),
        poll_hash=service.digest(secret),
        browser_hash=service.digest(ticket),
        verifier=secrets.token_urlsafe(48),
        nonce=secrets.token_urlsafe(32),
        redirect_uri=c.redirect_uri,
        return_uri=back,
        expires_at=now + 300,
        authorization_url="",
        purpose=payload.purpose,
    )
    flow.authorization_url = service.authorization_url(
        c, state=state, nonce=flow.nonce, verifier=flow.verifier
    )
    session.add(flow)
    # 浏览器必须在回调的公开域名设置 cookie，兼容客户端通过内网别名连接同一服务端。
    url = c.redirect_uri.removesuffix("callback") + "browser/" + flow.id + "?ticket=" + ticket
    response.headers.update(NO_CACHE)
    return {"id": flow.id, "secret": secret, "authorizationUrl": url, "expiresIn": 300}


@router.get("/auth/external/browser/{flow_id}", name="external_browser")
async def browser(flow_id: str, ticket: str, session: SessionDep) -> Response:
    flow = await session.get(ExternalLogin, flow_id)
    if (
        flow is None
        or flow.expires_at < time.time()
        or flow.phase != "created"
        or not secrets.compare_digest(flow.browser_hash, service.digest(ticket))
    ):
        raise UnauthorizedError(t("external.session_invalid"))
    await service.enabled_provider(session, flow.provider_id)
    cookie = secrets.token_urlsafe(32)
    result = await session.execute(
        update(ExternalLogin)
        .where(ExternalLogin.id == flow.id, ExternalLogin.phase == "created")
        .values(phase="authorizing", browser_hash=service.digest(cookie))
    )
    if not result.rowcount:  # type: ignore[attr-defined]
        raise UnauthorizedError(t("external.session_used"))
    response = RedirectResponse(flow.authorization_url, status_code=303, headers=NO_CACHE)
    secure = flow.redirect_uri.startswith("https:")
    response.set_cookie(
        "external_" + flow.id,
        cookie,
        max_age=300,
        httponly=True,
        secure=secure,
        samesite="none" if secure else "lax",
    )
    return response


@router.get("/auth/external/callback")
@router.post("/auth/external/callback")
async def callback(request: Request, session: SessionDep, settings: SettingsDep) -> Response:
    params = dict(request.query_params) if request.method == "GET" else dict(await request.form())
    state = str(params.get("state", ""))
    flow = await session.scalar(
        select(ExternalLogin).where(ExternalLogin.state_hash == service.digest(state))
    )
    if flow is None or flow.expires_at < time.time():
        raise UnauthorizedError(t("external.session_expired"))
    cookie = request.cookies.get("external_" + flow.id, "")
    if not cookie or not secrets.compare_digest(flow.browser_hash, service.digest(cookie)):
        raise UnauthorizedError(t("external.browser_required"))
    p = await service.enabled_provider(session, flow.provider_id)
    if flow.revision != p.revision:
        raise UnauthorizedError(t("external.config_changed"))
    result = await session.execute(
        update(ExternalLogin)
        .where(ExternalLogin.id == flow.id, ExternalLogin.phase == "authorizing")
        .values(phase="processing")
    )
    if not result.rowcount:  # type: ignore[attr-defined]
        raise UnauthorizedError(t("external.callback_used"))
    # 先落盘占用状态，防止重复回调同时交换同一授权码。
    await session.commit()
    flow_id = flow.id
    success = False
    completion = secrets.token_urlsafe(32)
    web_cookie = ""
    try:
        if params.get("error") or not params.get("code"):
            raise ValueError(t("external.denied"))
        c = await service.resolved_config(service.config(p))
        if c.redirect_uri != flow.redirect_uri:
            raise ValueError(t("external.redirect_changed"))
        if params.get("iss") and params["iss"] != c.issuer:
            raise ValueError(t("external.response_issuer"))
        secret = (
            service.cipher(settings.jwt_secret).decrypt(p.secret_encrypted.encode()).decode()
            if p.secret_encrypted
            else ""
        )
        subject, name = await service.identity_claims(
            c, secret, str(params["code"]), flow.verifier, flow.nonce
        )
        # 外部请求期间可能撤销身份源或使会话过期，写入用户和 Cookie 前重新取得授权。
        locked = await session.execute(
            update(ExternalLogin)
            .where(
                ExternalLogin.id == flow_id,
                ExternalLogin.phase == "processing",
                ExternalLogin.expires_at > time.time(),
            )
            .values(phase="processing"),
            execution_options={"synchronize_session": False},
        )
        if not locked.rowcount:  # type: ignore[attr-defined]
            raise UnauthorizedError(t("external.session_expired"))
        await session.refresh(p)
        await service.enabled_provider(session, p.id)
        if flow.revision != p.revision:
            raise UnauthorizedError(t("external.config_changed"))
        # 并发首次登录由唯一约束收敛到同一个用户，失败的临时账号随 savepoint 回滚。
        try:
            async with session.begin_nested():
                user = await service.find_or_create_user(session, p.id, subject, name)
        except IntegrityError:
            user = await service.find_or_create_user(session, p.id, subject, name)
        if user.disabled:
            raise ValueError(t("external.account_disabled"))
        flow.user_id = user.id
        flow.completion_hash = service.digest(completion)
        flow.phase = "ready"
        username = user.username
        # 浏览器会话与客户端领取密钥独立；首次授权后即可停留在主账号管理页。
        web_cookie = secrets.token_urlsafe(32)
        await session.execute(
            delete(ExternalWebSession).where(ExternalWebSession.expires_at < time.time())
        )
        old_cookie = request.cookies.get("omioclink_accounts", "")
        if old_cookie:
            await session.execute(
                delete(ExternalWebSession).where(
                    ExternalWebSession.token_hash == service.digest(old_cookie)
                )
            )
        session.add(
            ExternalWebSession(
                token_hash=service.digest(web_cookie),
                user_id=user.id,
                csrf=secrets.token_urlsafe(32),
                expires_at=int(time.time()) + 8 * 3600,
                client_return=(
                    flow.return_uri + "?session=" + flow.id + "&completion=" + completion
                )
                if flow.purpose == "client"
                else "",
                client_expires_at=flow.expires_at,
            )
        )
        success = True
    except (ForbiddenError, UnauthorizedError):
        raise
    except Exception:
        # 失败时先回滚可能新建的用户；被管理员清理的流程不能再用旧 ORM 对象写回。
        await session.rollback()
        fresh_flow = await session.get(ExternalLogin, flow_id, populate_existing=True)
        if fresh_flow is None:
            raise UnauthorizedError(t("external.session_expired")) from None
        flow = fresh_flow
        flow.phase = "failed"
        username = "external:" + flow.provider_id
    await logins.record_login(
        session,
        source=logins.LOGIN_SOURCE_CLIENT,
        username=username,
        ip=client_ip(request),
        user_agent=request.headers.get("user-agent", ""),
        success=success,
    )
    await session.commit()
    message = t("external.callback_success" if success else "external.callback_failed")
    portal = flow.redirect_uri.removesuffix("/auth/external/callback") + "/accounts"
    if success:
        response: Response = RedirectResponse(portal, status_code=303, headers=NO_CACHE)
        response.set_cookie(
            "omioclink_accounts",
            web_cookie,
            max_age=8 * 3600,
            httponly=True,
            secure=flow.redirect_uri.startswith("https:"),
            samesite="lax",
        )
        response.delete_cookie("external_" + flow.id)
        return response
    target = json.dumps(portal)
    nonce = secrets.token_urlsafe(20)
    html = (
        f'<!doctype html><html lang="{get_current_locale()}">'
        '<meta charset="utf-8"><title>OmiocLink</title>'
        f'<body><p>{message}</p><a id="back">{t("sub.title")}</a>'
        f'<script nonce="{nonce}">const u={target};const a=document.getElementById("back");'
        "if(u){a.href=u;}else{a.remove();}</script></body></html>"
    )
    response = HTMLResponse(
        html,
        headers={
            **NO_CACHE,
            "Content-Security-Policy": (
                f"default-src 'none'; script-src 'nonce-{nonce}'; "
                "base-uri 'none'; frame-ancestors 'none'"
            ),
        },
    )
    response.delete_cookie("external_" + flow.id)
    return response


@router.post("/auth/external/sessions/{flow_id}/poll", response_model=TokenResponse | None)
async def poll(
    flow_id: str,
    payload: Poll,
    response: Response,
    session: SessionDep,
    settings: SettingsDep,
    hub: HubDep,
) -> TokenResponse | None:
    response.headers.update(NO_CACHE)
    flow = await session.get(ExternalLogin, flow_id)
    if (
        flow is None
        or flow.expires_at < time.time()
        or not secrets.compare_digest(flow.poll_hash, service.digest(payload.secret))
    ):
        raise UnauthorizedError(t("external.login_expired"), code="external_session_expired")
    p = await service.enabled_provider(session, flow.provider_id)
    if p.revision != flow.revision:
        raise UnauthorizedError(t("external.config_changed"))
    if flow.phase in {"failed", "consumed"}:
        raise ForbiddenError(t("external.login_failed"), code="external_login_failed")
    if flow.phase != "ready" or flow.user_id is None or not payload.completion_code:
        return None
    if not secrets.compare_digest(flow.completion_hash, service.digest(payload.completion_code)):
        raise ForbiddenError(t("external.completion_invalid"), code="external_completion_invalid")
    user = await accounts.get_user(session, flow.user_id)
    if user is None or user.disabled:
        raise ForbiddenError(t("external.account_unavailable"), code="account_disabled")
    result = await session.execute(
        update(ExternalLogin)
        .where(ExternalLogin.id == flow.id, ExternalLogin.phase == "ready")
        .values(phase="consumed")
    )
    if not result.rowcount:  # type: ignore[attr-defined]
        raise UnauthorizedError(t("external.result_used"))
    return _issue_token(user, settings, online=hub.state.is_user_online(user.id))


@router.post("/auth/external/sessions/{flow_id}/cancel", status_code=204)
async def cancel(flow_id: str, payload: Poll, session: SessionDep) -> Response:
    await session.execute(
        delete(ExternalLogin).where(
            ExternalLogin.id == flow_id, ExternalLogin.poll_hash == service.digest(payload.secret)
        )
    )
    return Response(status_code=204, headers=NO_CACHE)
