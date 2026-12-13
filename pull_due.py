"""Is a scheduled odds pull due right now? Exit 0 = yes.

GitHub runs scheduled jobs late or not at all, so no single run is trusted to pull. Every scheduled run asks:
  Sunday before 10am Pacific   and no pull since Sunday midnight  -> pull (Sunday/Monday games)
  Wed/Thu before 5pm Pacific   and no pull in the last 40 hours   -> pull (Thu-Sat games; Wednesday only
                                                                      spends credits in weeks with a Wednesday game)
Several backup times are scheduled on those mornings; whichever runs first pulls and the rest skip.
"""
import json, sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

PT = ZoneInfo("America/Los_Angeles")
now = datetime.now(PT)
try:
    f = (json.load(open("data.json")).get("odds") or {}).get("fetched")
    last = datetime.fromisoformat(f.replace("Z", "+00:00")).astimezone(PT) if f else None
except Exception:
    last = None
wd, hr = now.weekday(), now.hour + now.minute / 60
due = False
if wd == 6 and hr < 10:
    due = last is None or last < now.replace(hour=0, minute=0, second=0, microsecond=0)
elif wd in (2, 3) and hr < 17:
    due = last is None or now - last > timedelta(hours=40)
print(f"pull due: {due} (now {now:%a %H:%M} PT, last pull {last:%a %b %d %H:%M} PT)" if last else f"pull due: {due} (no pull on record)")
sys.exit(0 if due else 1)
