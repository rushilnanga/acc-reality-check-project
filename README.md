# acc-reality-check-project
Data: 
**How extraction works:** Section 1 saves all responses in 'raw/'
(`torvik_YYYY-MM-DD.csv`, `scoreboard_YYYYMMDD.json`, `summary_GAMEID.json`)
and skips files already saved. Scoreboards stop at yesterday (ensures only finished games are saved)
**Sources:**
- Bart Torvik ratings (CSV): https://barttorvik.com/2027_team_results.csv (snapshots from 2026-11-18)
- ESPN API (JSON), base URL https://site.api.espn.com/apis/site/v2/sports/basketball/mens-college-basketball (games 2026-11-01 to 2026-11-17)
- **Question:** Which ACC men's basketball teams are as good as their records, and which ones have built their records on easy opponents?

## Team
- Jackson Gayeski: extraction (Torvik snapshots, ESPN scoreboards and box scores, caching)
- Rushil Nanga: transformation, crosswalk, SQLite load, validation, decision log
- Luke Wellerman: SQL queries and charts
- Derek Hatherley: FastAPI app and PythonAnywhere deployment

## Data sources
- Bart Torvik ratings (CSV): https://barttorvik.com/2027_team_results.csv (snapshots dated 2026-12-07 and 2026-12-14)
- ESPN API (JSON), base URL: https://site.api.espn.com/apis/site/v2/sports/basketball/mens-college-basketball
  - `/scoreboard?groups=2&dates=YYYYMMDD&limit=200` for games from 2026-11-01 through 2026-12-13
  - `/summary?event=GAME_ID` for every completed game

## How to run
1. `pip install requests pandas matplotlib`
2. Open the notebook, then Restart and Run All.
3. Section 1 saves every raw response in `raw/` and skips files already saved. Torvik blocks Colab (403), so run Section 1 on a laptop.
4. Sections 2–3 build `acc.db`. Section 3 shows that a second load leaves row counts unchanged.

## Database (acc.db)
- `teams`: one row per team (ESPN id, ESPN name, Torvik name, ACC flag)
- `team_crosswalk`: ESPN name matched to Torvik name
- `ratings`: one row per team per snapshot date
- `games`: one row per game (Eastern date, UTC start, teams, scores, neutral site)
- `team_games`: one row per team per game (points, margin, box score totals, possessions)
- `player_games`: one row per player per game

## API
Live: https://derekhatherley.pythonanywhere.com (docs at `/docs`)
- `/teams`
- `/teams/{team}`
- `/games?date=YYYY-MM-DD`
- `/matchup?a=...&b=...`
- `/leaders?stat=...`

Code: `api/main.py` and `api/requirements.txt`

## Reflection
All five answers are at the end of the notebook, in Section 7.

## Presentation
- Video: https://drive.google.com/file/d/1VVTml9987CfKWv1EZWrwgY00RE5v8qTI/view?usp=sharing
- Slides: https://docs.google.com/presentation/d/1t6v9YFj_ihWGSTS2LAN8QdY4WkwoEn_MAX9P3dSp4JU/edit?usp=sharing
