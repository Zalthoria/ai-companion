from fastapi import APIRouter, Depends, File, HTTPException, Response, UploadFile
from pydantic import BaseModel
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import cards, media, presets
from ..auth import current_user, owned_or_404
from ..db import get_db
from ..models import Character, Media, Persona, User
from ..schemas import CharacterIn, CharacterOut, PersonaIn, PersonaOut

router = APIRouter(prefix="/api", tags=["characters"])


def _scope(q, model, user: User, all_users: bool):
    return q if (all_users and user.is_admin) else q.where(model.owner_id == user.id)


# --- Characters -------------------------------------------------------------

@router.get("/characters", response_model=list[CharacterOut])
def list_characters(all_users: bool = False, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return db.scalars(_scope(select(Character), Character, user, all_users).order_by(Character.updated_at.desc())).all()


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
    c = owned_or_404(db, Character, cid, user)
    db.delete(c)
    db.commit()
    return {"ok": True}


@router.get("/presets")
def list_presets(user: User = Depends(current_user)):
    return [{k: p[k] for k in ("key", "name", "age", "gender", "tagline")} for p in presets.PRESETS]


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
    mine = db.scalars(select(Character).where(Character.owner_id == user.id)).all()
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
