"""Builds wp_stats/<season>/week_N.json: the league-INDEPENDENT version of wp_timeline.

wp_timeline/week_N.json turns nflverse play-by-play into fantasy-point events using ONE league's scoring (DTF Club's). That cannot serve
other Sleeper leagues, so this writes the same timeline with each event carrying STAT COUNTS keyed like Sleeper's scoring_settings
({"rec": 1, "rec_yd": 13, "bonus_rec_te": 1, ...}) instead of points. A browser then applies any league's scoring_settings
(shell/league-replay.js in the Hub), reconciles to that league's real Sleeper points, and hands the result to the win-probability replay.

It reuses build_wp_timeline.py's play parser unchanged: the league's scoring values are replaced by symbolic stat keys, so every formula
there (yardage buckets, first-down bonuses, kicker distance, defence brackets...) yields a stat vector instead of a number.

  wp_stats/<season>/week_N.json
  { "v": 1, "season": 2025, "week": 7, "t0": <ms>, "g": {...}, "tg": {...}, "tm": {"<sleeper_id>": "ARI"},
    "ev": [[sec, "<sleeper_id>", {"stat": count, ...}, "label"], ...] }
  wp_stats/index.json  { "seasons": { "2025": [1, 2, ...] } }
"""
from __future__ import annotations

import json
import os
import sys

import build_wp_timeline as T

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "wp_stats")


class Lin(dict):
    """A linear combination of stat keys: what a play is worth, before any league's scoring is applied."""
    def __add__(self, o):
        r = Lin(self)
        if isinstance(o, dict):
            for k, v in o.items():
                r[k] = r.get(k, 0.0) + v
        return r
    __radd__ = __add__
    def __sub__(self, o):
        return self + (-o if isinstance(o, dict) else 0)
    def __neg__(self):
        return Lin({k: -v for k, v in self.items()})
    def __mul__(self, f):
        return Lin({k: v * f for k, v in self.items()})
    __rmul__ = __mul__
    def __bool__(self):
        return any(abs(v) > 1e-12 for v in self.values())
    def __abs__(self):
        return sum(abs(v) for v in self.values())
    def __round__(self, n=0):
        return Lin({k: round(v, 4) for k, v in self.items() if abs(v) > 1e-12})


def K(*keys: str) -> Lin:
    return Lin({k: 1.0 for k in keys})


# every scoring-dependent helper of build_wp_timeline, as a stat vector (keys Sleeper uses; both spellings where a league may use either)
def sc(scoring, key):
    return Lin({key: 1.0})


def fg_points(scoring, dist):
    keys = ["fgm", "fgm_0_19" if dist < 20 else "fgm_20_29" if dist < 30 else "fgm_30_39" if dist < 40 else "fgm_40_49" if dist < 50 else None]
    if dist >= 50:
        keys += ["fgm_50p", "fgm_50_plus"] + (["fgm_50_59"] if dist < 60 else ["fgm_60p", "fgm_60_plus"])
    return K(*[k for k in keys if k]) + Lin({"fgm_yds": dist, "fgm_yds_over_30": max(0.0, dist - 30)})


def pts_allowed_points(scoring, allowed):
    keys = (["pts_allow_0"] if allowed <= 0 else ["pts_allow_1_6"] if allowed <= 6 else ["pts_allow_7_13"] if allowed <= 13 else ["pts_allow_14_20"] if allowed <= 20
            else ["pts_allow_21_27"] if allowed <= 27 else ["pts_allow_28_34"] if allowed <= 34 else ["pts_allow_35p", "pts_allow_35_plus"])
    return K(*keys) + Lin({"pts_allow": allowed})


def rec_points(scoring, yds):
    r = K("rec")
    for key, lo, hi in T.REC_BUCKETS:
        if lo <= max(0.0, yds) <= hi:
            return r + K(key)
    return r


def yds_allowed_points(scoring, yds):
    for hi, key in ((100, "yds_allow_0_100"), (200, "yds_allow_100_199"), (300, "yds_allow_200_299"), (350, "yds_allow_300_349"),
                    (400, "yds_allow_350_399"), (450, "yds_allow_400_449"), (500, "yds_allow_450_499"), (550, "yds_allow_500_549")):
        if yds < hi:
            return K(key) + Lin({"yds_allow": yds})
    return K("yds_allow_550p") + Lin({"yds_allow": yds})


T.sc, T.fg_points, T.pts_allowed_points, T.rec_points, T.yds_allowed_points = sc, fg_points, pts_allowed_points, rec_points, yds_allowed_points
T.fd_points = lambda scoring, pos, generic: K(generic, "bonus_fd_" + pos.lower())


def stat_dict(v: Lin) -> dict:
    return {k: (int(x) if abs(x - round(x)) < 1e-9 else round(x, 3)) for k, x in v.items() if abs(x) > 1e-12}


def build_week(season: int, week: int, rows: list[dict], g2s: dict[str, str], pos_of: dict[str, str]) -> dict | None:
    by_game: dict[str, list[dict]] = {}
    for r in rows:
        if int(float(r["week"])) == week and (r.get("season_type") or "REG") == "REG":
            by_game.setdefault(r["game_id"], []).append(r)
    if not by_game:
        return None
    clocks, gmeta, raw, teams, order = {}, {}, [], {}, 0
    for gid, grows in by_game.items():
        grows.sort(key=lambda r: float(r.get("play_id") or 0))
        away, home = T.team_of(grows[0].get("away_team") or ""), T.team_of(grows[0].get("home_team") or "")
        gkey = f"{away}@{home}"
        clk = T.GameClock(grows)
        clocks[gkey] = clk
        if not clk.anchors:
            continue
        gmeta[gkey] = {"away": away, "home": home, "rows": grows}
        end_el = max((T.elapsed_of(r) or 0) for r in grows)
        for r in grows:
            el = T.elapsed_of(r)
            if el is None:
                continue
            ms = clk.ms(el)
            for sid, pts, label, team in T.play_components(r, {}, g2s, pos_of):
                order += 1
                raw.append((ms, order, sid, pts, label))
                teams.setdefault(sid, team)
        gmeta[gkey]["end_ms"] = clk.ms(end_el)
        gmeta[gkey]["ko_ms"] = clk.ms(0.0)
    if not gmeta:
        return None
    for gkey, m in gmeta.items():
        allowed, yds = T.points_allowed(m["rows"]), T.yards_allowed(m["rows"])
        for tm, a in allowed.items():
            order += 1
            raw.append((m["end_ms"], order, tm, pts_allowed_points(None, a) + yds_allowed_points(None, yds.get(tm, 0.0)), f"{a} points, {int(yds.get(tm, 0))} yards allowed"))
            teams[tm] = tm
    team_game = {}
    for gkey, m in gmeta.items():
        team_game[m["away"]] = gkey
        team_game[m["home"]] = gkey
    raw.sort(key=lambda x: (x[0], x[1]))
    t0 = min(m["ko_ms"] for m in gmeta.values())
    sec = lambda ms: int(round((ms - t0) / 1000))  # noqa: E731
    games = {}
    for gkey, m in gmeta.items():
        clk, rows_g = clocks[gkey], m["rows"]
        pts, last = [], -999
        for r in rows_g:
            el = T.elapsed_of(r)
            if el is None:
                continue
            s = sec(clk.ms(el))
            rem = 0 if el >= 3600 else int(round((3600 - el) / 3600 * 1000))
            if s - last >= 45 or rem == 0 or not pts:
                if pts and pts[-1][0] == s:
                    pts[-1][1] = rem
                else:
                    pts.append([s, rem])
                last = s
        if not pts or pts[0][1] != 1000:
            pts.insert(0, [sec(m["ko_ms"]), 1000])
        if pts[-1][1] != 0:
            pts.append([sec(m["end_ms"]), 0])
        games[gkey] = {"ko": sec(m["ko_ms"]), "end": sec(m["end_ms"]), "clk": pts}
    return {"v": 1, "season": season, "week": week, "t0": t0, "g": games, "tg": team_game, "tm": teams,
            "ev": [[sec(ms), sid, stat_dict(p), label] for ms, _, sid, p, label in raw if stat_dict(p)]}


def run(seasons: list[int]) -> None:
    g2s = T.id_crosswalk()
    pos_of = {pid: (p.get("position") or "") for pid, p in T.PLAYERS.items()}
    idx = {}
    if os.path.exists(os.path.join(OUT, "index.json")):
        idx = json.load(open(os.path.join(OUT, "index.json"))).get("seasons", {})
    for season in seasons:
        rows = T.load_pbp_rows(season)
        if rows is None:
            print(f"[warn] {season}: no play-by-play")
            continue
        played = sorted({int(float(r["week"])) for r in rows if (r.get("season_type") or "REG") == "REG"})
        d = os.path.join(OUT, str(season))
        os.makedirs(d, exist_ok=True)
        done = []
        for wk in played:
            doc = build_week(season, wk, rows, T.match_by_name(g2s, rows, set()), pos_of)
            if not doc:
                continue
            with open(os.path.join(d, f"week_{wk}.json"), "w") as fh:
                json.dump(doc, fh, separators=(",", ":"))
            done.append(wk)
            print(f"{season} wk{wk}: {len(doc['ev'])} events, {os.path.getsize(os.path.join(d, f'week_{wk}.json')) // 1024} KB")
        idx[str(season)] = done
        del rows
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, "index.json"), "w") as fh:
        json.dump({"seasons": idx}, fh, separators=(",", ":"))


if __name__ == "__main__":
    args = [int(a) for a in sys.argv[1:]]
    if not args:   # the current season (what update.yml runs); earlier seasons never change
        try:
            args = [int(json.load(open(os.path.join(HERE, "epa_weekly.json")))["season"])]
        except Exception:  # noqa: BLE001
            args = [2026]
    try:
        run(args)
    except Exception as e:  # noqa: BLE001 - an optional extra; never fail the standings build
        print(f"[warn] wp_stats build failed: {e}", file=sys.stderr)
