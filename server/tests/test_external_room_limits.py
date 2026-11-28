"""身份源的房间授权按用户生效，覆盖存量升级、类型切换与并发边界。"""

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.i18n import SUPPORTED_LOCALES, Locale, t
from app.main import create_app
from tests.conftest import admin_login, auth_headers, make_settings, register_user
from tests.test_external_auth import (
    ADMIN,
    BASE,
    add_provider,
    begin,
    finish,
    mock_oauth,
    poll,
    provider_payload,
)


def login_external(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, provider_id: str, subject: int = 42
) -> str:
    mock_oauth(monkeypatch, subject=subject)
    flow, query = begin(client, provider_id)
    assert finish(client, flow, query).status_code == 200
    response = poll(client, flow)
    assert response.status_code == 200, response.text
    return str(response.json()["accessToken"])


def room(client: TestClient, token: str, *, public: bool) -> Any:
    return client.post(BASE + "/rooms", headers=auth_headers(token), json={
        "name": "测试房间", "isPublic": public,
    })


def test_default_limits_apply_per_user_and_builtin_unaffected(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider, _ = add_provider(client)
    assert provider["roomLimits"] == {"privateRooms": 1, "publicRooms": 2}
    token = login_external(client, monkeypatch, provider["id"])
    assert room(client, token, public=False).status_code == 201
    assert room(client, token, public=False).json()["code"] == "room_creation_limit"
    assert room(client, token, public=True).status_code == 201
    assert room(client, token, public=True).status_code == 201
    assert room(client, token, public=True).status_code == 403
    # 同身份源其他用户有独立额度；内置用户仍保持原来的建房规则。
    other = login_external(client, monkeypatch, provider["id"], subject=43)
    assert room(client, other, public=False).status_code == 201
    builtin, _ = register_user(client, "builtin")
    for _ in range(4):
        assert room(client, builtin, public=False).status_code == 201
        assert room(client, builtin, public=True).status_code == 201


def test_permission_changes_preserve_rooms_logins_and_auth_config(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider, headers = add_provider(client)
    token = login_external(client, monkeypatch, provider["id"])
    created = room(client, token, public=False).json()
    flow, query = begin(client, provider["id"])
    url = ADMIN + "/" + provider["id"] + "/room-limits"
    limits = {"privateRooms": 0, "publicRooms": 0}
    result = client.put(url, headers=headers, json=limits)
    assert result.status_code == 200, result.text
    assert result.json()["roomLimits"] == limits
    assert result.json()["hasSecret"]
    assert "very-secret" not in result.text
    assert client.get(BASE + "/rooms/" + created["roomId"]).status_code == 200
    assert room(client, token, public=False).status_code == 403
    assert room(client, token, public=True).status_code == 403
    # 授权不是认证配置变更，不应中断浏览器中的登录。
    assert finish(client, flow, query).status_code == 200
    assert poll(client, flow).status_code == 200
    update = provider_payload(name="改名身份源")
    update.pop("clientSecret")
    edited = client.put(ADMIN + "/" + provider["id"], headers=headers, json=update)
    assert edited.status_code == 200
    assert edited.json()["roomLimits"] == limits
    assert edited.json()["hasSecret"]
    raised = client.put(url, headers=headers, json={"privateRooms": 2, "publicRooms": 3})
    assert raised.status_code == 200
    assert room(client, token, public=False).status_code == 201
    assert room(client, token, public=False).status_code == 403
    second_provider, _ = add_provider(client, name="另一身份源")
    other = login_external(client, monkeypatch, second_provider["id"])
    assert room(client, other, public=False).status_code == 201
    assert room(client, other, public=False).status_code == 403


def test_deleting_room_frees_slot_and_switching_type_checks_target_limit(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider, headers = add_provider(client)
    token = login_external(client, monkeypatch, provider["id"])
    private = room(client, token, public=False).json()["roomId"]
    public = room(client, token, public=True).json()["roomId"]
    public2 = room(client, token, public=True).json()["roomId"]
    url = BASE + "/rooms/"
    user = auth_headers(token)
    assert client.patch(url + public, headers=user, json={"isPublic": False}).status_code == 403
    assert client.get(url + public).json()["isPublic"] is True
    assert client.patch(url + private, headers=user, json={"isPublic": True}).status_code == 403
    assert client.delete(url + public2, headers=user).status_code == 204
    assert client.patch(url + private, headers=user, json={"isPublic": True}).status_code == 200
    assert room(client, token, public=False).status_code == 201
    client.put(ADMIN + "/" + provider["id"] + "/room-limits", headers=headers,
               json={"privateRooms": 0, "publicRooms": 0})
    # 降额不影响已有房间的改名、容量调整或保持原类型。
    assert client.patch(url + public, headers=user,
                        json={"name": "保留房间", "capacity": 4, "isPublic": True}).status_code == 200


@pytest.mark.parametrize("invalid", [-1, 1.5, True, "2", None, 2147483648])
def test_permissions_require_admin_and_nonnegative_integers(client: TestClient, invalid: Any) -> None:
    provider, headers = add_provider(client)
    url = ADMIN + "/" + provider["id"] + "/room-limits"
    assert client.put(url, json={"privateRooms": 1, "publicRooms": 2}).status_code == 401
    for key in ("privateRooms", "publicRooms"):
        payload = {"privateRooms": 1, "publicRooms": 2, key: invalid}
        assert client.put(url, headers=headers, json=payload).status_code == 422
    assert client.get(ADMIN, headers=headers).json()["items"][0]["roomLimits"] == {
        "privateRooms": 1, "publicRooms": 2,
    }


@pytest.mark.parametrize("locale", SUPPORTED_LOCALES)
@pytest.mark.parametrize("public", [False, True])
def test_room_limit_errors_follow_request_language(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, locale: Locale, public: bool
) -> None:
    provider, headers = add_provider(client)
    token = login_external(client, monkeypatch, provider["id"])
    url = ADMIN + "/" + provider["id"] + "/room-limits"
    client.put(url, headers=headers, json={"privateRooms": 0, "publicRooms": 0})
    response = client.post(BASE + "/rooms", headers={**auth_headers(token), "Accept-Language": locale},
                           json={"name": "房间", "isPublic": public})
    assert response.status_code == 403
    assert response.json()["message"] == t(
        "external.public_room_limit" if public else "external.private_room_limit", locale=locale, limit=0,
    )
    assert response.headers["content-language"] == locale


def test_room_permissions_persist_and_old_database_gets_defaults(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    # 使用升级前的身份源表，确保 create_all 不会掩盖缺列问题。
    with closing(sqlite3.connect(tmp_path / "test.db")) as connection, connection:
        connection.execute("CREATE TABLE identity_providers (id VARCHAR(32) PRIMARY KEY, "
                           "config_json TEXT NOT NULL, secret_encrypted TEXT NOT NULL, "
                           "revision INTEGER NOT NULL)")
        payload = provider_payload()
        payload.pop("clientSecret")
        connection.execute("INSERT INTO identity_providers VALUES (?, ?, ?, ?)",
                           ("old-provider", json.dumps(payload), "", 1))
    with TestClient(create_app(settings)) as client:
        headers = admin_login(client)
        old = client.get(ADMIN, headers=headers).json()["items"][0]
        assert old["roomLimits"] == {"privateRooms": 1, "publicRooms": 2}
        assert client.put(ADMIN + "/old-provider/room-limits", headers=headers,
                          json={"privateRooms": 4, "publicRooms": 5}).status_code == 200
    with TestClient(create_app(settings)) as client:
        headers = admin_login(client)
        assert client.get(ADMIN, headers=headers).json()["items"][0]["roomLimits"] == {
            "privateRooms": 4, "publicRooms": 5,
        }


def test_concurrent_creation_cannot_exceed_limit(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider, _ = add_provider(client)
    token = login_external(client, monkeypatch, provider["id"])
    barrier = Barrier(2)

    def create() -> int:
        barrier.wait(timeout=5)
        return int(room(client, token, public=False).status_code)

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: create(), range(2)))
    assert sorted(results) == [201, 403]
    mine = client.get(BASE + "/rooms?scope=mine", headers=auth_headers(token)).json()
    assert mine["total"] == 1
