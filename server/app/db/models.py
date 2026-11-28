"""ORM 模型。

服务器只持久化「账号 / 好友关系 / 房间元数据 / 进房历史」——
不落任何媒体、不落聊天内容（聊天走 P2P DataChannel），
也没有任何音乐元数据表（插件订阅地址存在 data 目录的 JSON 文件里）。
"""

from datetime import UTC, datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

__all__ = [
    "AdminAccount",
    "Friendship",
    "FriendshipStatus",
    "LoginRecord",
    "Room",
    "RoomMembership",
    "User",
    "utcnow",
]


def utcnow() -> datetime:
    return datetime.now(UTC)


class FriendshipStatus:
    PENDING = "pending"
    ACCEPTED = "accepted"

    ALL = (PENDING, ACCEPTED)


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    display_name: Mapped[str] = mapped_column(String(48))
    password_hash: Mapped[str] = mapped_column(String(128))
    avatar: Mapped[str | None] = mapped_column(String(64), default=None)
    #: 被管理员禁用后：不能登录、已签发的令牌立即失效、在线会话被踢下线
    disabled: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Room(Base):
    __tablename__ = "rooms"

    id: Mapped[str] = mapped_column(String(12), primary_key=True)
    name: Mapped[str] = mapped_column(String(48))
    owner_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    capacity: Mapped[int] = mapped_column(Integer, default=5)
    has_password: Mapped[bool] = mapped_column(Boolean, default=False)
    password_hash: Mapped[str | None] = mapped_column(String(128), default=None)
    is_public: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class RoomMembership(Base):
    """用户进房历史，用于「我的房间」列表（服务器不记录会话内容）。"""

    __tablename__ = "room_memberships"
    __table_args__ = (UniqueConstraint("room_id", "user_id", name="uq_room_membership"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    room_id: Mapped[str] = mapped_column(ForeignKey("rooms.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    joined_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_joined_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Friendship(Base):
    """好友关系。

    ``accepted`` 后写入双向两行，便于直接按 ``user_id`` 查询好友列表；
    ``pending`` 只存在一行（requester → addressee）。
    """

    __tablename__ = "friendships"
    __table_args__ = (
        UniqueConstraint("user_id", "friend_id", name="uq_friendship_pair"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    friend_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    status: Mapped[str] = mapped_column(String(16), default=FriendshipStatus.PENDING)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class AdminAccount(Base):
    """管理台管理员（单行表，``id`` 恒为 1）。

    独立成一张表而不是给 ``users`` 加 ``is_admin`` 列：管理员不该出现在客户端的
    账号列表里，也不需要禁用/好友那套语义；新表在旧库上由 ``create_all`` 直接建出来，
    不用写列升级。
    """

    __tablename__ = "admin_account"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    password_hash: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class LoginRecord(Base):
    """一次登录尝试（成功与失败都记）。

    只用于安全审计与「谁在扫号」的排查：不存密码、不存会话内容。
    ``username`` 是客户端填的原样值（可能是根本不存在或故意乱填的），
    所以这里**不做外键**——失败记录的账号可能压根没有对应的 ``users`` 行。
    """

    __tablename__ = "login_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    #: "client" = 客户端账号登录；"admin" = 管理台密码登录
    source: Mapped[str] = mapped_column(String(16), default="client")
    username: Mapped[str] = mapped_column(String(64), default="")
    ip: Mapped[str] = mapped_column(String(64), default="", index=True)
    user_agent: Mapped[str] = mapped_column(String(200), default="")
    success: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )


class ExternalAuthSettings(Base):
    """独立持久化开关，避免管理台设置随重启丢失。"""

    __tablename__ = "external_auth_settings"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)


class IdentityProvider(Base):
    __tablename__ = "identity_providers"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    config_json: Mapped[str] = mapped_column(Text)
    secret_encrypted: Mapped[str] = mapped_column(Text, default="")
    revision: Mapped[int] = mapped_column(Integer, default=1)
    private_room_limit: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    public_room_limit: Mapped[int] = mapped_column(Integer, default=2, server_default="2")
    subaccounts_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    subaccount_limit: Mapped[int] = mapped_column(Integer, default=1, server_default="1")


class SubAccount(Base):
    __tablename__ = "subaccounts"
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    parent_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    admin_disabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")


class ExternalWebSession(Base):
    """管理页使用独立 Cookie 会话，不接受客户端令牌或内置账号登录。"""

    __tablename__ = "external_web_sessions"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    csrf: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[int] = mapped_column(Integer, index=True)
    client_return: Mapped[str] = mapped_column(Text, default="")
    client_expires_at: Mapped[int] = mapped_column(Integer, default=0)


class ExternalIdentity(Base):
    __tablename__ = "external_identities"
    __table_args__ = (UniqueConstraint("provider_id", "subject"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    provider_id: Mapped[str] = mapped_column(ForeignKey("identity_providers.id"), index=True)
    subject: Mapped[str] = mapped_column(String(512))
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), unique=True, index=True
    )


class ExternalLogin(Base):
    """浏览器与客户端分别持有凭证，回调地址从不携带应用令牌。"""

    __tablename__ = "external_logins"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    provider_id: Mapped[str] = mapped_column(
        ForeignKey("identity_providers.id", ondelete="CASCADE"), index=True
    )
    revision: Mapped[int] = mapped_column(Integer)
    state_hash: Mapped[str] = mapped_column(String(64), unique=True)
    poll_hash: Mapped[str] = mapped_column(String(64))
    completion_hash: Mapped[str] = mapped_column(String(64), default="")
    browser_hash: Mapped[str] = mapped_column(String(64), default="")
    verifier: Mapped[str] = mapped_column(String(128))
    nonce: Mapped[str] = mapped_column(String(64))
    authorization_url: Mapped[str] = mapped_column(Text)
    redirect_uri: Mapped[str] = mapped_column(Text)
    return_uri: Mapped[str] = mapped_column(Text, default="")
    expires_at: Mapped[int] = mapped_column(Integer, index=True)
    phase: Mapped[str] = mapped_column(String(16), default="created")
    purpose: Mapped[str] = mapped_column(String(16), default="client", server_default="client")
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), default=None
    )
