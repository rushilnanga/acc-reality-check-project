"""
ACC Reality Check API (DS2002 Capstone).

Reads only acc.db, which sits next to this file on PythonAnywhere. The API never
calls Torvik or ESPN.

Routes
    GET /                         list of routes
    GET /teams                    all 18 ACC teams with record, efficiency margin,
                                  average opponent Barthag and a label
    GET /teams/{team}             one ACC team's summary and its last five games (404 if unknown)
    GET /games?date=YYYY-MM-DD    every game on that Eastern date (400 if the date is malformed)
    GET /matchup?a=...&b=...      both teams' current ratings, the favorite and the margin gap
    GET /leaders?stat=...         ACC players ranked per game by points, rebounds,
                                  assists, steals or blocks (400 for any other stat)

Team names can be given as the ESPN name ("Miami"), the Torvik name ("Miami FL"),
or the ESPN team id ("2390"). Case does not matter, and hyphens may replace
spaces ("north-carolina").

Every value that comes from a request is passed to SQLite with a ? placeholder.

Run locally from this folder:
    pip install -r requirements.txt
    uvicorn main:app --reload
    then open http://127.0.0.1:8000/docs
"""
from __future__ import annotations

import os
import re
import sqlite3
from contextlib import contextmanager
from datetime import date
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

HERE = Path(__file__).resolve().parent

# Where to find acc.db: the ACC_DB environment variable if it is set, else next to
# this file (the PythonAnywhere layout), else one folder up (the repo layout,
# where main.py is in api/ and acc.db is at the root).
_CANDIDATES = [Path(os.environ["ACC_DB"])] if os.environ.get("ACC_DB") else []
_CANDIDATES += [HERE / "acc.db", HERE.parent / "acc.db"]

# The only stats /leaders accepts. Each maps to a player_games column. The column
# name comes from this dictionary, never from the request, so it is safe to put
# into the SQL text.
LEADER_STATS = {
    "points": "points",
    "rebounds": "rebounds",
    "assists": "assists",
    "steals": "steals",
    "blocks": "blocks",
}

app = FastAPI(
    title="ACC Reality Check API",
    description=(
        "Which ACC men's basketball teams are as good as their records? "
        "Built from Bart Torvik ratings and ESPN box scores, read from acc.db."
    ),
    version="1.0.0",
)


# --------------------------------------------------------------------------
# Database helpers
# --------------------------------------------------------------------------

def db_path() -> Path:
    for path in _CANDIDATES:
        if path.is_file() and path.stat().st_size > 0:
            return path
    raise HTTPException(
        status_code=503,
        detail="acc.db was not found next to main.py, or the file is empty. "
               "Upload the real database and reload the web app.",
    )


@contextmanager
def connect():
    # Opened read-only: a missing file raises an error rather than silently
    # creating an empty 0-byte acc.db. Closed after every request.
    conn = sqlite3.connect(f"file:{db_path()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()


def rows(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> list[dict]:
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def name_variants(text: str) -> tuple[str, str]:
    """The name as given, and with hyphens/underscores read as spaces."""
    text = text.strip()
    return text, re.sub(r"[-_]+", " ", text)


def find_team_id(conn: sqlite3.Connection, team: str) -> str | None:
    """Return the ESPN team_id that matches an id, ESPN name or Torvik name."""
    raw, spaced = name_variants(team)
    row = conn.execute(
        """
        SELECT team_id
        FROM teams
        WHERE team_id = ?
           OR lower(espn_name)   IN (lower(?), lower(?))
           OR lower(torvik_name) IN (lower(?), lower(?))
        ORDER BY is_acc DESC
        LIMIT 1
        """,
        (raw, raw, spaced, raw, spaced),
    ).fetchone()
    return row["team_id"] if row else None


# Latest rating for each Torvik team, plus per-team record and schedule strength
# from the team's own games. Used by /teams and /teams/{team}.
TEAM_SUMMARY_SQL = """
WITH latest AS (
    SELECT r.*
    FROM ratings r
    WHERE r.snapshot_date = (
        SELECT MAX(r2.snapshot_date) FROM ratings r2
        WHERE r2.torvik_name = r.torvik_name
    )
),
played AS (
    SELECT t.team_id,
           t.espn_name,
           t.torvik_name,
           COUNT(tg.game_id)                         AS games,
           COALESCE(SUM(tg.win), 0)                  AS wins,
           COUNT(tg.game_id) - COALESCE(SUM(tg.win), 0) AS losses,
           ROUND(AVG(tg.margin), 1)                  AS avg_margin,
           ROUND(AVG(opp_r.barthag), 3)              AS avg_opp_barthag,
           COUNT(tg.game_id) - COUNT(opp_r.barthag)  AS unrated_opponents
    FROM teams t
    LEFT JOIN team_games tg ON tg.team_id = t.team_id
    LEFT JOIN teams opp     ON opp.team_id = tg.opponent_id
    LEFT JOIN latest opp_r  ON opp_r.torvik_name = opp.torvik_name
    WHERE t.is_acc = 1
    GROUP BY t.team_id
)
SELECT p.*,
       ROUND(CASE WHEN p.games > 0 THEN 1.0 * p.wins / p.games END, 3) AS win_pct,
       ROUND(l.adjoe - l.adjde, 1) AS eff_margin,
       ROUND(l.adjoe, 1)           AS adj_offense,
       ROUND(l.adjde, 1)           AS adj_defense,
       ROUND(l.barthag, 3)         AS barthag,
       l.rank                      AS torvik_rank,
       l.record                    AS torvik_record,
       l.sos                       AS torvik_sos,
       l.snapshot_date             AS rating_date
FROM played p
LEFT JOIN latest l ON l.torvik_name = p.torvik_name
ORDER BY eff_margin DESC
"""


def rank_positions(items: list[dict], key: str) -> dict[str, int]:
    """1 = highest value of `key` among the ACC teams (missing values last)."""
    ordered = sorted(items, key=lambda d: (d[key] is None, -(d[key] or 0)))
    return {d["team_id"]: i + 1 for i, d in enumerate(ordered)}


def add_labels(teams: list[dict]) -> list[dict]:
    """
    Label rules (relative to the 18 ACC teams, so they work at any point in the season):
      * Record part: "Unbeaten" with no losses, "Winless" with no wins, else "W-L".
      * Schedule tier by average opponent Barthag: top third "strong",
        bottom third "weak", the rest "average".
      * If a team ranks 5+ places higher in win% than in efficiency margin,
        "record flatters them"; 5+ places lower, "better than their record".
    """
    sched = rank_positions(teams, "avg_opp_barthag")
    wins = rank_positions(teams, "win_pct")
    eff = rank_positions(teams, "eff_margin")
    n = len(teams)
    for t in teams:
        tid = t["team_id"]
        if t["games"] and t["losses"] == 0:
            record = "Unbeaten"
        elif t["games"] and t["wins"] == 0:
            record = "Winless"
        else:
            record = f"{t['wins']}-{t['losses']}"

        if sched[tid] <= n / 3:
            tier = "strong"
        elif sched[tid] > 2 * n / 3:
            tier = "weak"
        else:
            tier = "average"

        label = f"{record}, {tier} schedule"
        gap = eff[tid] - wins[tid]
        if gap >= 5:
            label += "; record flatters them"
        elif gap <= -5:
            label += "; better than their record"

        t["schedule_rank"] = sched[tid]
        t["label"] = label
    return teams


def acc_summaries(conn: sqlite3.Connection) -> list[dict]:
    return add_labels(rows(conn, TEAM_SUMMARY_SQL))


# --------------------------------------------------------------------------
# Error responses
# --------------------------------------------------------------------------

@app.exception_handler(RequestValidationError)
async def bad_request(request: Request, exc: RequestValidationError):
    """Missing or malformed query parameters are a 400, not FastAPI's default 422."""
    problems = [
        f"{'.'.join(str(p) for p in e['loc'][1:])}: {e['msg']}" for e in exc.errors()
    ]
    return JSONResponse(status_code=400, content={"detail": problems})


@app.exception_handler(sqlite3.OperationalError)
async def database_error(request: Request, exc: sqlite3.OperationalError):
    return JSONResponse(
        status_code=503,
        content={"detail": f"Database problem: {exc}. Check that the real acc.db was uploaded."},
    )


# --------------------------------------------------------------------------
# Routes
# --------------------------------------------------------------------------

@app.get("/", summary="List the routes")
def index():
    return {
        "name": "ACC Reality Check API",
        "routes": [
            "/teams",
            "/teams/{team}",
            "/games?date=YYYY-MM-DD",
            "/matchup?a=TEAM&b=TEAM",
            "/leaders?stat=points|rebounds|assists|steals|blocks",
            "/docs",
        ],
    }


@app.get("/teams", summary="All 18 ACC teams")
def list_teams():
    with connect() as conn:
        teams = acc_summaries(conn)
    return {"count": len(teams), "teams": teams}


@app.get("/teams/{team}", summary="One ACC team's summary and last five games")
def get_team(team: str):
    with connect() as conn:
        team_id = find_team_id(conn, team)
        summary = next(
            (t for t in acc_summaries(conn) if t["team_id"] == team_id), None
        ) if team_id else None
        if summary is None:
            raise HTTPException(
                status_code=404,
                detail=f"No ACC team named '{team}'. See /teams for the list.",
            )
        last_five = rows(
            conn,
            """
            SELECT tg.game_id,
                   tg.game_date,
                   tg.location,
                   COALESCE(opp.espn_name, tg.opponent_id) AS opponent,
                   tg.points_for,
                   tg.points_against,
                   tg.margin,
                   CASE WHEN tg.win = 1 THEN 'W' ELSE 'L' END AS result
            FROM team_games tg
            JOIN games g       ON g.game_id = tg.game_id
            LEFT JOIN teams opp ON opp.team_id = tg.opponent_id
            WHERE tg.team_id = ?
            ORDER BY g.start_utc DESC
            LIMIT 5
            """,
            (team_id,),
        )
    return {"team": summary, "last_five_games": last_five}


@app.get("/games", summary="Every game on one Eastern date")
def games_on(
    date_: str = Query(..., alias="date", description="Eastern date, YYYY-MM-DD",
                       examples=["2026-11-14"]),
):
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_):
        raise HTTPException(status_code=400, detail="date must look like YYYY-MM-DD")
    try:
        day = date.fromisoformat(date_)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"{date_} is not a real date")

    with connect() as conn:
        games = rows(
            conn,
            """
            SELECT g.game_id,
                   g.game_date,
                   g.start_utc,
                   COALESCE(h.espn_name, g.home_team_id) AS home_team,
                   g.home_score,
                   COALESCE(a.espn_name, g.away_team_id) AS away_team,
                   g.away_score,
                   g.neutral_site,
                   CASE WHEN g.home_score > g.away_score
                        THEN COALESCE(h.espn_name, g.home_team_id)
                        ELSE COALESCE(a.espn_name, g.away_team_id) END AS winner
            FROM games g
            LEFT JOIN teams h ON h.team_id = g.home_team_id
            LEFT JOIN teams a ON a.team_id = g.away_team_id
            WHERE g.game_date = ?
            ORDER BY g.start_utc
            """,
            (day.isoformat(),),
        )
    for g in games:
        g["neutral_site"] = bool(g["neutral_site"])
    return {"date": day.isoformat(), "count": len(games), "games": games}


def current_rating(conn: sqlite3.Connection, team: str) -> dict:
    """Latest Torvik rating for any Division I team (ACC or not)."""
    team_id = find_team_id(conn, team)
    if team_id:
        torvik = conn.execute(
            "SELECT torvik_name FROM teams WHERE team_id = ?", (team_id,)
        ).fetchone()["torvik_name"]
        candidates = (torvik, torvik)
    else:
        candidates = name_variants(team)  # a rated team that is not in our games

    row = conn.execute(
        """
        SELECT torvik_name AS team, conf, record, snapshot_date AS rating_date,
               ROUND(adjoe, 1) AS adj_offense, ROUND(adjde, 1) AS adj_defense,
               ROUND(adjoe - adjde, 1) AS eff_margin, ROUND(barthag, 3) AS barthag,
               rank AS torvik_rank, adjt AS tempo
        FROM ratings
        WHERE lower(torvik_name) IN (lower(?), lower(?))
        ORDER BY snapshot_date DESC
        LIMIT 1
        """,
        candidates,
    ).fetchone()
    if row is None:
        raise HTTPException(
            status_code=404, detail=f"No Torvik rating found for '{team}'."
        )
    return dict(row)


@app.get("/matchup", summary="Compare two teams' current ratings")
def matchup(
    a: str = Query(..., description="First team", examples=["Virginia"]),
    b: str = Query(..., description="Second team", examples=["Duke"]),
):
    with connect() as conn:
        team_a = current_rating(conn, a)
        team_b = current_rating(conn, b)
    if team_a["team"] == team_b["team"]:
        raise HTTPException(status_code=400, detail="a and b must be different teams")

    favorite = team_a if team_a["barthag"] >= team_b["barthag"] else team_b
    return {
        "a": team_a,
        "b": team_b,
        "favorite": favorite["team"],
        "favorite_rule": "higher Barthag in the latest snapshot",
        "eff_margin_gap": round(abs(team_a["eff_margin"] - team_b["eff_margin"]), 1),
    }


@app.get("/leaders", summary="ACC players ranked per game")
def leaders(
    stat: str = Query(..., description="points, rebounds, assists, steals or blocks",
                      examples=["points"]),
    limit: int = Query(10, ge=1, le=100, description="How many players to return"),
    min_games: int = Query(3, ge=1, description="Minimum games played to qualify"),
):
    column = LEADER_STATS.get(stat.strip().lower())
    if column is None:
        raise HTTPException(
            status_code=400,
            detail=f"stat must be one of: {', '.join(LEADER_STATS)}",
        )
    with connect() as conn:
        players = rows(
            conn,
            f"""
            SELECT pg.player_id,
                   MAX(pg.player_name)        AS player,
                   t.espn_name                AS team,
                   COUNT(*)                   AS games,
                   ROUND(AVG(pg.{column}), 1) AS per_game,
                   SUM(pg.{column})           AS total
            FROM player_games pg
            JOIN teams t ON t.team_id = pg.team_id
            WHERE t.is_acc = 1
            GROUP BY pg.player_id, pg.team_id
            HAVING COUNT(*) >= ?
            ORDER BY per_game DESC, total DESC
            LIMIT ?
            """,
            (min_games, limit),
        )
    for rank, p in enumerate(players, start=1):
        p["rank"] = rank
    return {"stat": column, "per": "game played", "min_games": min_games,
            "count": len(players), "leaders": players}
