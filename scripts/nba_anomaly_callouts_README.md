# NBA Anomaly Callouts — Documentation

**File:** `nba_anomaly_callouts.py`  
**Location:** Google Drive / DRONE  
**Created:** 2026-12-12

## Purpose
Standalone Python 3 script that detects live NBA stat anomalies by comparing live game box scores against each player's current-season baseline. Outputs compact, LED-friendly callouts suitable for a 64×32 or 256×32 RGB LED matrix.

## Requirements
- Python 3
- `requests` library (`pip install requests`)
- No API keys required (uses public ESPN endpoints)

## Features
1. **Baseline cache** (`nba_baselines.json`)
   - Fetches current-season per-game averages (PTS, FG%, 3P%, 3PA, REB, AST, PF) once per day.
   - Source: ESPN public leaders endpoint.
   - Keyed by `Player Name|TEAM`.

2. **Live game poller**
   - Polls ESPN scoreboard for live games.
   - Fetches full box scores.
   - Supports `--demo` and `--date YYYYMMDD` for testing against completed games.

3. **Deviation engine**
   - Scoring pace / surge
   - Hot/cold 3PT shooting (≥4 attempts, ±25% vs season)
   - Foul trouble
   - Ranked by simple score and deduplicated.

4. **Output**
   - Writes `callouts.json` with `short` (max 28 chars) and `long` (max 52 chars) fields.
   - Optional built-in HTTP server on port 8787 serving `/callouts.json`.

## Usage

```bash
# One-shot (live games only)
python3 nba_anomaly_callouts.py

# Test against a past date
python3 nba_anomaly_callouts.py --demo --date 20261212

# Poll every 30 seconds and serve on :8787
python3 nba_anomaly_callouts.py --loop 30 --serve
```

## Output fields
- `game_id`
- `team`
- `player`
- `category` (`hot`, `cold`, `pace`, `foul`, `team`)
- `delta`
- `short` (≤28 chars, ALL CAPS, LED-friendly)
- `long` (≤52 chars for 4-panel ticker)

## Notes
- Resilient to missing ESPN fields.
- Only standard library + `requests`.
- Designed for unattended / LED matrix use.
