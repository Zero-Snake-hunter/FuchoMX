from datetime import date, datetime
from typing import Annotated, List, Literal, Optional

from pydantic import BaseModel, EmailStr, Field, StringConstraints, model_validator


# ── Auth ──────────────────────────────────────────────────────────────────────

class UserRegister(BaseModel):
    email: EmailStr
    password: str = Field(min_length=6)
    display_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=20)]

    @model_validator(mode="before")
    @classmethod
    def _sin_campos_de_rol(cls, data):
        # El rol solo se asigna directamente en la base, nunca desde el registro.
        if isinstance(data, dict) and ({"role", "is_admin"} & data.keys()):
            raise ValueError("Campo no permitido")
        return data


class UserLogin(BaseModel):
    email: EmailStr
    password: str


class UserResponse(BaseModel):
    id: str
    email: str
    display_name: str
    avatar_base64: Optional[str] = None
    total_points: int = 0
    created_at: datetime
    is_admin: bool = False


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserResponse


class RecoverPasswordRequest(BaseModel):
    email: EmailStr


class ResetPasswordRequest(BaseModel):
    token: str
    new_password: str = Field(min_length=6)


def serialize_user(user: dict) -> UserResponse:
    return UserResponse(
        id=str(user["_id"]),
        email=user["email"],
        display_name=user["display_name"],
        avatar_base64=user.get("avatar_base64"),
        total_points=user.get("total_points", 0),
        created_at=user["created_at"],
        is_admin=user.get("role") == "admin",
    )


# ── Quiniela ──────────────────────────────────────────────────────────────────

class QuinielaSubmit(BaseModel):
    jornada_id: str
    selections: List[dict]  # [{match_id: str, selection: str}]


# ── Leagues ───────────────────────────────────────────────────────────────────

MAX_MEMBERS_FREE = 25


class CreateLeagueRequest(BaseModel):
    name: str
    mode: str = "quiniela"  # "quiniela" o "fantasy"


class JoinLeagueRequest(BaseModel):
    code: str


# ── Admin ─────────────────────────────────────────────────────────────────────

class UpdateScoreRequest(BaseModel):
    home_score: int = Field(ge=0, le=99)
    away_score: int = Field(ge=0, le=99)


class UpdateKickoffRequest(BaseModel):
    start_at: datetime


class WCMatchStatsRequest(BaseModel):
    game_id: int
    match_id: str


class UpdateVisibilityRequest(BaseModel):
    hidden: bool


class UpdatePlayerNumberRequest(BaseModel):
    number: int = Field(ge=1, le=999)


class RosterPlayerIn(BaseModel):
    name: str
    position: str  # POR/DEF/MED/DEL
    number: Optional[int] = None


class TeamRosterUpdate(BaseModel):
    team_short_name: str
    players: List[RosterPlayerIn]


class UpdateRostersRequest(BaseModel):
    teams: List[TeamRosterUpdate]


# ── Fantasy ───────────────────────────────────────────────────────────────────

class FantasyTeamCreate(BaseModel):
    name: str


class FantasyLineupSubmit(BaseModel):
    jornada_id: str
    players: List[dict]  # [{player_id, position_slot}]
    dt_team_id: Optional[str] = None  # Director Técnico


# ── Liguilla ──────────────────────────────────────────────────────────────────

class BracketUpdateRequest(BaseModel):
    cuartos_winners: Optional[List[str]] = None
    semis_left_winner: Optional[str] = None
    semis_right_winner: Optional[str] = None
    champion: Optional[str] = None
    temporada: Optional[str] = None  # por defecto la temporada en curso; se indica para temporadas ya cerradas


class LiguillaLoadPhaseRequest(BaseModel):
    season: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]
    stage_num: int = Field(ge=1, le=10)
    phase: Literal["cuartos", "semis", "final"]
    desde: date
    hasta: date
    dry_run: bool = False
    force_deactivate: bool = False

    @model_validator(mode="after")
    def _rango_valido(self):
        if self.hasta < self.desde:
            raise ValueError("hasta debe ser igual o posterior a desde")
        if (self.hasta - self.desde).days > 31:
            raise ValueError("el rango no puede exceder 31 días")
        return self


# ── Push Notifications ────────────────────────────────────────────────────────

class RegisterPushTokenRequest(BaseModel):
    token: str
