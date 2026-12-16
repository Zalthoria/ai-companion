"""Password login with server-side sessions in an HttpOnly cookie.

Access rule (Christopher's choice, Dec 2026): every user sees only their own
characters, chats, memories, summaries and images. Admins can read everything.
Nothing is shared with third parties.
"""

import hashlib
import secrets
from datetime import timedelta

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from fastapi import Depends, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import get_settings
from .db import get_db
from .models import AuthSession, User, utcnow

COOKIE = "aic_session"
SESSION_DAYS = 30
_hasher = PasswordHasher()


def hash_password(pw: str) -> str:
    return _hasher.hash(pw)


def verify_password(pw: str, hashed: str) -> bool:
    try:
        return _hasher.verify(hashed, pw)
    except VerificationError:
        return False


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def start_session(db: Session, user: User, response: Response) -> None:
    token = secrets.token_urlsafe(32)
    db.add(AuthSession(id=_digest(token), user_id=user.id, expires_at=utcnow() + timedelta(days=SESSION_DAYS)))
    db.commit()
    response.set_cookie(
        COOKIE, token, max_age=SESSION_DAYS * 86400, httponly=True,
        samesite="strict", secure=get_settings().cookie_secure, path="/",
    )


def end_session(db: Session, request: Request, response: Response) -> None:
    token = request.cookies.get(COOKIE)
    if token:
        s = db.get(AuthSession, _digest(token))
        if s:
            db.delete(s)
            db.commit()
    response.delete_cookie(COOKIE, path="/")


def current_user(request: Request, db: Session = Depends(get_db)) -> User:
    token = request.cookies.get(COOKIE)
    if not token:
        raise HTTPException(401, "Not logged in")
    s = db.get(AuthSession, _digest(token))
    if not s:
        raise HTTPException(401, "Session expired")
    expires = s.expires_at if s.expires_at.tzinfo else s.expires_at.replace(tzinfo=utcnow().tzinfo)
    if expires < utcnow():
        db.delete(s)
        db.commit()
        raise HTTPException(401, "Session expired")
    user = db.get(User, s.user_id)
    if not user:
        raise HTTPException(401, "User gone")
    return user


def require_admin(user: User = Depends(current_user)) -> User:
    if not user.is_admin:
        raise HTTPException(403, "Admin only")
    return user


def can_access(user: User, owner_id: int) -> bool:
    return user.is_admin or user.id == owner_id


def owned_or_404(db: Session, model, obj_id: int, user: User, include_deleted: bool = False):
    obj = db.get(model, obj_id)
    # 404 rather than 403 so ids of other users' rows aren't confirmed to exist.
    if obj is None or not can_access(user, obj.owner_id) or (not include_deleted and getattr(obj, "deleted_at", None)):
        raise HTTPException(404, "Not found")
    return obj


def user_count(db: Session) -> int:
    return len(db.scalars(select(User.id).limit(1)).all())
