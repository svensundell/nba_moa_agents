"""Contrats communs aux deux interpréteurs. Aucun import de SDK d'orchestration."""

import hashlib
import json
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Literal
from uuid import uuid4
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field

DATA = json.loads(Path(__file__).with_name("finals.json").read_text())
ZONE = ZoneInfo("America/New_York")
ROLES = ("scores", "news", "stats", "injuries", "social")
READERS = ("analyst", "narrative")
GRAPH = "nba_maf_v1"
PROMPT = "review-v1"
SCENARIOS = ("normal", "social", "repair", "conflict", "missing", "empty", "demo")


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def uid():
    return uuid4().hex


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Budget(Contract):
    tools: int = Field(20, ge=0, le=20)
    models: int = Field(12, ge=0, le=12)
    tokens: int = Field(128, ge=1, le=128)
    seconds: float = Field(90, gt=0, le=90)


class Request(Contract):
    owner_id: str = Field(min_length=1)
    run_id: str = Field(default_factory=uid, pattern="^[a-f0-9]{32}$")
    trace_id: str = Field(default_factory=uid, pattern="^[a-f0-9]{32}$")
    anchor_date: date = date(2025, 6, 23)
    language: Literal["fr"] = "fr"
    question: Literal["Qui a gagné hier, de combien, et sur quelles sources ?"] = (
        "Qui a gagné hier, de combien, et sur quelles sources ?"
    )
    dataset_version: Literal["finals-v1"] = "finals-v1"
    budget: Budget = Budget()

    @property
    def day(self):
        return (self.anchor_date - timedelta(days=1)).isoformat()


class Evidence(Contract):
    evidence_id: int
    source: str
    tool: str
    args_hash: str
    observed_at: datetime
    game_id: str
    facts: dict[str, int]
    url: str | None
    status: Literal["ok", "unavailable", "no_game", "invalid", "budget", "timeout", "denied"]
    role: str
    turn: Literal[0, 1] = 0


class Claim(Contract):
    role: str
    text: str
    refs: list[int]
    turn: int


class Draft(Contract):
    evidence: list[Evidence]
    claims: list[Claim]
    text: str
    status: Literal["ok", "partial", "abstain"]
    turn: int


def spec(role, day):
    return {
        "scores": ("espn", "nba_scoreboard", {"date": day}),
        "stats": ("espn", "nba_boxscore", {"event_id": DATA["game"]}),
        "news": ("espn", "nba_headlines", {"limit": 5}),
        "injuries": ("espn", "nba_injury_headlines", {"limit": 5}),
        "social": ("reddit", "top_posts", {"limit": 5, "subreddit": "nba", "timeframe": "day"}),
    }[role]


def evidence(role, day, turn=0, status="ok", **facts):
    source, tool, args = spec(role, day)
    return Evidence(
        evidence_id=ROLES.index(role) + 1,
        role=role,
        source=source,
        tool=tool,
        args_hash=digest(args),
        observed_at=DATA["observed_at"],
        game_id=DATA["game"],
        facts=facts,
        url=("https://www.espn.com/nba/scoreboard/_/date/" + day.replace("-", ""))
        if role == "scores" and status == "ok"
        else None,
        status=status,
        turn=turn,
    )


def ordered(parts, roles, turn):
    by_role = {p.role: p for p in parts}
    if len(parts) != len(roles) or set(by_role) != set(roles) or any(p.turn != turn for p in parts):
        raise ValueError("Jonction incomplète, en double ou hors tour")
    return [by_role[r] for r in roles]


def normalize(role, day, raw, turn=0):
    def result(status="ok", **facts):
        return evidence(role, day, turn, status, **facts)

    if day != DATA["day"] or "error" in raw:
        return result("unavailable")
    if len(json.dumps(raw).encode()) > 16384:
        return result("invalid")
    if role == "social":
        return result(count=len(raw["posts"]))
    if role in ("news", "injuries"):
        if any(
            datetime.fromisoformat(i["published"]).astimezone(ZONE).date().isoformat() != day
            for i in raw["items"]
        ):
            return result("invalid")
        return result(count=len(raw["items"]))
    if role == "scores":
        if raw["date"] != day:
            return result("invalid")
        if not raw["games"]:
            return result("no_game")
        (game,) = raw["games"]
        if (
            not game["completed"]
            or game["event_id"] != DATA["game"]
            or game["start"] != DATA["start"]
            or datetime.fromisoformat(game["start"]).astimezone(ZONE).date().isoformat() != day
        ):
            return result("invalid")
        teams = game["teams"]
        scores = {t["abbrev"]: int(t["score"]) for t in teams}
    else:
        if raw["event_id"] != DATA["game"] or raw["status"] != "Final":
            return result("invalid")
        teams = raw["teams"]
        scores = {t["abbrev"]: sum(int(p["stats"]["PTS"]) for p in t["players"]) for t in teams}
    if (
        len(teams) != 2
        or set(scores) != {"OKC", "IND"}
        or not all(0 < n < 300 for n in scores.values())
        or scores["OKC"] == scores["IND"]
    ):
        return result("invalid")
    return result(**scores)


def conflict(ev):
    return ev[0].status == ev[2].status == "ok" and ev[0].facts != ev[2].facts


def refine(role, ev):
    score, news, stats, injuries, social = ev
    turn = stats.turn
    if role == "analyst":
        if score.status != "ok" or conflict(ev):
            text, refs = "Résultat non confirmé.", []
        else:
            f = score.facts
            win, lose = sorted(f, key=f.get, reverse=True)
            refs = [1, 3] if stats.status == "ok" else [1]
            text = f"{win} bat {lose} {f[win]}–{f[lose]}, écart de {f[win] - f[lose]} points."
    else:
        context = [(news, "Actualités"), (injuries, "Blessures"), (social, "Reddit")]
        refs = [e.evidence_id for e, _ in context if e.status == "ok"]
        text = " · ".join(
            f"{label} : " + (str(e.facts["count"]) if e.status == "ok" else "indisponible")
            for e, label in context
        )
    return Claim(role=role, text=text, refs=refs, turn=turn)


def compose(ev, claims):
    turn = ev[2].turn
    claims = ordered(claims, READERS, turn)
    if claims != [refine(r, ev) for r in READERS]:
        raise ValueError("Affirmation ou citation non vérifiée")
    status = "partial" if any(e.status != "ok" for e in ev) else "ok"
    if ev[0].status != "ok" or conflict(ev) or (turn and ev[2].status != "ok"):
        status = "abstain"
        text = (
            "Scores contradictoires."
            if conflict(ev)
            else "Aucun match au calendrier."
            if ev[0].status == "no_game" and ev[2].status != "ok"
            else "Score officiel manquant ou incohérent."
        )
    else:
        text = "\n".join(c.text + " " + "".join(f"[{i}]" for i in c.refs) for c in claims)
        if ev[2].status != "ok":
            text += "\nFeuille de match indisponible."
    return Draft(evidence=ev, claims=claims, text=text, status=status, turn=turn)


def validate(draft, day):
    ev = draft.evidence
    if len(ev) != len(ROLES):
        raise ValueError("Nombre de preuves")
    for role, e in zip(ROLES, ev, strict=True):
        expected = evidence(role, day, draft.turn if role == "stats" else 0, e.status, **e.facts)
        if e != expected or (e.status != "ok" and e.facts):
            raise ValueError("Preuve hors contrat")
        if e.status == "ok":
            if day != DATA["day"] or (
                role in ("stats", "scores") and e.facts != DATA["scoreboard"]
            ):
                raise ValueError("Score hors jeu de référence")
            if role in ("news", "social", "injuries") and (
                set(e.facts) != {"count"} or not 0 <= e.facts["count"] <= 5
            ):
                raise ValueError("Contexte invalide")
    if compose(ev, draft.claims) != draft or draft.status == "abstain":
        raise ValueError("Brouillon invalide")


def review_input(draft):
    return {
        "draft": draft.text,
        "evidence": [
            {"id": e.evidence_id, "facts": e.facts, "status": e.status, "role": e.role}
            for e in draft.evidence
        ],
    }


class LocalModel:
    name = "simulated"

    async def complete(self, task, payload, tokens):
        if task == "review":
            return "OK"
        if task == "select":
            return "nba_boxscore" if "feuille" in payload["question"] else "nba_scoreboard"
        raise ValueError(task)
