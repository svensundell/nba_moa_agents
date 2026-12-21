"""Collecte NBA sans dépendance au serveur web. Au déploiement, chaque service reçoit ce module."""

import re
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx

ESPN = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba"
THREADS = "https://arctic-shift.photon-reddit.com/api/posts/search"
NY = ZoneInfo("America/New_York")


async def fetch(url, **params):
    async with httpx.AsyncClient(timeout=7, follow_redirects=False) as client:
        response = await client.get(url, params=params)
        response.raise_for_status()
        return response.json(), str(response.url)


def schedule(raw, day):
    games = []
    for row in raw["events"]:
        (match,) = row["competitions"]
        if datetime.fromisoformat(row["date"]).astimezone(NY).date() != day:
            continue
        status = row["status"]["type"]
        games.append(
            dict(
                event=row["id"],
                start=row["date"],
                state=status["description"],
                final=status["completed"] is True and status["state"] == "post",
                teams=[
                    {"team": c["team"]["abbreviation"], "points": c.get("score")}
                    for c in match["competitors"]
                ],
            )
        )
    return games


def sheet(raw, role):
    teams, absences = [], []
    for t in raw["boxscore"]["players"]:
        club = t["team"]["abbreviation"]
        players = []
        for g in t["statistics"]:
            idx = g["keys"].index("points")
            for row in g["athletes"]:
                athlete = row["athlete"]
                if row["didNotPlay"]:
                    reason = (row.get("reason") or "").strip()
                    if reason and "COACH" not in reason.upper():
                        absences.append(
                            dict(team=club, name=athlete["displayName"], reason=reason[:100])
                        )
                    continue
                players.append(
                    dict(id=athlete["id"], name=athlete["displayName"], points=row["stats"][idx])
                )
        teams.append(dict(team=club, players=players))
    return {"teams": teams} if role == "stats" else {"absences": absences}


async def discussion(match, start):
    names = [c["team"]["name"].casefold() for c in match["competitors"]]
    if len(names) != 2 or not all(names):
        raise ValueError
    start_at = datetime.fromisoformat(start)
    after = int(start_at.timestamp())
    before = int((start_at + timedelta(hours=5)).timestamp())
    raw, url = await fetch(
        THREADS,
        subreddit="nba",
        sort="asc",
        after=after + 5400,
        before=before,
        limit=100,
        fields="id,title,subreddit,created_utc",
    )
    for post in raw["data"]:
        title = post["title"].casefold()
        if (
            post.get("subreddit", "").lower() == "nba"
            and "post game thread" in title
            and all(name in title for name in names)
            and after <= int(post["created_utc"]) < before
            and re.fullmatch("[a-z0-9]+", post["id"])
            and not post.get("removed_by_category")
        ):
            return {
                "thread": "https://www.reddit.com/r/nba/comments/" + post["id"] + "/",
                "created": int(post["created_utc"]),
            }, url
    return {}, url


async def read(role, day, event=None, *, fetch_summary=None):
    urls = []
    try:
        if role in ("schedule", "scores"):
            raw, url = await fetch(ESPN + "/scoreboard", dates=day.strftime("%Y%m%d"))
            urls.append(url)
            games = schedule(raw, day)
            if role == "schedule":
                for game in games:
                    for t in game["teams"]:
                        del t["points"]
                data = {"games": games}
            else:
                (data,) = [g for g in games if g["event"] == event and g["final"]]
        else:
            raw, url = await (fetch_summary or fetch)(ESPN + "/summary", event=event)
            urls.append(url)
            (match,) = raw["header"]["competitions"]
            state = match["status"]["type"]
            start = match["date"]
            if (
                raw["header"]["id"] != event
                or match["id"] != event
                or datetime.fromisoformat(start).astimezone(NY).date() != day
                or state["completed"] is not True
                or state["state"] != "post"
            ):
                raise ValueError
            if role == "news":
                a = raw.get("article") or {}
                data = {"headline": a.get("headline", "")[:250], "published": a.get("published")}
            elif role == "social":
                data, url = await discussion(match, start)
                urls.append(url)
            else:
                data = sheet(raw, role)
            data["start"] = start
        empty = (
            (role == "news" and not data.get("headline"))
            or (role == "social" and not data.get("thread"))
            or (role == "injuries" and not data.get("absences"))
        )
        status = "empty" if empty else "ok"
    except (
        httpx.HTTPError,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        AttributeError,
        OverflowError,
    ):
        data, status = {}, "unavailable"
    return dict(
        role=role,
        day=day.isoformat(),
        event=event,
        status=status,
        data=data,
        urls=urls,
        retrieved_at=datetime.now(UTC).isoformat(),
    )
