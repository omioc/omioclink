"""第三方登录协议边界与管理操作回归。"""

import base64
import hashlib
import json
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx2 as httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.asymmetric.ed448 import Ed448PrivateKey
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

from app.main import create_app
from app.services import external_auth as service
from tests.conftest import admin_login, auth_headers, make_settings, register_user

BASE = "/api/v1"
ADMIN = BASE + "/admin/identity-providers"
CALLBACK = BASE + "/auth/external/callback"


async def test_upstream_body_limit_aborts_stream_and_closes_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    class LargeBody(httpx.AsyncByteStream):
        read_count = 0
        closed = False

        async def __aiter__(self) -> AsyncIterator[bytes]:
            for _ in range(20):
                self.read_count += 1
                yield b"x" * (256 * 1024)

        async def aclose(self) -> None:
            self.closed = True

    stream = LargeBody()
    original = httpx.AsyncClient
    transport = httpx.MockTransport(lambda request: httpx.Response(200, stream=stream))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original(transport=transport, **kwargs))
    with pytest.raises(ValueError):
        await service.request_json("GET", "https://issuer.example/userinfo")
    assert stream.read_count == 5
    assert stream.closed


@pytest.mark.parametrize("body, valid", [(b'{"sub":"user"}', True), (b'[]', False), (b'broken', False)])
async def test_upstream_stream_json_validation(monkeypatch: pytest.MonkeyPatch, body: bytes, valid: bool) -> None:
    original = httpx.AsyncClient
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=body))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original(transport=transport, **kwargs))
    if valid:
        assert await service.request_json("GET", "https://issuer.example/userinfo") == {"sub": "user"}
    else:
        with pytest.raises(ValueError):
            await service.request_json("GET", "https://issuer.example/userinfo")


def provider_payload(**changes: Any) -> dict[str, Any]:
    return {
        "name": "测试身份源", "protocol": "oauth2", "clientId": "client-id",
        "clientSecret": "very-secret", "redirectUri": "http://testserver" + CALLBACK,
        "authorizationEndpoint": "http://issuer/authorize", "tokenEndpoint": "http://issuer/token",
        "userinfoEndpoint": "http://issuer/user", "scopes": "profile", "allowHttp": True,
        "subjectClaim": "id", "nameClaim": "name", **changes,
    }


def add_provider(client: TestClient, **changes: Any) -> tuple[dict, dict]:
    headers = admin_login(client)
    result = client.post(ADMIN, json=provider_payload(**changes), headers=headers)
    assert result.status_code == 201, result.text
    assert client.put(ADMIN + "/settings", json={"enabled": True}, headers=headers).status_code == 200
    return result.json(), headers


def begin(client: TestClient, provider_id: str) -> tuple[dict, dict]:
    result = client.post(BASE + f"/auth/external/{provider_id}/start", json={"returnUri": "omioclink://oauth/complete"})
    assert result.status_code == 200, result.text
    flow = result.json()
    response = client.get(flow["authorizationUrl"], follow_redirects=False)
    assert response.status_code == 303, response.text
    return flow, parse_qs(urlsplit(response.headers["location"]).query)


def poll(client: TestClient, flow: dict) -> Any:
    return client.post(BASE + f"/auth/external/sessions/{flow['id']}/poll", json={"secret": flow["secret"], "completionCode": flow.get("completion", "")})


def finish(client: TestClient, flow: dict, query: dict, code: str = "code") -> Any:
    response = client.get(CALLBACK, params={"state": query["state"][0], "code": code})
    status = client.get(BASE + "/accounts/session")
    if status.status_code == 200 and status.json()["clientReturn"]:
        flow["completion"] = parse_qs(urlsplit(status.json()["clientReturn"]).query)["completion"][0]
    return response


def mock_oauth(monkeypatch: pytest.MonkeyPatch, *, subject: Any = 42) -> list:
    requests: list = []

    async def request(method: str, url: str, **kwargs: Any) -> dict:
        requests.append((method, url, kwargs))
        if url.endswith("/token"):
            return {"access_token": "upstream-token", "token_type": "Bearer"}
        return {"id": subject, "name": "外部用户"}

    monkeypatch.setattr(service, "request_json", request)
    return requests


def test_management_public_metadata_and_restart(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    with TestClient(create_app(settings)) as client:
        assert client.get(ADMIN).status_code == 401
        assert client.get(BASE + "/server/info").json()["externalProviders"] == []
        p, headers = add_provider(client, iconUrl="http://issuer/logo.png")
        assert "clientSecret" not in p and p["hasSecret"]
        info = client.get(BASE + "/server/info").json()
        assert info["externalProviders"] == [{"id": p["id"], "name": p["name"], "iconUrl": p["iconUrl"]}]
        assert "very-secret" not in client.get(ADMIN, headers=headers).text
        page = client.get("/admin").text
        assert "accountSources" in page and "function editProvider" in page
        assert "EXTERNAL_AUTH_SCRIPT" not in page
    assert b"very-secret" not in (tmp_path / "test.db").read_bytes()
    with TestClient(create_app(settings)) as client:
        assert client.get(BASE + "/server/info").json()["externalProviders"][0]["id"] == p["id"]


def test_oauth_signup_isolated_from_builtin_and_single_use(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    register_user(client, "builtin")
    p, headers = add_provider(client)
    client.post(BASE + "/admin/registration", json={"allow": False}, headers=headers)
    assert client.post(BASE + "/auth/register", json={"username": "blocked", "password": "test-password"}).status_code == 403
    requests = mock_oauth(monkeypatch)
    flow, query = begin(client, p["id"])
    assert query["code_challenge_method"] == ["S256"]
    assert poll(client, flow).json() is None
    assert poll(client, {**flow, "secret": "x" * 40}).status_code == 401
    assert client.get(CALLBACK, params={"state": "wrong", "code": "code"}).status_code == 401
    response = finish(client, flow, query)
    assert response.status_code == 200
    assert "upstream-token" not in response.text and "accessToken" not in response.text
    assert poll(client, {**flow, "completion": ""}).json() is None
    assert poll(client, {**flow, "completion": "x" * 40}).status_code == 403
    session = poll(client, flow)
    assert session.status_code == 200, session.text
    user = session.json()["user"]
    assert user["displayName"] == "外部用户"
    assert user["passwordLogin"] is False
    assert client.get(BASE + "/auth/me", headers=auth_headers(session.json()["accessToken"])).status_code == 200
    assert poll(client, flow).status_code == 403
    assert client.get(CALLBACK, params={"state": query["state"][0], "code": "code"}).status_code == 401
    token_request = requests[0][2]["data"]
    assert base64.urlsafe_b64encode(hashlib.sha256(token_request["code_verifier"].encode()).digest()).decode().rstrip("=") == query["code_challenge"][0]
    assert client.get(BASE + "/admin/users?providerId=builtin", headers=headers).json()["total"] == 1
    assert client.get(BASE + f"/admin/users?providerId={p['id']}", headers=headers).json()["total"] == 1
    flow2, query2 = begin(client, p["id"])
    finish(client, flow2, query2, "another")
    assert poll(client, flow2).json()["user"]["id"] == user["id"]
    p2, _ = add_provider(client, name="另一个身份源")
    flow3, query3 = begin(client, p2["id"])
    finish(client, flow3, query3, "third")
    assert poll(client, flow3).json()["user"]["id"] != user["id"]
    assert client.delete(ADMIN + "/" + p["id"], headers=headers).status_code == 409
    assert client.put(ADMIN + "/" + p["id"], headers=headers, json=provider_payload(userinfoEndpoint="http://other/user")).status_code == 409
    client.patch(BASE + f"/admin/users/{user['id']}", headers=headers, json={"disabled": True})
    assert client.get(BASE + "/auth/me", headers=auth_headers(session.json()["accessToken"])).status_code == 401
    flow4, query4 = begin(client, p["id"])
    finish(client, flow4, query4, "fourth")
    assert poll(client, flow4).status_code == 403


def test_cancel_denied_callback_cookie_and_provider_disable(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    p, headers = add_provider(client)
    mock_oauth(monkeypatch)
    flow, query = begin(client, p["id"])
    cookies = dict(client.cookies)
    client.cookies.clear()
    assert client.get(CALLBACK, params={"state": query["state"][0], "code": "c"}).status_code == 401
    client.cookies.update(cookies)
    assert client.get(CALLBACK, params={"state": query["state"][0], "error": "access_denied"}).status_code == 200
    assert poll(client, flow).status_code == 403
    flow, _ = begin(client, p["id"])
    assert client.post(BASE + f"/auth/external/sessions/{flow['id']}/cancel", json={"secret": flow["secret"]}).status_code == 204
    assert poll(client, flow).status_code == 401
    flow, _ = begin(client, p["id"])
    client.put(ADMIN + "/settings", headers=headers, json={"enabled": False})
    assert poll(client, flow).status_code == 401
    assert client.get(BASE + "/server/info").json()["externalProviders"] == []
    assert client.post(BASE + f"/auth/external/{p['id']}/start", json={}).status_code == 403


@pytest.mark.parametrize("changes", [
    {"authorizationParams": {"state": "override"}}, {"tokenParams": {"code": "override"}},
    {"tokenHeaders": {"Authorization": "override"}}, {"allowHttp": False},
    {"protocol": "oidc", "issuer": "http://issuer", "scopes": "openid", "subjectClaim": "id"},
    {"name": " "}, {"iconUrl": "javascript:alert(1)"},
])
def test_config_rejects_unsafe_overrides(client: TestClient, changes: dict) -> None:
    assert client.post(ADMIN, headers=admin_login(client), json=provider_payload(**changes)).status_code == 422


@pytest.mark.parametrize("uri", ["https://evil/callback", "file:///tmp/x", "http://127.0.0.1.evil:123/oauth/complete", "http://localhost:123/oauth/complete"])
def test_return_uri_restrictions(client: TestClient, uri: str) -> None:
    p, _ = add_provider(client)
    assert client.post(BASE + f"/auth/external/{p['id']}/start", json={"returnUri": uri}).status_code == 422


def test_secret_rotation_and_expiry(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    p, headers = add_provider(client)
    mock_oauth(monkeypatch)
    flow, _ = begin(client, p["id"])
    payload = provider_payload(clientSecret="rotated-secret")
    response = client.put(ADMIN + "/" + p["id"], headers=headers, json=payload)
    assert response.status_code == 200 and response.json()["hasSecret"]
    assert "rotated-secret" not in response.text
    assert poll(client, flow).status_code == 401
    payload.pop("clientSecret")
    assert client.put(ADMIN + "/" + p["id"], headers=headers, json=payload).json()["hasSecret"]
    flow, query = begin(client, p["id"])
    monkeypatch.setattr("app.api.external_auth.time.time", lambda: 9999999999)
    assert poll(client, flow).status_code == 401
    assert client.get(CALLBACK, params={"state": query["state"][0], "code": "expired"}).status_code == 401


def test_missing_subject_and_form_post_callback(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    p, _ = add_provider(client)
    mock_oauth(monkeypatch, subject=None)
    flow, query = begin(client, p["id"])
    response = client.post(CALLBACK, data={"state": query["state"][0], "code": "code"})
    assert response.status_code == 200
    assert poll(client, flow).status_code == 403


def test_callback_uses_public_domain(client: TestClient) -> None:
    p, _ = add_provider(client, redirectUri="https://public.example/api/v1/auth/external/callback")
    response = client.post(BASE + f"/auth/external/{p['id']}/start", json={"returnUri": "omioclink://oauth/complete"})
    assert response.status_code == 200
    assert response.json()["authorizationUrl"].startswith("https://public.example/api/v1/auth/external/browser/")


@pytest.mark.parametrize("failure", [None, "nonce", "issuer", "audience", "signature", "expired", "userinfo", "azp", "algorithm"])
def test_oidc_signed_id_token_validation(client: TestClient, monkeypatch: pytest.MonkeyPatch, failure: str | None) -> None:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    jwk.update(kid="test", use="sig", alg="RS256")
    p, _ = add_provider(client, protocol="oidc", issuer="http://issuer", subjectClaim="sub", scopes="openid profile")
    query: dict = {}

    async def request(method: str, url: str, **kwargs: Any) -> dict:
        if url.endswith("openid-configuration"):
            return {"issuer": "http://issuer", "jwks_uri": "http://issuer/jwks"}
        if url.endswith("jwks"):
            return {"keys": [jwk]}
        if url.endswith("token"):
            now = int(time.time())
            claims = {"iss": "wrong" if failure == "issuer" else "http://issuer",
                      "aud": "wrong" if failure == "audience" else "client-id", "sub": "oidc-user",
                      "exp": now - 100 if failure == "expired" else now + 120, "iat": now,
                      "nonce": "wrong" if failure == "nonce" else query["nonce"][0]}
            if failure == "azp":
                claims["azp"] = "other-client"
            raw = jwt.encode(claims, "bad-key" * 8, algorithm="HS256") if failure == "algorithm" else jwt.encode(claims, other if failure == "signature" else key, algorithm="RS256", headers={"kid": "test"})
            return {"id_token": raw, "access_token": "access"}
        return {"sub": "wrong" if failure == "userinfo" else "oidc-user", "name": "OIDC 用户"}

    monkeypatch.setattr(service, "request_json", request)
    flow, query = begin(client, p["id"])
    assert finish(client, flow, query).status_code == 200
    result = poll(client, flow)
    assert result.status_code == (403 if failure else 200), result.text
    if not failure:
        assert result.json()["user"]["displayName"] == "OIDC 用户"


@pytest.mark.parametrize("userinfo", ["", "http://issuer/custom-user"])
async def test_manual_oidc_endpoints_still_discover_userinfo(
    monkeypatch: pytest.MonkeyPatch, userinfo: str
) -> None:
    calls: list[str] = []

    async def request(method: str, url: str, **kwargs: Any) -> dict:
        calls.append(url)
        return {
            "issuer": "http://issuer", "authorization_endpoint": "http://other/authorize",
            "token_endpoint": "http://other/token", "jwks_uri": "http://other/jwks",
            "userinfo_endpoint": "http://issuer/discovered-user",
        }

    monkeypatch.setattr(service, "request_json", request)
    config = service.ProviderConfig.model_validate(provider_payload(
        protocol="oidc", issuer="http://issuer", scopes="openid", subjectClaim="sub",
        jwksUri="http://issuer/jwks", userinfoEndpoint=userinfo,
    ))
    resolved = await service.resolved_config(config)
    assert resolved.userinfo_endpoint == (userinfo or "http://issuer/discovered-user")
    assert resolved.authorization_endpoint == config.authorization_endpoint
    assert resolved.token_endpoint == config.token_endpoint
    assert resolved.jwks_uri == config.jwks_uri
    assert len(calls) == (0 if userinfo else 1)


@pytest.mark.parametrize("explicit", [False, True])
async def test_manual_oidc_without_discovery_and_explicit_discovery_failure(
    monkeypatch: pytest.MonkeyPatch, explicit: bool
) -> None:
    async def request(method: str, url: str, **kwargs: Any) -> dict:
        raise ValueError("No discovery document")

    monkeypatch.setattr(service, "request_json", request)
    config = service.ProviderConfig.model_validate(provider_payload(
        protocol="oidc", issuer="http://issuer", scopes="openid", subjectClaim="sub",
        jwksUri="http://issuer/jwks", userinfoEndpoint="",
        discoveryUrl="http://issuer/discovery" if explicit else "",
    ))
    if explicit:
        with pytest.raises(ValueError, match="No discovery document"):
            await service.resolved_config(config)
    else:
        assert (await service.resolved_config(config)).userinfo_endpoint == ""


async def test_optional_userinfo_discovery_rejects_wrong_issuer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def request(method: str, url: str, **kwargs: Any) -> dict:
        return {"issuer": "http://wrong", "userinfo_endpoint": "http://wrong/user"}

    monkeypatch.setattr(service, "request_json", request)
    config = service.ProviderConfig.model_validate(provider_payload(
        protocol="oidc", issuer="http://issuer", scopes="openid", subjectClaim="sub",
        jwksUri="http://issuer/jwks", userinfoEndpoint="",
    ))
    with pytest.raises(ValueError):
        await service.resolved_config(config)


@pytest.mark.parametrize("curve", ["Ed25519", "Ed448"])
@pytest.mark.parametrize("failure", [None, "hash", "empty", "missing_token", "signature"])
async def test_eddsa_at_hash_validation(
    monkeypatch: pytest.MonkeyPatch, curve: str, failure: str | None
) -> None:
    key_type = Ed25519PrivateKey if curve == "Ed25519" else Ed448PrivateKey
    key, other = key_type.generate(), key_type.generate()
    jwk = json.loads(jwt.algorithms.OKPAlgorithm.to_jwk(key.public_key()))
    jwk.update(kid="eddsa", use="sig", alg="EdDSA")
    token = "upstream-access-token"
    hashed = hashlib.sha512(token.encode()).digest() if curve == "Ed25519" else (
        hashlib.shake_256(token.encode()).digest(114)
    )
    at_hash = base64.urlsafe_b64encode(hashed[: len(hashed) // 2]).decode().rstrip("=")
    now = int(time.time())
    claims = {
        "iss": "http://issuer", "aud": "client-id", "sub": "eddsa-user",
        "name": "EdDSA 用户", "iat": now, "exp": now + 120, "nonce": "nonce",
        "at_hash": "wrong" if failure == "hash" else "" if failure == "empty" else at_hash,
    }
    raw = jwt.encode(claims, other if failure == "signature" else key,
                     algorithm="EdDSA", headers={"kid": "eddsa"})

    async def request(method: str, url: str, **kwargs: Any) -> dict:
        if url.endswith("jwks"):
            return {"keys": [jwk]}
        return {"id_token": raw, **({} if failure == "missing_token" else {"access_token": token})}

    monkeypatch.setattr(service, "request_json", request)
    config = service.ProviderConfig.model_validate(provider_payload(
        protocol="oidc", issuer="http://issuer", scopes="openid", subjectClaim="sub",
        jwksUri="http://issuer/jwks", userinfoEndpoint="", idTokenAlgorithms=["EdDSA"],
    ))
    if failure:
        with pytest.raises((ValueError, jwt.PyJWTError)):
            await service.identity_claims(config, "secret", "code", "verifier", "nonce")
    else:
        assert await service.identity_claims(config, "secret", "code", "verifier", "nonce") == (
            "eddsa-user", "EdDSA 用户"
        )
