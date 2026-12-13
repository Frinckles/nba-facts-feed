# nba-facts-feed

Static fact files and small Python scripts for the **Marionette Flight Box** LED matrix.

Facts are grouped by category under `facts/`, so new collections (NFL teams, musicians, etc.)
can be added as sibling folders without changing the existing layout.

## Layout

```text
.nojekyll                         # serve raw files on GitHub Pages
facts/
  index.json                      # catalog of categories
  nba/
    index.json                    # NBA manifest: 19/30 teams, per-team counts, missing teams
    <TEAM>.json                   # {"team", "source", "facts":[{"num","text"}, ...]}
    <TEAM>.txt                    # NUM|text, one fact per line (on-board flash format)
scripts/
  nba_facts_server.py             # Markdown -> JSON packager + local feed server
  nba_anomaly_callouts.py         # live ESPN box score vs season baseline anomalies
  nba_anomaly_callouts_README.md  # documentation for the anomaly script
```

## GitHub Pages

- Catalog: https://frinckles.github.io/nba-facts-feed/facts/index.json
- NBA manifest: https://frinckles.github.io/nba-facts-feed/facts/nba/index.json
- One team (JSON): https://frinckles.github.io/nba-facts-feed/facts/nba/GSW.json
- One team (TXT): https://frinckles.github.io/nba-facts-feed/facts/nba/GSW.txt

Team codes are ESPN-style abbreviations (`ATL`, `BKN`, `GSW`, `NYK`, ...).

Current NBA coverage: **19/30 teams, 3,790 facts**.
Loaded: ATL, BKN, BOS, CHA, CHI, CLE, DEN, GSW, MEM, MIA, MIL, MIN, NYK, ORL, PHI, PHX, POR, UTA, WAS.
Missing: DAL, DET, HOU, IND, LAC, LAL, NOP, OKC, SAC, SAS, TOR.

## Scripts

### `scripts/nba_facts_server.py` (stdlib only)

Reads numbered Markdown files (`nba_facts_<team_name>.md`), folds text to ASCII, and writes
per-team JSON, or serves the feed the Flight Box polls
(`GET /nba/feed?teams=AWAY,HOME`, replies kept under 7.5 KB, facts rotate every `--rotate` seconds).

```bash
python3 scripts/nba_facts_server.py --dir path/to/markdown --build-json out/
python3 scripts/nba_facts_server.py --dir path/to/markdown --serve --port 8787
python3 scripts/nba_facts_server.py --list
```

Optional: `--callouts callouts.json` merges anomalies into the served feed.

### `scripts/nba_anomaly_callouts.py` (needs `requests`)

Compares live ESPN box scores against cached season baselines (`nba_baselines.json`, refreshed daily)
and writes LED-friendly callouts to `callouts.json`. No API keys required.

```bash
pip install requests
python3 scripts/nba_anomaly_callouts.py                       # one-shot, live games only
python3 scripts/nba_anomaly_callouts.py --demo --date 20261212 # test on completed games
python3 scripts/nba_anomaly_callouts.py --loop 30 --serve      # poll every 30 s, serve on :8787
```

Runtime outputs (`nba_baselines.json`, `callouts.json`) are git-ignored.
