"""First-run setup, unlock/lock, login/logout."""

import asyncio
import time

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import auth, crypto, llm
from ..config import get_settings
from ..db import get_db
from ..models import Persona, User
from ..schemas import Credentials

router = APIRouter(prefix="/api", tags=["system"])
_fail = {"count": 0, "until": 0.0}


class SetupIn(BaseModel):
    passphrase: str = Field(min_length=12, max_length=500)
    username: str = Field(min_length=3, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$")
    password: str = Field(min_length=8, max_length=200)


class UnlockIn(BaseModel):
    passphrase: str = Field(min_length=1, max_length=500)


@router.get("/status")
def status(request: Request, db: Session = Depends(get_db)):
    out = {"initialised": crypto.is_initialised(), "unlocked": crypto.is_unlocked(), "user": None}
    if crypto.is_unlocked():
        try:
            u = auth.current_user(request, db)
            out["user"] = {"id": u.id, "username": u.username, "is_admin": u.is_admin}
        except HTTPException:
            pass
        out["registration_open"] = get_settings().allow_registration
    return out


@router.post("/setup")
def setup(body: SetupIn, response: Response, db: Session = Depends(get_db)):
    """First run only: choose the encryption passphrase and create the admin account."""
    if crypto.is_initialised():
        raise HTTPException(409, "Already set up")
    if body.passphrase == body.password:
        raise HTTPException(400, "Use a different passphrase and login password.")
    if db.scalars(select(User.id).limit(1)).first() is not None:
        raise HTTPException(409, "Users already exist")
    try:
        crypto.setup(body.passphrase)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    user = User(username=body.username, password_hash=auth.hash_password(body.password), is_admin=True)
    db.add(user)
    db.commit()
    db.add(Persona(owner_id=user.id, name=body.username, description="", is_default=True))
    db.commit()
    auth.start_session(db, user, response)
    return {"ok": True}


@router.post("/unlock")
async def unlock(body: UnlockIn):
    if not crypto.is_initialised():
        raise HTTPException(409, "Not set up yet")
    if crypto.is_unlocked():
        return {"ok": True}
    now = time.monotonic()
    if now < _fail["until"]:
        raise HTTPException(429, f"Too many attempts. Try again in {int(_fail['until'] - now) + 1}s.")
    try:
        await asyncio.to_thread(crypto.unlock, body.passphrase)
    except crypto.WrongPassphrase:
        _fail["count"] += 1
        if _fail["count"] >= 5:
            _fail["until"] = now + 30 * (2 ** min(_fail["count"] - 5, 6))
        raise HTTPException(401, "Wrong passphrase") from None
    _fail.update(count=0, until=0.0)
    return {"ok": True}


@router.post("/lock")
def lock(_: User = Depends(auth.require_admin)):
    crypto.lock()
    return {"ok": True}


@router.post("/login")
def login(body: Credentials, response: Response, db: Session = Depends(get_db)):
    user = db.scalars(select(User).where(User.username == body.username)).first()
    if not user or not auth.verify_password(body.password, user.password_hash):
        raise HTTPException(401, "Wrong username or password")
    auth.start_session(db, user, response)
    return {"id": user.id, "username": user.username, "is_admin": user.is_admin}


@router.post("/register")
def register(body: Credentials, response: Response, db: Session = Depends(get_db)):
    if not get_settings().allow_registration:
        raise HTTPException(403, "Registration is closed")
    if db.scalars(select(User).where(User.username == body.username)).first():
        raise HTTPException(409, "Username taken")
    user = User(username=body.username, password_hash=auth.hash_password(body.password), is_admin=False)
    db.add(user)
    db.commit()
    db.add(Persona(owner_id=user.id, name=body.username, is_default=True))
    db.commit()
    auth.start_session(db, user, response)
    return {"id": user.id, "username": user.username, "is_admin": False}


@router.post("/logout")
def logout(request: Request, response: Response, db: Session = Depends(get_db)):
    auth.end_session(db, request, response)
    return {"ok": True}


@router.get("/llm/health")
async def llm_health(_: User = Depends(auth.current_user)):
    return await llm.health()


@router.get("/admin/users")
def list_users(_: User = Depends(auth.require_admin), db: Session = Depends(get_db)):
    return [{"id": u.id, "username": u.username, "is_admin": u.is_admin, "created_at": u.created_at} for u in db.scalars(select(User)).all()]
