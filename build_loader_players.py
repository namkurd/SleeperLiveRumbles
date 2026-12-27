#!/usr/bin/env python3
"""Writes loader_players.json: the season's top 50 QB/RB/WR/TE by fantasy points so far, with what the pixel player needs to be drawn
(name, team, position, jersey number, skin tone, height, weight, hand-kept look). build_matchups.js bakes it into matchups.html, so the
loading screen's runner is a real NFL player and nothing has to be fetched to draw him.   Run: python3 build_loader_players.py"""
import json, urllib.request, sys

HUB = "https://raw.githubusercontent.com/namkurd/namkurd.github.io/main/data/"
def get(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "rumble-central-build"}), timeout=60) as r:
        return json.load(r)

state = get("https://api.sleeper.app/v1/state/nfl")
season = str(state.get("league_season") or state.get("season"))
stats = get("https://api.sleeper.app/v1/stats/nfl/regular/" + season)
slim, bios, skin, builds, looks = (get(HUB + f) for f in ("players_slim.json", "player_bios.json", "skin.json", "builds.json", "looks.json"))

rows = []
for sid, st in stats.items():
    p = slim.get(sid) or {}
    pos = p.get("position")
    pts = st.get("pts_ppr") or 0
    if pos not in ("QB", "RB", "WR", "TE") or not p.get("team") or pts <= 0: continue
    b = bios.get(sid) or []
    no = p.get("number") if p.get("number") is not None else (b[5] if len(b) > 5 else None)
    if no is None: continue
    ht, wt = (builds.get(sid) or [b[1] if len(b) > 1 else None, b[2] if len(b) > 2 else None])[:2]
    name = p["full_name"]
    rows.append((pts, [name, p["team"], pos.lower(), int(no), skin.get(sid, 2), ht, wt, looks.get(name.lower())]))
rows.sort(key=lambda r: -r[0])
top = [r[1] for r in rows[:50]]
json.dump({"season": season, "players": top}, open("loader_players.json", "w"), separators=(",", ":"))
print("loader_players.json:", len(top), "players, season", season, "| first:", top[0][0], "| last:", top[-1][0])
