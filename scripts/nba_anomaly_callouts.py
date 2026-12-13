#!/usr/bin/env python3
"""
nba_anomaly_callouts.py
Detect live NBA stat anomalies by comparing live box scores to season baselines.
Outputs compact LED-friendly callouts (64x32 / 256x32 matrix).

Uses only stdlib + requests. No API keys.
"""

import argparse
import json
import os
import time
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode

import requests

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
BASELINE_FILE = Path("nba_baselines.json")
CALLOUTS_FILE = Path("callouts.json")
BASELINE_MAX_AGE_HOURS = 24
ESPN_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
    "Accept-Language": "en-US,en;q=0.9",
}
SCOREBOARD_URL = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard"
SUMMARY_URL = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/summary"
LEADERS_URL = (
    "https://site.web.api.espn.com/apis/common/v3/sports/basketball/nba/"
    "statistics/byathlete"
)

# Season year for 2026-27 (ESPN uses ending year)
CURRENT_SEASON = 2027

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def fetch_json(url: str, params: Optional[Dict] = None, timeout: int = 15) -> Optional[Dict]:
    """Fetch JSON with retries and browser-like headers."""
    try:
        resp = requests.get(
            url, params=params, headers=ESPN_HEADERS, timeout=timeout
        )
        resp.raise_for_status()
        return resp.json()
    except Exception as e:
        print(f"[fetch] {url} failed: {e}")
        return None


def safe_float(val: Any, default: float = 0.0) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def safe_int(val: Any, default: int = 0) -> int:
    try:
        return int(float(val))
    except (TypeError, ValueError):
        return default


def parse_made_att(s: str) -> Tuple[int, int]:
    """Parse '5-8' or '5/8' into (made, attempted)."""
    if not s or not isinstance(s, str):
        return 0, 0
    for sep in ("-", "/"):
        if sep in s:
            parts = s.split(sep)
            if len(parts) == 2:
                return safe_int(parts[0]), safe_int(parts[1])
    return 0, 0


def truncate(s: str, max_len: int) -> str:
    s = s.strip().upper()
    return s[:max_len] if len(s) > max_len else s


# ---------------------------------------------------------------------------
# Baseline cache
# ---------------------------------------------------------------------------
def load_baselines() -> Dict:
    if not BASELINE_FILE.exists():
        return {}
    try:
        with open(BASELINE_FILE, "r") as f:
            data = json.load(f)
        age = datetime.now() - datetime.fromisoformat(data.get("fetched_at", "2000-01-01"))
        if age > timedelta(hours=BASELINE_MAX_AGE_HOURS):
            print("[baseline] cache stale, will refresh")
            return {}
        return data
    except Exception as e:
        print(f"[baseline] load failed: {e}")
        return {}


def save_baselines(data: Dict):
    data["fetched_at"] = datetime.now().isoformat()
    with open(BASELINE_FILE, "w") as f:
        json.dump(data, f, indent=2)
    print(f"[baseline] saved {len(data.get('players', {}))} players")


def fetch_baselines() -> Dict:
    """Fetch current-season per-game averages from ESPN leaders endpoint."""
    print("[baseline] fetching season averages...")
    players: Dict[str, Dict] = {}

    # Fetch offensive category (covers PTS, FG%, 3P%, 3PA, AST, etc.)
    # and general (REB, PF)
    for category in ("offensive", "general"):
        page = 1
        while page <= 10:  # safety limit
            params = {
                "category": category,
                "season": CURRENT_SEASON,
                "seasontype": 2,
                "limit": 100,
                "page": page,
            }
            data = fetch_json(LEADERS_URL, params)
            if not data or "athletes" not in data:
                break
            athletes = data.get("athletes", [])
            if not athletes:
                break

            for entry in athletes:
                ath = entry.get("athlete", {})
                name = ath.get("displayName") or ath.get("fullName")
                team = ath.get("team", {}).get("abbreviation") or ath.get("teamAbbreviation") or ""
                if not name:
                    continue
                key = f"{name}|{team}"

                if key not in players:
                    players[key] = {
                        "name": name,
                        "team": team,
                        "pts": 0.0,
                        "fg_pct": 0.0,
                        "tp_pct": 0.0,
                        "tpa": 0.0,
                        "reb": 0.0,
                        "ast": 0.0,
                        "pf": 0.0,
                    }

                # Parse categories
                for cat in entry.get("categories", []):
                    names = cat.get("names") or []
                    values = cat.get("values") or []
                    for i, n in enumerate(names):
                        if i >= len(values):
                            continue
                        v = safe_float(values[i])
                        n_lower = n.lower()
                        if n_lower in ("pts", "points"):
                            players[key]["pts"] = v
                        elif n_lower in ("fg%", "fieldgoalpct"):
                            players[key]["fg_pct"] = v
                        elif n_lower in ("3p%", "threepointfieldgoalpct"):
                            players[key]["tp_pct"] = v
                        elif n_lower in ("3pa", "threepointfieldgoalsattempted"):
                            players[key]["tpa"] = v
                        elif n_lower in ("reb", "rebounds"):
                            players[key]["reb"] = v
                        elif n_lower in ("ast", "assists"):
                            players[key]["ast"] = v
                        elif n_lower in ("pf", "personalfouls"):
                            players[key]["pf"] = v

            pagination = data.get("pagination", {})
            if page >= pagination.get("pages", 1):
                break
            page += 1

    result = {"players": players, "season": CURRENT_SEASON}
    save_baselines(result)
    return result


def get_baselines() -> Dict:
    cached = load_baselines()
    if cached.get("players"):
        return cached
    return fetch_baselines()


# ---------------------------------------------------------------------------
# Live game parsing
# ---------------------------------------------------------------------------
def get_scoreboard(date: Optional[str] = None) -> List[Dict]:
    params = {}
    if date:
        params["dates"] = date
    data = fetch_json(SCOREBOARD_URL, params)
    if not data:
        return []
    return data.get("events", [])


def is_live(event: Dict) -> bool:
    status = event.get("competitions", [{}])[0].get("status", {})
    state = status.get("type", {}).get("state", "")
    return state in ("in", "live")


def get_summary(event_id: str) -> Optional[Dict]:
    return fetch_json(SUMMARY_URL, {"event": event_id})


def parse_boxscore(summary: Dict) -> List[Dict]:
    """Extract per-player live stats from summary boxscore."""
    players = []
    box = summary.get("boxscore", {})
    for team_block in box.get("players", []):
        team_info = team_block.get("team", {})
        team_abbr = team_info.get("abbreviation", "")
        stats_block = team_block.get("statistics", [])
        if not stats_block:
            continue
        # Usually one statistics array with labels + athletes
        stat_group = stats_block[0] if stats_block else {}
        labels = stat_group.get("labels") or stat_group.get("names") or []
        for ath in stat_group.get("athletes", []):
            athlete = ath.get("athlete", {})
            name = athlete.get("displayName") or athlete.get("fullName")
            if not name:
                continue
            stats = ath.get("stats", [])
            row = {"name": name, "team": team_abbr, "stats": {}}
            for i, label in enumerate(labels):
                if i < len(stats):
                    row["stats"][label.upper()] = stats[i]
            # Normalize common fields
            row["min"] = safe_float(row["stats"].get("MIN", "0").replace(":", "."))
            row["pts"] = safe_int(row["stats"].get("PTS", 0))
            row["reb"] = safe_int(row["stats"].get("REB", 0))
            row["ast"] = safe_int(row["stats"].get("AST", 0))
            row["pf"] = safe_int(row["stats"].get("PF", 0))
            fg = parse_made_att(row["stats"].get("FG", "0-0"))
            tp = parse_made_att(row["stats"].get("3PT", "0-0"))
            row["fgm"], row["fga"] = fg
            row["tpm"], row["tpa"] = tp
            row["fg_pct"] = (fg[0] / fg[1] * 100) if fg[1] else 0
            row["tp_pct"] = (tp[0] / tp[1] * 100) if tp[1] else 0
            players.append(row)
    return players


def get_game_period(summary: Dict) -> Tuple[int, float]:
    """Return (period, minutes_elapsed_approx)."""
    status = summary.get("header", {}).get("competitions", [{}])[0].get("status", {})
    period = status.get("period", 1)
    clock = status.get("displayClock", "12:00")
    # Rough elapsed minutes (regulation only)
    try:
        mm, ss = clock.split(":")
        remaining = int(mm) + int(ss) / 60
    except Exception:
        remaining = 0
    elapsed = (period - 1) * 12 + (12 - remaining)
    return period, max(elapsed, 0.1)


# ---------------------------------------------------------------------------
# Deviation engine
# ---------------------------------------------------------------------------
def score_callout(callout: Dict) -> float:
    """Simple ranking score. Higher = more noteworthy."""
    cat = callout.get("category", "")
    delta = abs(callout.get("delta", 0))
    base = {"hot": 10, "cold": 8, "pace": 7, "foul": 6, "team": 5}.get(cat, 1)
    return base + delta / 10


def generate_callouts(
    players: List[Dict], baselines: Dict, game_id: str, period: int, elapsed_min: float
) -> List[Dict]:
    callouts = []
    base_players = baselines.get("players", {})
    seen = set()  # dedup key

    for p in players:
        name = p["name"]
        team = p["team"]
        key = f"{name}|{team}"
        base = base_players.get(key, {})
        if not base:
            # try name-only fallback
            for k, v in base_players.items():
                if v.get("name") == name:
                    base = v
                    break

        # --- 3PT hot/cold ---
        if p["tpa"] >= 4 and base.get("tp_pct", 0) > 0:
            live_pct = p["tp_pct"]
            season_pct = base["tp_pct"]
            delta = live_pct - season_pct
            if abs(delta) >= 25:
                cat = "hot" if delta > 0 else "cold"
                short = truncate(f"{name.split()[-1]} {p['tpm']}/{p['tpa']} 3PT", 28)
                long = truncate(
                    f"{name} {p['tpm']}/{p['tpa']} 3PT ({delta:+.0f}% vs season)", 52
                )
                ckey = f"{game_id}|{name}|3pt"
                if ckey not in seen:
                    seen.add(ckey)
                    callouts.append({
                        "game_id": game_id,
                        "team": team,
                        "player": name,
                        "category": cat,
                        "delta": round(delta, 1),
                        "short": short,
                        "long": long,
                        "score": 0,
                    })

        # --- Scoring pace ---
        season_ppg = base.get("pts", 0)
        if season_ppg > 0 and elapsed_min > 6:
            expected = season_ppg * (elapsed_min / 36)
            delta_pts = p["pts"] - expected
            # >=85% of PPG before Q4, or +10 above pace
            before_q4 = period < 4 and p["pts"] >= 0.85 * season_ppg
            surge = delta_pts >= 10
            if before_q4 or surge:
                short = truncate(f"{name.split()[-1]} {p['pts']} PTS", 28)
                long = truncate(
                    f"{name} {p['pts']} PTS (pace +{delta_pts:.0f} vs {season_ppg:.1f} PPG)", 52
                )
                ckey = f"{game_id}|{name}|pace"
                if ckey not in seen:
                    seen.add(ckey)
                    callouts.append({
                        "game_id": game_id,
                        "team": team,
                        "player": name,
                        "category": "pace",
                        "delta": round(delta_pts, 1),
                        "short": short,
                        "long": long,
                        "score": 0,
                    })

        # --- Foul trouble ---
        foul_flag = False
        if period <= 2 and p["pf"] >= 3:
            foul_flag = True
        elif period == 3 and p["pf"] >= 4:
            foul_flag = True
        elif period >= 4 and p["pf"] >= 5:
            foul_flag = True
        if foul_flag:
            short = truncate(f"{name.split()[-1]} {p['pf']} FOULS", 28)
            long = truncate(f"{name} in foul trouble ({p['pf']} PF in Q{period})", 52)
            ckey = f"{game_id}|{name}|foul"
            if ckey not in seen:
                seen.add(ckey)
                callouts.append({
                    "game_id": game_id,
                    "team": team,
                    "player": name,
                    "category": "foul",
                    "delta": p["pf"],
                    "short": short,
                    "long": long,
                    "score": 0,
                })

    # Score and sort
    for c in callouts:
        c["score"] = round(score_callout(c), 2)
    callouts.sort(key=lambda x: x["score"], reverse=True)
    # Strip score from output if desired; keep for ranking
    return callouts


# ---------------------------------------------------------------------------
# Main poller
# ---------------------------------------------------------------------------
def run_once(date: Optional[str] = None, demo: bool = False) -> List[Dict]:
    baselines = get_baselines()
    events = get_scoreboard(date)
    all_callouts = []

    for event in events:
        eid = event.get("id")
        status = event.get("competitions", [{}])[0].get("status", {})
        state = status.get("type", {}).get("state", "")
        # In demo mode accept completed games; otherwise only live
        if not demo and not is_live(event):
            continue
        if demo and state not in ("in", "live", "post"):
            continue

        summary = get_summary(eid)
        if not summary:
            continue
        players = parse_boxscore(summary)
        period, elapsed = get_game_period(summary)
        callouts = generate_callouts(players, baselines, eid, period, elapsed)
        all_callouts.extend(callouts)
        print(f"[game] {eid} period={period} callouts={len(callouts)}")

    # Write output
    output = {
        "generated_at": datetime.now().isoformat(),
        "count": len(all_callouts),
        "callouts": all_callouts,
    }
    with open(CALLOUTS_FILE, "w") as f:
        json.dump(output, f, indent=2)
    print(f"[output] wrote {len(all_callouts)} callouts to {CALLOUTS_FILE}")
    return all_callouts


# ---------------------------------------------------------------------------
# Optional HTTP server
# ---------------------------------------------------------------------------
class CalloutHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path in ("/callouts.json", "/"):
            try:
                with open(CALLOUTS_FILE, "rb") as f:
                    data = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(data)
            except Exception:
                self.send_response(404)
                self.end_headers()
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format, *args):
        return  # quiet


def start_server(port: int = 8787):
    server = HTTPServer(("0.0.0.0", port), CalloutHandler)
    print(f"[server] serving callouts.json on http://0.0.0.0:{port}/callouts.json")
    server.serve_forever()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def main():
    parser = argparse.ArgumentParser(description="NBA live anomaly callouts for LED matrix")
    parser.add_argument("--demo", action="store_true", help="Include completed games for testing")
    parser.add_argument("--date", type=str, help="YYYYMMDD to query (with --demo)")
    parser.add_argument("--serve", action="store_true", help="Start HTTP server on port 8787")
    parser.add_argument("--port", type=int, default=8787, help="HTTP port (default 8787)")
    parser.add_argument("--loop", type=int, default=0, help="Poll every N seconds (0 = once)")
    args = parser.parse_args()

    if args.serve:
        # Run poller once then serve
        run_once(date=args.date, demo=args.demo or bool(args.date))
        start_server(args.port)
        return

    if args.loop > 0:
        while True:
            run_once(date=args.date, demo=args.demo or bool(args.date))
            time.sleep(args.loop)
    else:
        run_once(date=args.date, demo=args.demo or bool(args.date))


if __name__ == "__main__":
    main()
