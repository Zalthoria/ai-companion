from fastapi import APIRouter, Depends, File, HTTPException, Response, UploadFile
from pydantic import BaseModel
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import cards, maintenance, media, presets
from ..auth import current_user, owned_or_404
from ..db import get_db
from ..models import Character, Chat, Media, Persona, User, utcnow
from ..schemas import CharacterIn, CharacterOut, PersonaIn, PersonaOut

router = APIRouter(prefix="/api", tags=["characters"])


def _scope(q, model, user: User, all_users: bool):
    return q if (all_users and user.is_admin) else q.where(model.owner_id == user.id)


# --- Characters -------------------------------------------------------------

@router.get("/characters", response_model=list[CharacterOut])
def list_characters(all_users: bool = False, user: User = Depends(current_user), db: Session = Depends(get_db)):
    q = _scope(select(Character), Character, user, all_users).where(Character.deleted_at.is_(None))
    return db.scalars(q.order_by(Character.updated_at.desc())).all()


@router.post("/characters", response_model=CharacterOut)
def create_character(body: CharacterIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    c = Character(owner_id=user.id, **body.model_dump())
    db.add(c)
    db.commit()
    return c


@router.get("/characters/{cid}", response_model=CharacterOut)
def get_character(cid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return owned_or_404(db, Character, cid, user)


@router.put("/characters/{cid}", response_model=CharacterOut)
def update_character(cid: int, body: CharacterIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    c = owned_or_404(db, Character, cid, user)
    for k, v in body.model_dump().items():
        setattr(c, k, v)
    db.commit()
    return c


@router.delete("/characters/{cid}")
def delete_character(cid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Moves the character, and every chat they're in, to the Trash."""
    c = owned_or_404(db, Character, cid, user)
    now = utcnow()
    c.deleted_at = now
    for chat_id in maintenance.chats_with_character(db, c.id):
        chat = db.get(Chat, chat_id)
        if chat and chat.deleted_at is None:
            chat.deleted_at = now
    db.commit()
    return {"ok": True}


# --- Trash ---------------------------------------------------------------------

def _trash_scope(model, user: User):
    q = select(model).where(model.deleted_at.is_not(None))
    return q if user.is_admin else q.where(model.owner_id == user.id)


@router.get("/trash")
def list_trash(user: User = Depends(current_user), db: Session = Depends(get_db)):
    chats = db.scalars(_trash_scope(Chat, user).order_by(Chat.deleted_at.desc())).all()
    chars = db.scalars(_trash_scope(Character, user).order_by(Character.deleted_at.desc())).all()
    return {
        "days": maintenance.TRASH_DAYS,
        "chats": [{"id": c.id, "title": c.title, "mode": c.mode, "deleted_at": c.deleted_at} for c in chats],
        "characters": [{"id": c.id, "name": c.name, "age": c.age, "deleted_at": c.deleted_at} for c in chars],
    }


@router.post("/trash/chats/{chat_id}/restore")
def restore_chat(chat_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    chat = owned_or_404(db, Chat, chat_id, user, include_deleted=True)
    chat.deleted_at = None
    for p in chat.participants:  # bring back its characters too
        p.character.deleted_at = None
    db.commit()
    return {"ok": True}


@router.post("/trash/characters/{cid}/restore")
def restore_character(cid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    c = owned_or_404(db, Character, cid, user, include_deleted=True)
    when = c.deleted_at
    c.deleted_at = None
    for chat_id in maintenance.chats_with_character(db, c.id):  # chats trashed along with them
        chat = db.get(Chat, chat_id)
        if chat and chat.deleted_at == when:
            chat.deleted_at = None
    db.commit()
    return {"ok": True}


@router.delete("/trash/chats/{chat_id}")
def purge_chat(chat_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    chat = owned_or_404(db, Chat, chat_id, user, include_deleted=True)
    if chat.deleted_at is None:
        raise HTTPException(400, "Move it to the Trash first")
    maintenance.purge_chats(db, [chat.id])
    return {"ok": True}


@router.delete("/trash/characters/{cid}")
def purge_character(cid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    c = owned_or_404(db, Character, cid, user, include_deleted=True)
    if c.deleted_at is None:
        raise HTTPException(400, "Move it to the Trash first")
    maintenance.purge_characters(db, [c.id])
    return {"ok": True}


@router.delete("/trash")
def empty_trash(user: User = Depends(current_user), db: Session = Depends(get_db)):
    chars = [c.id for c in db.scalars(_trash_scope(Character, user)).all()]
    chats = [c.id for c in db.scalars(_trash_scope(Chat, user)).all()]
    maintenance.purge_characters(db, chars)
    maintenance.purge_chats(db, [c for c in chats if db.get(Chat, c)])
    maintenance.compact(db)
    return {"ok": True}


@router.get("/presets")
def list_presets(user: User = Depends(current_user)):
    return [{k: p[k] for k in ("key", "name", "age", "gender", "tagline")} for p in presets.PRESETS]


@router.get("/presets/{key}")
def get_preset(key: str, user: User = Depends(current_user)):
    p = presets.BY_KEY.get(key)
    if not p:
        raise HTTPException(404, "Not found")
    return {k: v for k, v in p.items() if k != "key"} | {"warnings": []}


@router.post("/presets/{key}", response_model=CharacterOut)
def add_preset(key: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    p = presets.BY_KEY.get(key)
    if not p:
        raise HTTPException(404, "Not found")
    body = CharacterIn.model_validate({k: v for k, v in p.items() if k != "key"})
    c = Character(owner_id=user.id, **body.model_dump())
    db.add(c)
    db.commit()
    return c


@router.get("/scenarios")
def list_scenarios(user: User = Depends(current_user)):
    out = []
    for sc in presets.SCENARIOS:
        d = {k: sc[k] for k in ("key", "title", "tagline", "you_play", "role")}
        d["default_character"] = presets.character_spec(sc["cast"][0])["name"]
        out.append(d)
    return out


class ScenarioStart(BaseModel):
    character_id: int | None = None  # who plays the main role; default = the scenario's own character


@router.post("/scenarios/{key}")
def start_scenario(key: str, body: ScenarioStart | None = None, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Open a new scenario chat, casting one of the user's characters in the main role
    or creating/reusing the scenario's default character."""
    from ..schemas import ChatCreate
    from .chats import create_chat

    sc = presets.SCENARIO_BY_KEY.get(key)
    if not sc:
        raise HTTPException(404, "Not found")
    if body and body.character_id:
        lead = owned_or_404(db, Character, body.character_id, user)
        req = ChatCreate(mode="scenario", character_ids=[lead.id], title=f"{sc['title']} ({lead.name})",
                         premise=sc["premise"], narrator_style=sc["narrator_style"])
        return create_chat(req, user, db)
    mine = db.scalars(select(Character).where(Character.owner_id == user.id, Character.deleted_at.is_(None))).all()
    ids = []
    for ck in sc["cast"]:
        spec = presets.character_spec(ck)
        existing = next((c for c in mine if c.name == spec["name"]), None)
        if existing is None:
            body = CharacterIn.model_validate(spec)
            existing = Character(owner_id=user.id, **body.model_dump())
            db.add(existing)
            db.commit()
        ids.append(existing.id)
    req = ChatCreate(mode="scenario", character_ids=ids, title=sc["title"], premise=sc["premise"], narrator_style=sc["narrator_style"])
    return create_chat(req, user, db)


@router.post("/characters/import")
async def import_card(file: UploadFile = File(...), user: User = Depends(current_user)):
    """Parse a SillyTavern V1/V2/V3 card (JSON or PNG). Returns a draft; nothing is saved
    until the user sets an adult age and saves it through POST /characters."""
    raw = await file.read()
    if len(raw) > 20 * 1024 * 1024:
        raise HTTPException(413, "File too large")
    try:
        card = cards.parse_card(raw, file.filename or "")
    except cards.CardError as e:
        raise HTTPException(400, str(e)) from e
    draft = cards.card_to_draft(card)
    # Run the content checks now so problems show up before the user fills in the form.
    try:
        CharacterIn.model_validate({**draft, "age": draft["age"] or 18})
    except ValidationError as e:
        draft["warnings"].append("; ".join(err["msg"] for err in e.errors()))
    draft["has_image"] = raw.startswith(cards.PNG_SIG)
    return draft


@router.get("/characters/{cid}/export")
def export_card(cid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    c = owned_or_404(db, Character, cid, user)
    return cards.character_to_card(c)


@router.post("/characters/{cid}/avatar", response_model=CharacterOut)
async def upload_avatar(cid: int, file: UploadFile = File(...), user: User = Depends(current_user), db: Session = Depends(get_db)):
    c = owned_or_404(db, Character, cid, user)
    data = await file.read()
    try:
        m = media.save(db, c.owner_id, data, kind="avatar")
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    old = db.get(Media, c.avatar_media_id) if c.avatar_media_id else None
    c.avatar_media_id = m.id
    db.commit()
    if old:
        media.delete(db, old)
    return c


@router.get("/media/{mid}")
def get_media(mid: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    m = db.get(Media, mid)
    if m is None or not (user.is_admin or m.owner_id == user.id):
        raise HTTPException(404, "Not found")
    return Response(media.load(m), media_type=m.mime, headers={"Cache-Control": "private, max-age=3600"})


# --- Personas ----------------------------------------------------------------

@router.get("/personas", response_model=list[PersonaOut])
def list_personas(user: User = Depends(current_user), db: Session = Depends(get_db)):
    return db.scalars(select(Persona).where(Persona.owner_id == user.id).order_by(Persona.id)).all()


def _set_default(db: Session, user: User, p: Persona):
    if p.is_default:
        for other in db.scalars(select(Persona).where(Persona.owner_id == user.id, Persona.id != p.id)).all():
            other.is_default = False


@router.post("/personas", response_model=PersonaOut)
def create_persona(body: PersonaIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    p = Persona(owner_id=user.id, **body.model_dump())
    db.add(p)
    db.flush()
    _set_default(db, user, p)
    db.commit()
    return p


@router.put("/personas/{pid}", response_model=PersonaOut)
def update_persona(pid: int, body: PersonaIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    p = owned_or_404(db, Persona, pid, user)
    for k, v in body.model_dump().items():
        setattr(p, k, v)
    _set_default(db, user, p)
    db.commit()
    return p


@router.delete("/personas/{pid}")
def delete_persona(pid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    p = owned_or_404(db, Persona, pid, user)
    db.delete(p)
    db.commit()
    return {"ok": True}
