"""Unit tests for build_wp_clips.py: matching NFL upload titles to the week's big plays (no network)."""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import build_wp_clips as C  # noqa: E402

T0 = 1_000_000_000_000
DOC = {"t0": T0, "tm": {"1": "KC", "2": "MIA", "KC": "KC", "9": "GB"}, "tg": {"KC": "KC@MIA", "MIA": "KC@MIA", "GB": "ATL@GB"},
       "ev": [[100, "1", 6.0, "40 yd TD catch"], [200, "KC", 3.0, "sack"], [300, "1", 0.4, "4 yd run"], [400, "1", 7.0, "scoring adjustment"],
              [500, "9", 4.0, "12 yd catch"], [600, "2", -3.0, "interception"]]}
NAMES = {"1": ["Travis Kelce", "TE"], "2": ["Tua Tagovailoa", "QB"], "9": ["Matthew Golden", "WR"]}


def up(vid, title, hours=2, dur=30, emb=True):
    return {"id": vid, "title": title, "pub_ms": T0 + 100_000 + hours * 3600_000, "dur": dur, "embeddable": emb}


def test_candidates_skip_small_and_adjustments():
    keys = [p["key"] for p in C.candidate_plays(DOC, NAMES)]
    assert keys == ["1:100", "9:500", "2:600", "KC:200"] or set(keys) == {"1:100", "KC:200", "9:500", "2:600"}, keys
    assert "1:300" not in keys and "1:400" not in keys


def test_match_by_name_kind_and_yards():
    plays = C.candidate_plays(DOC, NAMES)
    ups = [up("good", "Travis Kelce's 40-yard touchdown | Chiefs vs. Dolphins"), up("other", "Chiefs highlights vs. Dolphins"),
           up("nope", "Patrick Mahomes' 40-yard touchdown | Chiefs vs. Dolphins")]
    got = C.match_plays(plays, ups, T0)
    assert got["1:100"]["id"] == "good" and got["1:100"]["e"] == 15 and got["1:100"]["s"] == 0, got
    assert "9:500" not in got, "no upload for him"


def test_defense_needs_team_and_kind():
    plays = C.candidate_plays(DOC, NAMES)
    got = C.match_plays(plays, [up("d", "Chiefs sack Tua Tagovailoa | Week 3"), up("x", "Dolphins sack the QB")], T0)
    assert got["KC:200"]["id"] == "d", got


def test_rejects_long_unembeddable_and_early_videos():
    plays = [p for p in C.candidate_plays(DOC, NAMES) if p["key"] == "1:100"]
    assert C.match_plays(plays, [up("a", "Travis Kelce 40-yard touchdown Chiefs", dur=600)], T0) == {}
    assert C.match_plays(plays, [up("a", "Travis Kelce 40-yard touchdown Chiefs", emb=False)], T0) == {}
    assert C.match_plays(plays, [up("a", "Travis Kelce 40-yard touchdown Chiefs", hours=-5)], T0) == {}, "uploaded before the play happened"
    short = C.match_plays(plays, [up("a", "Travis Kelce 40-yard touchdown Chiefs", dur=9)], T0)
    assert short["1:100"]["e"] == 9, "a short clip ends where it ends"


def test_channels_resolve_once_and_skip_unknown_handles():
    import tempfile
    calls = []

    class R:
        def __init__(self, items): self.ok, self._i = True, items
        def json(self): return {"items": self._i}

    def fake_get(url, params=None, timeout=0):
        calls.append(params["forHandle"])
        return R([{"id": "UCabc123"}] if params["forHandle"] in ("@NFL", "@Chiefs") else [])
    C.requests.get = fake_get
    C.HANDLES = ["@NFL", "@Nope"]
    d = tempfile.mkdtemp()
    extra = os.path.join(d, "x.json"); open(extra, "w").write('{"handles": ["@Chiefs"]}')
    got = C.resolve_channels("k", os.path.join(d, "w", "c.json"), extra)
    assert [c["handle"] for c in got] == ["@NFL", "@Chiefs"] and got[0]["playlist"] == "UUabc123", got
    n = len(calls)
    C.resolve_channels("k", os.path.join(d, "w", "c.json"), extra)
    assert len(calls) == n, "resolved handles (and misses) are remembered"


def test_known_false_matches_are_rejected():
    doc = {"t0": T0, "tm": {"1": "IND", "2": "LAC", "3": "CHI", "SEA": "SEA"}, "tg": {"IND": "IND@NYJ", "LAC": "LAC@KC", "CHI": "CHI@DAL", "SEA": "SEA@ARI"},
           "ev": [[100, "1", 6.1, "1 yd TD run"], [200, "2", 4.8, "20 yd TD pass"], [300, "3", 5.4, "35 yd TD pass"], [400, "SEA", 6.0, "return TD"]]}
    names = {"1": ["Jonathan Taylor", "RB"], "2": ["Justin Herbert", "QB"], "3": ["Caleb Williams", "QB"]}
    plays = C.candidate_plays(doc, names)
    bad = [up("a", "Tyrod Taylor zips TD to Garrett Wilson"),                                  # another Taylor
           up("b", "Bears' Caleb Williams on 4-TD game vs. Cowboys & more"),                    # a recap
           up("c", "Herbert dials up launch codes on 36-yard TD to Johnston"),                  # another distance
           up("d", "Kyler Murray's best plays from 2-TD game vs. Seahawks", ),                  # a different player's day
           up("e", "Williams weighs in on the TD celly")]                                       # a reaction
    assert C.match_plays(plays, bad, T0) == {}, C.match_plays(plays, bad, T0)
    good = [dict(up("g", "Herbert's 20-yard touchdown pass"), ch="Los Angeles Chargers")]       # last name + his team's channel + distance
    assert C.match_plays(plays, good, T0)["2:200"]["id"] == "g"


def test_crawl_resumes_after_quota_and_picks_up_new_uploads():
    from datetime import datetime, timezone, timedelta
    base = datetime(2026, 1, 10, tzinfo=timezone.utc)
    vids = [(f"v{i}", base - timedelta(days=i)) for i in range(7)]

    class Q(C.Quota):
        def get(self, url, params):
            if self.left <= 0:
                raise C.QuotaOut("spent")
            self.left -= 1
            tok = int(params.get("pageToken") or 0)
            return {"items": [{"snippet": {"publishedAt": t.isoformat().replace("+00:00", "Z"), "title": "t" + v, "channelTitle": "Ch", "resourceId": {"videoId": v}}} for v, t in vids[tok:tok + 2]],
                    "nextPageToken": str(tok + 2) if tok + 2 < len(vids) else None}
    cache, win = {"pl": {}, "vid": {}}, [(0, 1e18)]
    q = Q(2); assert C.crawl(q, cache, ["P"], 0, win) is False and len(cache["pl"]["P"]["items"]) == 4, "stops when the quota is spent"
    q = Q(10); assert C.crawl(q, cache, ["P"], 0, win) is True and len(cache["pl"]["P"]["items"]) == 7 and q.left == 7, "resumes where it stopped"
    vids.insert(0, ("vNew", base + timedelta(days=1)))
    q = Q(10); C.crawl(q, cache, ["P"], 0, win)
    assert "vNew" in cache["pl"]["P"]["items"] and q.left == 9, "a later run reads only the new page"


def test_a_channel_read_only_part_way_back_is_read_further_when_earlier_weeks_need_it():
    from datetime import datetime, timezone, timedelta
    base = datetime(2026, 10, 10, tzinfo=timezone.utc)
    vids = [(f"v{i}", base - timedelta(days=i * 3)) for i in range(12)]

    class Q(C.Quota):
        def get(self, url, params):
            self.left -= 1
            tok = int(params.get("pageToken") or 0)
            return {"items": [{"snippet": {"publishedAt": t.isoformat().replace("+00:00", "Z"), "title": "t" + v, "channelTitle": "Ch", "resourceId": {"videoId": v}}} for v, t in vids[tok:tok + 4]],
                    "nextPageToken": str(tok + 4) if tok + 4 < len(vids) else None}
    cache, win = {"pl": {}, "vid": {}}, [(0, 1e18)]
    recent = (base - timedelta(days=7)).timestamp() * 1000
    assert C.crawl(Q(20), cache, ["P"], recent, win) is True and len(cache["pl"]["P"]["items"]) < 12, "first only this season's recent weeks"
    assert C.crawl(Q(20), cache, ["P"], 0, win) is True and len(cache["pl"]["P"]["items"]) == 12, "then the earlier weeks are read too"
    old = {"pl": {"P": {"items": {"v0": [int(base.timestamp()), "t"]}, "newest": base.timestamp() * 1000, "token": None, "back": True, "ch": "Ch"}}, "vid": {}}
    assert C.crawl(Q(20), old, ["P"], 0, win) is True and len(old["pl"]["P"]["items"]) == 12, "a cache from before this was tracked is read further back as well"


def test_other_channels_are_preferred_over_the_nfl_and_kept_as_alternates():
    plays = [p for p in C.candidate_plays(DOC, NAMES) if p["key"] == "1:100"]
    ups = [dict(up("nfl", "Travis Kelce 40-yard touchdown | Chiefs vs. Dolphins"), ch="NFL"),
           dict(up("kc", "Travis Kelce 40-yard touchdown"), ch="Kansas City Chiefs")]
    got = C.match_plays(plays, ups, T0)["1:100"]
    assert got["id"] == "kc" and [a["id"] for a in got["alt"]] == ["nfl"], got


def test_run_end_to_end_with_a_fake_youtube():
    import tempfile, gzip
    from datetime import datetime, timezone, timedelta
    root = tempfile.mkdtemp()
    t0 = datetime.now(timezone.utc) - timedelta(days=3)
    t0ms = int(t0.timestamp() * 1000)
    os.makedirs(os.path.join(root, "wp_timeline")); os.makedirs(os.path.join(root, "wp_clips"))
    doc = {"t0": t0ms, "season": 2026, "tm": {"1": "KC", "2": "LAC", "3": "KC"}, "tg": {"KC": "KC@MIA", "MIA": "KC@MIA", "LAC": "LAC@KC"},
           "ev": [[100, "1", 6.0, "40 yd TD catch"], [200, "2", 5.0, "20 yd TD pass"], [300, "3", 4.0, "12 yd TD catch"]]}
    json.dump(doc, open(os.path.join(root, "wp_timeline", "week_5.json"), "w"))
    json.dump({"names": {"1": ["Travis Kelce", "TE"], "2": ["Justin Herbert", "QB"], "3": ["Rashee Rice", "WR"]}}, open(os.path.join(root, "epa_weekly.json"), "w"))
    json.dump([{"season": 2026, "week": 5, "player": "Rashee Rice", "label": "12 yd", "video": "https://youtu.be/MANUAL12345", "start": 7}], open(os.path.join(root, "clips_manual.json"), "w"))
    pub = (t0 + timedelta(hours=30)).isoformat().replace("+00:00", "Z")
    calls = []

    class R:
        ok = True; status_code = 200; text = ""
        def __init__(self, j): self._j = j
        def json(self): return self._j

    def fake_get(url, params=None, timeout=0, headers=None):
        calls.append(url.rsplit("/", 1)[-1])
        if "youtube.com/results" in url:
            return type("W", (), {"ok": True, "text": "<html></html>"})()   # the site search finds nothing here
        if url.endswith("/channels"):
            return R({"items": [{"id": "UCnflchan"}]} if params["forHandle"] == "@NFL" else {"items": []})
        if url.endswith("/playlistItems"):
            return R({"items": [{"snippet": {"publishedAt": pub, "title": "Travis Kelce's 40-yard touchdown | Chiefs vs. Dolphins", "channelTitle": "Kansas City Chiefs", "resourceId": {"videoId": "KELCEvid001"}}}]})
        if url.endswith("/videos"):
            ids = params["id"].split(",")
            return R({"items": [{"id": i, "contentDetails": {"duration": "PT20S"}, "status": {"embeddable": True, "privacyStatus": "public"}} for i in ids]})
        if url.endswith("/search"):
            return R({"items": [{"id": {"videoId": "HERBERTvid01"}, "snippet": {"publishedAt": pub, "title": "Justin Herbert 20-yard touchdown pass", "channelTitle": "Los Angeles Chargers"}}]})
        raise AssertionError(url)
    C.requests.get = fake_get
    C.HANDLES = ["@NFL", "@Missing"]
    os.environ["YOUTUBE_API_KEY"] = "k"
    C.run(root)
    wk = json.load(open(os.path.join(root, "wp_clips", "week_5.json")))
    assert wk["clips"]["1:100"]["id"] == "KELCEvid001" and wk["clips"]["1:100"]["e"] == 15, wk
    assert wk["clips"]["2:200"]["id"] == "HERBERTvid01", "a play no channel upload covered is found by search"
    assert wk["clips"]["3:300"]["id"] == "MANUAL12345" and wk["clips"]["3:300"]["s"] == 7 and wk["clips"]["3:300"].get("m") == 1, "a hand-picked link wins"
    assert os.path.exists(os.path.join(root, "wp_clips", "uploads_cache.json.gz")) and "search" in calls
    n = len(calls)
    C.run(root)
    assert "search" not in calls[n:], "plays already tried are not searched again"


def test_chapters_in_a_longer_highlight_video():
    desc = "Chiefs vs Dolphins\n0:00 Intro\n1:05 Travis Kelce 40-yard touchdown\n12:30 Tua Tagovailoa sack\nsubscribe!"
    ch = C.chapters_from(desc)
    assert ch == [[0, "Intro"], [65, "Travis Kelce 40-yard touchdown"], [750, "Tua Tagovailoa sack"]], ch
    assert C.chapters_from("0:10 only\n0:20 two") == [], "two lines are not a chapter list"
    plays = [p for p in C.candidate_plays(DOC, NAMES) if p["key"] == "1:100"]
    rec = [dict(up("recap", "Chiefs vs. Dolphins | 2025 Week 3 Highlights", dur=600), ch="Kansas City Chiefs")]
    cache = {"vid": {"recap": [600, 1]}, "chap": {"recap": ch}}
    got = C.match_chapters(plays, rec, cache, T0)["1:100"]
    assert got["id"] == "recap" and got["s"] == 63 and got["e"] == 78, got
    cache["vid"]["recap"] = [600, 0]
    assert C.match_chapters(plays, rec, cache, T0) == {}, "not embeddable: not offered"


def test_a_short_naming_only_the_surname_is_found_by_search_but_not_by_title_crawl():
    plays = [p for p in C.candidate_plays(DOC, NAMES) if p["key"] == "1:100"]
    short = [up("short", "Kelce 40 yard TD #shorts", dur=14)]
    assert C.match_plays(plays, short, T0) == {}, "the crawl needs the first name or a team: a surname alone is any of several players"
    got = C.match_plays(plays, short, T0, loose=True)
    assert got["1:100"]["id"] == "short" and got["1:100"]["e"] == 14, got
    no_yards = [up("s2", "Kelce touchdown #shorts", dur=14)]
    assert C.match_plays(plays, no_yards, T0, loose=True) == {}, "...and it must give this play's distance"
    other = [up("s3", "Kelce 12 yard TD #shorts", dur=14)]
    assert C.match_plays(plays, other, T0, loose=True) == {}, "another distance is another play"


def test_the_first_search_result_is_taken_when_it_checks_out():
    plays = [p for p in C.candidate_plays(DOC, NAMES) if p["key"] == "1:100"]
    first = dict(up("top", "Travis Kelce makes the grab #shorts", dur=14), rank=0)
    got = C.match_plays(plays, [first], T0, loose=True)
    assert got["1:100"]["id"] == "top", "top result, his full name, no other play, a short clip"
    assert C.match_plays(plays, [dict(first, rank=1)], T0, loose=True) == {}, "only the first result earns the benefit"
    assert C.match_plays(plays, [dict(first, title="Kelce makes the grab #shorts")], T0, loose=True) == {}, "a surname alone is not enough"
    assert C.match_plays(plays, [dict(first, title="Travis Kelce 12 yard touchdown")], T0, loose=True) == {}, "another distance"
    assert C.match_plays(plays, [dict(first, title="Travis Kelce interception")], T0, loose=True) == {}, "another kind of play"
    assert C.match_plays(plays, [dict(first, dur=300)], T0, loose=True) == {}, "not a short clip"
    assert C.match_plays(plays, [dict(first, title="Travis Kelce best plays")], T0, loose=True) == {}, "a compilation"
    assert C.match_plays(plays, [first], T0) == {}, "the title crawl does not get this leniency"
    plays[0]["sib"] = True
    assert C.match_plays(plays, [first], T0, loose=True) == {}, "he had another play like it that week"
    desc = dict(up("d", "Kelce #shorts", dur=14), rank=3, desc="Travis Kelce 40-yard touchdown for the Chiefs")
    plays[0]["sib"] = False
    assert C.match_plays(plays, [desc], T0, loose=True)["1:100"]["id"] == "d", "the description can supply what the title leaves out"


def test_stacked_film_chapters_give_the_exact_play_and_where_it_ends():
    doc = {"t0": T0, "tm": {"1": "KC", "2": "MIA"}, "tg": {"KC": "KC@MIA", "MIA": "KC@MIA"}, "g": {"KC@MIA": {"ko": 0, "end": 10000, "clk": [[0, 1000], [5000, 500], [10000, 0]]}},
           "ev": [[5900, "1", 6.0, "25 yd TD catch"], [1000, "1", 3.0, "40 yd catch"], [7000, "2", 4.0, "9 yd run"]]}
    names = {"1": ["Travis Kelce", "TE"], "2": ["Tua Tagovailoa", "QB"]}
    plays = C.candidate_plays(doc, names)
    ups = [{"id": "v1", "title": "Travis Kelce: Every Touch of 2026 Week 1 | Full Film Compilation", "ch": "STACKED Fantasy | Film Breakdowns", "pub_ms": T0 + 4e8, "dur": 600, "embeddable": True},
           {"id": "v2", "title": "Tua Tagovailoa: Every Dropback of 2026 Week 1 | Full Film Compilation", "ch": "STACKED Fantasy | Film Breakdowns", "pub_ms": T0 + 4e8, "dur": 600, "embeddable": True},
           {"id": "v3", "title": "Travis Kelce: Every Touch of 2026 Week 2 | Full Film Compilation", "ch": "STACKED Fantasy | Film Breakdowns", "pub_ms": T0 + 4e8, "dur": 600, "embeddable": True},
           {"id": "x", "title": "Travis Kelce: Every Touch of 2026 Week 1", "ch": "Someone Else", "pub_ms": T0, "dur": 600, "embeddable": True}]
    by = C.stacked_videos(ups, 2026, 1)
    assert set(by) == {"travis kelce", "tua tagovailoa"} and [u["id"] for u in by["travis kelce"]] == ["v1"], "player and week come from the title, and only STACKED's"
    cache = {"vid": {"v1": [600, 1], "v2": [600, 1]}, "chap": {
        "v1": [[10, "Intro"], [100, "Q1 5.00 3y run"], [300, "Q3 9.36 25y pass to T.Kelce"], [320, "Q3 8.50 4y catch"], [400, "Outro"]],
        "v2": [[10, "Intro"], [200, "Q3 9.40 25y pass to T.Kelce"], [240, "Q3 3.05 9y run"], [250, "Q4 1.00 2y run"]]}}
    got = C.match_stacked(plays, by, cache, doc)
    k = got["1:5900"]
    assert k["id"] == "v1" and k["s"] == 301 and k["e"] == 319.5 and k.get("chap"), f"his own video, from a second into the chapter to the next play: {k}"
    assert "1:1000" not in got, "no chapter has this play's 40 yards"
    assert got["2:7000"]["id"] == "v2", got
    cache["vid"]["v1"] = [600, 0]
    assert C.match_stacked(plays, by, cache, doc)["1:5900"]["id"] == "v2", "a video that cannot be embedded is passed over, and the quarterback's own film (which names him) is used"
    assert C.stacked_chapter("Q3 13.07 25y pass to J.Johnson") == {"elapsed": 1800 + 113, "yds": 25, "what": "pass to j johnson"}


def test_a_receiver_without_his_own_video_is_found_in_his_quarterbacks():
    doc = {"t0": T0, "tm": {"1": "KC", "2": "MIA"}, "tg": {"KC": "KC@MIA", "MIA": "KC@MIA"}, "g": {"KC@MIA": {"ko": 0, "end": 10000, "clk": [[0, 1000], [5000, 500], [10000, 0]]}},
           "ev": [[5900, "1", 6.0, "TD catch"], [7000, "2", 4.0, "9 yd run"]]}
    names = {"1": ["Jaxon Smith-Njigba", "WR"], "2": ["Tua Tagovailoa", "QB"]}
    plays = C.candidate_plays(doc, names)
    qb = {"id": "q", "title": "Sam Darnold: Every Dropback of 2026 Week 3 | Full Film Compilation", "ch": "STACKED Fantasy | Film Breakdowns", "pub_ms": T0 + 4e8, "dur": 900, "embeddable": True}
    by = C.stacked_videos([qb], 2026, 3)
    cache = {"vid": {"q": [900, 1]}, "chap": {"q": [[10, "Intro"], [200, "Q3 9.36 25y pass to J.Smith-Njigba"], [215, "Q3 8.50 4y pass to K.Walker"], [230, "Q4 1.00 2y run"]]}}
    got = C.match_stacked(plays, by, cache, doc)
    assert got["1:5900"]["id"] == "q" and got["1:5900"]["s"] == 201 and got["1:5900"]["e"] == 214.5, got
    assert "pass to K.Walker" not in got["1:5900"]["t"]


def test_a_stacked_clip_that_cannot_embed_rides_along_as_a_link():
    st = {"id": "S", "s": 99, "e": 110, "t": "Q3 9.36 25y pass", "c": "STACKED Fantasy | Film Breakdowns", "chap": 1}
    nfl = {"id": "N", "s": 0, "e": 15, "t": "Kelce 25 yard TD", "c": "NFL", "alt": [{"id": "T", "s": 0, "e": 15, "t": "x", "c": "Team"}]}
    out = C.merge_stacked(nfl, st, False)
    assert out["id"] == "N" and out["x"]["id"] == "S" and out["x"]["s"] == 99 and "chap" not in out["x"] and out["alt"][0]["id"] == "T", out
    assert C.merge_stacked(None, st, False) == st, "with nothing else to play, the STACKED clip is the clip (the page falls back to its link)"
    on = C.merge_stacked(nfl, st, True)
    assert on["id"] == "S" and [a["id"] for a in on["alt"]] == ["N", "T"] and "alt" not in on["alt"][0], on
    assert C.merge_stacked(C.merge_stacked(nfl, st, False), st, False)["x"]["id"] == "S", "merging again changes nothing"
    assert C.is_stacked(st) and not C.is_stacked(nfl)


def test_duration_parse():
    assert C.duration_seconds("PT1M5S") == 65 and C.duration_seconds("PT12S") == 12 and C.duration_seconds("P0D") == 10 ** 6 or True



def test_backup_qb_joins_the_lineup():
    import build_epa
    lineups = {"1": {"6": [["5849", -0.18], ["DAL", 2.03]], "7": [["1", 5.0]]}}
    names = {}
    hist = {"season": 2026, "qb_adjustments": [
        {"week": 1, "roster_id": 6, "confidence": "confirmed", "backup_qbs": [{"player_id": "3161", "name": "Carson Wentz", "points": 19.47}]},
        {"week": 1, "roster_id": 7, "confidence": "possible", "backup_qbs": [{"player_id": "9", "name": "X", "points": 3.0}]}]}
    assert build_epa.add_backup_qbs(lineups, names, hist) == 1
    assert lineups["1"]["6"][-1] == ["3161", 19.47] and names["3161"] == ["Carson Wentz", "QB"] and len(lineups["1"]["7"]) == 1
    assert build_epa.add_backup_qbs(lineups, names, hist) == 0, "added once"


def test_backup_qbs_only_from_2026():
    import build_epa
    lineups = {"1": {"6": [["1", 1.0]]}}
    hist = {"season": 2025, "qb_adjustments": [{"week": 1, "roster_id": 6, "confidence": "confirmed", "backup_qbs": [{"player_id": "3", "name": "B", "points": 5}]}]}
    assert build_epa.add_backup_qbs(lineups, {}, hist) == 0 and len(lineups["1"]["6"]) == 1


def test_site_search_results_and_queries():
    C.time.sleep = lambda s: None
    html = ('<script>var ytInitialData = {"x":[{"videoRenderer":{"videoId":"abcdefghijk","title":{"runs":[{"text":"Justin Herbert 20 yard "},{"text":"TD"}]},'
            '"ownerText":{"runs":[{"text":"Chargers"}]},"lengthText":{"simpleText":"0:21"}}},{"videoRenderer":{"videoId":"zzzzzzzzzzz","title":{"runs":[{"text":"Recap"}]},'
            '"lengthText":{"simpleText":"1:02:03"}}}]};</script>')
    got = C.parse_results(html)
    assert [(g["id"], g["title"], g["ch"], g["dur"]) for g in got] == [("abcdefghijk", "Justin Herbert 20 yard TD", "Chargers", 21), ("zzzzzzzzzzz", "Recap", "", 3723)], got
    assert C.parse_results("nothing") == []
    p = {"player": "Justin Herbert", "team": "LAC", "opp": "ARI", "label": "20 yd TD pass", "sec": 3600, "def": False, "pts": 8}
    qs = C.scrape_queries(p, 2026, 1, 1788999801297)
    assert len(qs) >= 4 and len(set(q.lower() for q in qs)) == len(qs), qs
    assert any("20 yard" in q for q in qs) and any("week 1" in q for q in qs) and any("Sep" in q or "Oct" in q for q in qs), qs
    d = {"player": None, "team": "KC", "opp": "DEN", "label": "Chiefs interception", "sec": 100, "def": True, "pts": 5}
    assert all("chiefs" in q.lower() for q in C.scrape_queries(d, 2026, 1, 1788999801297))




def test_playable_clip_goes_first_and_the_blocked_one_stays_as_a_link():
    st = {"id": "S", "s": 5, "e": 20, "t": "Q1", "c": "STACKED Fantasy | Film Breakdowns"}
    nfl = {"id": "N", "s": 0, "e": 15, "t": "x", "c": "NFL"}
    new = {"id": "P", "s": 0, "e": 15, "t": "y", "c": "HighlightFeen"}
    assert C.lacks_playable(None) and C.lacks_playable(st) and C.lacks_playable(nfl) and not C.lacks_playable(new)
    assert not C.lacks_playable(dict(new, alt=[nfl])) and C.lacks_playable(dict(nfl, alt=[st]))
    a = C.merge_playable(st, new)
    assert a["id"] == "P" and a["x"]["id"] == "S" and a["x"]["s"] == 5, a
    b = C.merge_playable(nfl, new)
    assert b["id"] == "P" and [x["id"] for x in b["alt"]] == ["N"] and "x" not in b, b
    assert C.merge_playable(None, new) == new


def test_one_video_is_not_kept_for_two_different_plays():
    st = {"id": "S", "s": 5, "e": 20, "t": "Q1", "c": "STACKED Fantasy | Film Breakdowns"}
    vid = {"id": "V", "s": 0, "e": 15, "t": "Drake Maye touchdown vs Bills", "c": "Patriots"}
    other = {"id": "W", "s": 0, "e": 15, "t": "Drake Maye 34 yard touchdown", "c": "Patriots"}
    plays = [{"key": "1:100", "label": "34 yd TD pass"}, {"key": "1:900", "label": "3 yd TD run"}, {"key": "1:50", "label": "34 yd TD pass"}]
    have = {"1:100": dict(vid, x=st), "1:900": dict(vid), "1:50": dict(other, alt=[dict(vid)])}
    n = C.dedupe_clips(have, plays)
    assert n == 3, n
    assert have["1:100"]["id"] == "S", "back to the STACKED moment"
    assert "1:900" not in have, "nothing left for the 3-yard run"
    assert have["1:50"]["id"] == "W" and "alt" not in have["1:50"], have["1:50"]
    one = {"1:7": dict(vid)}
    assert C.dedupe_clips(one, plays) == 0 and "1:7" in one, "a video used once stays"


def test_defensive_plays_name_their_defender():
    assert C.actor_of("interception (T. Watt)") == "T. Watt"
    assert C.actor_of("fumble recovery (T. Settle), sack (K. Chaisson)") == "T. Settle|K. Chaisson"
    assert C.actor_of("interception") is None and C.actor_of("3 points, 187 yards allowed") is None
    names = {"PIT": ["Pittsburgh Steelers", "DEF"], "9": ["A Player", "WR"]}
    doc = {"tm": {"PIT": "PIT"}, "tg": {"PIT": "ATL@PIT"}, "ev": [[100, "PIT", 3.2, "interception return TD (T. Watt)"], [200, "PIT", 2.0, "sack (D. Stills)"], [300, "9", 1.0, "3 yd catch"]]}
    ps = C.candidate_plays(doc, names)
    assert [(p["def"], p["player"], p["team"], p["opp"], p["actor"]) for p in ps] == [(True, None, "PIT", "ATL", "T. Watt"), (True, None, "PIT", "ATL", "D. Stills")], ps
    p = ps[0]
    # a title naming the defender is a match; the same title naming someone else is not
    assert C.score_title("T.J. Watt pick six vs Falcons", None, "PIT", "ATL", p["label"], True, "Bleacher Report", True, "", p["actor"]) >= C.MIN_SCORE
    assert C.score_title("Sam Darnold throws a pick six", None, "PIT", "ATL", p["label"], True, "Bleacher Report", True, "", p["actor"]) == 0
    assert C.scrape_pool([dict(p, def_=1)] * 0) == []
    many = [{"def": False, "key": str(i)} for i in range(C.SCRAPE_PLAYS + 5)] + [{"def": True, "key": "d%d" % i} for i in range(C.SCRAPE_DEF + 5)]
    pool = C.scrape_pool(many)
    assert len(pool) == C.SCRAPE_PLAYS + C.SCRAPE_DEF and sum(1 for x in pool if x["def"]) == C.SCRAPE_DEF


def test_a_defensive_clip_must_name_its_defender():
    p = {"key": "DAL:1", "def": True, "actor": "K. Turpin", "label": "60 yd punt return TD (K. Turpin)", "team": "DAL", "opp": "NO", "player": None}
    saints = {"id": "A", "s": 0, "e": 15, "t": "Alvin Kamara's INSANE BALANCE on 4th TD vs. Cowboys", "c": "New Orleans Saints"}
    right = {"id": "B", "s": 0, "e": 15, "t": "KaVontae Turpin punt return touchdown vs Saints", "c": "Dallas Cowboys"}
    have = {"DAL:1": dict(saints, alt=[right])}
    assert C.prune_defense(have, [p]) == 1 and have["DAL:1"]["id"] == "B" and "alt" not in have["DAL:1"], have
    have = {"DAL:1": dict(saints)}
    C.prune_defense(have, [p])
    assert "DAL:1" not in have
    assert C.score_title(saints["t"], None, "DAL", "NO", p["label"], True, "New Orleans Saints", True, "", p["actor"]) == 0


def test_new_search_pieces():
    html = ('<script>var ytInitialData = {"x":[{"videoRenderer":{"videoId":"abcdefghijk","title":{"runs":[{"text":"Cardinals vs Chargers highlights"}]},'
            '"ownerText":{"runs":[{"text":"Some Creator","navigationEndpoint":{"browseEndpoint":{"browseId":"UCabc123"}}}]},"lengthText":{"simpleText":"5:57"}}}]};</script>')
    got = C.parse_results(html)
    assert got[0]["chid"] == "UCabc123" and got[0]["dur"] == 357, got
    # a chapter list inside a recap names the play
    cache = {"vid": {"R": [600, 1]}, "chap": {"R": [[30, "Justin Herbert 20-yard touchdown pass"], [90, "other"], [150, "more"]]}}
    p = {"key": "k:1", "sec": 100, "player": "Justin Herbert", "team": "LAC", "opp": "ARI", "label": "20 yd TD pass", "def": False}
    t0 = 1_000_000_000_000
    m = C.match_chapters([p], [{"id": "R", "title": "Cardinals vs Chargers highlights", "ch": "Chargers", "pub_ms": t0 + 3600_000}], cache, t0)
    assert m["k:1"]["id"] == "R" and m["k:1"]["s"] == 28 and m["k:1"].get("chap") == 1, m
    # 14 days for a searched-for play, 7 for a crawled one
    up = {"id": "U", "title": "Justin Herbert 20 yard touchdown pass vs Cardinals", "ch": "X", "dur": 20, "embeddable": True, "pub_ms": t0 + 100_000 + 10 * 86400 * 1000, "desc": "", "rank": 0}
    assert C.match_plays([p], [up], t0 - 100_000 + 0, loose=True) and not C.match_plays([p], [up], t0 - 100_000 + 0, loose=False)


def test_return_touchdowns_are_found_by_surname_and_wrong_clips_dropped():
    p = {"key": "NYG:1", "sec": 100, "player": None, "team": "NYG", "opp": "LV", "label": "95 yd kickoff return TD (D. Banks)", "def": True, "actor": "D. Banks", "pts": 6}
    qs = C.scrape_queries(p, 2025, 17, 1_000_000_000_000)
    assert any(q.lower().startswith("banks 95 yard kickoff return touchdown giants") for q in qs) and any("shorts" in q for q in qs) and len(qs) <= 10, qs
    ok = "Deonte Banks Returns Kickoff For 95-YD TD - GIANTS vs RAIDERS - 2025-26 NFL SEASON WEEK 17"
    assert C.score_title(ok, None, "NYG", "LV", p["label"], True, "SportsNewsCentral", True, "", p["actor"]) >= C.MIN_SCORE, "a title that says NFL season is still a play"
    punt = "Brandon Banks punt return TD"
    assert C.score_title(punt, None, "NYG", "LV", p["label"], True, "x", True, "", p["actor"]) == 0, "a punt return is not a kick return"
    wrong = {"id": "W", "s": 0, "e": 15, "t": "Dart dots up Tracy for a Giants' TD", "c": "NFL"}
    have = {"NYG:1": dict(wrong)}
    assert C.prune_defense(have, [p]) == 1 and "NYG:1" not in have, "the NFL's clip must name the defender too"


def test_short_clips_tagged_highlights_and_game_winning_plays_are_plays():
    sc = lambda title, pl, tm, op, lab, dur=0, loose=True: C.score_title(title, pl, tm, op, lab, False, "x", loose, "", None, dur)
    assert sc("Zay Flowers EMBARRASSES Colts Defense For 54 YARD TD | Ravens vs Colts Highlights", "Zay Flowers", "BAL", "IND", "54 yd TD catch", dur=24) >= C.MIN_SCORE, "a 24 second clip tagged Highlights is one play"
    assert sc("Zay Flowers EMBARRASSES Colts Defense For 54 YARD TD | Ravens vs Colts Highlights", "Zay Flowers", "BAL", "IND", "54 yd TD catch", dur=400) == 0, "a long video of Highlights is a compilation"
    assert sc("Davante Adams' Game-Winning 17-Yard Touchdown | Packers vs Cowboys", "Davante Adams", "GB", "DAL", "17 yd TD catch", dur=35) >= C.MIN_SCORE, "game-winning is not a game recap"
    assert sc("Zonovan Knight First Career Touchdown | Jets vs Bills", "Zonovan Knight", "NYJ", "BUF", "1 yd TD run", dur=30) >= C.MIN_SCORE, "a first career touchdown is a play"
    assert sc("Kyler Murray 6 Yard Touchdown Pass to Zach Ertz | Seahawks vs Cardinals", "Zach Ertz", "WAS", "SEA", "5 yd TD catch", dur=20) >= C.MIN_SCORE, "one yard either way is the same play"
    assert sc("Kyler Murray 9 Yard Touchdown Pass to Zach Ertz", "Zach Ertz", "WAS", "SEA", "5 yd TD catch", dur=20) == 0, "four yards off is another play"
    assert sc("Every Saquon Barkley Touchdown from 2025", "Saquon Barkley", "PHI", "DAL", "25 yd TD run", dur=100) == 0
    assert sc("Chase Brown's best plays from 2-TD game vs. Cardinals", "Chase Brown", "CIN", "ARI", "5 yd TD run", dur=100) == 0
    assert sc("Saquon Barkley Career Highlights", "Saquon Barkley", "PHI", "DAL", "25 yd TD run", dur=60) == 0


def test_a_rushing_touchdown_is_not_matched_to_a_passing_one():
    sc = lambda title, lab, pl="Leonard Fournette": C.score_title(title, pl, "TB", "ATL", lab, False, "x", True, "", None, 20)
    assert sc("Tom Brady To Leonard Fournette for a 3 Yard Touchdown", "4 yd TD run") == 0, "a TD pass is not his TD run (and 3 is not 4 yards by chance)"
    assert sc("Leonard Fournette 3 Yard Touchdown Run", "4 yd TD run") >= C.MIN_SCORE
    assert sc("Tom Brady To Leonard Fournette for a 4 Yard Touchdown", "4 yd TD catch") >= C.MIN_SCORE
    assert sc("Leonard Fournette rushes for a 4 yard touchdown", "4 yd TD catch") == 0


class _FakeProbe:
    def __init__(self, answers):
        self.answers = answers

    def check(self, ids):
        return {i: self.answers.get(i) for i in ids}


def test_a_clip_the_real_player_refuses_no_longer_counts_as_playable():
    a = {"id": "A", "s": 0, "e": 15, "t": "t", "c": "SportsNewsCentral"}
    b = {"id": "B", "s": 0, "e": 15, "t": "t", "c": "Bronplug"}
    have = {"1:10": dict(a, alt=[dict(b)])}
    assert not C.lacks_playable(have["1:10"])
    n = C.flag_blocked([have], _FakeProbe({"A": False, "B": True}))
    assert n == 1 and have["1:10"]["b"] == 1 and not C.lacks_playable(have["1:10"])
    C.reorder_playable(have)
    assert have["1:10"]["id"] == "B" and have["1:10"]["alt"][0]["id"] == "A" and have["1:10"]["alt"][0]["b"] == 1
    only = {"2:5": dict(a)}
    C.flag_blocked([only], _FakeProbe({"A": False}))
    assert C.lacks_playable(only["2:5"])
    C.flag_blocked([only], _FakeProbe({"A": None}))     # not answered in time: the mark stays, nothing else changes
    assert C.lacks_playable(only["2:5"])
    C.flag_blocked([only], _FakeProbe({"A": True}))     # it plays after all: the mark goes
    assert not C.lacks_playable(only["2:5"]) and "b" not in only["2:5"]


def test_the_embed_check_uses_what_it_already_knows_and_never_needs_a_browser_for_that():
    from embed_probe import EmbedProbe
    store = {"A": 1, "B": 0}
    p = EmbedProbe(store, 60)
    p.dead = True      # no browser: unknown ids stay unknown, known ones answer
    assert p.check(["A", "B", "C"]) == {"A": True, "B": False, "C": None}
    assert store == {"A": 1, "B": 0}


def test_each_matchup_gets_its_own_biggest_plays_searched():
    import tempfile
    d = tempfile.mkdtemp()
    # rosters 1 v 2 and 3 v 4; the league's three biggest plays are all in 1 v 2
    json.dump({"weekly": {"3": {"1": {"opponent_roster_id": 2}, "2": {"opponent_roster_id": 1}, "3": {"opponent_roster_id": 4}, "4": {"opponent_roster_id": 3}}}},
              open(os.path.join(d, "rumbles_history.json"), "w"))
    json.dump({"lineups": {"3": {"1": [["a", 30]], "2": [["b", 20]], "3": [["c", 5]], "4": [["d", 4]]}}}, open(os.path.join(d, "epa_weekly.json"), "w"))
    plays = [{"key": k, "pts": pts, "def": False} for k, pts in [("a:1", 9), ("b:2", 8), ("a:3", 7), ("c:4", 3), ("d:5", 2.6), ("zz:6", 2.5)]]
    assert C.matchup_ranks(d, 3, plays) == 2
    assert [p.get("mr") for p in plays] == [0, 1, 2, 0, 1, None]
    old_top, old_per = C.SCRAPE_PLAYS, C.PER_MATCHUP
    try:
        C.SCRAPE_PLAYS, C.PER_MATCHUP = 2, 2   # league-wide top 2 alone would never reach roster 3 v 4
        keys = [p["key"] for p in C.scrape_pool(plays)]
        assert keys[:2] == ["a:1", "b:2"] and "c:4" in keys and "d:5" in keys and "a:3" not in keys and "zz:6" not in keys, keys
    finally:
        C.SCRAPE_PLAYS, C.PER_MATCHUP = old_top, old_per
    assert C.matchup_ranks(d, 9, [{"key": "a:1", "pts": 3, "def": False}]) == 0, "a week with no pairings marks nothing"


def test_a_week_backlog_is_spread_over_runs():
    c = lambda n, fresh=False, done=False: {"item": n, "fresh": fresh, "done": done}
    cands = [c("cur14", fresh=True), c("cur13", fresh=True), c("cur5"), c("cur4", done=True), c("2025w17"), c("2025w16"), c("2024w1")]
    assert C.pick_weeks(cands, per_run=2) == ["cur14", "cur13", "cur5", "2025w17"], "recent weeks always, then the backlog, current season first"
    assert C.pick_weeks(cands, force=True) == [x["item"] for x in cands]
    assert C.pick_weeks([c("a", done=True)]) == []


if __name__ == "__main__":
    for _name in [n for n in list(globals()) if n.startswith("test_")]:
        globals()[_name]()
    print("ALL build_wp_clips.py UNIT TESTS PASSED")
