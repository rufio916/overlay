"""Build the self-contained pages: Today (index.html), NFL (nfl.html), NBA (nba.html).
Usage: python assemble.py [today|nfl|nba|all] [out_path]"""
import json, os, re, sys
here = os.path.dirname(os.path.abspath(__file__))
rd = lambda f: open(os.path.join(here, f)).read()
PAGES = {"today": ("today.part", "today.json", "index.html", "Overlay"),
         "nfl": ("body.part", "data.json", "nfl.html", "Overlay NFL"),
         "nba": ("nba.part", "nba.json", "nba.html", "Overlay NBA"),
         "cfb": ("cfb.part", "cfb.json", "cfb.html", "Overlay CFB"),
         "nhl": ("nhl.part", "nhl.json", "nhl.html", "Overlay NHL"),
         "cbb": ("cbb.part", "cbb.json", "cbb.html", "Overlay CBB"),
         "record": ("today.part", "today.json", "record.html", "Overlay · Track record")}
NAV = [("today", "./", "Today"), ("nfl", "nfl.html", "NFL"), ("nba", "nba.html", "NBA"), ("nhl", "nhl.html", "NHL"),
       ("cfb", "cfb.html", "CFB"), ("cbb", "cbb.html", "CBB")]


def nav(current):
    """One sport switcher for every page, so adding a sport is a one-line change."""
    return ('<nav class="sport" aria-label="Sport">' + "".join(
        f'<a href="{h}"{" aria-current=\"page\"" if k == current else ""}>{t}</a>' for k, h, t in NAV) + "</nav>")
ICON = {"today": "M3 11l9-7 9 7v9a1 1 0 0 1-1 1h-5v-6H9v6H4a1 1 0 0 1-1-1z", "nfl": "M5 19C5 10 10 5 19 5c0 9-5 14-14 14zM9 15l6-6M10 10l1 1M13 13l1 1",
        "nba": "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM3 12h18M12 3v18M5.5 5.5c3 3 3 10 0 13M18.5 5.5c-3 3-3 10 0 13",
        "nhl": "M4 4l7 12M20 4l-7 12M8 18h8a2 2 0 0 1 0 0", "more": "M5 12h.01M12 12h.01M19 12h.01"}


def tabbar(current):
    """Phone-only bottom tab bar (the pill row at the top is for wider screens). More opens CFB, CBB and the records."""
    tab = lambda k, h, t: (f'<a href="{h}"{" aria-current=\"page\"" if k == current else ""}><svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
                           f'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="{ICON[k]}"/></svg>{t}</a>')
    more = current in ("cfb", "cbb", "record")
    return ('<nav class="tabbar" aria-label="Sections">' + tab("today", "./", "Today") + tab("nfl", "nfl.html", "NFL") + tab("nba", "nba.html", "NBA") + tab("nhl", "nhl.html", "NHL")
            + f'<details class="tbmore"><summary{" class=\"on\"" if more else ""}><svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" aria-hidden="true"><path d="{ICON["more"]}"/></svg>More</summary>'
            '<div class="tbpop"><a href="record.html#mine">My record</a><a href="record.html">Overlay track record</a><a href="cfb.html">College football</a><a href="cbb.html">College basketball</a><a href="nfl.html#pickem">NFL pick\'em</a></div></details></nav>')


HEAD = ('<!doctype html>\n<html lang="en">\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">\n'
        '<meta name="theme-color" content="#0e141b">\n<link rel="manifest" href="manifest.webmanifest">\n'
        '<link rel="icon" href="icon-192.png" type="image/png">\n<link rel="apple-touch-icon" href="apple-touch-icon.png">\n'
        '<meta name="apple-mobile-web-app-capable" content="yes">\n<meta name="mobile-web-app-capable" content="yes">\n'
        '<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">\n<meta name="apple-mobile-web-app-title" content="Overlay">\n'
        '<style>body{margin:0;font-size:14px}img{max-width:100%}[hidden]{display:none!important}</style>\n')
FONTS = ('<link rel="preconnect" href="https://fonts.googleapis.com">\n<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>\n'
         '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Barlow+Condensed:wght@600;700;800&family=IBM+Plex+Sans:wght@400;500;600&family=IBM+Plex+Mono:wght@400;500;600&display=swap">\n')
SW = ('<script>(function(){const a=document.querySelector("nav.sport [aria-current]");if(a&&a.scrollIntoView)a.scrollIntoView({block:"nearest",inline:"center"});})();</script>\n'
      + '<script>if("serviceWorker" in navigator&&location.protocol==="https:")navigator.serviceWorker.register("sw.js",{updateViaCache:"none"}).catch(()=>{});</script>\n')

def calib():
    """Per-sport calibration the tracker fitted on graded picks (history.json); {} until it exists."""
    try: return json.dumps(json.load(open(os.path.join(here, "history.json"))).get("calib") or {})
    except Exception: return "{}"

def fresh(name, data_f):
    """'Updated …' bar under the header: when this page's data was built, and for NFL when the sportsbook lines were pulled.
    Times are written in the viewer's own time zone; it turns amber when the data is over 12 hours old."""
    try: d = json.load(open(os.path.join(here, data_f)))
    except Exception: return ""
    gen = d.get("generated") or ""
    lines = (d.get("odds") or {}).get("fetched") if name == "nfl" else d.get("nflLinesAt") if name == "today" else None
    if name in ("nba", "nhl", "cbb", "cfb"): lines = gen  # DraftKings/ESPN lines are re-pulled on every refresh
    return (f'<div class="freshbar" data-gen="{gen}" data-lines="{lines or ""}" data-ln="{"NFL lines" if name == "today" else "Lines"}"></div>'
            '<style>.freshbar{max-width:1180px;margin:6px auto 0;padding:0 16px;font-size:12px;color:var(--muted);font-family:var(--mono)}.freshbar b{font-weight:600;color:var(--fg)}.freshbar .old{color:var(--warn)}</style>'
            '<script>(function(){const e=document.querySelector(".freshbar");if(!e)return;'
            'const f=s=>{if(!s)return "";const d=new Date(s.replace(/([+-]\\d\\d:\\d\\d)$/,"$1"));if(isNaN(d))return "";const h=(Date.now()-d)/36e5;'
            'const t=d.toLocaleString("en-US",{weekday:"short",month:"short",day:"numeric",hour:"numeric",minute:"2-digit"});'
            'const ago=h<1?Math.max(1,Math.round(h*60))+" min ago":h<48?Math.round(h)+" hr ago":Math.round(h/24)+" days ago";'
            'return `<b class="${h>12?"old":""}">${t}</b> (${ago})`;};'
            'const g=f(e.dataset.gen),l=f(e.dataset.lines);'
            'e.innerHTML=(g?"Data updated "+g:"")+(l&&e.dataset.lines!==e.dataset.gen?` · ${e.dataset.ln} pulled ${l}`:"");})();</script>')


def build(name, out=None):
    part, data_f, default_out, title = PAGES[name]
    data = rd(data_f).replace("</", "<\\/")
    shared = "" if name == "nfl" else "\n".join(re.findall(r"<style>.*?</style>", rd("body.part"), re.S))
    body = re.sub(r'<nav class="sport".*?</nav>', lambda m: nav(name), rd(part), count=1, flags=re.S).replace("__DATA__", data).replace("__CALIB__", calib()).replace("__PAGE__", name)
    body = re.sub(r"</header>", lambda m: m.group(0) + fresh(name, data_f), body, count=1)
    page = HEAD + f"<title>{title}</title>\n" + FONTS + rd("style.part") + rd("common.part") + shared + body + rd("polish.part") + tabbar(name) + SW  # polish last so it wins
    out = out or os.path.join(here, default_out)
    open(out, "w").write(page)
    print("wrote", out, len(page))

if __name__ == "__main__":
    which = sys.argv[1] if len(sys.argv) > 1 else "all"
    for n in (PAGES if which == "all" else [which]):
        if os.path.exists(os.path.join(here, PAGES[n][1])): build(n, sys.argv[2] if len(sys.argv) > 2 and which != "all" else None)
        else: print("skip", n, "(no", PAGES[n][1] + ")")
