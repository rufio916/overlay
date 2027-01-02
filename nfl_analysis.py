"""Full NFL game analysis, shared by the pick'em tab and Overlay's tracked NFL game bets.

Starts from the betting line (the best single predictor) and nudges it only for things the line tends to
under-price. Everything else is listed as context. One breakdown per game:
  market, team strength, matchups, QB and injuries, situation, weather.
"edge" = points Overlay thinks the home side is better than the spread; "tedge" = points over the total.
"""
import math

WEST = {"SF", "SEA", "LA", "LAC", "LV", "ARI"}
EAST = {"NE", "NYJ", "NYG", "BUF", "MIA", "PHI", "PIT", "BAL", "WAS", "CLE", "CIN", "DET", "ATL", "CAR", "TB", "JAX", "IND"}
SD_MARGIN, SD_TOTAL = 13.5, 13.0
STRONG, LEAN = .045, .02  # cover chance this far from 50% = Strong / Lean


def cdf(z): return .5 * (1 + math.erf(z / math.sqrt(2)))


def ordn(n):
    n = int(n)
    return f"{n}{'th' if 11 <= n % 100 <= 13 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def norm(s): return "".join(ch for ch in (s or "").lower() if ch.isalnum())


def spread_txt(g, sp=None):
    sp = g["spread"] if sp is None else sp
    if sp is None: return ""
    if sp == 0: return "Pick'em"
    return f"{g['home'] if sp > 0 else g['away']} -{abs(sp):g}"


def ml_prob(g):
    """Market home win chance with the fee removed."""
    def imp(o): return 100 / (o + 100) if o > 0 else -o / (-o + 100)
    if g.get("mlA") is not None and g.get("mlH") is not None:
        a, h = imp(g["mlA"]), imp(g["mlH"]); return h / (a + h)
    return cdf(g["spread"] / SD_MARGIN) if g.get("spread") is not None else .5


def rain_sev(w):
    """How much rain matters: heavy rain or storms a lot, steady rain some, a chance of showers barely."""
    if "rate" not in w: return .25 if (w.get("rain") or 0) >= 70 else 0  # older forecasts without amounts
    return .35 if w.get("heavy") else .15 if (w.get("rate") or 0) >= .1 else .05 if (w.get("precip") or 0) >= .05 else 0


def wx_severity(g):
    w = g.get("wx") or {}
    if not w or g.get("roof") in ("dome", "closed"): return 0.0
    return min(1.0, max(0, ((w.get("wind") or 0) - 12) / 12) + max(0, ((w.get("gust") or 0) - 28) / 40) + (.4 if w.get("snow") else 0) + rain_sev(w))


def conf_of(c):
    d = abs(c - .5)
    return "Strong" if d >= STRONG else "Lean" if d >= LEAN else "Toss-up"


# NFL final margins pile up on key numbers: about 15% of games end by exactly 3 and 9% by 7 (vs ~5% and ~6% a smooth curve gives)
KEY = {0: .25, 1: .85, 2: .9, 3: 2.6, 4: 1.15, 5: .85, 6: 1.25, 7: 1.75, 8: .95, 10: 1.35, 11: .9, 13: .9, 14: 1.3, 17: 1.15, 21: 1.1}


def cover_prob(mu, line):
    """Chance a team covers `line` (e.g. +3.5) when we expect it to win by `mu`, using a margin distribution with key-number spikes.
    Pushes (landing exactly on a whole-number line) are left out of both sides."""
    ws = {m: math.exp(-.5 * ((m - mu) / SD_MARGIN) ** 2) * KEY.get(abs(m), 1.0) for m in range(-60, 61)}
    tot = sum(ws.values()); win = sum(w for m, w in ws.items() if m + line > 0); push = sum(w for m, w in ws.items() if m + line == 0)
    return (win / tot) / max(1e-9, 1 - push / tot)


def fair_mu(sp):
    """The expected home margin the market means by a spread: where the home side covers exactly half the time."""
    lo, hi = sp - 4, sp + 4
    for _ in range(40):
        m = (lo + hi) / 2
        if cover_prob(m, -sp) < .5: lo = m
        else: hi = m
    return (lo + hi) / 2


def qb_penalty(team_stats, qb_now):
    """Points to take off a team whose expected starter isn't the QB its season numbers were built with
    (the market prices the change; our season ratings don't, so without this we'd lean toward the weakened team)."""
    L = [q for q in (team_stats or {}).get("qbStarts") or [] if q]
    if not L or not qb_now: return 0.0, 0.0
    share_season = sum(norm(q) == norm(qb_now) for q in L) / len(L); last6 = L[-6:]
    share6 = sum(norm(q) == norm(qb_now) for q in last6) / len(last6)
    if share_season >= .6: return 0.0, share_season
    return round(3.0 * (1 - share6) + 1.0 * (1 - share_season), 1), share_season


def analyze(g, teams, injuries, absences):
    T = teams or {}; A, H = T.get(g["away"]), T.get(g["home"])
    R = {k: [] for k in ("Market", "Strength", "Matchups", "QB & injuries", "Situation", "Weather")}
    def add(cat, txt, side=None, pts=0.0): R[cat].append({"txt": txt, "side": side, "pts": round(abs(pts), 2)})
    sp, tot = g.get("spread"), g.get("total"); edge = tedge = 0.0
    fav = None if sp is None else "H" if sp > 0 else "A" if sp < 0 else None
    dog = {"H": "A", "A": "H"}.get(fav)
    tm = lambda s: g["home"] if s == "H" else g["away"]
    sgn = lambda s: 1 if s == "H" else -1
    pm = ml_prob(g)
    # ---- market
    if sp is not None:
        add("Market", f"{spread_txt(g)}{f', total {tot:g}' if tot is not None else ''}. Moneyline makes {tm('H' if pm >= .5 else 'A')} {round(max(pm, 1 - pm) * 100)}% to win.")
    so = g.get("spreadOpen")
    if sp is not None and so is not None and abs(sp - so) >= .5:
        m = sp - so; s = "H" if m > 0 else "A"; w = max(-1, min(1, .3 * m)); edge += w
        add("Market", f"Line moved {abs(m):g} pts toward {tm(s)} this week (was {spread_txt(g, so)}). Moves usually follow sharp money.", s, w)
    elif sp is not None:
        add("Market", "No real line movement this week.")
    # ---- team strength
    gp = 0
    if A and H:
        hfa = 0 if g.get("neutral") else 1.5
        rw = lambda t, k: .6 * t[k] + .4 * t.get(k + "6", t[k])  # weight the last 6 games more (season 60%, last 6 40%)
        netA, netH = rw(A, "epaPlay") - rw(A, "epaAllowed"), rw(H, "epaPlay") - rw(H, "epaAllowed")
        epaM = 62 * (netH - netA); pdM = (H["ppg"] - H["oppg"]) - (A["ppg"] - A["oppg"]); gp = min(A["games"], H["games"])
        raw = (.5 * epaM + .5 * pdM) * gp / (gp + 6) + hfa
        qpA, shA = qb_penalty(A, g.get("qbA")); qpH, shH = qb_penalty(H, g.get("qbH")); raw += qpA - qpH
        for t_, q_, qp_, sh_ in ((g["away"], g.get("qbA"), qpA, shA), (g["home"], g.get("qbH"), qpH, shH)):
            if qp_: add("QB & injuries", f"{t_}: {q_} has started {round(sh_ * 100)}% of their games, so their season numbers overrate them; Overlay takes {qp_:g} points off.", "H" if t_ == g["away"] else "A", 0)
        add("Strength", f"EPA per play: {g['away']} offense {ordn(A['epaPlayRank'])}, defense {ordn(A['epaAllowedRank'])} · {g['home']} offense {ordn(H['epaPlayRank'])}, defense {ordn(H['epaAllowedRank'])}.", "H" if netH > netA else "A")
        add("Strength", f"Points per game: {g['away']} {A['ppg']} for, {A['oppg']} against ({A['record']}) · {g['home']} {H['ppg']} for, {H['oppg']} against ({H['record']}).",
            "H" if (H["ppg"] - H["oppg"]) > (A["ppg"] - A["oppg"]) else "A")
        if sp is not None:
            d = raw - sp; w = .25 * d; edge += w; s = "H" if d > 0 else "A"
            add("Strength", f"Overlay's power rating makes it {tm('H' if raw >= 0 else 'A')} by {abs(raw):.1f}{' (neutral site)' if g.get('neutral') else ' with home field'}, vs the line's {abs(sp):g}. "
                + ("Close to the line." if abs(d) < 1.5 else f"That leans {tm(s)}."), None if abs(d) < 1.5 else s, w)
        def form(t):
            l = (t.get("last") or [])[-3:]
            return sum(x["pts"] - x["oppPts"] for x in l) / len(l) if l else 0.0
        fA, fH = form(A), form(H); wl = lambda t: "".join("W" if x["won"] else "L" for x in (t.get("last") or [])[-5:]) or "–"
        add("Strength", f"Recent form (last 5): {g['away']} {wl(A)}, {fA:+.1f} a game over the last 3 · {g['home']} {wl(H)}, {fH:+.1f}.", None if abs(fA - fH) < 4 else "H" if fH > fA else "A")
        # matchups (already inside EPA, so context only)
        for off, de, o, s in ((A, H, g["away"], "A"), (H, A, g["home"], "H")):
            for k in ("pass", "rush"):
                gap = de[f"{k}AllowedRank"] - off[f"{k}YpgRank"]
                if gap >= 10: add("Matchups", f"{o} {k} offense ({ordn(off[k + 'YpgRank'])}) vs a {ordn(de[k + 'AllowedRank'])} {k} defense: edge {o}.", s)
                elif gap <= -10: add("Matchups", f"{o} {k} offense ({ordn(off[k + 'YpgRank'])}) runs into a {ordn(de[k + 'AllowedRank'])} {k} defense: tough spot.", "A" if s == "H" else "H")
        if not R["Matchups"]: add("Matchups", "No big pass or run mismatches between these offenses and defenses.")
        to = (H["take"] - H["give"]) - (A["take"] - A["give"])
        if abs(to) >= 6:
            add("Matchups", f"Turnover margin: {g['away']} {A['take'] - A['give']:+d}, {g['home']} {H['take'] - H['give']:+d}. Turnovers swing games but don't repeat reliably.", "H" if to > 0 else "A")
        # total: each offense against the other defense, pulled toward the league average early in the season
        if tot is not None:
            lg = sum(t["ppg"] for t in T.values()) / max(1, len(T)) * 2
            exp_pts = (H["ppg"] + A["oppg"]) / 2 + (A["ppg"] + H["oppg"]) / 2
            # pace and efficiency: expected plays in this game, and each offense's EPA per play against the other defense
            lg_pl = sum(t.get("plays") or 62 for t in T.values()) / max(1, len(T))
            pace = ((A.get("plays") or lg_pl) + (H.get("playsAllowed") or lg_pl) + (H.get("plays") or lg_pl) + (A.get("playsAllowed") or lg_pl)) / 4
            ppp = lg / (2 * lg_pl)  # league points per play
            lgE = sum(rw(t, "epaPlay") for t in T.values() if t.get("epaPlay") is not None) / max(1, len(T))  # league average isn't exactly 0
            eA = rw(A, "epaPlay") - lgE + rw(H, "epaAllowed") - lgE; eH = rw(H, "epaPlay") - lgE + rw(A, "epaAllowed") - lgE
            exp_epa = lg + 2 * (pace - lg_pl) * ppp + .8 * pace * (eA + eH)
            exp = .5 * exp_pts + .5 * exp_epa; exp = lg + (exp - lg) * gp / (gp + 6)
            d = exp - tot; tedge += .25 * d
            to = g.get("totalOpen")
            if to is not None and abs(tot - to) >= 1:
                m = tot - to; w = max(-1, min(1, .3 * m)); tedge += w
                add("Market", f"Total moved {abs(m):g} points {'up' if m > 0 else 'down'} this week (opened {to:g}). Moves usually follow sharp money.", None, w)
            if pace >= lg_pl + 3 or pace <= lg_pl - 3:
                add("Matchups", f"Pace: about {pace:.0f} plays a game between these teams (league {lg_pl:.0f}), {'more' if pace > lg_pl else 'fewer'} chances to score.", None)
            add("Market", f"Scoring: these offenses and defenses point to about {exp:.0f} points, vs a total of {tot:g}." + ("" if abs(d) < 2 else f" Leans {'over' if d > 0 else 'under'}."), None)
    else:
        add("Strength", "Not enough team stats yet.")
    # ---- QB and injuries (the line already prices these, so they're shown, not added)
    for s, now_, last_ in (("A", g.get("qbA"), g.get("qbALast")), ("H", g.get("qbH"), g.get("qbHLast"))):
        t = tm(s); other = "A" if s == "H" else "H"
        inj = next((x for x in (injuries or {}).get(t, []) if x.get("pos") == "QB" and last_ and norm(x["name"]) == norm(last_) and x.get("status") in ("Out", "Doubtful", "Questionable")), None)
        if now_ and last_ and norm(now_) != norm(last_): add("QB & injuries", f"{t} QB change: {now_} expected to start over {last_}.", other)
        elif inj: add("QB & injuries", f"{t} QB {inj['name']} is {inj['status'].lower()} ({inj.get('injury') or ''}).", other)
        elif now_: add("QB & injuries", f"{t}: {now_} starting.")
        outs = [f"{x['name']} ({x['pos']})" for x in (absences or {}).get(t, []) if x.get("status") == "Out" and ((x.get("tgt") or 0) >= 5 or (x.get("car") or 0) >= 10)]
        n = sum(1 for x in (injuries or {}).get(t, []) if x.get("status") in ("Out", "Doubtful"))
        if outs or n >= 4:
            add("QB & injuries", f"{t}{' without ' + ', '.join(outs) if outs else ''}{(';' if outs else '') + f' {n} out or doubtful on the report' if n else ''}.", other)
    # ---- situation
    rA, rH = g.get("restA"), g.get("restH")
    if rA is not None and rH is not None:
        d = max(-7, min(7, rH - rA))
        if abs(d) >= 3:
            s = "H" if d > 0 else "A"; w = .1 * abs(d); edge += sgn(s) * w
            add("Situation", f"Rest: {g['away']} {rA} days, {g['home']} {rH} days{' (off a bye)' if max(rA, rH) >= 12 else ''}. Edge {tm(s)}.", s, w)
        elif min(rA, rH) <= 4: add("Situation", "Short week for both teams.")
    if g.get("div") and dog:
        edge += sgn(dog) * .15; add("Situation", f"Division game: division underdogs have covered a bit more often, though the market has mostly caught up. Slight edge {tm(dog)}.", dog, .15)
    if not g.get("neutral") and g.get("time") and int(g["time"].split(":")[0]) < 14 and g["away"] in WEST and g["home"] in EAST:
        edge += .3; add("Situation", f"{g['away']} travel east for a 1pm ET kickoff (10am body clock). Slight edge {g['home']}.", "H", .3)
    if not g.get("neutral"):
        add("Situation", f"{g['home']} at home{' indoors' if g.get('roof') in ('dome', 'closed') else ''}. Home field is worth about 1.5 points now.", "H")
    else: add("Situation", "Neutral site: no home field.")
    if dog and abs(sp) >= 10:
        edge += sgn(dog) * .1; add("Situation", f"Big spread: double-digit underdogs have covered slightly more often. Tiny edge {tm(dog)}.", dog, .1)
    # ---- end of season: teams with nothing to play for may rest starters, which no model can see coming
    mot = None
    if (g.get("week") or 0) >= 17:
        cA, cH = g.get("clinchA"), g.get("clinchH")
        locked = [tm(s) for s, c in (("A", cA), ("H", cH)) if c == "*" or (g.get("week", 0) >= 18 and c in ("x", "y", "z"))]
        out_ = [tm(s) for s, c in (("A", cA), ("H", cH)) if c == "e"]
        if locked:
            mot = "skip"; add("Situation", f"{' and '.join(locked)} {'has' if len(locked) == 1 else 'have'} already clinched and may rest starters. Overlay skips bets on this game.", None)
        elif out_:
            add("Situation", f"{' and '.join(out_)} {'is' if len(out_) == 1 else 'are'} eliminated: watch for stars sitting out.", None)
    # ---- weather
    wx, sev = g.get("wx"), wx_severity(g)
    if g.get("roof") in ("dome", "closed"): add("Weather", "Indoors: no weather.")
    elif wx:
        bad = sev > 0
        temp = f"{wx['temp']}°F, " if wx.get("temp") is not None else ""
        gust = f" (gusts {wx['gust']})" if wx.get("gust") else ""
        rain = f", {wx['desc'][0].lower() + wx['desc'][1:]}" if wx.get("desc") else f", {wx['rain']}% chance of rain" if wx.get("rain") else ""
        add("Weather", f"Forecast for the game: {temp}wind {wx.get('wind', '?')} mph{gust}{rain}{', snow' if wx.get('snow') and not wx.get('desc') else ''}."
            + (" Bad weather shrinks scoring, which helps the underdog and the under." if bad else ""), dog if bad else None, .4 * sev if bad and dog else 0)
        if bad:
            if dog: edge += sgn(dog) * .4 * sev
            tedge -= 3.0 * sev
    else: add("Weather", "No forecast yet (it arrives a few days before kickoff).")
    # home team's expected margin = the line's, plus our edge; chance from the key-number margin distribution
    cover = .5 if sp is None else max(.4, min(.6, cover_prob(fair_mu(sp) + edge, -sp)))
    over = .5 if tot is None else max(.4, min(.6, cdf(tedge / SD_TOTAL)))
    return {"R": R, "edge": round(edge, 2), "cover": round(cover, 4), "pickATS": "H" if edge >= 0 else "A", "conf": conf_of(cover),
            "tedge": round(tedge, 2), "over": round(over, 4), "pickTot": "Over" if tedge >= 0 else "Under", "tconf": conf_of(over), "pm": round(pm, 4), "skip": mot == "skip"}
