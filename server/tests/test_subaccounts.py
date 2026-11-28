"""子账号权限、Cookie 会话与第三方身份源隔离回归。"""

import asyncio
import json
import shutil
import sqlite3
import subprocess
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier, Event
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.api import subaccounts as portal_api
from app.core.i18n import MESSAGES, SUPPORTED_LOCALES
from app.db.base import Database
from tests.conftest import auth_headers, register_user
from tests.test_external_auth import (
    ADMIN,
    BASE,
    CALLBACK,
    add_provider,
    begin,
    finish,
    mock_oauth,
    poll,
    provider_payload,
)

PORTAL = BASE + "/accounts"


def authorize(client: TestClient, provider: dict, headers: dict, *, enabled: bool = True, limit: int = 2) -> None:
    result = client.put(ADMIN + "/" + provider["id"] + "/room-limits", headers=headers,
        json={"privateRooms": 1, "publicRooms": 2, "subaccountsEnabled": enabled, "subaccountLimit": limit})
    assert result.status_code == 200, result.text


def owner_login(client: TestClient, monkeypatch: pytest.MonkeyPatch, provider: dict,
                *, subject: int = 42) -> tuple[dict, str, dict]:
    mock_oauth(monkeypatch, subject=subject)
    flow, query = begin(client, provider["id"])
    result = finish(client, flow, query)
    assert result.status_code == 200, result.text
    status = client.get(PORTAL + "/session")
    assert status.status_code == 200, status.text
    cookie = client.cookies.get("omioclink_accounts")
    assert cookie
    return status.json(), cookie, flow


def csrf(status: dict) -> dict:
    return {"X-CSRF-Token": status["csrf"]}


def child(client: TestClient, status: dict, username: str = "child_one") -> Any:
    return client.post(PORTAL + "/subaccounts", headers=csrf(status), json={
        "username": username, "password": "child-password", "displayName": "子用户",
    })


def child_login(client: TestClient, username: str = "child_one", password: str = "child-password") -> Any:
    return client.post(BASE + "/auth/login", json={"username": username, "password": password})


def test_main_cookie_login_crud_client_password_and_logout(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    provider, headers = add_provider(client)
    assert provider["subaccounts"] == {"enabled": False, "limit": 1}
    authorize(client, provider, headers)
    status, _, flow = owner_login(client, monkeypatch, provider)
    assert status["enabled"] and status["limit"] == 2
    assert status["clientReturn"].startswith("omioclink://oauth/complete?")
    assert poll(client, flow).status_code == 200
    assert client.get(PORTAL + "/session").json()["clientReturn"] == ""
    created = child(client, status)
    assert created.status_code == 201, created.text
    user = created.json()
    assert "password" not in user and "passwordHash" not in user
    token = child_login(client).json()["accessToken"]
    assert client.get(BASE + "/auth/me", headers=auth_headers(token)).status_code == 200
    url = PORTAL + "/subaccounts/" + str(user["id"])
    changed = client.patch(url, headers=csrf(status), json={"displayName": "新昵称", "password": "changed-password"})
    assert changed.status_code == 200
    assert client.get(BASE + "/auth/me", headers=auth_headers(token)).status_code == 401
    assert child_login(client, password="changed-password").status_code == 200
    assert client.get(PORTAL + "/subaccounts?query=新昵称").json()["total"] == 1
    assert client.delete(url, headers=csrf(status)).status_code == 204
    assert client.get(PORTAL + "/subaccounts").json()["total"] == 0
    assert client.post(PORTAL + "/logout", headers=csrf(status)).status_code == 204
    assert client.get(PORTAL + "/session").status_code == 401


@pytest.mark.parametrize("other_provider", [False, True])
def test_no_cross_parent_or_provider_access(client: TestClient, monkeypatch: pytest.MonkeyPatch, other_provider: bool) -> None:
    provider, headers = add_provider(client)
    authorize(client, provider, headers)
    first, cookie, _ = owner_login(client, monkeypatch, provider)
    user = child(client, first).json()
    if other_provider:
        provider, _ = add_provider(client, name="Other provider")
        authorize(client, provider, headers)
    second, _, _ = owner_login(client, monkeypatch, provider, subject=99)
    assert client.get(PORTAL + "/subaccounts").json()["items"] == []
    url = PORTAL + "/subaccounts/" + str(user["id"])
    assert client.patch(url, headers=csrf(second), json={"disabled": True}).status_code == 404
    assert client.delete(url, headers=csrf(second)).status_code == 404
    assert child(client, second).status_code == 409
    client.cookies.set("omioclink_accounts", cookie, domain="testserver.local", path="/")
    # 切换浏览器主账号会轮换会话，旧 Cookie 不能重新进入上一个租户。
    assert client.get(PORTAL + "/subaccounts").status_code == 401


def test_session_requires_real_external_cookie_and_csrf(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    builtin, _ = register_user(client, "builtin")
    assert client.get(PORTAL + "/session", headers=auth_headers(builtin)).status_code == 401
    assert client.post(PORTAL + "/login/missing").status_code == 403
    provider, headers = add_provider(client)
    authorize(client, provider, headers)
    status, _, flow = owner_login(client, monkeypatch, provider)
    owner_token = poll(client, flow).json()["accessToken"]
    assert client.post(PORTAL + "/subaccounts", json={"username": "bad", "password": "password"}).status_code == 403
    assert client.post(PORTAL + "/logout", headers={"X-CSRF-Token": "wrong"}).status_code == 403
    assert child(client, status).status_code == 201
    child_token = child_login(client).json()["accessToken"]
    client.cookies.clear()
    assert client.get(PORTAL + "/session", headers=auth_headers(owner_token)).status_code == 401
    assert client.get(PORTAL + "/session", headers=auth_headers(child_token)).status_code == 401
    assert client.get(ADMIN, headers=auth_headers(child_token)).status_code == 401


def test_subaccount_limits_disable_parent_and_admin_nested_list(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    provider, headers = add_provider(client)
    status, _, flow = owner_login(client, monkeypatch, provider)
    assert child(client, status).status_code == 403
    authorize(client, provider, headers, limit=1)
    created = child(client, status)
    assert created.status_code == 201
    user = created.json()
    assert child(client, status, "child_two").status_code == 403
    main = poll(client, flow).json()["user"]
    builtin, _ = register_user(client, "builtin")
    listing = client.get(BASE + "/admin/users?providerId=builtin", headers=headers).json()
    assert [item["username"] for item in listing["items"]] == ["builtin"]
    assert client.get(BASE + f"/admin/users?providerId={provider['id']}", headers=headers).json()["total"] == 1
    children = client.get(BASE + f"/admin/users/{main['id']}/subaccounts", headers=headers)
    assert children.json()["items"][0]["id"] == user["id"]
    assert client.get(BASE + f"/admin/users/{main['id']}/subaccounts", headers=auth_headers(builtin)).status_code == 401
    token = child_login(client).json()["accessToken"]
    client.patch(BASE + f"/admin/users/{main['id']}", headers=headers, json={"disabled": True})
    assert child_login(client).status_code == 403
    assert client.get(BASE + "/auth/me", headers=auth_headers(token)).status_code == 401
    assert client.get(PORTAL + "/session").status_code == 401
    client.patch(BASE + f"/admin/users/{main['id']}", headers=headers, json={"disabled": False})
    status, _, _ = owner_login(client, monkeypatch, provider)
    client.patch(BASE + f"/admin/users/{user['id']}", headers=headers, json={"disabled": True})
    assert child_login(client).status_code == 403
    assert client.patch(PORTAL + f"/subaccounts/{user['id']}", headers=csrf(status), json={"disabled": False}).status_code == 403
    client.patch(BASE + f"/admin/users/{user['id']}", headers=headers, json={"disabled": False})
    authorize(client, provider, headers, enabled=False)
    assert child_login(client).status_code == 403
    assert client.get(BASE + "/auth/me", headers=auth_headers(token)).status_code == 401
    assert client.get(PORTAL + "/subaccounts").json()["total"] == 1


def test_parent_delete_cascades_children_and_child_rooms(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    provider, headers = add_provider(client)
    authorize(client, provider, headers)
    status, _, flow = owner_login(client, monkeypatch, provider)
    created = child(client, status).json()
    token = child_login(client).json()["accessToken"]
    room = client.post(BASE + "/rooms", headers=auth_headers(token), json={"name": "子房间", "isPublic": False})
    assert room.status_code == 201
    assert client.post(BASE + "/rooms", headers=auth_headers(token), json={"name": "超额房间", "isPublic": False}).status_code == 403
    main = poll(client, flow).json()["user"]
    assert client.delete(BASE + f"/admin/users/{main['id']}", headers=headers).status_code == 204
    assert client.get(BASE + f"/admin/users/{main['id']}/subaccounts", headers=headers).json()["total"] == 0
    assert client.patch(BASE + f"/admin/users/{created['id']}", headers=headers, json={"disabled": False}).status_code == 404
    assert client.get(BASE + "/rooms/" + room.json()["roomId"]).status_code == 404
    assert client.get(BASE + "/auth/me", headers=auth_headers(token)).status_code == 401
    assert client.get(PORTAL + "/session").status_code == 401


def test_browser_only_signin_and_portal_security_headers(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    provider, _ = add_provider(client)
    mock_oauth(monkeypatch)
    result = client.post(PORTAL + "/login/" + provider["id"], headers={"X-OmiocLink-Request": "1"})
    assert result.status_code == 200
    assert list(result.json()) == ["authorizationUrl"]
    redirect = client.get(result.json()["authorizationUrl"], follow_redirects=False)
    state = parse_qs(urlsplit(redirect.headers["location"]).query)["state"][0]
    response = client.get(CALLBACK, params={"state": state, "code": "code"}, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"].endswith(PORTAL)
    assert "HttpOnly" in response.headers["set-cookie"]
    assert client.get(PORTAL + "/session").json()["clientReturn"] == ""
    page = client.get(PORTAL)
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
    assert page.headers["cache-control"] == "no-store"
    assert "client-session-secret" not in page.text


def test_parent_cannot_mass_assign_identity_or_admin_state(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    provider, headers = add_provider(client)
    authorize(client, provider, headers)
    status, _, _ = owner_login(client, monkeypatch, provider)
    for key, value in [("parentId", 999), ("providerId", "other"), ("admin_disabled", False)]:
        response = client.post(PORTAL + "/subaccounts", headers=csrf(status), json={
            "username": "child", "password": "child-password", key: value,
        })
        assert response.status_code == 422
    user = child(client, status).json()
    assert client.patch(PORTAL + f"/subaccounts/{user['id']}", headers=csrf(status), json={"parentId":999}).status_code == 422
    token = child_login(client).json()["accessToken"]
    client.put(ADMIN + "/settings", headers=headers, json={"enabled":False})
    assert child_login(client).status_code == 403
    assert client.get(BASE + "/auth/me", headers=auth_headers(token)).status_code == 401


def test_expired_cookie_is_rejected(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    provider, _ = add_provider(client)
    owner_login(client, monkeypatch, provider)
    monkeypatch.setattr("app.api.subaccounts.time.time", lambda: 9999999999)
    assert client.get(PORTAL + "/session").status_code == 401


def test_concurrent_child_creation_and_limit_reduction(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    provider, headers = add_provider(client)
    authorize(client, provider, headers, limit=1)
    status, _, _ = owner_login(client, monkeypatch, provider)
    barrier = Barrier(2)
    def create(index: int) -> int:
        barrier.wait(timeout=5)
        return int(child(client, status, "concurrent_" + str(index)).status_code)
    with ThreadPoolExecutor(max_workers=2) as executor:
        assert sorted(executor.map(create, [1, 2])) == [201, 403]
    authorize(client, provider, headers, limit=0)
    assert client.get(PORTAL + "/subaccounts").json()["total"] == 1
    assert child(client, status, "third_child").status_code == 403


def test_parent_delete_racing_creation_leaves_no_orphan(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    provider, headers = add_provider(client)
    authorize(client, provider, headers)
    status, _, flow = owner_login(client, monkeypatch, provider)
    main = poll(client, flow).json()["user"]
    barrier = Barrier(2)
    def create() -> int:
        barrier.wait(timeout=5)
        return int(child(client, status, "race_child").status_code)
    def remove() -> int:
        barrier.wait(timeout=5)
        return int(client.delete(BASE + f"/admin/users/{main['id']}", headers=headers).status_code)
    with ThreadPoolExecutor(max_workers=2) as executor:
        created, deleted = executor.submit(create), executor.submit(remove)
        assert created.result() in {201, 401}
        assert deleted.result() == 204
    assert client.get(BASE + "/admin/users?query=race_child", headers=headers).json()["total"] == 0


@pytest.mark.parametrize("method, revocation", [("POST", "permission"), ("PATCH", "logout"), ("DELETE", "global")])
def test_waiting_mutation_rechecks_authorization(client: TestClient, monkeypatch: pytest.MonkeyPatch, method: str, revocation: str) -> None:
    provider, headers = add_provider(client)
    authorize(client, provider, headers)
    status, _, _ = owner_login(client, monkeypatch, provider)
    user = child(client, status).json()
    arrived, release = Event(), Event()
    original = portal_api.lock_owner

    async def delayed(owner: Any, session: Any) -> Any:
        arrived.set()
        assert await asyncio.to_thread(release.wait, 5)
        return await original(owner, session)

    monkeypatch.setattr(portal_api, "lock_owner", delayed)
    url = PORTAL + "/subaccounts" + ("" if method == "POST" else f"/{user['id']}")
    payload = {"username": "late_child", "password": "child-password"} if method == "POST" else {"displayName": "late change"}
    request_options: dict[str, Any] = {"json": payload} if method != "DELETE" else {}
    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(client.request, method, url, headers=csrf(status), **request_options)
        try:
            assert arrived.wait(5)
            if revocation == "permission":
                authorize(client, provider, headers, enabled=False)
            elif revocation == "logout":
                assert client.post(PORTAL + "/logout", headers=csrf(status)).status_code == 204
            else:
                assert client.put(ADMIN + "/settings", headers=headers, json={"enabled": False}).status_code == 200
        finally:
            release.set()
        assert pending.result().status_code in {401, 403}
    users = client.get(BASE + "/admin/users?query=child", headers=headers).json()
    assert users["total"] == 1
    assert users["items"][0]["displayName"] == "子用户"


@pytest.mark.parametrize("global_switch", [False, True])
def test_disabled_login_revokes_browser_cookie_even_after_reenable(client: TestClient, monkeypatch: pytest.MonkeyPatch, global_switch: bool) -> None:
    provider, headers = add_provider(client)
    _, cookie, _ = owner_login(client, monkeypatch, provider)
    for enabled in (False, True):
        if global_switch:
            result = client.put(ADMIN + "/settings", headers=headers, json={"enabled": enabled})
        else:
            result = client.put(ADMIN + "/" + provider["id"], headers=headers, json=provider_payload(enabled=enabled))
        assert result.status_code == 200
    client.cookies.set("omioclink_accounts", cookie, domain="testserver.local", path="/")
    assert client.get(PORTAL + "/session").status_code == 401


@pytest.mark.parametrize("global_switch", [False, True])
def test_in_progress_callback_cannot_restore_revoked_login(client: TestClient, monkeypatch: pytest.MonkeyPatch, global_switch: bool) -> None:
    provider, headers = add_provider(client)
    mock_oauth(monkeypatch)
    flow, query = begin(client, provider["id"])
    arrived, release = Event(), Event()

    async def upstream(*args: Any, **kwargs: Any) -> tuple[str, str]:
        arrived.set()
        assert await asyncio.to_thread(release.wait, 5)
        return "new-owner", "Late owner"

    monkeypatch.setattr("app.services.external_auth.identity_claims", upstream)
    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(client.get, CALLBACK, params={"state": query["state"][0], "code": "code"})
        try:
            assert arrived.wait(5)
            if global_switch:
                result = client.put(ADMIN + "/settings", headers=headers, json={"enabled": False})
            else:
                result = client.put(ADMIN + "/" + provider["id"], headers=headers, json=provider_payload(enabled=False))
            assert result.status_code == 200
        finally:
            release.set()
        response = pending.result()
    assert response.status_code in {401, 403}
    assert "omioclink_accounts=" not in response.headers.get("set-cookie", "")
    assert client.get(BASE + f"/admin/users?providerId={provider['id']}", headers=headers).json()["total"] == 0
    assert poll(client, flow).status_code == 401


def test_admin_disable_racing_owner_enable_stays_disabled(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    provider, headers = add_provider(client)
    authorize(client, provider, headers)
    status, _, _ = owner_login(client, monkeypatch, provider)
    user = child(client, status).json()
    barrier = Barrier(2)
    def enable() -> int:
        barrier.wait(timeout=5)
        return int(client.patch(PORTAL + f"/subaccounts/{user['id']}", headers=csrf(status), json={"disabled":False}).status_code)
    def disable() -> int:
        barrier.wait(timeout=5)
        return int(client.patch(BASE + f"/admin/users/{user['id']}", headers=headers, json={"disabled":True}).status_code)
    with ThreadPoolExecutor(max_workers=2) as executor:
        enabled, disabled = executor.submit(enable), executor.submit(disable)
        assert enabled.result() in {200,403}
        assert disabled.result() == 200
    assert child_login(client).status_code == 403


def test_subaccount_messages_and_page_four_languages(client: TestClient) -> None:
    for key, values in MESSAGES.items():
        if not key.startswith("sub."):
            continue
        assert set(values) == set(SUPPORTED_LOCALES)
        for value in values.values():
            assert value and not value.endswith((".", "。")) and "。" not in value
    for locale in SUPPORTED_LOCALES:
        page = client.get("/accounts", headers={"Accept-Language": locale})
        assert page.status_code == 200
        assert f'lang="{locale}"' in page.text
        assert MESSAGES["sub.title"][locale] in page.text


def test_portal_script_without_browser() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("需要 Node.js 验证管理页脚本")
    config = {"api": BASE, "messages": {key[4:]: values for key, values in MESSAGES.items() if key.startswith("sub.")}}
    result = subprocess.run([node, str(Path(__file__).parent / "check_subaccounts_ui.cjs")],
                            input=json.dumps(config), text=True, capture_output=True, check=False)
    assert result.returncode == 0, result.stdout + result.stderr


async def test_upgrade_old_provider_and_in_progress_login(tmp_path: Path) -> None:
    path=tmp_path / "old.db"
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("CREATE TABLE identity_providers (id VARCHAR(32) PRIMARY KEY, config_json TEXT NOT NULL, secret_encrypted TEXT NOT NULL, revision INTEGER NOT NULL, private_room_limit INTEGER NOT NULL, public_room_limit INTEGER NOT NULL)")
        connection.execute("INSERT INTO identity_providers VALUES ('old', '{}', 'encrypted-secret', 5, 3, 4)")
        connection.execute("CREATE TABLE external_logins (id VARCHAR(64) PRIMARY KEY)")
        connection.execute("INSERT INTO external_logins VALUES ('pending')")
    database=Database(f"sqlite+aiosqlite:///{path}")
    try:
        await database.create_all()
        await database.create_all()
        async with database.session() as session:
            provider=(await session.execute(text("SELECT subaccounts_enabled, subaccount_limit, secret_encrypted, private_room_limit, public_room_limit FROM identity_providers"))).one()
            assert provider == (0, 1, 'encrypted-secret', 3, 4)
            assert (await session.execute(text("SELECT purpose FROM external_logins WHERE id='pending'"))).scalar_one() == 'client'
    finally:
        await database.dispose()
