"""OIDC / OAuth2 授权码登录；身份只由提供方的稳定标识决定。"""

import base64
import hashlib
import json
import secrets
from typing import Any, Literal, Self
from urllib.parse import urlencode, urlsplit

import httpx2 as httpx
import jwt
from cryptography.fernet import Fernet
from pydantic import BaseModel, ConfigDict, Field, ModelWrapValidatorHandler, model_validator
from pydantic import ValidationError as PydanticValidationError
from pydantic.alias_generators import to_camel
from pydantic_core import PydanticCustomError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ForbiddenError, ValidationError
from app.core.i18n import t
from app.db.models import ExternalAuthSettings, ExternalIdentity, IdentityProvider, User

type IdTokenAlgorithm = Literal["RS256", "RS384", "RS512", "ES256", "ES384", "ES512", "EdDSA"]


class ExternalAuthModel(BaseModel):
    @model_validator(mode="wrap")
    @classmethod
    def _localized_validation(cls, value: Any, handler: ModelWrapValidatorHandler[Self]) -> Self:
        try:
            return handler(value)
        except PydanticValidationError as exc:
            # 内置类型/长度校验默认只有英文，第三方登录表单必须沿用请求语言。
            first = exc.errors()[0]
            if first["type"] == "value_error":
                message = str(first.get("ctx", {}).get("error", t("error.validation_failed")))
            else:
                field = ".".join(str(part) for part in first.get("loc", ())) or "body"
                message = t("external.config_field", field=field)
            raise PydanticCustomError("external_config", message) from exc


class ProviderRoomLimits(ExternalAuthModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")
    private_rooms: int = Field(ge=0, le=2147483647, strict=True)
    public_rooms: int = Field(ge=0, le=2147483647, strict=True)
    subaccounts_enabled: bool | None = Field(default=None, strict=True)
    subaccount_limit: int | None = Field(default=None, ge=0, le=2147483647, strict=True)


class ProviderConfig(ExternalAuthModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")
    name: str = Field(min_length=1, max_length=48)
    icon_url: str = Field(default="", max_length=4096)
    enabled: bool = True
    protocol: Literal["oidc", "oauth2"] = "oidc"
    issuer: str = Field(default="", max_length=2048)
    discovery_url: str = Field(default="", max_length=2048)
    client_id: str = Field(min_length=1, max_length=512)
    client_secret: str | None = Field(default=None, max_length=4096)
    redirect_uri: str = Field(min_length=1, max_length=2048)
    authorization_endpoint: str = Field(default="", max_length=2048)
    token_endpoint: str = Field(default="", max_length=2048)
    userinfo_endpoint: str = Field(default="", max_length=2048)
    jwks_uri: str = Field(default="", max_length=2048)
    scopes: str = Field(default="openid profile email", max_length=1024)
    token_auth_method: Literal["client_secret_basic", "client_secret_post", "none"] = (
        "client_secret_basic"
    )
    pkce: bool = True
    id_token_algorithms: list[IdTokenAlgorithm] = Field(
        default_factory=lambda: list[IdTokenAlgorithm](["RS256"]), min_length=1, max_length=7
    )
    subject_claim: str = Field(default="sub", min_length=1, max_length=128)
    name_claim: str = Field(default="name", min_length=1, max_length=128)
    userinfo_method: Literal["GET", "POST"] = "GET"
    userinfo_token_method: Literal["header", "query"] = "header"
    authorization_params: dict[str, str] = Field(default_factory=dict, max_length=30)
    token_params: dict[str, str] = Field(default_factory=dict, max_length=30)
    userinfo_params: dict[str, str] = Field(default_factory=dict, max_length=30)
    token_headers: dict[str, str] = Field(default_factory=dict, max_length=30)
    userinfo_headers: dict[str, str] = Field(default_factory=dict, max_length=30)
    allow_http: bool = False

    @model_validator(mode="after")
    def validate_config(self) -> "ProviderConfig":
        self.name = self.name.strip()
        if not self.name:
            raise PydanticCustomError("external_config", t("external.name_required"))
        for key in (
            "issuer",
            "discovery_url",
            "authorization_endpoint",
            "token_endpoint",
            "userinfo_endpoint",
            "jwks_uri",
            "redirect_uri",
            "icon_url",
        ):
            value = getattr(self, key)
            if value:
                parsed = urlsplit(value)
                if (
                    parsed.scheme not in (("https", "http") if self.allow_http else ("https",))
                    or not parsed.hostname
                    or parsed.username
                    or parsed.password
                    or parsed.fragment
                ):
                    raise PydanticCustomError(
                        "external_config", t("external.https_required", field=key)
                    )
        callback = urlsplit(self.redirect_uri)
        if not callback.path.endswith("/auth/external/callback") or callback.query:
            raise PydanticCustomError("external_config", t("external.callback_path"))
        if self.protocol == "oidc":
            if not self.issuer or "openid" not in self.scopes.split():
                raise PydanticCustomError("external_config", t("external.oidc_required"))
            if self.subject_claim != "sub":
                raise PydanticCustomError("external_config", t("external.oidc_subject"))
        elif not (self.authorization_endpoint and self.token_endpoint and self.userinfo_endpoint):
            raise PydanticCustomError("external_config", t("external.oauth_endpoints"))
        reserved = {
            "state",
            "nonce",
            "client_id",
            "redirect_uri",
            "response_type",
            "code_challenge",
            "code_challenge_method",
            "scope",
            "request",
            "request_uri",
        }
        if reserved & self.authorization_params.keys():
            raise PydanticCustomError("external_config", t("external.auth_override"))
        if {
            "code",
            "grant_type",
            "redirect_uri",
            "client_id",
            "client_secret",
            "code_verifier",
        } & self.token_params.keys():
            raise PydanticCustomError("external_config", t("external.token_override"))
        for headers in (self.token_headers, self.userinfo_headers):
            if any(
                k.lower() in {"authorization", "host", "cookie", "content-length"}
                or "\r" in k + v
                or "\n" in k + v
                for k, v in headers.items()
            ):
                raise PydanticCustomError("external_config", t("external.headers_override"))
        return self


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def cipher(secret: str) -> Fernet:
    # 与服务端持久化密钥绑定，数据库备份本身不暴露第三方 client secret。
    key = hashlib.sha256(("external-auth:" + secret).encode()).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def config(provider: IdentityProvider) -> ProviderConfig:
    return ProviderConfig.model_validate_json(provider.config_json)


async def is_enabled(session: AsyncSession) -> bool:
    row = await session.get(ExternalAuthSettings, 1, populate_existing=True)
    return row is not None and row.enabled


async def public_providers(session: AsyncSession) -> list[dict[str, str]]:
    if not await is_enabled(session):
        return []
    rows = (await session.scalars(select(IdentityProvider).order_by(IdentityProvider.id))).all()
    return [
        {"id": p.id, "name": c.name, "iconUrl": c.icon_url}
        for p in rows
        if (c := config(p)).enabled
    ]


async def enabled_provider(session: AsyncSession, provider_id: str) -> IdentityProvider:
    provider = await session.get(IdentityProvider, provider_id, populate_existing=True)
    if not await is_enabled(session) or provider is None or not config(provider).enabled:
        raise ForbiddenError(t("external.provider_disabled"), code="provider_disabled")
    return provider


async def request_json(method: str, url: str, **kwargs: Any) -> dict[str, Any]:
    # 不跟随重定向，避免凭证随错误配置的 30x 泄露到另一个主机。
    async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
        async with client.stream(method, url, **kwargs) as response:
            response.raise_for_status()
            content = bytearray()
            async for chunk in response.aiter_bytes():
                content.extend(chunk)
                if len(content) > 1024 * 1024:
                    raise ValueError(t("external.response_large"))
        # 分块校验在读取过程中执行，不能把不受限响应全部载入内存后才判断大小。
        result = json.loads(content)
        if not isinstance(result, dict):
            raise ValueError(t("external.response_json"))
        return result


async def resolved_config(c: ProviderConfig) -> ProviderConfig:
    if c.protocol != "oidc":
        return c
    manual = all((c.authorization_endpoint, c.token_endpoint, c.jwks_uri))
    metadata: dict[str, Any] = {}
    if c.discovery_url or not (manual and c.userinfo_endpoint):
        try:
            metadata = await request_json(
                "GET", c.discovery_url or c.issuer.rstrip("/") + "/.well-known/openid-configuration"
            )
        except (httpx.HTTPError, ValueError):
            # UserInfo 是可选项；没有发现文档的提供方仍可用手动端点校验 ID Token。
            if c.discovery_url or not manual:
                raise
        else:
            if metadata.get("issuer") != c.issuer:
                raise ValueError(t("external.discovery_issuer"))
    fields = c.model_dump()
    for key in ("authorization_endpoint", "token_endpoint", "userinfo_endpoint", "jwks_uri"):
        fields[key] = fields[key] or metadata.get(key, "")
    result = ProviderConfig.model_validate(fields)
    if not all((result.authorization_endpoint, result.token_endpoint, result.jwks_uri)):
        raise ValueError(t("external.oidc_endpoints"))
    return result


def authorization_url(c: ProviderConfig, *, state: str, nonce: str, verifier: str) -> str:
    params = {
        **c.authorization_params,
        "client_id": c.client_id,
        "redirect_uri": c.redirect_uri,
        "response_type": "code",
        "scope": c.scopes,
        "state": state,
    }
    if c.protocol == "oidc":
        params["nonce"] = nonce
    if c.pkce:
        params.update(
            code_challenge=base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
            .decode()
            .rstrip("="),
            code_challenge_method="S256",
        )
    return (
        c.authorization_endpoint
        + ("&" if "?" in c.authorization_endpoint else "?")
        + urlencode(params)
    )


def claim(data: dict[str, Any], path: str) -> Any:
    value: Any = data
    for part in path.split("."):
        value = value.get(part) if isinstance(value, dict) else None
    return value


async def identity_claims(
    c: ProviderConfig, secret: str, code: str, verifier: str, nonce: str
) -> tuple[str, str]:
    data = {
        **c.token_params,
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": c.redirect_uri,
        "client_id": c.client_id,
    }
    if c.pkce:
        data["code_verifier"] = verifier
    auth = None
    if c.token_auth_method == "client_secret_basic":
        from urllib.parse import quote_plus

        auth = httpx.BasicAuth(quote_plus(c.client_id), quote_plus(secret))
        data.pop("client_id")
    elif c.token_auth_method == "client_secret_post":
        data["client_secret"] = secret
    tokens = await request_json(
        "POST",
        c.token_endpoint,
        data=data,
        auth=auth,
        headers={"Accept": "application/json", **c.token_headers},
    )
    claims: dict[str, Any] = {}
    if c.protocol == "oidc":
        raw = tokens.get("id_token")
        if not isinstance(raw, str):
            raise ValueError(t("external.id_token_missing"))
        header = jwt.get_unverified_header(raw)
        if header.get("alg") not in c.id_token_algorithms:
            raise ValueError(t("external.algorithm_invalid"))
        jwks = await request_json("GET", c.jwks_uri)
        keys = [
            key
            for key in jwks.get("keys", [])
            if isinstance(key, dict)
            and (not header.get("kid") or key.get("kid") == header["kid"])
            and key.get("use", "sig") == "sig"
            and key.get("alg", header["alg"]) == header["alg"]
            and ("key_ops" not in key or "verify" in key["key_ops"])
        ]
        if len(keys) != 1:
            raise ValueError(t("external.signing_key"))
        key = jwt.PyJWK.from_dict(keys[0], algorithm=header["alg"])
        claims = jwt.decode(
            raw,
            key.key,
            algorithms=c.id_token_algorithms,
            audience=c.client_id,
            issuer=c.issuer,
            leeway=30,
            options={"require": ["exp", "iat", "sub", "iss", "aud", "nonce"]},
        )
        if claims["nonce"] != nonce or not isinstance(claims["sub"], str) or not claims["sub"]:
            raise ValueError(t("external.nonce_invalid"))
        if (
            (isinstance(claims["aud"], list) and len(claims["aud"]) > 1) or "azp" in claims
        ) and claims.get("azp") != c.client_id:
            raise ValueError(t("external.azp_invalid"))
        if "at_hash" in claims:
            if not isinstance(claims["at_hash"], str) or not claims["at_hash"]:
                raise ValueError(t("external.at_hash_invalid"))
            access_token = tokens.get("access_token")
            if not isinstance(access_token, str) or not access_token:
                raise ValueError(t("external.access_token_missing"))
            token_bytes = access_token.encode("ascii")
            if header["alg"] == "EdDSA":
                # EdDSA 的摘要取决于已验证签名的密钥曲线，不能只凭 alg 选 SHA-512。
                curve = keys[0].get("crv")
                if curve == "Ed25519":
                    hashed = hashlib.sha512(token_bytes).digest()
                elif curve == "Ed448":
                    hashed = hashlib.shake_256(token_bytes).digest(114)
                else:
                    raise ValueError(t("external.at_hash_unsupported"))
            else:
                bits = {
                    "RS256": 256,
                    "RS384": 384,
                    "RS512": 512,
                    "ES256": 256,
                    "ES384": 384,
                    "ES512": 512,
                }.get(header["alg"])
                if bits is None:
                    raise ValueError(t("external.at_hash_unsupported"))
                hashed = hashlib.new(f"sha{bits}", token_bytes).digest()
            expected = base64.urlsafe_b64encode(hashed[: len(hashed) // 2]).decode().rstrip("=")
            if not secrets.compare_digest(expected, claims["at_hash"]):
                raise ValueError(t("external.at_hash_invalid"))
    if c.userinfo_endpoint:
        token = tokens.get("access_token")
        if not isinstance(token, str) or not token:
            raise ValueError(t("external.access_token_missing"))
        headers = {"Accept": "application/json", **c.userinfo_headers}
        params = dict(c.userinfo_params)
        if c.userinfo_token_method == "header":
            if tokens.get("token_type", "Bearer").lower() != "bearer":
                raise ValueError(t("external.access_token_type"))
            headers["Authorization"] = "Bearer " + token
        else:
            params["access_token"] = token
        info = await request_json(
            c.userinfo_method,
            c.userinfo_endpoint,
            headers=headers,
            **({"params": params} if c.userinfo_method == "GET" else {"data": params}),
        )
        if c.protocol == "oidc" and info.get("sub") != claims["sub"]:
            raise ValueError(t("external.userinfo_subject"))
        claims.update(info)
    subject = claim(claims, c.subject_claim)
    if (
        isinstance(subject, bool)
        or not isinstance(subject, (str, int))
        or not str(subject)
        or len(str(subject)) > 512
    ):
        raise ValueError(t("external.subject_missing"))
    name = claim(claims, c.name_claim) or claims.get("preferred_username") or c.name
    return str(subject), str(name)[:48]


async def find_or_create_user(
    session: AsyncSession, provider_id: str, subject: str, name: str
) -> User:
    identity = await session.scalar(
        select(ExternalIdentity).where(
            ExternalIdentity.provider_id == provider_id, ExternalIdentity.subject == subject
        )
    )
    if identity:
        user = await session.get(User, identity.user_id)
        if user is None:
            raise ValidationError(t("external.identity_missing"))
        return user
    # 不按邮箱或昵称自动关联，防止第三方同名账号接管内置用户。
    user = User(username="ext_" + secrets.token_hex(14), display_name=name, password_hash="")
    session.add(user)
    await session.flush()
    session.add(ExternalIdentity(provider_id=provider_id, subject=subject, user_id=user.id))
    await session.flush()
    return user


def return_uri(value: str) -> str:
    if not value:
        raise ValidationError(t("external.return_required"), code="invalid_return_uri")
    parsed = urlsplit(value)
    if value == "omioclink://oauth/complete":
        return value
    if (
        parsed.scheme == "http"
        and parsed.hostname == "127.0.0.1"
        and parsed.port
        and parsed.path == "/oauth/complete"
        and not parsed.query
        and not parsed.fragment
        and not parsed.username
        and not parsed.password
    ):
        return value
    raise ValidationError(
        t("external.return_invalid"), code="invalid_return_uri"
    )
