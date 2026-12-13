#!/usr/bin/env python3
"""NBA Facts packager + tiny local feed server for Marionette Flight Box (1.4.7+).

Stdlib only. Reads numbered Markdown fact files (nba_facts_<team_name>.md), folds
text to clean ASCII, and either writes compact JSON (--build-json) or serves the
feed Flight Box polls (--serve):

    GET /nba/feed?teams=AWAY,HOME
    -> {"anomalies":[{"team","badge","text"}],
        "facts":[{"team","num","text"}]}

Flight Box keeps at most 16 facts (8 per team when two teams are asked for) and
8 anomalies, and reads at most 8192 bytes of the reply, so every reply is kept
under 7.5 KB. Facts rotate: a new window of each team's list every --rotate
seconds, walking through the whole file over time.

Optional live anomalies: put a callouts.json next to this script (or pass
--callouts) shaped like {"anomalies":[{"team","badge","text"}]} or a bare list;
matching teams are merged into the feed.

Examples:
    python3 nba_facts_server.py --build-json /workspace/nba_facts/json
    python3 nba_facts_server.py --serve --port 8787
    python3 nba_facts_server.py --list
"""
import argparse
import json
import os
import re
import sys
import time
import unicodedata
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
MAX_REPLY = 7500          # bytes; Flight Box caps the reply at 8192
MAX_FACTS_TOTAL = 16      # Flight Box fact slots
MAX_ANOMALIES = 8         # Flight Box anomaly slots
FACT_MAX_CHARS = 180      # Flight Box stores 180 chars per fact
ANOM_MAX_CHARS = 95       # Flight Box stores 95 chars per anomaly

# code -> (canonical file slug, nickname, extra filename aliases)
TEAMS = {
    "ATL": ("atlanta_hawks", "hawks", []),
    "BOS": ("boston_celtics", "celtics", []),
    "BKN": ("brooklyn_nets", "nets", ["brk", "brooklyn"]),
    "CHA": ("charlotte_hornets", "hornets", ["cho"]),
    "CHI": ("chicago_bulls", "bulls", []),
    "CLE": ("cleveland_cavaliers", "cavaliers", ["cavs"]),
    "DAL": ("dallas_mavericks", "mavericks", ["mavs"]),
    "DEN": ("denver_nuggets", "nuggets", []),
    "DET": ("detroit_pistons", "pistons", []),
    "GSW": ("golden_state_warriors", "warriors", ["gs", "golden_state"]),
    "HOU": ("houston_rockets", "rockets", []),
    "IND": ("indiana_pacers", "pacers", []),
    "LAC": ("la_clippers", "clippers", ["los_angeles_clippers"]),
    "LAL": ("los_angeles_lakers", "lakers", ["la_lakers"]),
    "MEM": ("memphis_grizzlies", "grizzlies", []),
    "MIA": ("miami_heat", "heat", []),
    "MIL": ("milwaukee_bucks", "bucks", []),
    "MIN": ("minnesota_timberwolves", "timberwolves", ["wolves"]),
    "NOP": ("new_orleans_pelicans", "pelicans", ["no", "new_orleans"]),
    "NYK": ("new_york_knicks", "knicks", ["ny", "new_york"]),
    "OKC": ("oklahoma_city_thunder", "thunder", ["oklahoma_city"]),
    "ORL": ("orlando_magic", "magic", []),
    "PHI": ("philadelphia_76ers", "76ers", ["sixers", "philadelphia_sixers"]),
    "PHX": ("phoenix_suns", "suns", ["pho"]),
    "POR": ("portland_trail_blazers", "trail_blazers", ["blazers", "portland_blazers"]),
    "SAC": ("sacramento_kings", "kings", []),
    "SAS": ("san_antonio_spurs", "spurs", ["sa", "san_antonio"]),
    "TOR": ("toronto_raptors", "raptors", []),
    "UTA": ("utah_jazz", "jazz", ["utah"]),
    "WAS": ("washington_wizards", "wizards", ["wsh", "washington"]),
}

# alias (lowercase) -> canonical code, built from codes, slugs, nicknames, extras
ALIAS = {}
for _code, (_slug, _nick, _extra) in TEAMS.items():
    for _a in [_code.lower(), _slug, _nick] + _extra:
        ALIAS[_a] = _code

_FOLD = {
    "\u2018": "'", "\u2019": "'", "\u201a": "'", "\u201b": "'", "\u2032": "'",
    "\u201c": '"', "\u201d": '"', "\u201e": '"', "\u2033": '"',
    "\u2013": "-", "\u2014": "-", "\u2015": "-", "\u2212": "-", "\u2011": "-",
    "\u2026": "...", "\u00a0": " ", "\u202f": " ", "\u2009": " ", "\u200b": "",
    "\u2022": "*", "\u00d7": "x", "\u00bd": "1/2", "\u00bc": "1/4", "\u00be": "3/4",
}


def to_ascii(s):
    """Fold curly quotes, dashes, accents etc. to plain ASCII; drop the rest."""
    s = "".join(_FOLD.get(ch, ch) for ch in s)
    s = unicodedata.normalize("NFKD", s)
    s = s.encode("ascii", "ignore").decode("ascii")
    return re.sub(r"\s+", " ", s).strip()


def strip_md(s):
    s = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", s)            # images
    s = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", s)        # links -> text
    s = s.replace("**", "").replace("__", "").replace("`", "")
    s = re.sub(r"(?<!\w)[*_](.+?)[*_](?!\w)", r"\1", s)   # italics
    return s


FACT_RE = re.compile(r"^\s*(?:[-*+]\s+)?(?:\*\*)?(\d{1,4})(?:\*\*)?\s*[.):\-]\s*(?:\*\*)?\s*(.+?)\s*$")


def parse_md(path):
    """Return [(num, text)] in file order; continuation lines are joined."""
    facts, cur = [], None
    with open(path, encoding="utf-8", errors="replace") as f:
        for raw in f:
            line = raw.rstrip("\n")
            m = FACT_RE.match(line)
            if m:
                if cur:
                    facts.append(cur)
                cur = [int(m.group(1)), m.group(2)]
            elif cur and line.strip() and not line.lstrip().startswith("#"):
                cur[1] += " " + line.strip()
            elif not line.strip():
                if cur:
                    facts.append(cur)
                    cur = None
    if cur:
        facts.append(cur)
    out, seen = [], set()
    for num, text in facts:
        text = to_ascii(strip_md(text))
        if not text or num in seen:
            continue
        seen.add(num)
        if len(text) > FACT_MAX_CHARS:
            cut = text[:FACT_MAX_CHARS - 3].rsplit(" ", 1)[0].rstrip(",;:-")
            text = cut + "..."
        out.append((num, text))
    return out


def slug_of(fname):
    s = fname.lower()
    s = re.sub(r"\.md$", "", s)
    s = re.sub(r"^nba[_\- ]*facts[_\- ]*", "", s)
    s = re.sub(r"[_\- ]*facts$", "", s)
    return re.sub(r"[\s\-]+", "_", s).strip("_")


def code_for(fname):
    slug = slug_of(fname)
    if slug in ALIAS:
        return ALIAS[slug]
    for alias, code in ALIAS.items():          # e.g. "chicago_bulls_v2"
        if len(alias) > 3 and alias in slug:
            return code
    return None


def load_dir(folder):
    """Return {code: {...}} and a list of notes."""
    teams, notes = {}, []
    if not os.path.isdir(folder):
        return teams, ["folder not found: %s" % folder]
    for fn in sorted(os.listdir(folder)):
        if not fn.lower().endswith(".md") or "changelog" in fn.lower():
            continue
        code = code_for(fn)
        if not code:
            notes.append("unrecognised file skipped: %s" % fn)
            continue
        path = os.path.join(folder, fn)
        facts = parse_md(path)
        if code in teams:
            # duplicate team file: keep the one with more facts, then the newer one
            old = teams[code]
            better = (len(facts), os.path.getmtime(path)) > (len(old["facts"]), os.path.getmtime(old["path"]))
            notes.append("duplicate for %s: %s vs %s (kept %s)" % (
                code, old["file"], fn, fn if better else old["file"]))
            if not better:
                continue
        teams[code] = {"file": fn, "path": path, "facts": facts}
    return teams, notes


def load_callouts(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return []
    items = data.get("anomalies", []) if isinstance(data, dict) else data
    out = []
    for it in items if isinstance(items, list) else []:
        if not isinstance(it, dict):
            continue
        team = ALIAS.get(str(it.get("team", "")).lower().strip(), "")
        text = to_ascii(str(it.get("text", it.get("short", ""))))[:ANOM_MAX_CHARS]
        badge = str(it.get("badge", it.get("category", "INFO"))).upper()
        badge = badge if badge in ("HOT", "COLD", "PACE", "FOUL") else "INFO"
        if team and text:
            try:
                score = float(it.get("score", 0) or 0)
            except (TypeError, ValueError):
                score = 0.0
            out.append({"team": team, "badge": badge, "text": text, "_score": score})
    out.sort(key=lambda a: -a["_score"])
    for a in out:
        a.pop("_score", None)
    return out


class Feed:
    def __init__(self, folder, callouts, per_team=8, rotate=50):
        self.folder, self.callouts = folder, callouts
        self.per_team, self.rotate = per_team, max(1, rotate)
        self.teams, self.sig = {}, None

    def refresh(self):
        try:
            sig = tuple(sorted((f, os.path.getmtime(os.path.join(self.folder, f)))
                               for f in os.listdir(self.folder)))
        except OSError:
            sig = None
        if sig != self.sig:
            self.teams, notes = load_dir(self.folder)
            for n in notes:
                print("[nba_facts]", n, file=sys.stderr)
            self.sig = sig

    def build(self, codes, now=None):
        self.refresh()
        now = time.time() if now is None else now
        codes = [c for c in codes if c][:2] or sorted(self.teams)
        per = min(self.per_team, MAX_FACTS_TOTAL // max(1, len(codes)))
        window = int(now // self.rotate)
        facts = []
        for c in codes:
            fl = self.teams.get(c, {}).get("facts", [])
            if not fl:
                continue
            n = min(per, len(fl))
            start = (window * n) % len(fl)
            for k in range(n):
                num, text = fl[(start + k) % len(fl)]
                facts.append({"team": c, "num": num, "text": text})
        anomalies = [a for a in load_callouts(self.callouts) if a["team"] in codes][:MAX_ANOMALIES]
        while True:                                   # shrink until the reply fits the byte cap
            body = json.dumps({"anomalies": anomalies, "facts": facts},
                              separators=(",", ":"), ensure_ascii=True).encode("ascii")
            if len(body) <= MAX_REPLY:
                return body
            if len(facts) > len(codes):
                facts.pop()
            elif anomalies:
                anomalies.pop()
            else:
                return body


def make_handler(feed):
    class H(BaseHTTPRequestHandler):
        server_version = "NBAFactsFeed/1.0"

        def _send(self, code, body, ctype="application/json"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            u = urlparse(self.path)
            q = parse_qs(u.query)
            if u.path in ("/nba/feed", "/nba/feed/", "/callouts.json"):
                codes = []
                for t in ",".join(q.get("teams", [])).replace(" ", ",").split(","):
                    c = ALIAS.get(t.lower().strip())
                    if c and c not in codes:
                        codes.append(c)
                self._send(200, feed.build(codes))
            elif u.path in ("/", "/nba", "/nba/status"):
                feed.refresh()
                st = {"ok": True, "teams_loaded": sorted(feed.teams),
                      "counts": {c: len(v["facts"]) for c, v in sorted(feed.teams.items())},
                      "missing": [c for c in TEAMS if c not in feed.teams]}
                self._send(200, json.dumps(st, indent=1).encode())
            else:
                self._send(404, b'{"error":"not_found"}')

        def log_message(self, fmt, *args):
            sys.stderr.write("[nba_facts] %s %s\n" % (self.address_string(), fmt % args))
    return H


def build_json(teams, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    index = {"generated": time.strftime("%Y-%m-%d %H:%M:%S"), "teams": {}}
    for code, v in sorted(teams.items()):
        data = {"team": code, "source": v["file"],
                "facts": [{"num": n, "text": t} for n, t in v["facts"]]}
        with open(os.path.join(out_dir, code + ".json"), "w", encoding="ascii") as f:
            json.dump(data, f, separators=(",", ":"), ensure_ascii=True)
        index["teams"][code] = data
    index["count"] = len(index["teams"])
    index["missing"] = [c for c in TEAMS if c not in index["teams"]]
    with open(os.path.join(out_dir, "nba_facts_all.json"), "w", encoding="ascii") as f:
        json.dump(index, f, separators=(",", ":"), ensure_ascii=True)
    return index


def main():
    ap = argparse.ArgumentParser(description="NBA Facts packager and local feed server for Flight Box")
    ap.add_argument("--dir", default="/workspace/nba_facts/raw", help="folder of nba_facts_<team>.md files")
    ap.add_argument("--build-json", metavar="OUT_DIR", help="write per-team JSON + nba_facts_all.json")
    ap.add_argument("--serve", action="store_true", help="run the feed server")
    ap.add_argument("--port", type=int, default=8787)
    ap.add_argument("--bind", default="0.0.0.0")
    ap.add_argument("--callouts", default=os.path.join(HERE, "callouts.json"), help="optional anomalies JSON")
    ap.add_argument("--per-team", type=int, default=8, help="facts per requested team (max 8)")
    ap.add_argument("--rotate", type=int, default=50, help="seconds per rotation window")
    ap.add_argument("--list", action="store_true", help="print loaded teams and counts")
    a = ap.parse_args()
    a.per_team = max(1, min(8, a.per_team))

    if a.build_json or a.list or not a.serve:
        teams, notes = load_dir(a.dir)
        for n in notes:
            print("[nba_facts]", n, file=sys.stderr)
        print("Loaded %d/30 teams from %s" % (len(teams), a.dir))
        for c, v in sorted(teams.items()):
            lens = [len(t) for _, t in v["facts"]]
            print("  %-3s %-28s %3d facts  avg %3d chars  max %3d" % (
                c, v["file"], len(lens), (sum(lens) // len(lens)) if lens else 0, max(lens) if lens else 0))
        missing = [c for c in TEAMS if c not in teams]
        if missing:
            print("Missing:", " ".join(missing))
        if a.build_json:
            idx = build_json(teams, a.build_json)
            print("Wrote %d team files + nba_facts_all.json to %s" % (idx["count"], a.build_json))
    if a.serve:
        feed = Feed(a.dir, a.callouts, a.per_team, a.rotate)
        srv = ThreadingHTTPServer((a.bind, a.port), make_handler(feed))
        print("Serving http://%s:%d/nba/feed?teams=AWAY,HOME (dir %s)" % (a.bind, a.port, a.dir))
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
