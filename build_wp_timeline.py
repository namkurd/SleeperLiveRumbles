"""Builds wp_timeline/week_N.json: a play-by-play fantasy-points timeline for every completed week, so the
page can draw a win-probability chart for any past Rumble.

Sleeper only reports running totals, but nflverse publishes every play (the day after the game). This turns
each play into fantasy-point events for the players who were in a league lineup that week, scored with the
league's own scoring_settings, and places them on a real wall-clock axis (nflverse stamps the start of every
drive with the real time). It then reconciles to Sleeper's real final points (epa_weekly.json "lineups"): any
difference becomes a labeled "adjustment" event at the end of that player's game, so a chart never ends
anywhere but on the true final score.

The page computes win probability from these events with the same model it uses live; nothing about
probability is computed here.

  wp_timeline/week_N.json
  { "v": 1, "season": 2026, "week": 7, "src": "pbp", "t0": <ms of the week's first kickoff>,
    "q": 0.97,                       # share of the week's points the play-by-play explained on its own
    "approx": false,                 # true when q is low enough that the chart is only a rough guide
    "g":  { "ARI@LAC": { "ko": 0, "end": 11000, "clk": [[sec, remaining_permille], ...] } },
    "tg": { "ARI": "ARI@LAC", "LAC": "ARI@LAC" },            # team -> game
    "tm": { "<sleeper_id>": "ARI" },                          # lineup player -> team (a D/ST is its own team)
    "ev": [[sec, "<sleeper_id>", points, "label"], ...],      # time-ordered; sec is seconds after t0
    "pre": { "<sleeper_id>": pregame_projection },
    "preSrc": "sleeper" | "avg" }
"""
from __future__ import annotations

import csv
import gzip
import io
import json
import os
import re
import sys
from datetime import datetime

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(HERE, "wp_timeline")
EPA_PATH = os.path.join(HERE, "epa_weekly.json")
HISTORY_PATH = os.path.join(HERE, "rumbles_history.json")
SCORING_CACHE = os.path.join(OUT_DIR, "scoring.json")
PBP_URL = "https://github.com/nflverse/nflverse-data/releases/download/pbp/play_by_play_{season}.csv.gz"
PLAYER_IDS_URL = "https://raw.githubusercontent.com/dynastyprocess/data/master/files/db_playerids.csv"
SLEEPER_API = "https://api.sleeper.app/v1"
SLEEPER_STATE = "https://api.sleeper.app/v1/state/nfl"
SLEEPER_PLAYERS = "https://api.sleeper.app/v1/players/nfl"
SLEEPER_PROJ = "https://api.sleeper.app/projections/nfl/{season}/{week}?season_type=regular"
THREE_AND_OUT_PLAYS = 4   # nflverse counts the punt in a drive's plays: three downs plus the punt
TEAM_FIX = {"LA": "LAR"}          # nflverse -> Sleeper team abbreviations
REAL_SECONDS_PER_GAME_SECOND = 3.2   # only used past the last drive anchor of a game
APPROX_BELOW = 0.9

# Used only when the league's scoring_settings cannot be fetched and none is cached.
# The league's own scoring_settings (DTF Club, 2026), kept as the fallback for when Sleeper cannot be reached.
DEFAULT_SCORING = {
    "blk_kick": 2.0, "blk_kick_ret_yd": 0.01, "bonus_fd_qb": 0.2, "bonus_fd_rb": 0.5, "bonus_fd_te": 0.5,
    "bonus_fd_wr": 0.5, "def_2pt": 4.0, "def_3_and_out": 0.5, "def_4_and_stop": 1.0, "def_st_ff": 1.0,
    "def_st_fum_rec": 1.0, "def_st_td": 6.0, "def_td": 6.0, "ff": 0.5, "fg_ret_yd": 0.01, "fgm": 3.0,
    "fgm_yds_over_30": 0.1, "fgmiss": -1.0, "fum": -0.5, "fum_lost": -1.5, "fum_rec": 1.5, "fum_rec_td": 6.0,
    "fum_ret_yd": 0.04, "int": 2.0, "int_ret_yd": 0.04, "kr_yd": 0.04, "pass_2pt": 2.0, "pass_int": -2.0,
    "pass_int_td": -2.0, "pass_sack": -0.25, "pass_td": 4.0, "pass_yd": 0.04, "pr_yd": 0.04, "pts_allow": -0.23,
    "pts_allow_0": 4.62, "pts_allow_14_20": 4.62, "pts_allow_1_6": 4.62, "pts_allow_21_27": 4.62,
    "pts_allow_28_34": 4.62, "pts_allow_35p": 4.62, "pts_allow_7_13": 4.62, "rec_0_4": 1.0, "rec_10_19": 1.0,
    "rec_20_29": 1.0, "rec_2pt": 2.0, "rec_30_39": 1.0, "rec_40p": 1.0, "rec_5_9": 1.0, "rec_td": 6.0, "rec_yd": 0.1,
    "rush_2pt": 2.0, "rush_td": 6.0, "rush_yd": 0.1, "sack": 1.0, "safe": 2.0, "st_ff": 1.0, "st_fum_rec": 1.0,
    "st_td": 6.0, "tkl_loss": 0.2, "xpm": 1.0, "xpmiss": -0.33, "yds_allow": -0.02, "yds_allow_0_100": 5.75,
    "yds_allow_100_199": 5.75, "yds_allow_200_299": 5.75, "yds_allow_300_349": 5.75, "yds_allow_350_399": 5.75,
    "yds_allow_400_449": 5.75, "yds_allow_450_499": 5.75, "yds_allow_500_549": 5.75, "yds_allow_550p": 5.75,
}


def num(row: dict, key: str) -> float:
    try:
        return float(row.get(key) or 0)
    except ValueError:
        return 0.0


def sc(scoring: dict, key: str) -> float:
    """What the league scores for one stat key (0 when it does not score it)."""
    default = 0.0
    v = scoring.get(key)
    if v is None and key == "fgm_60p":
        v = scoring.get("fgm_60_plus")
    if v is None and key == "fgm_50p":
        v = scoring.get("fgm_50_plus")
    if v is None and key == "pts_allow_35p":
        v = scoring.get("pts_allow_35_plus")
    return float(v if v is not None else default)


def team_of(abbr: str) -> str:
    return TEAM_FIX.get(abbr, abbr)


def fg_points(scoring: dict, dist: float) -> float:
    """Sleeper adds every key that applies: a flat per-FG value, the distance bucket, per yard, per yard past 30."""
    bucket = ("fgm_0_19" if dist < 20 else "fgm_20_29" if dist < 30 else "fgm_30_39" if dist < 40 else "fgm_40_49" if dist < 50
              else "fgm_50p" if "fgm_50p" in scoring or "fgm_50_plus" in scoring else "fgm_50_59" if dist < 60 else "fgm_60p")
    return (sc(scoring, "fgm") + sc(scoring, bucket) + dist * sc(scoring, "fgm_yds") + max(0.0, dist - 30) * sc(scoring, "fgm_yds_over_30"))


def pts_allowed_points(scoring: dict, allowed: int) -> float:
    """The bracket's value plus the per-point term."""
    key = ("pts_allow_0" if allowed <= 0 else "pts_allow_1_6" if allowed <= 6 else "pts_allow_7_13" if allowed <= 13 else "pts_allow_14_20" if allowed <= 20
           else "pts_allow_21_27" if allowed <= 27 else "pts_allow_28_34" if allowed <= 34 else "pts_allow_35p")
    return sc(scoring, key) + allowed * sc(scoring, "pts_allow")


REC_BUCKETS = (("rec_0_4", 0, 4), ("rec_5_9", 5, 9), ("rec_10_19", 10, 19), ("rec_20_29", 20, 29), ("rec_30_39", 30, 39), ("rec_40p", 40, 10 ** 6))


def rec_points(scoring: dict, yds: float) -> float:
    """A catch is worth `rec`, plus the value of the yardage bucket it falls in (this league scores them that way, 1 each)."""
    pts = sc(scoring, "rec")
    for key, lo, hi in REC_BUCKETS:
        if lo <= max(0.0, yds) <= hi:
            pts += sc(scoring, key)
            break
    return pts


def fd_points(scoring: dict, pos: str, generic: str) -> float:
    return sc(scoring, generic) + sc(scoring, "bonus_fd_" + pos.lower())


def yds_allowed_points(scoring: dict, yds: float) -> float:
    """The bracket's value plus the per-yard term."""
    return _yds_bracket(scoring, yds) + yds * sc(scoring, "yds_allow")


def _yds_bracket(scoring: dict, yds: float) -> float:
    for hi, key in ((100, "yds_allow_0_100"), (200, "yds_allow_100_199"), (300, "yds_allow_200_299"), (350, "yds_allow_300_349"),
                    (400, "yds_allow_350_399"), (450, "yds_allow_400_449"), (500, "yds_allow_450_499"), (550, "yds_allow_500_549")):
        if yds < hi:
            return sc(scoring, key)
    return sc(scoring, "yds_allow_550p")


def play_components(row: dict, scoring: dict, g2s: dict[str, str], pos_of: dict[str, str]) -> list[tuple[str, float, str, str]]:
    """(sleeper id, points, label, team) for one play, one entry per player. A D/ST is keyed by its team abbreviation."""
    merged: dict[str, list] = {}
    for sid, pts, label, team in _components(row, scoring, g2s, pos_of):
        m = merged.setdefault(sid, [0.0, [], team])
        m[0] += pts
        m[1].append((abs(pts), label))
    out = []
    for sid, (pts, parts, team) in merged.items():
        parts.sort(key=lambda x: -x[0])
        label = parts[0][1] + (", " + parts[1][1] if len(parts) > 1 and parts[1][0] >= 1 else "")
        out.append((sid, round(pts, 4), label, team))
    return out


def _components(row: dict, scoring: dict, g2s: dict[str, str], pos_of: dict[str, str]) -> list[tuple[str, float, str, str]]:
    out: list[tuple[str, float, str, str]] = []
    ptype = row.get("play_type") or ""
    if ptype == "no_play":
        return out
    pos, deft = team_of(row.get("posteam") or ""), team_of(row.get("defteam") or "")

    def add(gsis: str, pts: float, label: str, fd: str = "", team: str = "", bonus: str = "") -> None:
        sid = g2s.get(gsis or "")
        if sid:
            if fd and row.get("touchdown") != "1":
                pts += fd_points(scoring, pos_of.get(sid, ""), fd)
                if label:   # the league pays a bonus for a first down: say so, so the page can show it
                    label += ", 1st down"
            if bonus:   # a position-keyed per-play bonus, e.g. bonus_rec_te
                pts += sc(scoring, bonus + pos_of.get(sid, "").lower())
            if pts:
                out.append((sid, pts, label, team or pos))

    def who(*cols: str) -> str:
        """The defender named in the play ("T. Watt"), so a defensive play says who made it."""
        for c in cols:
            n = (row.get(c) or "").strip()
            if n:
                # the full name when the player is known by his id ("Deonte Banks", as a video title says it), else "D. Banks"
                full = (PLAYERS.get(g2s.get((row.get(c[:-5] + "_id") or "").strip(), "")) or {}).get("full_name")
                return " (" + (full or re.sub(r"^((?:[A-Z][a-z]?\.)+)(?=[A-Za-z])", r"\1 ", n)) + ")"
        return ""

    def add_def(team: str, pts: float, label: str) -> None:
        if team and pts:
            out.append((team, pts, label, team))

    two_pt = row.get("two_point_attempt") == "1"
    td = row.get("touchdown") == "1"
    td_team = team_of(row.get("td_team") or "")
    yds = num(row, "yards_gained")

    if two_pt:
        if row.get("two_point_conv_result") == "success":
            if ptype == "pass":
                add(row.get("passer_player_id"), sc(scoring, "pass_2pt"), "2-pt pass")
                add(row.get("receiver_player_id"), sc(scoring, "rec_2pt"), "2-pt catch")
            elif ptype == "run":
                add(row.get("rusher_player_id"), sc(scoring, "rush_2pt"), "2-pt run")
        return out

    if ptype == "pass":
        if row.get("sack") == "1":
            add_def(deft, sc(scoring, "sack"), "sack" + who("sack_player_name", "half_sack_1_player_name"))
            add(row.get("passer_player_id"), sc(scoring, "pass_sack"), "sacked")
        else:
            complete = row.get("complete_pass") == "1"
            py = num(row, "passing_yards") if complete else 0.0
            ptd = row.get("pass_touchdown") == "1"
            add(row.get("passer_player_id"), py * sc(scoring, "pass_yd") + (sc(scoring, "pass_td") if ptd else 0) + sc(scoring, "pass_att") + (sc(scoring, "pass_cmp") if complete else 0),
                (f"{int(py)} yd TD pass" if ptd else f"{int(py)} yd pass") if complete else "",
                "pass_fd" if row.get("first_down_pass") == "1" else "")
            if complete:
                ry = num(row, "receiving_yards")
                add(row.get("receiver_player_id"), rec_points(scoring, ry) + sc(scoring, "rec_tgt") + ry * sc(scoring, "rec_yd") + ((sc(scoring, "rec_td") + (sc(scoring, "rec_td_40p") if ry >= 40 else 0)) if ptd else 0),
                    f"{int(ry)} yd TD catch" if ptd else f"{int(ry)} yd catch",
                    "rec_fd" if row.get("first_down_pass") == "1" else "", bonus="bonus_rec_")
            else:
                add(row.get("receiver_player_id"), sc(scoring, "rec_tgt"), "")
            if row.get("interception") == "1":
                add(row.get("passer_player_id"), sc(scoring, "pass_int"), "interception")
                add_def(deft, sc(scoring, "int") + num(row, "return_yards") * sc(scoring, "int_ret_yd"), "interception" + who("interception_player_name"))
                if td and td_team == deft:
                    add_def(deft, sc(scoring, "def_td"), ("%d yd " % num(row, "return_yards") if num(row, "return_yards") > 0 else "") + "interception return TD" + who("interception_player_name"))
                    add(row.get("passer_player_id"), sc(scoring, "pass_int_td"), "pick-six")
    elif ptype == "run":
        ry = num(row, "rushing_yards")
        rtd = row.get("rush_touchdown") == "1"
        add(row.get("rusher_player_id"), ry * sc(scoring, "rush_yd") + (sc(scoring, "rush_td") if rtd else 0) + sc(scoring, "rush_att"),
            f"{int(ry)} yd TD run" if rtd else f"{int(ry)} yd run",
            "rush_fd" if row.get("first_down_rush") == "1" else "")
    elif ptype == "field_goal":
        res = row.get("field_goal_result")
        dist = num(row, "kick_distance")
        if res == "made":
            add(row.get("kicker_player_id"), fg_points(scoring, dist), f"{int(dist)} yd field goal")
        else:
            add(row.get("kicker_player_id"), sc(scoring, "fgmiss"), f"missed {int(dist)} yd field goal")
            if res == "blocked":
                add_def(deft, sc(scoring, "blk_kick"), "blocked kick" + who("blocked_player_name"))
    elif ptype == "extra_point":
        if row.get("extra_point_result") == "good":
            add(row.get("kicker_player_id"), sc(scoring, "xpm"), "extra point")
        else:
            add(row.get("kicker_player_id"), sc(scoring, "xpmiss"), "missed extra point")
            if row.get("extra_point_result") == "blocked":
                add_def(deft, sc(scoring, "blk_kick"), "blocked kick" + who("blocked_player_name"))
    elif ptype == "punt":
        if row.get("punt_blocked") == "1":
            add_def(deft, sc(scoring, "blk_kick"), "blocked punt" + who("blocked_player_name"))
        # a drive that ends in a punt after three plays without a first down
        if row.get("fixed_drive_result") == "Punt" and num(row, "drive_play_count") <= THREE_AND_OUT_PLAYS and num(row, "drive_first_downs") == 0:
            add_def(deft, sc(scoring, "def_3_and_out"), "3-and-out")

    if row.get("fourth_down_failed") == "1" and ptype in ("pass", "run"):
        add_def(deft, sc(scoring, "def_4_and_stop"), "4th-down stop")
    if ptype in ("pass", "run"):
        if row.get("tackled_for_loss") == "1":
            add_def(deft, sc(scoring, "tkl_loss"), "tackle for loss" + who("tackle_for_loss_1_player_name"))
        if row.get("qb_hit") == "1" and ptype == "pass":
            add_def(deft, sc(scoring, "qb_hit"), "QB hit" + who("qb_hit_1_player_name"))
        if row.get("fumble") == "1":
            add(row.get("fumbled_1_player_id"), sc(scoring, "fum"), "fumble")
            if team_of(row.get("forced_fumble_player_1_team") or "") == deft:
                add_def(deft, sc(scoring, "ff"), "forced fumble" + who("forced_fumble_player_1_player_name"))
    # Fumbles and safeties can happen on any scrimmage play; returns on kicks.
    if ptype in ("pass", "run") and row.get("fumble_lost") == "1":
        add(row.get("fumbled_1_player_id"), sc(scoring, "fum_lost"), "fumble lost")
        if team_of(row.get("fumble_recovery_1_team") or "") == deft:
            add_def(deft, sc(scoring, "fum_rec"), "fumble recovery" + who("fumble_recovery_1_player_name"))
            if td and td_team == deft:
                add_def(deft, sc(scoring, "def_td") + sc(scoring, "fum_rec_td"), ("%d yd " % num(row, "return_yards") if num(row, "return_yards") > 0 else "") + "fumble return TD" + who("fumble_recovery_1_player_name"))
    if row.get("safety") == "1":
        add_def(deft, sc(scoring, "safe"), "safety" + who("safety_player_name"))
    if ptype in ("kickoff", "punt") and row.get("fumble") == "1":
        # a fumble on a kick: the unit that forced it, and the unit that recovered it
        if row.get("forced_fumble_player_1_team"):
            add_def(team_of(row["forced_fumble_player_1_team"]), sc(scoring, "def_st_ff"), "forced fumble")
        rec_t, fum_t = team_of(row.get("fumble_recovery_1_team") or ""), team_of(row.get("fumbled_1_team") or "")
        if rec_t and rec_t != fum_t:
            add_def(rec_t, sc(scoring, "def_st_fum_rec"), "fumble recovery")
    if ptype in ("kickoff", "punt"):
        rs = row.get("punt_returner_player_id") if ptype == "punt" else row.get("kickoff_returner_player_id")
        add(rs, num(row, "return_yards") * sc(scoring, "pr_yd" if ptype == "punt" else "kr_yd"), "")
    if ptype in ("kickoff", "punt") and td and row.get("return_touchdown") == "1":
        rt = row.get("punt_returner_player_id") or row.get("kickoff_returner_player_id")
        ry = int(num(row, "return_yards"))
        what = ("%d yd " % ry if ry > 0 else "") + ("punt" if ptype == "punt" else "kickoff") + " return TD"
        add(rt, sc(scoring, "st_td"), what, team=td_team)
        add_def(td_team, sc(scoring, "def_st_td"), what + who("punt_returner_player_name" if ptype == "punt" else "kickoff_returner_player_name"))
    return out


def elapsed_of(row: dict) -> float | None:
    """Seconds of game clock used so far (overtime continues past 3600)."""
    try:
        gsr = float(row["game_seconds_remaining"])
        q = int(float(row["qtr"]))
    except (KeyError, ValueError):
        return None
    return 3600 + (600 - gsr) if q >= 5 else 3600 - gsr


def parse_iso_ms(s: str) -> int | None:
    try:
        return int(datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp() * 1000)
    except ValueError:
        return None


class GameClock:
    """Maps a game's elapsed clock to real wall-clock ms, anchored on the real start time nflverse stamps on each drive."""

    def __init__(self, rows: list[dict]):
        anchors: list[tuple[float, int]] = []
        seen = set()
        for r in rows:
            d = r.get("drive")
            if not d or d in seen:
                continue
            ms = parse_iso_ms(r.get("drive_real_start_time") or "")
            el = elapsed_of(r)
            if ms is None or el is None:
                continue
            seen.add(d)
            anchors.append((el, ms))
        anchors.sort()
        mono: list[tuple[float, int]] = []
        for el, ms in anchors:
            if mono and (ms <= mono[-1][1] or el <= mono[-1][0]):
                continue
            mono.append((el, ms))
        self.anchors = mono
        self.ok = len(mono) >= 2

    def ms(self, el: float) -> int | None:
        a = self.anchors
        if not a:
            return None
        if el <= a[0][0]:
            return int(a[0][1] - (a[0][0] - el) * 1000 * 2.5)
        for i in range(1, len(a)):
            if el <= a[i][0]:
                (e0, m0), (e1, m1) = a[i - 1], a[i]
                return int(m0 + (m1 - m0) * (el - e0) / (e1 - e0))
        e, m = a[-1]
        return int(m + (el - e) * 1000 * REAL_SECONDS_PER_GAME_SECOND)


def yards_allowed(rows: list[dict]) -> dict[str, float]:
    out: dict[str, float] = {}
    for r in rows:
        if r.get("play_type") in ("pass", "run") and r.get("two_point_attempt") != "1" and r.get("defteam"):
            d = team_of(r["defteam"])
            out[d] = out.get(d, 0.0) + num(r, "yards_gained")
    return out


def points_allowed(rows: list[dict]) -> dict[str, int]:
    """Points each defense allowed: the other team's final score minus its own defensive / special-teams touchdowns."""
    last = None
    for r in rows:
        if r.get("total_home_score") not in (None, ""):
            last = r
    if not last:
        return {}
    home, away = team_of(last.get("home_team") or ""), team_of(last.get("away_team") or "")
    hs, aws = int(float(last["total_home_score"])), int(float(last["total_away_score"]))
    extra = {home: 0, away: 0}
    for r in rows:
        if r.get("touchdown") == "1" and r.get("play_type") != "no_play":
            tdt, pos = team_of(r.get("td_team") or ""), team_of(r.get("posteam") or "")
            if tdt and pos and tdt != pos:
                extra[tdt] = extra.get(tdt, 0) + 6
    return {home: max(0, aws - extra.get(away, 0)), away: max(0, hs - extra.get(home, 0))}


def build_week(week: int, rows: list[dict], lineup: dict[str, list], g2s: dict[str, str], scoring: dict,
               prior_points: dict[str, list[float]], proj: dict[str, float] | None, season: int,
               pos_of: dict[str, str], partial: bool = False) -> dict | None:
    """One week's timeline. `lineup` is {roster_id: [[sleeper_id, points], ...]} (final, from Sleeper).

    partial=True is for a week still in progress: only the games already in the play-by-play are built, and only the
    players in those games are reconciled (everyone else has simply not scored yet, as far as the plays know)."""
    want = {pid: float(p) for starters in lineup.values() for pid, p in starters}
    g2s = match_by_name(g2s, rows, set(want))
    by_game: dict[str, list[dict]] = {}
    for r in rows:
        if int(float(r["week"])) == week and (r.get("season_type") or "REG") == "REG":
            by_game.setdefault(r["game_id"], []).append(r)
    if not by_game:
        return None

    clocks: dict[str, GameClock] = {}
    gmeta: dict[str, dict] = {}
    raw: list[tuple[int, int, str, float, str, str]] = []   # (ms, order, sid, pts, label, gkey)
    teams: dict[str, str] = {}
    order = 0
    for gid, grows in by_game.items():
        grows.sort(key=lambda r: float(r.get("play_id") or 0))
        away, home = team_of(grows[0].get("away_team") or ""), team_of(grows[0].get("home_team") or "")
        gkey = f"{away}@{home}"
        clk = GameClock(grows)
        clocks[gkey] = clk
        if not clk.anchors:
            continue
        gmeta[gkey] = {"away": away, "home": home, "rows": grows}
        end_el = max((elapsed_of(r) or 0) for r in grows)
        for r in grows:
            el = elapsed_of(r)
            if el is None:
                continue
            ms = clk.ms(el)
            for sid, pts, label, team in play_components(r, scoring, g2s, pos_of):
                if sid not in want:
                    continue
                order += 1
                raw.append((ms, order, sid, pts, label, gkey))
                teams.setdefault(sid, team)
        gmeta[gkey]["end_ms"] = clk.ms(end_el)
        gmeta[gkey]["ko_ms"] = clk.ms(0.0)
    if not gmeta:
        return None

    # D/ST points allowed resolve when the game ends.
    for gkey, m in gmeta.items():
        allowed, yds = points_allowed(m["rows"]), yards_allowed(m["rows"])
        for tm, a in allowed.items():
            if tm in want:
                order += 1
                raw.append((m["end_ms"], order, tm, pts_allowed_points(scoring, a) + yds_allowed_points(scoring, yds.get(tm, 0.0)),
                            f"{a} points, {int(yds.get(tm, 0))} yards allowed", gkey))

    # A kicker / skill player's team: from the play he appeared in; a D/ST is its own team.
    for sid in want:
        if pos_of.get(sid) == "DEF":
            teams[sid] = sid
    team_game = {}
    for gkey, m in gmeta.items():
        team_game[m["away"]] = gkey
        team_game[m["home"]] = gkey

    # Reconcile to Sleeper's real final points.
    totals: dict[str, float] = {}
    for _, _, sid, pts, _, _ in raw:
        totals[sid] = totals.get(sid, 0.0) + pts
    explained = 0.0
    scored = 0.0
    week_end = max(m["end_ms"] for m in gmeta.values())
    for sid, final in want.items():
        tm = teams.get(sid)
        gkey = team_game.get(tm) if tm else None
        if partial and not gkey:
            continue
        diff = round(final - totals.get(sid, 0.0), 2)
        scored += abs(final)
        explained += max(0.0, abs(final) - abs(diff))
        if abs(diff) >= 0.01:
            # A player whose game is not in the play-by-play yet settles when the last known game ends.
            order += 1
            raw.append((gmeta[gkey]["end_ms"] if gkey else week_end, order, sid, diff, "scoring adjustment", gkey or ""))
    q = round(explained / scored, 3) if scored else 1.0

    raw.sort()
    t0 = min(m["ko_ms"] for m in gmeta.values())
    sec = lambda ms: int(round((ms - t0) / 1000))  # noqa: E731

    games = {}
    for gkey, m in gmeta.items():
        clk, rows_g = clocks[gkey], m["rows"]
        pts: list[list[int]] = []
        last = -999
        for r in rows_g:
            el = elapsed_of(r)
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

    # Pregame projection per lineup player.
    pre, src = {}, "avg"
    for sid in want:
        if proj and sid in proj:
            pre[sid] = round(proj[sid], 2)
            src = "sleeper"
    for sid in want:
        if sid in pre:
            continue
        hist = prior_points.get(sid) or []
        if hist:
            pre[sid] = round(sum(hist) / len(hist), 2)
        else:
            same = [p for s2, h in prior_points.items() if pos_of.get(s2) == pos_of.get(sid) for p in h]
            pre[sid] = round(sum(same) / len(same), 2) if same else 8.0

    return {
        "v": 1, "lv": LABEL_VERSION, "season": season, "week": week, "src": "pbp", "t0": t0, "q": q, "approx": q < APPROX_BELOW,
        "g": games, "tg": team_game, "tm": {sid: teams[sid] for sid in want if sid in teams},
        "ev": [[sec(ms), sid, round(p, 2), label] for ms, _, sid, p, label, _ in raw],
        "pre": pre, "preSrc": src,
    }


def write_index(out_dir: str = OUT_DIR) -> None:
    """Which weeks have a timeline, so the page asks only for files that exist."""
    weeks = sorted(int(f[5:-5]) for f in os.listdir(out_dir) if f.startswith("week_") and f.endswith(".json"))
    with open(os.path.join(out_dir, "index.json"), "w") as fh:
        json.dump({"weeks": weeks}, fh, separators=(",", ":"))


LABEL_VERSION = 2   # 2: a play that was a first down says so (", 1st down"); a timeline built with an older label set is rebuilt once


def already_good(path: str, have_league: bool = False, lineup: dict | None = None) -> bool:
    """A finished timeline is kept; one flagged approximate is retried, since nflverse fills in a day late, and one
    built with the fitted default is rebuilt once the league's own settings can be fetched."""
    try:
        d = json.load(open(path))
        if d.get("lv", 1) < LABEL_VERSION:
            return False
        if d.get("approx", True) or (have_league and d.get("scoring", "default") == "default" and d.get("q", 1) < 0.995):
            return False
        if lineup:   # a player the lineup now credits (a backup QB added after the week was built) with points the timeline lacks: rebuild
            got: dict[str, float] = {}
            for e in d.get("ev", []):
                got[e[1]] = got.get(e[1], 0.0) + e[2]
            for starters in lineup.values():
                for pid, pts in starters:
                    if abs(float(pts) - got.get(pid, 0.0)) > 0.05 and pid not in got and abs(float(pts)) > 0.05:
                        return False
        return True
    except Exception:  # noqa: BLE001
        return False


def load_scoring(league_id: str | None = None, cache: str = SCORING_CACHE) -> dict | None:
    """A league's scoring_settings (cached after the first fetch), or None when neither is available."""
    try:
        lid = league_id or json.load(open(HISTORY_PATH))["league_id"]
        s = requests.get(f"{SLEEPER_API}/league/{lid}", timeout=30).json().get("scoring_settings")
        if s:
            os.makedirs(os.path.dirname(cache), exist_ok=True)
            json.dump(s, open(cache, "w"), separators=(",", ":"))
            return s
    except Exception as e:  # noqa: BLE001
        print(f"[warn] league scoring unavailable ({e})", file=sys.stderr)
    try:
        return json.load(open(cache))
    except Exception:  # noqa: BLE001
        return None


def scoring_candidates(league: dict | None) -> list[tuple[str, dict]]:
    """The league's own rules first, then the built-in ones fitted to its real points."""
    return ([("league", league)] if league else []) + [("default", dict(DEFAULT_SCORING))]


def build_best(week: int, rows: list[dict], lineup: dict, g2s: dict, candidates: list[tuple[str, dict]], prior: dict,
               proj: dict | None, season: int, pos_of: dict, partial: bool = False) -> dict | None:
    """Build with each candidate scoring and keep the one that explains Sleeper's real points best. The league's own
    settings win ties; the fitted default is the safety net if a key means something other than what we assume."""
    best = None
    for name, scoring in candidates:
        tl = build_week(week, rows, lineup, g2s, scoring, prior, proj, season, pos_of, partial=partial)
        if tl and (best is None or tl["q"] > best["q"] + 0.002):
            tl["scoring"] = name
            best = tl
    return best


def fetch_projections(season: int, week: int, scoring: dict) -> dict[str, float] | None:
    """Sleeper's pregame projections for a week, as league fantasy points (None when unavailable)."""
    try:
        arr = requests.get(SLEEPER_PROJ.format(season=season, week=week), timeout=60).json()
        out = {}
        for e in arr or []:
            st = e.get("stats") or {}
            if not st:
                continue
            out[str(e.get("player_id"))] = sum(float(v) * float(scoring.get(k, 0)) for k, v in st.items() if isinstance(v, (int, float)))
        return out or None
    except Exception:  # noqa: BLE001
        return None


_XWALK: dict[str, str] = {}


def id_crosswalk() -> dict[str, str]:
    """gsis id -> Sleeper id: the community table first, then Sleeper's own gsis_id (it has the newest players).
    Fetched once per run (several seasons are built in one go)."""
    if _XWALK:
        return _XWALK
    out = _XWALK
    text = requests.get(PLAYER_IDS_URL, timeout=120).text
    for row in csv.DictReader(io.StringIO(text)):
        g, s = row.get("gsis_id"), row.get("sleeper_id")
        if g and s and g != "NA" and s != "NA":
            out[g] = s
    try:
        PLAYERS.update(requests.get(SLEEPER_PLAYERS, timeout=120).json())
        for pid, p in PLAYERS.items():
            if p.get("gsis_id") and p["gsis_id"] not in out:
                out[p["gsis_id"]] = pid
    except Exception as e:  # noqa: BLE001
        print(f"[warn] Sleeper's own player ids unavailable ({e})", file=sys.stderr)
    return out


PLAYERS: dict = {}   # Sleeper's player list, filled in by id_crosswalk (used to match the few players no id table knows)


def match_by_name(g2s: dict[str, str], rows: list[dict], want: set[str]) -> dict[str, str]:
    """Players in a lineup that no id table maps (a brand-new kicker, say): match nflverse's "T.Smack" on a team to
    Sleeper's "Trey Smack" of that team. Only an unambiguous match counts."""
    missing = [sid for sid in want if sid.isdigit() and sid not in g2s.values() and PLAYERS.get(sid)]
    if not missing:
        return g2s
    seen: dict[tuple[str, str], set[str]] = {}
    for r in rows:
        for role in ("passer", "rusher", "receiver", "kicker", "punter"):
            gid, nm = r.get(f"{role}_player_id"), r.get(f"{role}_player_name")
            if gid and nm and r.get("posteam"):
                seen.setdefault((nm, team_of(r["posteam"])), set()).add(gid)
    out = dict(g2s)
    for sid in missing:
        p = PLAYERS[sid]
        first, last = (p.get("first_name") or " ")[:1], re.sub(r"\s+(Jr\.?|Sr\.?|II|III|IV)$", "", p.get("last_name") or "", flags=re.I)
        hits = seen.get((f"{first}.{last}", team_of(p.get("team") or "")), set())
        if len(hits) == 1:
            out[next(iter(hits))] = sid
    return out


def load_pbp_rows(season: int) -> list[dict] | None:
    """Every play of the season so far, or None when nflverse has none yet."""
    resp = requests.get(PBP_URL.format(season=season), timeout=300)
    if resp.status_code != 200:
        return None
    return list(csv.DictReader(io.StringIO(gzip.decompress(resp.content).decode("utf-8"))))


def run(epa_path: str = EPA_PATH, out_dir: str = OUT_DIR, league_id: str | None = None) -> None:
    """Builds every finished week of one season's timelines into out_dir (the current season by default)."""
    epa = json.load(open(epa_path))
    season = int(epa["season"])
    lineups = epa.get("lineups") or {}
    names = epa.get("names") or {}
    if not lineups:
        print("[info] no completed-week lineups yet; nothing to build")
        return
    rows = load_pbp_rows(season)
    if rows is None:
        print("[warn] no play-by-play yet; leaving wp_timeline as is")
        return
    played = {int(float(r["week"])) for r in rows if (r.get("season_type") or "REG") == "REG"}
    candidates = scoring_candidates(load_scoring(league_id, os.path.join(out_dir, "scoring.json")))
    scoring = candidates[0][1]
    g2s = id_crosswalk()
    pos_of = {sid: v[1] for sid, v in names.items()}
    os.makedirs(out_dir, exist_ok=True)
    by_week: dict[int, dict[str, float]] = {}
    for w, lu in lineups.items():
        for starters in lu.values():
            for pid, p in starters:
                by_week.setdefault(int(w), {})[pid] = float(p)
    for wk in sorted(int(w) for w in lineups):
        # Fallback pregame estimate when Sleeper's projections are gone: his average over his other weeks.
        prior: dict[str, list[float]] = {}
        for w2, d in by_week.items():
            if w2 != wk:
                for pid, p in d.items():
                    prior.setdefault(pid, []).append(p)
        path = os.path.join(out_dir, f"week_{wk}.json")
        lineup = lineups[str(wk)]
        if wk in played and not already_good(path, candidates[0][0] == "league", lineup):
            tl = build_best(wk, rows, lineup, g2s, candidates, prior, fetch_projections(season, wk, scoring), season, pos_of)
            if tl and tl["q"] >= 0.5:
                with open(path, "w") as fh:
                    json.dump(tl, fh, separators=(",", ":"))
                print(f"[info] week {wk}: {len(tl['ev'])} events, q={tl['q']}, {os.path.getsize(path) // 1024} KB")
            elif tl:
                print(f"[warn] week {wk}: only {tl['q']:.0%} of the points explained so far (play-by-play incomplete?); will retry")
    write_index(out_dir)


def main() -> None:
    run()


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # noqa: BLE001 - an optional extra; never fail the standings build
        print(f"[warn] win-probability timeline build failed: {e}", file=sys.stderr)
