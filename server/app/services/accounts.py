"""账号服务。"""

import json
from collections.abc import Sequence

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password, verify_password
from app.db.models import ExternalAuthSettings, ExternalIdentity, IdentityProvider, SubAccount, User

__all__ = [
    "authenticate",
    "change_password",
    "count_users",
    "create_user",
    "delete_user",
    "get_user",
    "get_user_by_username",
    "list_users",
    "set_user_disabled",
    "update_profile",
]


async def list_users(
    session: AsyncSession,
    *,
    query: str | None = None,
    provider_id: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> Sequence[User]:
    """管理端用：列出账号，可按用户名/昵称模糊过滤。"""
    statement = select(User)
    if provider_id is not None:
        linked = select(ExternalIdentity.user_id)
        if provider_id == "builtin":
            statement = statement.where(
                User.id.not_in(linked), User.id.not_in(select(SubAccount.user_id))
            )
        else:
            statement = statement.where(
                User.id.in_(linked.where(ExternalIdentity.provider_id == provider_id))
            )
    if query:
        pattern = f"%{query.strip()}%"
        statement = statement.where(
            or_(User.username.ilike(pattern), User.display_name.ilike(pattern))
        )
    statement = statement.order_by(User.id).limit(limit).offset(offset)
    result = await session.execute(statement)
    return result.scalars().all()


async def count_users(
    session: AsyncSession, *, query: str | None = None, provider_id: str | None = None
) -> int:
    statement = select(func.count(User.id))
    if provider_id is not None:
        linked = select(ExternalIdentity.user_id)
        if provider_id == "builtin":
            statement = statement.where(
                User.id.not_in(linked), User.id.not_in(select(SubAccount.user_id))
            )
        else:
            statement = statement.where(
                User.id.in_(linked.where(ExternalIdentity.provider_id == provider_id))
            )
    if query:
        pattern = f"%{query.strip()}%"
        statement = statement.where(
            or_(User.username.ilike(pattern), User.display_name.ilike(pattern))
        )
    result = await session.execute(statement)
    return int(result.scalar_one())


async def get_user(session: AsyncSession, user_id: int) -> User | None:
    return await session.get(User, user_id)


async def get_user_by_username(session: AsyncSession, username: str) -> User | None:
    result = await session.execute(select(User).where(User.username == username))
    return result.scalar_one_or_none()


async def create_user(
    session: AsyncSession,
    *,
    username: str,
    password: str,
    display_name: str | None = None,
    avatar: str | None = None,
) -> User:
    user = User(
        username=username,
        display_name=display_name or username,
        password_hash=hash_password(password),
        avatar=avatar,
    )
    session.add(user)
    await session.flush()
    return user


async def authenticate(session: AsyncSession, username: str, password: str) -> User | None:
    user = await get_user_by_username(session, username)
    if user is None:
        # 仍然执行一次哈希校验，避免用响应时间区分「用户不存在」与「密码错误」
        verify_password(password, "$2b$12$" + "x" * 53)
        return None
    if not verify_password(password, user.password_hash):
        return None
    return user


async def account_available(session: AsyncSession, user: User) -> bool:
    if user.disabled:
        return False
    child = await session.get(SubAccount, user.id)
    if child is None:
        return True
    parent = await session.get(User, child.parent_id)
    provider = await session.scalar(
        select(IdentityProvider)
        .join(ExternalIdentity)
        .where(ExternalIdentity.user_id == child.parent_id)
    )
    enabled = await session.get(ExternalAuthSettings, 1)
    return bool(
        parent
        and not parent.disabled
        and provider
        and provider.subaccounts_enabled
        and enabled
        and enabled.enabled
        and json.loads(provider.config_json).get("enabled", True)
    )


async def family_ids(session: AsyncSession, user_id: int) -> list[int]:
    # 与子账号创建共用父用户写锁，删除时不能漏掉刚创建的子用户而留下孤儿账号。
    await session.execute(
        update(User).where(User.id == user_id).values(id=User.id),
        execution_options={"synchronize_session": False},
    )
    return [
        user_id,
        *(
            await session.scalars(select(SubAccount.user_id).where(SubAccount.parent_id == user_id))
        ).all(),
    ]


async def change_password(session: AsyncSession, user: User, password: str) -> User:
    """改口令。

    口令一变，「口令指纹」随之变化，此前签发的所有令牌立即失效
    （见 ``app.core.security.password_fingerprint`` 与 ``app.api.deps``）。
    """
    user.password_hash = hash_password(password)
    await session.flush()
    return user


async def set_user_disabled(session: AsyncSession, user: User, *, disabled: bool) -> User:
    """启用 / 禁用账号。禁用后令牌立即失效（校验侧会拒绝），在线会话由调用方踢下线。"""
    user.disabled = disabled
    await session.flush()
    return user


async def delete_user(session: AsyncSession, user: User) -> None:
    """删除账号。

    名下的房间、进房历史、好友关系都靠外键 ON DELETE CASCADE 一并清理
    （SQLite 需要在连接上打开 PRAGMA foreign_keys，见 ``Database``）。
    """
    # 归属表的级联只删关系，不会删除 User，必须先删除子用户，避免留下失去归属的账号。
    ids = await family_ids(session, user.id)
    await session.execute(delete(User).where(User.id.in_(ids[1:])))
    await session.execute(delete(User).where(User.id == user.id))


async def update_profile(
    session: AsyncSession,
    user: User,
    *,
    display_name: str | None = None,
) -> User:
    """改昵称。头像不走这里——它由 ``AvatarStore`` 落文件、由接口写版本号。"""
    if display_name is not None:
        user.display_name = display_name
    await session.flush()
    return user
