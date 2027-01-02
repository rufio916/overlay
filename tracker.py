"""Overlay track record + Today page data (free data only).

Every run:
  1. logs Overlay's picks before games start (NFL props that beat a 6-pick Flex break-even,
     NBA spread/total leans from the rough team model), updating them until kickoff;
  2. grades logged picks once games are final, from nflverse / sportsdataverse results;
  3. writes today.json for the Today page (best picks, games, injury news, track record,
     and recent results so saved bets can be graded in the browser).

Usage: python tracker.py [--nfl data.json] [--nba nba.json] [--history history.json] [--out today.json] [--local DIR]
"""
import warnings; warnings.filterwarnings("ignore")
import argparse, io, json, math, os, sys, urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import pandas as pd

ET, PT = ZoneInfo("America/New_York"), ZoneInfo("America/Los_Angeles")
BREAK_EVEN = 0.542  # 6-pick Flex
SHARP = ["pinnacle", "fanduel", "draftkings", "betmgm", "espnbet", "betrivers", "bovada"]
BOOKW = {"pinnacle": 3, "fanduel": 1.5, "draftkings": 1.5, "betmgm": 1, "espnbet": 1, "betrivers": 1, "bovada": .5}
NFL_COL = {"Pass Yds": "passing_yards", "Rush Yds": "rushing_yards", "Rec Yds": "receiving_yards", "Receptions": "receptions", "Pass Att": "attempts", "Rush Att": "carries"}
NFL_PICKS_PER_GAME = 3     # Overlay's NFL picks: best 3 props (54%+) in each game
BLEND = 0.20               # Overlay's model share of the chance; the rest is DraftKings. Cut from .35 on Jan 2: DraftKings alone predicted results better
MODEL_CAP = .08            # ...and the model can add at most 8 points over DraftKings before blending (it ran ~14 points too confident)
PROP_MIN_MKT = .53         # DraftKings itself must give our side at least 53% (hit rate tracked DraftKings' number, not the model's)
LATE_HOURS = 3             # no NEW prop picks within 3 hours of the start: those went 79-90, vs 212-166 for earlier picks (late line moves we hadn't caught)
PICK_MIN = .53             # a pick must still show at least 53% after calibration
MODEL_V = 2                # v2 (Nov 27): skewed count distributions, DraftKings must agree, chances calibrated on our own results
CAL = {}                   # per-sport calibration fitted from graded picks (see fit_calib)
NHL_PROPS_PER_DAY = 8
NBA_PROPS_PER_DAY = 8      # Overlay's daily NBA prop picks (biggest matchup boosts)
NBA_PROP_MIN_CHANCE = .55  # Overlay must give the side at least 55%
NBA_PROP_MIN_EDGE = .05    # ...and at least 5 points more than DraftKings does
NBA_PROP_MAX_EDGE = .20    # a bigger gap usually means the book knows something we don't (minutes, injuries), so skip it
NBA_COL = {"Points": "points", "Rebounds": "rebounds", "Assists": "assists", "3-Pointers": "three_point_field_goals_made", "Pts+Reb+Ast": "pra",
           "Pts+Reb": "pr", "Pts+Ast": "pa", "Reb+Ast": "ra", "FG Made": "field_goals_made", "Steals": "steals", "Blocks": "blocks", "Blks+Stls": "sb", "Turnovers": "turnovers"}
NBA_K = {"Points": .3, "Rebounds": .35, "Assists": .4, "3-Pointers": .6, "Pts+Reb+Ast": .25, "Pts+Reb": .27, "Pts+Ast": .28, "Reb+Ast": .32,
         "FG Made": .35, "Steals": .8, "Blocks": .8, "Blks+Stls": .6, "Turnovers": .55}
NBA_MIN = {"Points": 8, "Rebounds": 3, "Assists": 2, "3-Pointers": .9, "Pts+Reb+Ast": 14, "Pts+Reb": 10, "Pts+Ast": 10, "Reb+Ast": 5,
           "FG Made": 3, "Steals": .6, "Blocks": .5, "Blks+Stls": 1, "Turnovers": 1}
# new stats are picked and graded on their own ("trial") until they've earned a spot: they stay off Today's best bets and out of the NBA props record
NBA_TRIAL = {"Pts+Reb", "Pts+Ast", "Reb+Ast", "FG Made", "Steals", "Blocks", "Blks+Stls", "Turnovers"}
NBA_TRIAL_PER_DAY = 8


def nba_cols(df):
    z = lambda c: df[c].fillna(0) if c in df else 0
    df["pra"] = z("points") + z("rebounds") + z("assists"); df["pr"] = z("points") + z("rebounds"); df["pa"] = z("points") + z("assists")
    df["ra"] = z("rebounds") + z("assists"); df["sb"] = z("steals") + z("blocks")
    return df
NFLV = "https://github.com/nflverse/nflverse-data/releases/download"
SDV = "https://github.com/sportsdataverse/sportsdataverse-data/releases/download"


def now(): return datetime.fromisoformat(os.environ["OVERLAY_NOW"]) if os.environ.get("OVERLAY_NOW") else datetime.now(timezone.utc)  # override only for testing
def iso(t): return t.astimezone(timezone.utc).isoformat(timespec="minutes")
def norm(s): return "".join(ch for ch in str(s or "").lower().replace(" jr", "").replace(" sr", "").replace(" iii", "").replace(" ii", "") if ch.isalpha())
def imp(o): return (-o) / (-o + 100) if o < 0 else 100 / (o + 100)
def cdf(z): return 0.5 * (1 + math.erf(z / math.sqrt(2)))
def zinv(p):
    lo, hi = -8.0, 8.0
    for _ in range(60):
        m = (lo + hi) / 2
        if cdf(m) < p: lo = m
        else: hi = m
    return (lo + hi) / 2


def load_csv(url, local, name):
    if local and os.path.exists(os.path.join(local, name)):
        return pd.read_csv(os.path.join(local, name), low_memory=False)
    with urllib.request.urlopen(url, timeout=300) as r:
        return pd.read_csv(io.BytesIO(r.read()), low_memory=False)


def load_json(path, default):
    try: return json.load(open(path))
    except Exception: return default


# ---------------- NFL: same hit-chance math as the NFL page ----------------
def nfl_sd(pr):
    k = {"Receptions": .42, "Pass Yds": .24, "Pass Att": .18, "Rush Att": .3}.get(pr["stat"], .5)
    return max(math.sqrt(.5 * pr["sd"] ** 2 + .5 * (k * max(pr["proj"], 1)) ** 2), {"Receptions": 1, "Pass Att": 3, "Rush Att": 2}.get(pr["stat"], 5))


def nb_over(m, ratio, ln):
    """P(X > ln) for a count with mean m and variance m*ratio (negative binomial; Poisson when ratio ~1).
    Real stat lines are lopsided: lots of low games and the odd big one, so a bell curve overrates overs."""
    m = max(m, .01)
    if ratio <= 1.02: return pois_over(m, ln)
    r = m / (ratio - 1); q = m / (r + m); t = (1 - q) ** r; c = 0.0
    for k in range(int(math.floor(ln)) + 1):
        if k: t *= (k - 1 + r) / k * q
        c += t
    return max(0.0, 1 - c)


def fit_calib(picks):
    """Per sport, learn how our stated chances actually turned out: logit(hit) = a + b*logit(chance) + c*[More].
    Ridge pulls it toward 'trust the number' (a=0, b=1, c=0) so a small sample can't swing it far.
    v2 picks count fully; older (v1 model) picks count half."""
    out = {}
    for sp in ("nfl", "nba", "nhl"):
        rows = []
        for p in picks.values():
            if p["sport"] != sp or "stat" not in p or p.get("trial") or p.get("result") not in ("win", "loss"): continue
            c = blend(p["model"], p["mkt"]) if p.get("model") is not None and p.get("mkt") is not None and sp != "nfl" else p.get("raw", p["chance"])
            c = min(max(c, .01), .99)
            rows.append(([1.0, math.log(c / (1 - c)), 1.0 if p["side"] == "More" else 0.0], 1.0 if p["result"] == "win" else 0.0, 1.0 if p.get("v") == MODEL_V else .5))
        th, P, lam = [0.0, 1.0, 0.0], [0.0, 1.0, 0.0], [20.0, 60.0, 20.0]
        for _ in range(25):
            g = [lam[i] * (P[i] - th[i]) for i in range(3)]; H = [[lam[i] if i == j else 0.0 for j in range(3)] for i in range(3)]
            for x, y, w in rows:
                pr = 1 / (1 + math.exp(-sum(t * xi for t, xi in zip(th, x))))
                for i in range(3):
                    g[i] += w * (y - pr) * x[i]
                    for j in range(3): H[i][j] += w * pr * (1 - pr) * x[i] * x[j]
            for i in range(3):  # Gaussian elimination: H d = g
                for j in range(i + 1, 3):
                    f = H[j][i] / H[i][i]
                    for k in range(3): H[j][k] -= f * H[i][k]
                    g[j] -= f * g[i]
            d = [0.0] * 3
            for i in reversed(range(3)): d[i] = (g[i] - sum(H[i][k] * d[k] for k in range(i + 1, 3))) / H[i][i]
            th = [t + di for t, di in zip(th, d)]
        out[sp] = {"a": round(th[0], 4), "b": round(th[1], 4), "c": round(th[2], 4), "n": len(rows)}
    return out


def fit_leans(picks):
    """NBA game leans: chance of winning = logistic(a + b*gap), gap = points between our projection and the line (capped at 10).
    Ridge pulls toward a coin flip with no slope, so a small sample can't promise much. Fit separately for spreads and totals."""
    out = {}
    for typ in ("spread", "total"):
        rows = [(min(p["by"], 10.0), 1.0 if p["result"] == "win" else 0.0) for p in picks.values()
                if p["sport"] == "nba" and p.get("type") == typ and p.get("result") in ("win", "loss") and p.get("by") is not None]
        a, b, la, lb = 0.0, 0.0, 10.0, 400.0
        for _ in range(30):
            ga, gb, haa, hab, hbb = -la * a, -lb * b, la, 0.0, lb
            for x, y in rows:
                pr = 1 / (1 + math.exp(-(a + b * x))); w = pr * (1 - pr)
                ga += y - pr; gb += (y - pr) * x; haa += w; hab += w * x; hbb += w * x * x
            det = haa * hbb - hab * hab
            a += (hbb * ga - hab * gb) / det; b += (haa * gb - hab * ga) / det
        out[typ] = {"a": round(a, 4), "b": round(b, 4), "n": len(rows)}
    return out


def lean_chance(typ, by):
    k = (CAL.get("nbaLean") or {}).get(typ)
    if not k: return None
    return 1 / (1 + math.exp(-(k["a"] + k["b"] * min(by, 10.0))))


def blend(model, mkt):
    """The chance before calibration: mostly DraftKings, with Overlay's model as a capped nudge."""
    return BLEND * min(model, mkt + MODEL_CAP) + (1 - BLEND) * mkt


def cal(sport, chance, side):
    """Calibrated chance for a pick (what our track record says a stated chance really hits)."""
    k = CAL.get(sport)
    if not k or chance is None: return chance
    c = min(max(chance, .01), .99); z = k["a"] + k["b"] * math.log(c / (1 - c)) + (k["c"] if side == "More" else 0)
    return round(1 / (1 + math.exp(-z)), 4)


def pois_over(m, ln):
    c, t = 0.0, math.exp(-m)
    for i in range(int(math.floor(ln)) + 1):
        if i: t *= m / i
        c += t
    return 1 - c


def shift_over(stat, book_line, fair, line, sd):
    """Move a book's no-vig chance from its line to PrizePicks' line (same rules as the NFL page)."""
    if abs(book_line - line) < 1e-9: return fair
    if stat == "Receptions":
        lo, hi = .01, 20
        for _ in range(50):
            m = (lo + hi) / 2
            if pois_over(m, book_line) > fair: hi = m
            else: lo = m
        m = (lo + hi) / 2
        if abs(line - round(line)) < 1e-9:  # whole-number line: landing exactly on it is a push, so leave it out of both sides
            k = int(round(line)); p_eq = math.exp(-m) * m ** k / math.factorial(k)
            return pois_over(m, line) / max(1e-9, 1 - p_eq)
        return pois_over(m, line)
    s = max(sd, .65 * book_line) if book_line < 30 and stat.endswith("Yds") else sd
    return 1 - cdf((line - (book_line + s * zinv(fair))) / s)


def nfl_lines_index(lines):
    idx = {}
    for l in lines:
        idx.setdefault((norm(l["player"]), l["market"]), []).append(l)
    return idx


def nfl_price(p, pr, idx):
    ls = idx.get((norm(p["name"]), pr["market"]))
    if not ls: return None
    pp = next((l for l in ls if l["book"] == "prizepicks" and l["side"] == "Over"), None)
    if not pp: return None
    line = pp["line"]; sd = nfl_sd(pr); lim = max(3, .12 * line); wsum = psum = 0; n = 0
    for b in SHARP:
        by = {}
        for l in ls:
            if l["book"] == b: by.setdefault(l["line"], {})[l["side"]] = l["price"]
        two = [(ln, o) for ln, o in by.items() if "Over" in o and "Under" in o]
        if not two: continue
        ln, o = min(two, key=lambda x: abs(x[0] - line))
        if abs(ln - line) > lim: continue
        a, c = imp(o["Over"]), imp(o["Under"]); fair = a / (a + c)
        over = shift_over(pr["stat"], ln, fair, line, sd)
        w = BOOKW.get(b, 1); wsum += w; psum += w * over; n += 1
    if not wsum: return {"line": line, "fair": None, "n": 0}
    return {"line": line, "fair": psum / wsum, "n": n}


from nfl_analysis import rain_sev


def wx_shift(g, stat):
    """Shade the over chance for bad kickoff weather (mirrors wxShift on the NFL page)."""
    w = g.get("wx") or {}
    if not w or g.get("roof") in ("dome", "closed"): return 0.0
    s = min(1.0, max(0, (w.get("wind", 0) - 12) / 12) + max(0, (w.get("gust", 0) - 28) / 40) + (.4 if w.get("snow") else 0) + rain_sev(w))
    return -.04 * s if stat in ("Pass Yds", "Rec Yds", "Receptions") else .02 * s if stat in ("Rush Yds", "Rush Att") else 0.0


POIS_STATS = {"3-Pointers", "Steals", "Blocks", "Blks+Stls", "Turnovers", "Goals", "Assists", "Points", "Shots on Goal", "Blocked Shots", "Saves", "Power Play Points"}


def update_closing(picks, nba, nhl, nba_games, t_now):
    """Line movement: on every refresh before a game starts, record where DraftKings' line is now ("cl") against where it was
    when Overlay first made the pick ("open"). For props, clv = DraftKings' no-fee chance for our side at OUR line now, minus what
    it was when we picked (positive = the market moved toward us). For NBA game leans, clv is in points."""
    started = lambda p: datetime.fromisoformat((p.get("kickoff") or "1970-01-01T00:00Z").replace("Z", "+00:00")) <= t_now
    cur = {}
    for sp, d in (("nba", nba), ("nhl", nhl)):
        for pl in d.get("players", []):
            for pr in pl.get("props", []):
                if pr.get("line") is not None and pr.get("pOver") is not None: cur[(sp, str(pl["id"]), str(pl.get("game")), pr["stat"])] = pr
    for k, p in picks.items():
        if p.get("result") is not None or not p.get("open") or started(p): continue
        op = p["open"]
        if p.get("type") == "prop" and op.get("mkt") is not None:
            pr = cur.get((p["sport"], str(p.get("id")), str(p["game"]), p["stat"]))
            if not pr: continue
            nba_lowc = p["sport"] == "nba" and p["stat"] in POIS_STATS and p["stat"] not in ("Points", "Assists")
            if p["sport"] == "nhl" or nba_lowc:  # low counts: shift with a Poisson, like Receptions
                ov = shift_over("Receptions", pr["line"], pr["pOver"], op["line"], 1)
            else:
                sd = max(1.0, math.sqrt(.5 * (pr.get("sd") or 1) ** 2 + .5 * (NBA_K.get(p["stat"], .35) * max(pr.get("proj") or 1, 1)) ** 2))
                ov = shift_over(p["stat"], pr["line"], pr["pOver"], op["line"], sd)
            side = ov if p["side"] == "More" else 1 - ov
            p["cl"] = {"line": pr["line"], "odds": pr.get("overOdds") if p["side"] == "More" else pr.get("underOdds"), "p": round(side, 4),
                       "clv": round(side - op["mkt"], 4), "at": iso(t_now)}
        elif p["sport"] == "nba" and p.get("type") in ("spread", "total"):
            g = next((x for x in nba_games if str(x["id"]) == str(p["game"])), None); o = (g or {}).get("odds") or {}
            if p["type"] == "spread" and o.get("spreadH") is not None:
                now = o["spreadH"] if p.get("side") == "H" else -o["spreadH"]
                p["cl"] = {"line": now, "clv": round(op["line"] - now, 1), "at": iso(t_now)}  # took +4.5, closes +3.5 -> got 1 point more: +1
            elif p["type"] == "total" and o.get("total") is not None:
                now = o["total"]
                p["cl"] = {"line": now, "clv": round((now - op["line"]) if p["side"] == "Over" else (op["line"] - now), 1), "at": iso(t_now)}


def open_of(p):
    """For picks logged before Dec 28: their first snapshot becomes the opening line."""
    f = (p or {}).get("first")
    return {"line": f["line"], "odds": f.get("odds"), "mkt": f.get("chance"), "at": f.get("at")} if f and f.get("line") is not None and f.get("chance") is not None else None


def recent_days(picks, t_now, n=3):
    """Record of the last few days of tracked picks (by game date, Pacific), with every pick listed, for the Today summary tile.
    Same picks the Today list showed: no trial stats, no price-skipped leans, no paused college/price-edge bets."""
    today = t_now.astimezone(PT).strftime("%Y-%m-%d")
    def day(p):
        try: return datetime.fromisoformat((p.get("kickoff") or "").replace("Z", "+00:00")).astimezone(PT).strftime("%Y-%m-%d")
        except Exception: return ""
    sg = lambda v: "PK" if v == 0 else (f"+{v:g}" if v > 0 else f"{v:g}")
    days = {}
    for k, p in picks.items():
        d = day(p)
        if not d or d >= today or p["sport"] in ("cfb", "cbb", "nflev") or p.get("trial") or p.get("pass") or p.get("result") == "void": continue
        if p["sport"] == "nfl" and d >= "2027-01-02": continue  # NFL props left Today's list on Jan 2
        days.setdefault(d, []).append((k, p))
    out = []
    for d in sorted(days, reverse=True)[:n]:
        rec = {"date": d, "props": [0, 0], "games": [0, 0], "pending": 0, "picks": [], "lines": [0, 0, 0]}  # moved our way / against / tracked
        for k, p in sorted(days[d], key=lambda kp: (kp[1].get("kickoff") or "", kp[0])):
            prop = "stat" in p; r = p.get("result")
            if r in ("win", "loss"): rec["props" if prop else "games"][0 if r == "win" else 1] += 1
            else: rec["pending"] += 1
            sp = {"nflgame": "NFL", "nfl": "NFL"}.get(p["sport"], p["sport"].upper())
            if prop: lab = f'{p.get("name")} {p.get("side")} {p.get("line"):g} {p.get("stat")}'
            elif p.get("type") == "spread": lab = f'{p.get("team")} {sg(p.get("line"))}'
            else: lab = f'{p.get("side")} {p.get("line"):g} · {p.get("away")} @ {p.get("home")}'
            mv = moved(p) if p.get("cl") else None
            if mv is not None: rec["lines"][2] += 1; rec["lines"][0] += mv == 1; rec["lines"][1] += mv == -1
            rec["picks"].append({"sp": sp, "kind": "prop" if prop else "game", "label": lab, "result": r, "mv": mv,
                                 "got": (f'had {p["actual"]:g}' if prop and p.get("actual") is not None else p.get("final") or "")})
        out.append(rec)
    return out


def yday_summary(picks, t_now):
    """Most recent finished day (kept for older pages); see recent_days."""
    r = recent_days(picks, t_now, 1)
    return {k: r[0][k] for k in ("date", "props", "games")} if r else {"date": "", "props": [0, 0], "games": [0, 0]}


def nfl_game_bets(picks, nfl, t_now):
    """This week's NFL game bets for the Today page: each game with its bets and the full breakdown."""
    wk = nfl.get("week"); out = []
    for g in nfl.get("pickem", []):
        if g.get("week") != wk or not g.get("an"): continue
        bets = [{x: p.get(x) for x in ("type", "side", "team", "line", "chance", "conf", "result", "final", "units")}
                for p in picks.values() if p["sport"] == "nflgame" and p["game"] == g["id"]]
        if not bets: continue
        out.append({"id": g["id"], "away": g["away"], "home": g["home"], "kickoff": iso(nfl_kickoff(g)), "spread": g.get("spread"), "total": g.get("total"),
                    "bets": sorted(bets, key=lambda b: b["type"]), "R": g["an"]["R"], "edge": g["an"]["edge"], "tedge": g["an"]["tedge"]})
    return sorted(out, key=lambda x: x["kickoff"])


def nfl_kickoff(g):
    return datetime.strptime(f"{g['day']} {g['time']}", "%Y-%m-%d %H:%M").replace(tzinfo=ET)


# ---------------- NBA: same rough team model as the NBA page ----------------
def nba_model(g, nba):
    H, A = nba["teams"].get(g["home"]), nba["teams"].get(g["away"])
    if not H or not A or H.get("ortg") is None or A.get("ortg") is None: return None
    pace = (H["pace"] + A["pace"]) / 2; hca = 2.4
    pH = (H["ortg"] + A["drtg"]) / 2 * pace / 100 + hca / 2; pA = (A["ortg"] + H["drtg"]) / 2 * pace / 100 - hca / 2
    if g.get("restH") == 0: pH -= 1.2
    if g.get("restA") == 0: pA -= 1.2
    outH, outA = injury_hit(g["home"], nba), injury_hit(g["away"], nba)
    pH -= outH; pA -= outA
    return {"ptsH": pH, "ptsA": pA, "margin": pH - pA, "total": pH + pA, "pace": pace, "outH": round(outH, 1), "outA": round(outA, 1)}


def injury_hit(team, nba):
    """Points a team loses to players ruled Out who play 24+ minutes: 12% of their scoring, at most 3 each.
    (Rolled back Jan 2 from the fuller Dec 18 version: spread leans went 47-28 before it and 21-27 after, since
    the lines already move for injuries and a bigger penalty mostly made fake gaps.)"""
    hit = 0.0
    for x in nba["injuries"].get(team, []):
        if x.get("status") == "Out" and (x.get("min") or 0) >= 24: hit += min(3, (x.get("pts") or 0) * .12)
    return hit


def nba_win(g):
    o = g.get("odds") or {}
    if o.get("mlH") is not None and o.get("mlA") is not None:
        a, h = imp(o["mlA"]), imp(o["mlH"]); return h / (a + h)
    if o.get("spreadH") is not None: return cdf(-o["spreadH"] / 12)
    return None


def form_shift(team, nba):
    """Test only: how much better (+) or worse the team's last 5 point margins are than its season net rating, per game."""
    t = nba["teams"].get(team) or {}; L = t.get("last") or []
    if len(L) < 4 or t.get("net") is None: return 0.0
    return sum(x["pts"] - x["oppPts"] for x in L) / len(L) - t["net"] * (t.get("pace") or 100) / 100


def nba_leans(g, nba):
    """A lean when our projection is 3+ points off the spread or 5+ off the total. Each gets a chance from the leans' track record
    and the price DraftKings actually charges; it's marked 'pass' when that price needs more than the chance (bad price)."""
    o = g.get("odds"); m = nba_model(g, nba)
    if not o or not m or o.get("spreadH") is None: return []
    out = []; mkt = -o["spreadH"]; diff = m["margin"] - mkt
    fs = .25 * (form_shift(g["home"], nba) - form_shift(g["away"], nba))  # recent form, logged for testing, not used to pick
    def priced(l, odds):
        ch = lean_chance(l["type"], l["by"]); be = imp(odds) if odds is not None else 110 / 210
        l.update({"odds": odds if odds is not None else -110, "be": round(be, 4)})
        if ch is not None: l.update({"chance": round(ch, 4), "pass": ch < be + .01})
        return l
    if abs(diff) >= 3:
        side = "H" if diff > 0 else "A"; line = o["spreadH"] if side == "H" else -o["spreadH"]
        out.append(priced({"type": "spread", "side": side, "team": g["home"] if side == "H" else g["away"], "line": line, "by": round(abs(diff), 1),
                           "formBy": round(abs(diff) + (fs if side == "H" else -fs), 1)}, o.get("spreadHOdds" if side == "H" else "spreadAOdds")))
    if o.get("total") is not None and abs(m["total"] - o["total"]) >= 5:
        side = "Over" if m["total"] > o["total"] else "Under"
        out.append(priced({"type": "total", "side": side, "line": o["total"], "by": round(abs(m["total"] - o["total"]), 1)}, o.get("overOdds" if side == "Over" else "underOdds")))
    return out


def nba_rank(nba):
    """NBA props ranked by how much the matchup and pace lift the projection above his usual."""
    MIN = NBA_MIN
    nba_props = []
    for p in nba.get("players", []):
        if p.get("status") in ("Out", "Doubtful"): continue
        for pr in p["props"]:
            base = pr.get("base") or pr.get("avg") or pr.get("prior")
            if not base or base < MIN.get(pr["stat"], 0): continue
            d = (nba.get("dvp", {}).get(p["opp"], {}) or {}).get(f"{p['pos']}|{pr['stat']}")
            k = NBA_K.get(pr["stat"], .35)
            sd = max(math.sqrt(.5 * pr["sd"] ** 2 + .5 * (k * max(pr["proj"], 1)) ** 2), 1)
            nba_props.append({"name": p["name"], "team": p["team"], "opp": p["opp"], "home": p["home"], "pos": p["pos"], "stat": pr["stat"], "proj": pr["proj"], "base": base,
                              "lift": round((pr["proj"] - base) / sd, 3), "rank": d["rank"] if d else None, "game": p["game"], "img": p.get("img", ""), "id": p["id"]})
    return sorted(nba_props, key=lambda x: -x["lift"])


def moved(p):
    """+1 if the market moved toward our pick between logging and the start, -1 if away, 0 if no change."""
    c = p.get("cl")
    if c and c.get("clv") is not None:  # tracked closing line (since Dec 28): props by 1+ point of chance, leans by any points
        v = c["clv"]; tol = .01 if p.get("type") == "prop" else 0
        return 1 if v > tol else -1 if v < -tol else 0
    f = p.get("first") or {}
    if f.get("line") is None or p.get("line") is None: return None
    dl = p["line"] - f["line"]
    if dl: return 1 if (dl < 0) == (p["side"] == "More") else -1
    c0, c1 = f.get("chance"), p.get("mkt", p.get("chance"))
    if c0 is None or c1 is None or abs(c1 - c0) < .01: return 0
    return 1 if c1 > c0 else -1


def clv(L):
    m = [moved(p) for p in L if p.get("result") is not None]; m = [x for x in m if x is not None]
    pc = [p["cl"]["clv"] for p in L if p.get("result") is not None and p.get("type") == "prop" and (p.get("cl") or {}).get("clv") is not None]
    return {"n": len(m), "toward": sum(x == 1 for x in m), "away": sum(x == -1 for x in m), "same": sum(x == 0 for x in m),
            "tracked": len(pc), "avg": round(sum(pc) / len(pc), 4) if pc else None}


# ---------------- "Ready check": is a market good enough to build an app around? ----------------
READY_CLV_N, READY_CAL_N, READY_WIN_N = 200, 100, 300


def ready_row(label, L, breakeven):
    """Three tests: line movement (earliest), calibration, results. Each is pass / fail / not yet (with progress)."""
    g = [p for p in L if p.get("result") in ("win", "loss")]
    out = {"label": label, "n": len(g)}
    # 1. line movement: did the market move toward our side before the start?
    if breakeven is None:
        m = [1 if p["closeFair"] > p["fair"] + .005 else -1 if p["closeFair"] < p["fair"] - .005 else 0 for p in g if p.get("closeFair") is not None]
    else:
        m = [x for x in (moved(p) for p in g) if x is not None]
    moving = [x for x in m if x]
    share = sum(x == 1 for x in moving) / len(moving) if moving else None
    out["clv"] = {"n": len(m), "need": READY_CLV_N, "share": round(share, 3) if share is not None else None,
                  "status": "not yet" if len(m) < READY_CLV_N else ("pass" if share is not None and share >= .55 else "fail")}
    # 2. calibration: do 60% picks hit about 60%?
    c = [p for p in g if p.get("chance") is not None] if breakeven is not None else [p for p in g if p.get("fair") is not None]
    if c:
        exp = sum((p["chance"] if breakeven is not None else p["fair"]) for p in c) / len(c)
        act = sum(p["result"] == "win" for p in c) / len(c)
        gap = act - exp
    else: exp = act = gap = None
    out["cal"] = {"n": len(c), "need": READY_CAL_N, "expected": round(exp, 3) if exp is not None else None, "actual": round(act, 3) if act is not None else None,
                  "status": "not yet" if len(c) < READY_CAL_N else ("pass" if abs(gap) <= .04 else "fail")}
    # 3. results: above break-even (props) or making money (sportsbook edges)
    if breakeven is None:
        units = sum(p.get("units", 0) for p in L if p.get("result") in ("win", "loss", "push"))
        out["win"] = {"n": len(g), "need": READY_WIN_N, "value": round(units, 2), "kind": "units",
                      "status": "not yet" if len(g) < READY_WIN_N else ("pass" if units > 0 else "fail")}
    else:
        pct = sum(p["result"] == "win" for p in g) / len(g) if g else None
        out["win"] = {"n": len(g), "need": READY_WIN_N, "value": round(pct, 3) if pct is not None else None, "kind": "pct", "breakeven": breakeven,
                      "status": "not yet" if len(g) < READY_WIN_N else ("pass" if pct >= breakeven else "fail")}
    passed = sum(out[k]["status"] == "pass" for k in ("clv", "cal", "win"))
    out["verdict"] = "ready" if passed == 3 else "promising" if passed >= 1 and not any(out[k]["status"] == "fail" for k in ("clv", "cal", "win")) else "not yet"
    return out


def nba_picks(nba):
    """Overlay's NBA prop picks: where its projection disagrees most with the DraftKings line.
    chance = Overlay's estimate for the side it picks; mkt = DraftKings' no-vig chance for that side."""
    K = NBA_K
    out = []
    for p in nba.get("players", []):
        if p.get("status") in ("Out", "Doubtful"): continue
        for pr in p["props"]:
            if pr.get("line") is None or pr.get("pOver") is None: continue
            sd = max(math.sqrt(.5 * pr["sd"] ** 2 + .5 * (K.get(pr["stat"], .35) * max(pr["proj"], 1)) ** 2), .8 if pr["stat"] in ("3-Pointers", "Steals", "Blocks", "Blks+Stls", "Turnovers") else 1)
            ours = nb_over(pr["proj"], max(1.0, sd * sd / max(pr["proj"], .5)), pr["line"])  # lopsided count, not a bell curve
            side = "More" if ours >= pr["pOver"] else "Less"
            ch, mk = (ours, pr["pOver"]) if side == "More" else (1 - ours, 1 - pr["pOver"])
            odds = pr["overOdds"] if side == "More" else pr["underOdds"]
            if ch < NBA_PROP_MIN_CHANCE or not NBA_PROP_MIN_EDGE <= ch - mk <= NBA_PROP_MAX_EDGE or odds < -160 or mk < .5: continue  # DraftKings must lean our way too
            if mk < PROP_MIN_MKT or cal("nba", blend(ch, mk), side) < PICK_MIN: continue
            out.append({"name": p["name"], "id": p["id"], "team": p["team"], "opp": p["opp"], "game": p["game"], "stat": pr["stat"], "line": pr["line"],
                        "side": side, "odds": odds, "proj": pr["proj"], "raw": round(blend(ch, mk), 4), "chance": cal("nba", blend(ch, mk), side), "model": round(ch, 4), "mkt": round(mk, 4), "edge": round(ch - mk, 4), "img": p.get("img", "")})
    return sorted(out, key=lambda x: -x["mkt"])  # strongest DraftKings lean first (bigger model gaps didn't win more)


def nhl_picks(nhl):
    """Overlay's NHL prop picks: Overlay's Poisson chance vs DraftKings' no-vig chance, same filters as NBA."""
    out = []
    for p in nhl.get("players", []):
        for pr in p["props"]:
            if pr.get("line") is None or pr.get("ours") is None: continue
            side = "More" if pr["ours"] >= pr["pOver"] else "Less"
            ch, mk = (pr["ours"], pr["pOver"]) if side == "More" else (1 - pr["ours"], 1 - pr["pOver"])
            odds = pr["overOdds"] if side == "More" else pr["underOdds"]
            if ch < NBA_PROP_MIN_CHANCE or not NBA_PROP_MIN_EDGE <= ch - mk <= NBA_PROP_MAX_EDGE or odds < -160 or mk < .5: continue  # DraftKings must lean our way too
            if mk < PROP_MIN_MKT or cal("nhl", blend(ch, mk), side) < PICK_MIN: continue
            out.append({"name": p["name"], "id": p["id"], "team": p["team"], "opp": p["opp"], "game": p["game"], "stat": pr["stat"], "line": pr["line"],
                        "side": side, "odds": odds, "proj": pr["proj"], "raw": round(blend(ch, mk), 4), "chance": cal("nhl", blend(ch, mk), side), "model": round(ch, 4), "mkt": round(mk, 4), "edge": round(ch - mk, 4)})
    return sorted(out, key=lambda x: -x["mkt"])  # strongest DraftKings lean first (bigger model gaps didn't win more)


def run(a):
    nfl = load_json(a.nfl, {}); nba = load_json(a.nba, {}); cfb = load_json(a.cfb, {}); nhl = load_json(a.nhl, {}); cbb = load_json(a.cbb, {})
    hist = load_json(a.history, {"picks": {}, "injurySnap": {}, "injuryNews": []})
    picks = hist["picks"]; t_now = now()
    CAL.clear(); CAL.update(fit_calib(picks)); CAL["nbaLean"] = fit_leans(picks); hist["calib"] = CAL
    print("calibration:", CAL)

    # picks logged before chances were blended: switch them to the blended number (model kept separately)
    for p in picks.values():
        if p["sport"] in ("nba", "nhl") and p.get("type") == "prop" and p.get("result") is None and "model" not in p and p.get("mkt") is not None:
            p["model"] = p["chance"]; p["chance"] = round(BLEND * p["model"] + (1 - BLEND) * p["mkt"], 4)

    # remember where each pending pick started, so we can tell later whether the line moved our way
    def snap(p): return {"line": p.get("line"), "chance": p.get("mkt", p.get("chance")), "odds": p.get("odds"), "at": p.get("logged")}
    firsts = {k: (p.get("first") or snap(p)) for k, p in picks.items() if p.get("result") is None}

    # ---------- 1. log picks (update until kickoff, then freeze) ----------
    nfl_games = {g["id"]: g for g in nfl.get("games", [])}
    idx = nfl_lines_index(nfl.get("lines", []))
    nfl_rows = []
    fetched = (nfl.get("odds") or {}).get("fetched")
    for p in nfl.get("players", []):
        g = nfl_games.get(p["game"])
        if not g: continue
        ko = nfl_kickoff(g)
        for pr in p["props"]:
            pc = nfl_price(p, pr, idx) if idx else None
            row = {"sport": "nfl", "name": p["name"], "team": p["team"], "opp": p["opp"], "pos": p["pos"], "stat": pr["stat"], "proj": pr["proj"],
                   "avg": pr["avg"], "game": g["id"], "week": nfl.get("week"), "kickoff": iso(ko), "img": p.get("img", ""), "status": p.get("status", ""),
                   "log": [[(x.get("o") or "").split(" ")[-1], x.get("v")] for x in (pr.get("log") or [])[-10:]]}
            if pc and pc["fair"] is not None and pc["n"] >= 2:
                fair = min(.99, max(.01, pc["fair"] + wx_shift(g, pr["stat"])))
                side = "More" if fair >= .5 else "Less"; ch = max(fair, 1 - fair)
                row.update({"line": pc["line"], "side": side, "raw": round(ch, 4), "chance": cal("nfl", ch, side), "books": pc["n"]})
                if row["chance"] >= PICK_MIN and ko > t_now and fetched and p.get("status") not in ("Out", "Doubtful"):
                    k = f"nfl|{nfl['week']}|{norm(p['name'])}|{pr['stat']}"
                    late = ko - t_now < timedelta(hours=LATE_HOURS)
                    if (k not in picks and not late) or k in picks and picks[k].get("result") is None and datetime.fromisoformat(picks[k]["kickoff"]) > t_now:
                        picks[k] = {**{x: row[x] for x in ("sport", "name", "team", "opp", "stat", "line", "side", "raw", "chance", "game", "week", "kickoff")}, "v": MODEL_V, "logged": iso(t_now), "result": None}
            nfl_rows.append(row)
    for g in nfl.get("games", []):
        ko = nfl_kickoff(g)
        if ko <= t_now: continue
        now_fair = {(r["market"], r["side"], r.get("point")): r for r in g.get("best", [])}
        for r in g.get("ev", []):
            k = f"nflev|{g['id']}|{r['market']}|{r['side']}|{r.get('point')}"
            if k not in picks:
                picks[k] = {"sport": "nflev", "game": g["id"], "away": g["away"], "home": g["home"], "week": nfl.get("week"), **{x: r[x] for x in ("market", "side", "point", "book", "price", "fair", "ev", "src")},
                            "kickoff": iso(ko), "logged": iso(t_now), "result": None}
        for k, pk in picks.items():
            if pk["sport"] == "nflev" and pk["game"] == g["id"] and pk.get("result") is None:
                r = now_fair.get((pk["market"], pk["side"], pk.get("point")))
                if r: pk["closeFair"] = r["fair"]
    nba_games = nba.get("games", [])
    for g in nba_games:
        start = datetime.fromisoformat(g["start"].replace("Z", "+00:00"))
        if start <= t_now or g.get("state") != "pre": continue
        now_l = nba_leans(g, nba)
        if g.get("odds"):  # a lean the current model no longer makes is dropped before tip-off (like the NFL game bets)
            for typ in ("spread", "total"):
                k = f"nba|{g['id']}|{typ}"
                if k in picks and picks[k].get("result") is None and typ not in {l["type"] for l in now_l}: del picks[k]
        for l in now_l:
            k = f"nba|{g['id']}|{l['type']}"
            op = (picks.get(k) or {}).get("open") or {"line": l["line"], "odds": l.get("odds"), "at": iso(t_now)}
            picks[k] = {"open": op, "cl": (picks.get(k) or {}).get("cl"), "sport": "nba", "game": g["id"], "away": g["away"], "home": g["home"], **l, "kickoff": g["start"], "logged": iso(t_now), "result": None}

    # NFL game bets (spread/total) from the full game analysis: Strong and Lean only, updated until kickoff,
    # dropped if they fall to a toss-up before kickoff, graded at -110 from the final score
    for g in nfl.get("pickem", []):
        an = g.get("an")
        if not an or g.get("scoreA") is not None or g.get("week") != nfl.get("week"): continue  # this week's games only
        ko = nfl_kickoff(g)
        if ko <= t_now: continue
        for typ in ("spread", "total"):
            k = f"nflgame|{g['id']}|{typ}"
            if an.get("skip"):  # late season: a team has clinched and may rest starters
                if k in picks and picks[k].get("result") is None: del picks[k]
                continue
            if typ == "spread" and g.get("spread") is not None and an["conf"] != "Toss-up":
                s = an["pickATS"]; line = -g["spread"] if s == "H" else g["spread"]
                bet = {"type": "spread", "side": s, "team": g["home"] if s == "H" else g["away"], "line": line, "chance": an["cover"] if s == "H" else round(1 - an["cover"], 4), "conf": an["conf"]}
            elif typ == "total" and g.get("total") is not None and an["tconf"] != "Toss-up":
                s = an["pickTot"]; bet = {"type": "total", "side": s, "line": g["total"], "chance": an["over"] if s == "Over" else round(1 - an["over"], 4), "conf": an["tconf"]}
            else:
                if k in picks and picks[k].get("result") is None: del picks[k]
                continue
            why = sorted([x for c in an["R"].values() for x in c if x.get("pts", 0) >= .1], key=lambda x: -x["pts"])
            picks[k] = {**picks.get(k, {}), "sport": "nflgame", "game": g["id"], "week": g["week"], "away": g["away"], "home": g["home"], **bet,
                        "edge": an["edge"] if typ == "spread" else an["tedge"], "why": [x["txt"] for x in why[:3]], "kickoff": iso(ko),
                        "logged": picks.get(k, {}).get("logged", iso(t_now)), "result": None}
    for k, pk in picks.items():  # grade from nflverse's final scores (in data.json's pick'em list)
        if pk["sport"] != "nflgame" or pk.get("result") is not None: continue
        g = next((x for x in nfl.get("pickem", []) if x["id"] == pk["game"]), None)
        if not g or g.get("scoreA") is None or g.get("scoreH") is None: continue
        h, aw = g["scoreH"], g["scoreA"]; pk["final"] = f"{pk['away']} {aw} · {pk['home']} {h}"
        x = ((h - aw) if pk["side"] == "H" else (aw - h)) + pk["line"] if pk["type"] == "spread" else (h + aw - pk["line"]) * (1 if pk["side"] == "Over" else -1)
        pk["result"] = "push" if x == 0 else "win" if x > 0 else "loss"
        pk["units"] = .909 if pk["result"] == "win" else -1.0 if pk["result"] == "loss" else 0.0

    # college football leans (spread/total), updated until kickoff
    for g in cfb.get("games", []):
        if g.get("state") != "pre" or datetime.fromisoformat(g["start"].replace("Z", "+00:00")) <= t_now: continue
        for l in g.get("leans", []):
            k = f"cfb|{g['id']}|{l['type']}"
            picks[k] = {"sport": "cfb", "game": g["id"], "away": g["away"]["abbr"], "home": g["home"]["abbr"], **l, "kickoff": g["start"], "logged": iso(t_now), "result": None}
    for k in [k for k, p in picks.items() if p["sport"] == "cfb" and p.get("result") is None]:
        g = next((x for x in cfb.get("games", []) if x["id"] == picks[k]["game"]), None)
        if g and g.get("state") == "pre" and not any(f"cfb|{g['id']}|{l['type']}" == k for l in g.get("leans", [])): del picks[k]  # lean went away before kickoff

    for g in cbb.get("games", []):
        if g.get("state") != "pre" or datetime.fromisoformat(g["start"].replace("Z", "+00:00")) <= t_now: continue
        for l in g.get("leans", []):
            picks[f"cbb|{g['id']}|{l['type']}"] = {"sport": "cbb", "game": g["id"], "away": g["away"]["abbr"], "home": g["home"]["abbr"], **l, "kickoff": g["start"], "logged": iso(t_now), "result": None}
        for l_type in ("spread", "total"):
            k = f"cbb|{g['id']}|{l_type}"
            if k in picks and picks[k].get("result") is None and not any(l["type"] == l_type for l in g.get("leans", [])): del picks[k]
    nhl_g = {str(g["id"]): g for g in nhl.get("games", [])}
    for r in nhl_picks(nhl):
        g = nhl_g.get(str(r["game"]))
        if not g or g.get("state") != "pre" or datetime.fromisoformat(g["start"].replace("Z", "+00:00")) <= t_now: continue
        day = g["day"]; k = f"nhl|prop|{g['id']}|{r['id']}|{r['stat']}"
        if k in picks and picks[k].get("result") is not None: continue
        if k not in picks:
            if datetime.fromisoformat(g["start"].replace("Z", "+00:00")) - t_now < timedelta(hours=LATE_HOURS): continue  # no new late picks
            if sum(p["sport"] == "nhl" and p.get("day") == day for p in picks.values()) >= NHL_PROPS_PER_DAY: continue
            if any(p["sport"] == "nhl" and p.get("id") == r["id"] and str(p["game"]) == str(g["id"]) for p in picks.values()): continue
        op = (picks.get(k) or {}).get("open") or open_of(picks.get(k)) or {"line": r["line"], "odds": r["odds"], "mkt": r["mkt"], "at": iso(t_now)}
        picks[k] = {"open": op, "cl": (picks.get(k) or {}).get("cl"), "sport": "nhl", "type": "prop", "game": g["id"], "day": day, "away": g["away"], "home": g["home"], **{x: r[x] for x in ("name", "id", "team", "opp", "stat", "line", "side", "odds", "proj", "raw", "chance", "model", "mkt")}, "v": MODEL_V,
                    "kickoff": g["start"], "logged": iso(t_now), "result": None}

    starts = {str(g["id"]): g for g in nba_games}
    for r in nba_picks(nba):
        g = starts.get(str(r["game"]))
        if not g or g.get("state") != "pre" or datetime.fromisoformat(g["start"].replace("Z", "+00:00")) <= t_now: continue
        day = g["day"]; k = f"nba|prop|{g['id']}|{r['id']}|{r['stat']}"
        if k in picks and picks[k].get("result") is not None: continue
        trial = r["stat"] in NBA_TRIAL
        if k not in picks:
            if datetime.fromisoformat(g["start"].replace("Z", "+00:00")) - t_now < timedelta(hours=LATE_HOURS): continue  # no new late picks
            same = lambda p: p["sport"] == "nba" and p.get("type") == "prop" and bool(p.get("trial")) == trial
            if sum(same(p) and p.get("day") == day for p in picks.values()) >= (NBA_TRIAL_PER_DAY if trial else NBA_PROPS_PER_DAY): continue
            if any(same(p) and p.get("id") == r["id"] and str(p["game"]) == str(g["id"]) for p in picks.values()): continue  # one stat per player
        op = (picks.get(k) or {}).get("open") or open_of(picks.get(k)) or {"line": r["line"], "odds": r["odds"], "mkt": r["mkt"], "at": iso(t_now)}
        picks[k] = {"open": op, "cl": (picks.get(k) or {}).get("cl"), "sport": "nba", "type": "prop", "game": g["id"], "day": day, "away": g["away"], "home": g["home"], "name": r["name"], "id": r["id"],
                    "team": r["team"], "opp": r["opp"], "stat": r["stat"], "line": r["line"], "side": r["side"], "odds": r["odds"], "proj": r["proj"],
                    "raw": r["raw"], "chance": r["chance"], "v": MODEL_V, "model": r["model"], "mkt": r["mkt"], "kickoff": g["start"], "logged": iso(t_now), "result": None, **({"trial": True} if trial else {})}

    # pending props logged under the older rules that DraftKings doesn't back by 53%+ are dropped before they start
    for k in [k for k, p in picks.items() if p["sport"] in ("nba", "nhl") and p.get("type") == "prop" and p.get("result") is None and not p.get("trial")
              and (p.get("mkt") or 0) < PROP_MIN_MKT and datetime.fromisoformat(p["kickoff"].replace("Z", "+00:00")) > t_now]:
        del picks[k]
    update_closing(picks, nba, nhl, nba_games, t_now)

    for k, p in picks.items():
        if p.get("result") is None and "line" in p and p["sport"] in ("nfl", "nba", "nhl"):
            p["first"] = firsts.get(k) or snap(p)

    # ---------- 2. grade finished picks ----------
    try:
        st = load_csv(f"{NFLV}/stats_player/stats_player_week_{nfl.get('season', 2026)}.csv", a.local, f"stats_player_week_{nfl.get('season', 2026)}.csv")
        gm = load_csv(f"{NFLV}/schedules/games.csv", a.local, "games.csv")
        gm = gm[gm.season == nfl.get("season", 2026)]
        final_nfl = {r.game_id: r for r in gm[gm.result.notna()].itertuples()}
        st["k"] = st.player_display_name.map(norm)
        for k, pk in picks.items():
            if pk["sport"] != "nfl" or pk.get("result") is not None or pk["game"] not in final_nfl: continue
            row = st[(st.k == norm(pk["name"])) & (st.week == pk["week"])]
            if row.empty: pk["result"] = "void"; continue
            v = float(row.iloc[0][NFL_COL[pk["stat"]]] or 0); pk["actual"] = v
            pk["result"] = "push" if v == pk["line"] else ("win" if (v > pk["line"]) == (pk["side"] == "More") else "loss")
        dec = lambda o: 1 + (100 / -o if o < 0 else o / 100)
        for k, pk in picks.items():
            if pk["sport"] != "nflev" or pk.get("result") is not None or pk["game"] not in final_nfl: continue
            r = final_nfl[pk["game"]]; hs_, as_ = int(r.home_score), int(r.away_score)
            mine = hs_ - as_ if pk["side"] == pk["home"] else as_ - hs_
            if pk["market"] == "Moneyline": x = mine
            elif pk["market"] == "Spread": x = mine + pk["point"]
            else: x = (hs_ + as_ - pk["point"]) * (1 if pk["side"] == "Over" else -1)
            pk["final"] = f"{pk['away']} {as_} · {pk['home']} {hs_}"
            pk["result"] = "push" if x == 0 else ("win" if x > 0 else "loss")
            pk["units"] = round(dec(pk["price"]) - 1, 3) if pk["result"] == "win" else -1.0 if pk["result"] == "loss" else 0.0
    except Exception as e:
        print("NFL grading skipped:", e, file=sys.stderr); st = None; final_nfl = {}
    try:
        sch = load_csv(f"{SDV}/espn_nba_schedules/nba_schedule_2027.csv", a.local, "nba_schedule_2027.csv")
        done = sch[sch.status_type_completed == True]
        final_nba = {str(r.game_id): r for r in done.itertuples()}
        # ESPN's own finals and box scores (in nba.json) grade picks the same night
        from types import SimpleNamespace as NS
        for gid, (aw_, hm_, sa_, sh_) in (nba.get("finals") or {}).items():
            final_nba.setdefault(str(gid), NS(home_score=sh_, away_score=sa_))
        ebox = {str(g): {norm(n): v for n, v in d.items()} for g, d in (nba.get("box") or {}).items()}
        pbx = None
        for k, pk in picks.items():
            if pk["sport"] != "nba" or pk.get("result") is not None or str(pk["game"]) not in final_nba: continue
            if pk.get("type") == "prop":
                eb = ebox.get(str(pk["game"]))
                if eb is not None:
                    e = eb.get(norm(pk["name"]), "missing")
                    if e != "missing":
                        if e is None or not e.get("min"): pk["result"] = "void"; continue
                        v = float(e[pk["stat"]]); pk["actual"] = v
                        pk["result"] = "push" if v == pk["line"] else ("win" if (v > pk["line"]) == (pk["side"] == "More") else "loss"); continue
                if pbx is None:
                    pbx = load_csv(f"{SDV}/espn_nba_player_boxscores/player_box_2027.csv", a.local, "player_box_2027.csv")
                    nba_cols(pbx); pbx["k"] = pbx.athlete_display_name.map(norm)
                row = pbx[(pbx.game_id.astype(str) == str(pk["game"])) & (pbx.k == norm(pk["name"]))]
                if row.empty or row.iloc[0].did_not_play == True or pd.isna(row.iloc[0].minutes): pk["result"] = "void"; continue
                v = float(row.iloc[0][NBA_COL[pk["stat"]]] or 0); pk["actual"] = v
                pk["result"] = "push" if v == pk["line"] else ("win" if (v > pk["line"]) == (pk["side"] == "More") else "loss"); continue
            r = final_nba[str(pk["game"])]; h, aw = float(r.home_score), float(r.away_score); pk["final"] = f"{pk['away']} {int(aw)} · {pk['home']} {int(h)}"
            if pk["type"] == "spread":
                margin = (h - aw) if pk["side"] == "H" else (aw - h); x = margin + pk["line"]
            else:
                x = (h + aw - pk["line"]) * (1 if pk["side"] == "Over" else -1)
            pk["result"] = "push" if x == 0 else ("win" if x > 0 else "loss")
    except Exception as e:
        print("NBA grading skipped:", e, file=sys.stderr); sch = None

    nbox = {str(g): {norm(n): v for n, v in d.items()} for g, d in (nhl.get("box") or {}).items()}
    for k, pk in picks.items():  # NHL props: ESPN box scores in nhl.json
        if pk["sport"] != "nhl" or pk.get("result") is not None or str(pk["game"]) not in (nhl.get("finals") or {}): continue
        e = (nbox.get(str(pk["game"])) or {}).get(norm(pk["name"]))
        if e is None: pk["result"] = "void"; continue
        v = float(e.get(pk["stat"], 0)); pk["actual"] = v
        pk["result"] = "push" if v == pk["line"] else ("win" if (v > pk["line"]) == (pk["side"] == "More") else "loss")
    for k, pk in picks.items():  # college football + college basketball: ESPN finals
        src = cfb if pk["sport"] == "cfb" else cbb if pk["sport"] == "cbb" else None
        f = (src.get("finals") or {}).get(str(pk["game"])) if src and pk.get("result") is None else None
        if not f: continue
        aw_, hm_, sa_, sh_ = f; pk["final"] = f"{aw_} {sa_} · {hm_} {sh_}"
        x = ((sh_ - sa_) if pk["side"] == "H" else (sa_ - sh_)) + pk["line"] if pk["type"] == "spread" else (sa_ + sh_ - pk["line"]) * (1 if pk["side"] == "Over" else -1)
        pk["result"] = "push" if x == 0 else ("win" if x > 0 else "loss")

    # ---------- 3. injury news (what changed since the last run) ----------
    snap = hist.get("injurySnap", {}); news = [n for n in hist.get("injuryNews", []) if datetime.fromisoformat(n["at"]) > t_now - timedelta(days=3)]
    cur = {}
    for t, lst in (nfl.get("injuries") or {}).items():
        for x in lst: cur[f"nfl|{t}|{x['name']}"] = x["status"]
    for t, lst in (nba.get("injuries") or {}).items():
        for x in lst:
            if (x.get("min") or 0) >= 18: cur[f"nba|{t}|{x['name']}"] = x["status"]
    if snap:  # only report changes after the first run
        for k, s in cur.items():
            if snap.get(k) != s and s in ("Out", "Doubtful", "Questionable", "Day-To-Day"):
                sport, team, name = k.split("|", 2)
                news.append({"sport": sport, "team": team, "name": name, "status": s, "was": snap.get(k) or "healthy", "at": iso(t_now)})
        for k, s in snap.items():
            # NFL reports reset each week, so a missing name means "no report yet", not "healthy": carry it forward quietly
            if k.startswith("nfl|"):
                if k not in cur: cur[k] = s
                continue
            if k not in cur and s in ("Out", "Doubtful"):
                sport, team, name = k.split("|", 2)
                news.append({"sport": sport, "team": team, "name": name, "status": "Off report", "was": s, "at": iso(t_now)})
    hist["injurySnap"] = cur; hist["injuryNews"] = news[-60:]

    # drop old pending picks that never got graded (e.g. postponed), keep graded ones
    for k in [k for k, p in picks.items() if p.get("result") is None and datetime.fromisoformat(p["kickoff"].replace("Z", "+00:00")) < t_now - timedelta(days=10)]:
        picks[k]["result"] = "void"
    hist["updated"] = iso(t_now)
    json.dump(hist, open(a.history, "w"), separators=(",", ":"))

    # ---------- 4. track record ----------
    def summary(sel):
        g = [p for p in sel if p.get("result") in ("win", "loss")]
        w = sum(p["result"] == "win" for p in g)
        return {"n": len(g), "w": w, "l": len(g) - w, "pct": round(w / len(g), 3) if g else None}
    nflp = [p for p in picks.values() if p["sport"] == "nfl"]
    top = []  # Overlay's NFL picks: the 3 best-rated props in each game
    for gid in {p["game"] for p in nflp}:
        top += sorted([p for p in nflp if p["game"] == gid], key=lambda p: -p["chance"])[:NFL_PICKS_PER_GAME]
    buckets = []
    for lo, hi, label in ((.542, .56, "54–56%"), (.56, .58, "56–58%"), (.58, 1.01, "58%+")):
        sel = [p for p in nflp if lo <= p["chance"] < hi]; s = summary(sel)
        s["label"] = label; s["exp"] = round(sum(p["chance"] for p in sel if p.get("result") in ("win", "loss")) / s["n"], 3) if s["n"] else None
        buckets.append(s)
    nball = [p for p in picks.values() if p["sport"] == "nba" and p.get("type") != "prop"]
    nbap = [p for p in nball if not p.get("pass")]  # leans the price said to skip are graded on the side, not counted
    nbaprops = [p for p in picks.values() if p["sport"] == "nba" and p.get("type") == "prop" and not p.get("trial")]
    nbatrial = [p for p in picks.values() if p["sport"] == "nba" and p.get("trial")]
    nhlprops = [p for p in picks.values() if p["sport"] == "nhl"]
    cbbp = [p for p in picks.values() if p["sport"] == "cbb"]
    evp = [p for p in picks.values() if p["sport"] == "nflev"]
    evg = [p for p in evp if p.get("result") in ("win", "loss", "push")]
    cfbp = [p for p in picks.values() if p["sport"] == "cfb"]
    ngp = [p for p in picks.values() if p["sport"] == "nflgame"]
    graded = sorted([p for p in picks.values() if p.get("result") in ("win", "loss", "push")], key=lambda p: p["kickoff"], reverse=True)
    recent = {"nflProps": [p for p in graded if p["sport"] == "nfl"][:15], "nflEv": [p for p in graded if p["sport"] == "nflev"][:15], "nbaProps": [p for p in graded if p["sport"] == "nba" and p.get("type") == "prop" and not p.get("trial")][:24], "nbaTrial": [p for p in graded if p.get("trial")][:24],
              "nhlProps": [p for p in graded if p["sport"] == "nhl"][:24], "cbb": [p for p in graded if p["sport"] == "cbb"][:15],
              "nbaTeams": [p for p in graded if p["sport"] == "nba" and p.get("type") != "prop"][:15],
              "cfb": [p for p in graded if p["sport"] == "cfb"][:15], "nflGame": [p for p in graded if p["sport"] == "nflgame"][:15]}
    track = {"nfl": {**summary(nflp), "buckets": buckets, "pending": sum(p.get("result") is None for p in nflp),
                     "byWeek": {str(w): summary([p for p in nflp if p["week"] == w]) for w in sorted({p["week"] for p in nflp})},
                     "top": {**summary(top), "clv": clv(top), "pending": sum(p.get("result") is None for p in top),
                             "byWeek": {str(w): summary([p for p in top if p["week"] == w]) for w in sorted({p["week"] for p in top})}}},
             "nbaProps": {**summary(nbaprops), "clv": clv(nbaprops), "pending": sum(p.get("result") is None for p in nbaprops),
                          "ours": round(sum(p["chance"] for p in nbaprops if p.get("result") in ("win", "loss")) / max(1, summary(nbaprops)["n"]), 3),
                          "mkt": round(sum(p["mkt"] for p in nbaprops if p.get("result") in ("win", "loss")) / max(1, summary(nbaprops)["n"]), 3),
                          "byStat": {st_: summary([p for p in nbaprops if p["stat"] == st_]) for st_ in sorted({p["stat"] for p in nbaprops})}},
             "nbaTrial": {**summary(nbatrial), "pending": sum(p.get("result") is None for p in nbatrial),
                          "byStat": {st_: summary([p for p in nbatrial if p["stat"] == st_]) for st_ in sorted({p["stat"] for p in nbatrial})}},
             "nhlProps": {**summary(nhlprops), "clv": clv(nhlprops), "pending": sum(p.get("result") is None for p in nhlprops),
                          "ours": round(sum(p["chance"] for p in nhlprops if p.get("result") in ("win", "loss")) / max(1, summary(nhlprops)["n"]), 3),
                          "mkt": round(sum(p["mkt"] for p in nhlprops if p.get("result") in ("win", "loss")) / max(1, summary(nhlprops)["n"]), 3)},
             "nflEv": {**summary(evp), "pending": sum(p.get("result") is None for p in evp), "units": round(sum(p.get("units", 0) for p in evg), 2),
                       "roi": round(sum(p.get("units", 0) for p in evg) / len(evg), 3) if evg else None,
                       "clv": {"n": sum(1 for p in evg if p.get("closeFair") is not None), "toward": sum(1 for p in evg if p.get("closeFair") is not None and p["closeFair"] > p["fair"] + .005),
                               "away": sum(1 for p in evg if p.get("closeFair") is not None and p["closeFair"] < p["fair"] - .005)}},
             "cbb": {"spread": summary([p for p in cbbp if p["type"] == "spread"]), "total": summary([p for p in cbbp if p["type"] == "total"]), "pending": sum(p.get("result") is None for p in cbbp)},
             "cfb": {"spread": summary([p for p in cfbp if p["type"] == "spread"]), "total": summary([p for p in cfbp if p["type"] == "total"]),
                     "pending": sum(p.get("result") is None for p in cfbp)},
             "nba": {"spread": summary([p for p in nbap if p["type"] == "spread"]), "total": summary([p for p in nbap if p["type"] == "total"]),
                     "pending": sum(p.get("result") is None for p in nbap),
                     "passed": summary([p for p in nball if p.get("pass")]),
                     # recent-form test: leans where the last 5 games agree (gap grows) vs disagree
                     "formAgree": summary([p for p in nball if p.get("formBy") is not None and p["formBy"] >= p["by"]]),
                     "formDisagree": summary([p for p in nball if p.get("formBy") is not None and p["formBy"] < p["by"]])},
             "nflGame": {"spread": summary([p for p in ngp if p["type"] == "spread"]), "total": summary([p for p in ngp if p["type"] == "total"]),
                         "strong": summary([p for p in ngp if p["conf"] == "Strong"]), "lean": summary([p for p in ngp if p["conf"] == "Lean"]),
                         "units": round(sum(p.get("units", 0) for p in ngp if p.get("result")), 2), "pending": sum(p.get("result") is None for p in ngp)},
             "recent": recent, "since": min((p["logged"] for p in picks.values()), default=None)}
    v2 = lambda L: [p for p in L if p.get("v") == MODEL_V]  # the Ready check judges the current model (from Nov 27) only
    track["ready"] = [ready_row("NFL props", v2(top), .542), ready_row("NBA props", v2(nbaprops), .542), ready_row("NHL props", v2(nhlprops), .542),
                      ready_row("NFL sportsbook edges", evp, None)]

    # ---------- 5. Today page data ----------
    upcoming = [r for r in nfl_rows if datetime.fromisoformat(r["kickoff"]) > t_now]
    nfl_top = sorted([r for r in upcoming if r.get("chance") and r.get("status") not in ("Out", "Doubtful")], key=lambda r: -r["chance"])[:10]
    nba_day_games = []
    for g in nba_games:
        pH = nba_win(g); m = nba_model(g, nba)
        nba_day_games.append({"id": g["id"], "away": g["away"], "home": g["home"], "start": g["start"], "day": g["day"], "state": g.get("state"),
                              "pH": round(pH, 3) if pH is not None else None, "odds": g.get("odds"), "leans": nba_leans(g, nba) if g.get("state") == "pre" else [],
                              "model": {k: round(v, 1) for k, v in m.items()} if m else None, "scoreH": g.get("scoreH"), "scoreA": g.get("scoreA"), "detail": g.get("detail")})
    nba_top = nba_rank(nba)[:12]
    # Overlay's NFL picks for this week, game by game (the same picks the track record grades)
    pinfo = {norm(p["name"]): p for p in nfl.get("players", [])}
    nfl_picks = []
    for g in sorted(nfl.get("games", []), key=lambda g: iso(nfl_kickoff(g))):
        sel = sorted([p for p in picks.values() if p["sport"] == "nfl" and p["game"] == g["id"]], key=lambda p: -p["chance"])[:NFL_PICKS_PER_GAME]
        have = {(norm(p["name"]), p["stat"]) for p in sel}
        cand = sorted([r for r in nfl_rows if r["game"] == g["id"] and r.get("chance") and (norm(r["name"]), r["stat"]) not in have
                       and r.get("status") not in ("Out", "Doubtful") and nfl_kickoff(g) > t_now], key=lambda r: -r["chance"])
        close = cand[:max(0, NFL_PICKS_PER_GAME - len(sel))]
        # PrizePicks needs players from at least two teams, so make sure both teams show up
        for team in (g["away"], g["home"]):
            if not any(x["team"] == team for x in sel + close):
                extra = next((r for r in cand if r["team"] == team), None)
                if extra:
                    close.append(extra)
        nfl_picks.append({"game": g["id"], "away": g["away"], "home": g["home"], "kickoff": iso(nfl_kickoff(g)), "wx": (g.get("wx") or {}).get("flag", ""),
                          "picks": [{**p, "pos": pinfo.get(norm(p["name"]), {}).get("pos", ""), "img": pinfo.get(norm(p["name"]), {}).get("img", "")} for p in sel],
                          "close": [{x: r[x] for x in ("name", "pos", "team", "opp", "stat", "line", "side", "chance", "img")} for r in close]})

    # recent results so saved bets can be graded in the browser
    res = {"nfl": {}, "nflGames": {}, "nba": {}, "nbaGames": {}}
    try:
        wk = nfl.get("week") or 1; s2 = st[st.week >= wk - 2]
        for r in s2.itertuples():
            for lab, col in NFL_COL.items():
                v = getattr(r, col)
                if pd.notna(v) and r.position in ("QB", "RB", "WR", "TE"):
                    res["nfl"].setdefault(f"{norm(r.player_display_name)}|{lab}", []).append([int(r.week), float(v)])
        for gid, r in final_nfl.items():
            if r.week >= wk - 2: res["nflGames"][gid] = [r.away_team, r.home_team, int(r.away_score), int(r.home_score)]
    except Exception as e:
        print("NFL results skipped:", e, file=sys.stderr)
    try:
        pb = load_csv(f"{SDV}/espn_nba_player_boxscores/player_box_2027.csv", a.local, "player_box_2027.csv")
        pb = pb[(pb.did_not_play != True) & pb.minutes.notna()]
        days = sorted(pb.game_date.astype(str).unique())[-4:]; pb = pb[pb.game_date.astype(str).isin(days)].copy()
        nba_cols(pb)
        for r in pb.itertuples():
            for lab, col in NBA_COL.items():
                v = getattr(r, col)
                if pd.notna(v): res["nba"].setdefault(f"{norm(r.athlete_display_name)}|{lab}", []).append([str(r.game_date), float(v), str(r.game_id)])
        if sch is not None:
            for r in sch[(sch.status_type_completed == True) & sch.game_date.astype(str).isin(days)].itertuples():
                res["nbaGames"][str(r.game_id)] = [r.away_abbreviation, r.home_abbreviation, int(r.away_score), int(r.home_score)]
    except Exception as e:
        print("NBA results skipped:", e, file=sys.stderr)

    nfl_inj = sorted([n for n in news if n["sport"] == "nfl"], key=lambda n: n["at"], reverse=True)[:12]
    nba_inj = sorted([n for n in news if n["sport"] == "nba"], key=lambda n: n["at"], reverse=True)[:12]
    nba_inj_now = []
    for t, lst in (nba.get("injuries") or {}).items():
        for x in lst:
            if (x.get("min") or 0) >= 24 and x["status"] in ("Out", "Day-To-Day", "Questionable", "Doubtful") and t in {g["home"] for g in nba_games} | {g["away"] for g in nba_games}:
                nba_inj_now.append({"team": t, "name": x["name"], "status": x["status"], "min": x.get("min"), "pts": x.get("pts"), "note": x.get("note", "")[:140]})
    nba_inj_now.sort(key=lambda x: -(x["pts"] or 0))
    nfl_games_out = []
    for g in nfl.get("games", []):
        pH = None
        if g.get("mlH") is not None and g.get("mlA") is not None:
            pa, ph = imp(g["mlA"]), imp(g["mlH"]); pH = ph / (pa + ph)
        nfl_games_out.append({"id": g["id"], "away": g["away"], "home": g["home"], "kickoff": iso(nfl_kickoff(g)), "spread": g.get("spread"), "total": g.get("total"), "pH": round(pH, 3) if pH else None})
    imgs = {p["id"]: p.get("img", "") for p in nba.get("players", [])}
    nimgs = {p["id"]: p.get("img", "") for p in nhl.get("players", [])}
    # last 10 games of each pick's stat (opponent, value) and the season average, for the charts on Today
    def logs_of(players, opp_of):
        return {(pl["id"], pr["stat"]): {"log": [[opp_of(g), g.get("v")] for g in (pr.get("log") or [])[-10:]], "avg": pr.get("avg")}
                for pl in players for pr in pl.get("props", [])}
    nba_logs = logs_of(nba.get("players", []), lambda g: (g.get("o") or "").split(" ")[-1])
    nhl_logs = logs_of(nhl.get("players", []), lambda g: g.get("opp", ""))
    lg = lambda L, p: L.get((p.get("id"), p.get("stat")), {})
    today = {"generated": iso(t_now), "nflWeek": nfl.get("week"), "nflLinesAt": fetched, "nflEv": sorted([p for p in picks.values() if p["sport"] == "nflev" and p.get("week") == nfl.get("week")], key=lambda p: p["kickoff"]), "nflTop": nfl_top, "nflPicks": nfl_picks, "nflGames": nfl_games_out,
             "nbaGames": nba_day_games, "nbaTop": nba_top, "cfbWeek": cfb.get("week"), "cfbGames": [{x: g[x] for x in ("id", "start", "day", "state", "detail", "neutral", "tv", "pH", "odds", "leans", "model", "scoreH", "scoreA") if x in g}
                 | {"home": {k: g["home"][k] for k in ("abbr", "name", "rank", "logo", "rec")}, "away": {k: g["away"][k] for k in ("abbr", "name", "rank", "logo", "rec")}}
                 for g in cfb.get("games", []) if g["home"].get("rank") or g["away"].get("rank") or g.get("leans")],
             "nhlPicks": sorted([{**p, "img": nimgs.get(p["id"], ""), **lg(nhl_logs, p)} for p in picks.values() if p["sport"] == "nhl" and (p.get("result") is None or p.get("day") == t_now.astimezone(ZoneInfo("America/Los_Angeles")).strftime("%Y-%m-%d"))], key=lambda p: p["kickoff"])[:24],
             "nhlGames": [{x: g.get(x) for x in ("id", "start", "day", "state", "detail", "home", "away", "recH", "recA", "scoreH", "scoreA", "odds", "pH", "tv")} for g in nhl.get("games", [])],
             "cbbGames": [{x: g.get(x) for x in ("id", "start", "day", "state", "detail", "neutral", "home", "away", "scoreH", "scoreA", "odds", "pH", "tv", "leans")} for g in cbb.get("games", []) if g["home"].get("rank") or g["away"].get("rank") or g.get("leans")],
             "cbbReady": cbb.get("ready"),
             "nbaPicks": sorted([{**p, "img": imgs.get(p["id"], ""), **lg(nba_logs, p)} for p in picks.values() if p["sport"] == "nba" and p.get("type") == "prop" and not p.get("trial") and (p.get("result") is None or p.get("day") == t_now.astimezone(ZoneInfo("America/Los_Angeles")).strftime("%Y-%m-%d"))], key=lambda p: p["kickoff"])[:24], "nbaInjuries": nba_inj_now[:10], "injuryNews": {"nfl": nfl_inj, "nba": nba_inj},
             "track": track, "results": res, "credits": (nfl.get("odds") or {}).get("remaining"), "calib": CAL,
             "nflGameBets": nfl_game_bets(picks, nfl, t_now),
             # NBA game leans as tracked (stay listed with their result after the game, unlike the live game list)
             "nbaLeans": sorted([{**{x: p.get(x) for x in ("game", "away", "home", "type", "side", "team", "line", "by", "kickoff", "result", "final", "chance", "odds", "be", "pass", "open", "cl")}, "k": k}
                                 for k, p in picks.items() if p["sport"] == "nba" and p.get("type") in ("spread", "total")
                                 and (p.get("kickoff") or "") >= iso(t_now - timedelta(hours=30))], key=lambda x: x["kickoff"]),
             # yesterday's tracked picks (Pacific date of kickoff) for the summary card on Today
             "yday": yday_summary(picks, t_now), "days": recent_days(picks, t_now),
             # recent graded picks by key, so bets saved from the Today page grade themselves (result, actual stat, final score)
             "graded": {k: [p["result"], p.get("actual"), p.get("final")] for k, p in picks.items()
                        if p.get("result") and (p.get("kickoff") or "") >= iso(t_now - timedelta(days=6))}}
    json.dump(today, open(a.out, "w"), separators=(",", ":"))
    print(f"today: {len(nfl_top)} NFL picks, {len(nba_day_games)} NBA games, {len(nba_top)} NBA props; track NFL {track['nfl']['w']}-{track['nfl']['l']} "
          f"({track['nfl']['pending']} pending), NBA ATS {track['nba']['spread']['w']}-{track['nba']['spread']['l']}, totals {track['nba']['total']['w']}-{track['nba']['total']['l']}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--nfl", default="data.json"); ap.add_argument("--nba", default="nba.json"); ap.add_argument("--cfb", default="cfb.json"); ap.add_argument("--nhl", default="nhl.json"); ap.add_argument("--cbb", default="cbb.json")
    ap.add_argument("--history", default="history.json"); ap.add_argument("--out", default="today.json"); ap.add_argument("--local")
    run(ap.parse_args())
