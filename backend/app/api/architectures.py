"""Benchmark privé sur un lot fixe. La V1 publique conserve ses propres quotas."""

import asyncio
import hashlib
import hmac
import json
import os
import secrets
import sys
import time
from pathlib import Path
from typing import Any, Literal

import httpx
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app.core.config import PROJECT_ROOT

router = APIRouter(prefix="/architectures")
PRIVATE = Path("/home/data/nba-lab")


class Match(BaseModel):
    model_config = ConfigDict(extra="forbid")
    run: str = Field(pattern=r"^[a-f0-9]{32}$")
    date: Literal["2025-06-22"]
    dataset: Literal["finals-v1"]


def authorize(token: str) -> dict[str, Any]:
    config = PRIVATE / "config.json"
    if not token or not config.is_file():
        raise HTTPException(403, "private")
    settings: dict[str, Any] = json.loads(config.read_text())
    if (
        not secrets.compare_digest(hashlib.sha256(token.encode()).hexdigest(), settings["digest"])
        or time.time() >= settings["expires"]
    ):
        raise HTTPException(403, "private")
    return settings


def reserve(version: str, run: str) -> None:
    # Ouverture exclusive sur le volume persistant, y compris au redémarrage du site.
    for slot in range(5):
        try:
            with (PRIVATE / f"{version}-{slot}").open("x") as f:
                f.write(run)
            return
        except FileExistsError:
            continue
    raise HTTPException(429, "limit")


async def worker(
    version: str, run: str, settings: dict[str, Any], *, sports: str | None = None
) -> dict[str, Any]:
    if version == "v3":
        async with httpx.AsyncClient(timeout=65) as client:
            response = await client.post(
                settings["databricks_url"] + "/api/brief",
                headers={
                    "Authorization": "Bearer " + settings["oauth"],
                    "X-NBA-Internal": settings["internal"],
                },
                json={"run": run, "date": "2025-06-22", "dataset": "finals-v1"},
            )
            result: dict[str, Any] = response.raise_for_status().json()
            if result.get("run") != run or result.get("version") != "v3":
                raise ValueError
            return result
    env = {
        "PYTHONPATH": str(PROJECT_ROOT / "maf_lib"),
        "PYTHONNOUSERSITE": "1",
        "OTEL_SDK_DISABLED": "true",
    }
    if version == "v1":
        env["DEMO_OPENROUTER_KEY"] = os.environ["DEMO_OPENROUTER_KEY"]
    else:
        env.update(FOUNDRY_MODEL="nba-review", FOUNDRY_PROJECT_ENDPOINT=settings["endpoint"])
        if settings.get("hosted"):
            env["NBA_REMOTE"] = "1"
        if settings.get("agent_version"):
            env.update(
                FOUNDRY_AGENT_NAME="nba-referee", FOUNDRY_AGENT_VERSION=settings["agent_version"]
            )
        if settings.get("toolbox_version"):
            env["NBA_TOOLBOX_VERSION"] = settings["toolbox_version"]
        for key in ("IDENTITY_HEADER", "IDENTITY_ENDPOINT"):
            env[key] = os.environ[key]
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        *(["nba.relay"] if sports else ["nba.match", version, run]),
        stdin=asyncio.subprocess.PIPE if sports else asyncio.subprocess.DEVNULL,
        cwd=PROJECT_ROOT / "experiments/maf",
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        data, _ = await proc.communicate(sports.encode()) if sports else await proc.communicate()
        if proc.returncode:
            raise RuntimeError
        parsed: dict[str, Any] = json.loads(data)
        return parsed
    finally:
        if proc.returncode is None:
            import signal

            os.killpg(proc.pid, signal.SIGKILL)
            await proc.wait()


COOKIE = "__Host-nba-lab"
ORIGIN = "https://nba-moa-sven.azurewebsites.net"


def session_settings(request: Request, ticket: str) -> dict[str, Any]:
    if request.method == "POST" and request.headers.get("origin") != ORIGIN:
        raise HTTPException(403, "origin")
    config = PRIVATE / "config.json"
    if not ticket or not config.is_file():
        raise HTTPException(403, "private")
    settings: dict[str, Any] = json.loads(config.read_text())
    expiry, _, signature = ticket.partition(".")
    if (
        len(expiry) != 10
        or not expiry.isascii()
        or not expiry.isdigit()
        or time.time() >= min(int(expiry), settings["expires"])
    ):
        raise HTTPException(403, "expired")
    expected = hmac.digest(
        bytes.fromhex(settings["digest"]), ("nba-lab:" + expiry).encode(), "sha256"
    ).hex()
    if not secrets.compare_digest(expected.encode(), signature.encode()):
        raise HTTPException(403, "signature")
    return settings


@router.get("/session")
def session(request: Request, response: Response) -> dict[str, str]:
    response.headers["Cache-Control"] = "private, no-store"
    try:
        session_settings(request, request.cookies.get(COOKIE, ""))
    except HTTPException:
        return {"mode": "replay"}
    return {"mode": "online"}


@router.post("/session")
def login(request: Request, response: Response) -> dict[str, str]:
    ticket = request.headers.get("X-NBA-Ticket", "")
    session_settings(request, ticket)
    response.set_cookie(
        COOKIE, ticket, max_age=600, secure=True, httponly=True, samesite="strict", path="/"
    )
    response.headers["Cache-Control"] = "private, no-store"
    return {"mode": "online"}


@router.post("/{version}")
async def compare_one(
    version: Literal["v1", "v2", "v3"], body: Match, request: Request, response: Response
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "private, no-store"
    token = request.headers.get("X-NBA-Operator", "")
    settings = (
        authorize(token) if token else session_settings(request, request.cookies.get(COOKIE, ""))
    )
    if version not in settings["enabled"]:
        raise HTTPException(503, "unavailable")
    reserve(version, body.run)
    try:
        async with asyncio.timeout(90):
            return await worker(version, body.run, settings)
    except (TimeoutError, ValueError, RuntimeError, KeyError, OSError, httpx.HTTPError):
        raise HTTPException(502, "provider") from None


class LiveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["sports"]
    day: str = Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
    team: str | None = Field(default=None, pattern=r"^[A-Z0-9]{2,4}$")


@router.post("/{platform}/live")
async def foundry_live(
    platform: Literal["foundry", "databricks"],
    body: LiveRequest,
    request: Request,
    response: Response,
):
    from datetime import date

    response.headers["Cache-Control"] = "private, no-store"
    token = request.headers.get("X-NBA-Operator", "")
    settings = (
        authorize(token) if token else session_settings(request, request.cookies.get(COOKIE, ""))
    )
    try:
        date.fromisoformat(body.day)
    except ValueError:
        raise HTTPException(422, "day") from None
    version = "v2" if platform == "foundry" else "v3"
    if (
        version not in settings["enabled"]
        or settings.get("sports_until_" + version, 0) <= time.time()
    ):
        raise HTTPException(503, "hosted_stopped")
    reserve(version, secrets.token_hex(16))
    try:
        async with asyncio.timeout(110):
            if version == "v3":
                async with httpx.AsyncClient(timeout=100) as client:
                    r = await client.post(
                        settings["databricks_url"] + "/api/live",
                        headers={
                            "Authorization": "Bearer " + settings["oauth"],
                            "X-NBA-Internal": settings["internal"],
                        },
                        json=body.model_dump(),
                    )
                    result = r.raise_for_status().json()
                    if (
                        result["request"] != body.model_dump()
                        or result["location"] != "Databricks Apps"
                    ):
                        raise ValueError
                    return result
            return await worker("v2", "", settings, sports=body.model_dump_json())
    except (TimeoutError, ValueError, RuntimeError, KeyError, OSError, httpx.HTTPError):
        raise HTTPException(502, "provider") from None
