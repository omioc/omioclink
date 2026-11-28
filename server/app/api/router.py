"""REST 路由聚合。"""

from fastapi import APIRouter

from app.api import auth, avatars, external_auth, friends, meta, music, rooms, subaccounts

api_router = APIRouter()
api_router.include_router(meta.router)
api_router.include_router(auth.router)
api_router.include_router(avatars.router)
api_router.include_router(rooms.router)
api_router.include_router(friends.router)
api_router.include_router(music.router)
api_router.include_router(external_auth.router)
api_router.include_router(subaccounts.router)

__all__ = ["api_router"]
