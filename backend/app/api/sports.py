"""Routes sportives de la Toolbox Foundry."""

import hashlib
import secrets
from datetime import date
from pathlib import Path

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response

from app.sports_sources import read

KEY_FILE = Path("/home/data/nba-lab/sports.sha256")


def authorize(response: Response, x_nba_tools: str = Header(default="")):
    response.headers["Cache-Control"] = "private, no-store"
    if (
        not x_nba_tools
        or not KEY_FILE.is_file()
        or not secrets.compare_digest(
            hashlib.sha256(x_nba_tools.encode()).hexdigest(), KEY_FILE.read_text().strip()
        )
    ):
        raise HTTPException(403, "private")


router = APIRouter(prefix="/sports", dependencies=[Depends(authorize)])
event_id = Query(..., pattern=r"^[0-9]{1,14}$")


@router.get("/schedule", operation_id="schedule")
async def games(day: date):
    return await read("schedule", day)


def add_operation(role):
    @router.get("/" + role, operation_id=role)
    async def operation(day: date, event: str = event_id):
        return await read(role, day, event)


for name in ("scores", "stats", "news", "injuries", "social"):
    add_operation(name)
