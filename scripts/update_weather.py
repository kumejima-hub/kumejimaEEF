"""Fetch today's/tomorrow's weather and tides for Kume Island and save data/weather.json.
Run daily by GitHub Actions (.github/workflows/update-weather.yml). Standard library only.

Weather: Japan Meteorological Agency (JMA) forecast for 久米島 (area 471030, temperature point 91146).
Tides:   NAOJ NAO.99Jb model near EEF Beach (scripts/nao_tide.py); fallback tide736.net 儀間 (Gima) + offset.
         Set USE_NAO=0 to switch the model off.
"""
import json, os, sys, urllib.request
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from datetime import datetime, timedelta, timezone

JST = timezone(timedelta(hours=9))
JMA_URL = "https://www.jma.go.jp/bosai/forecast/data/forecast/471000.json"
JMA_AREA, JMA_TEMP = "471030", "91146"   # 久米島 forecast area / 久米島 temperature point
TIDE_PC, TIDE_HC = 47, 11                # tide736.net: Okinawa / 儀間 (Gima, Kume Island)
TIDE_OFFSET_MIN = 35                     # shift Gima times to match 久米島(仲里) on surf-life.blue (avg of Dec 13-19, 2026)
OUT = os.path.join(os.path.dirname(__file__), "..", "data", "weather.json")


def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "en-resort-hotel-guide/1.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def short_ja(text):
    """'くもり　時々　雨　所により　雷を伴う' -> 'くもり時々雨'"""
    t = text.split("所により")[0]
    return t.replace("　", "").replace(" ", "").strip() or text


def describe(code, text):
    """Return (icon, Japanese label, English label) from a JMA weather code and text."""
    main = code // 100
    t = text or ""
    rain, sun, cloud, snow, thunder = "雨" in t, "晴" in t, "くもり" in t, "雪" in t, "雷" in t
    if main == 1:
        icon = "🌦️" if rain else ("🌤️" if cloud else "☀️")
    elif main == 2:
        icon = "🌧️" if rain else ("⛅" if sun else "☁️")
    elif main == 3:
        icon = "🌧️"
    else:
        icon = "🌨️"
    if thunder and (rain or main == 3):
        icon = "⛈️"
    base = {1: "Sunny", 2: "Cloudy", 3: "Rain", 4: "Snow"}.get(main, "—")
    extra = []
    if main != 3 and rain:
        extra.append("brief rain" if "一時" in t else "rain at times")
    if main != 1 and sun:
        extra.append("sunny spells")
    if main == 1 and cloud:
        extra.append("some clouds")
    if main != 4 and snow:
        extra.append("snow possible")
    if thunder:
        extra.append("thunder possible")
    en = base + (", " + ", ".join(extra) if extra else "")
    return icon, short_ja(t) if t else "—", en


def jma_weather():
    ts = get(JMA_URL)[0]["timeSeries"]
    days = {}
    a = next(x for x in ts[0]["areas"] if x["area"]["code"] == JMA_AREA)
    for i, t in enumerate(ts[0]["timeDefines"]):
        icon, ja, en = describe(int(a["weatherCodes"][i]), (a.get("weathers") or [""] * 9)[i])
        days.setdefault(t[:10], {}).update(icon=icon, ja=ja, en=en)
    p = next(x for x in ts[1]["areas"] if x["area"]["code"] == JMA_AREA)
    for i, t in enumerate(ts[1]["timeDefines"]):
        v = p["pops"][i]
        if v not in ("", None):
            d = days.setdefault(t[:10], {})
            d["pop"] = max(d.get("pop", 0), int(v))
    tp = next(x for x in ts[2]["areas"] if x["area"]["code"] == JMA_TEMP)
    for i, t in enumerate(ts[2]["timeDefines"]):
        v = tp["temps"][i]
        if v in ("", None):
            continue
        # JMA convention: T00:00 = minimum, T09:00 = maximum of that date
        days.setdefault(t[:10], {})["tmin" if t[11:13] == "00" else "tmax"] = int(v)
    for d in days.values():  # JMA repeats the max as a placeholder once today's min has passed
        if d.get("tmin") is not None and d.get("tmin") == d.get("tmax"):
            d["tmin"] = None
    return days


def tides_736(now):
    t = get("https://tide736.net/api/get_tide.php?pc=%d&hc=%d&yr=%d&mn=%d&dy=%d&rg=week"
            % (TIDE_PC, TIDE_HC, now.year, now.month, now.day))
    out, off = {}, timedelta(minutes=TIDE_OFFSET_MIN)
    for d, v in t["tide"]["chart"].items():
        out.setdefault(d, {"high": [], "low": []})["shio"] = (v.get("moon") or {}).get("title")
    for d, v in t["tide"]["chart"].items():
        for key, kind in (("flood", "high"), ("edd", "low")):
            for x in v.get(key) or []:
                h, m = map(int, x["time"].split(":"))
                dt = datetime.strptime(d, "%Y-%m-%d") + timedelta(hours=h, minutes=m) + off
                day = out.setdefault(dt.strftime("%Y-%m-%d"), {"shio": None, "high": [], "low": []})
                day[kind].append({"t": dt.strftime("%H:%M"), "cm": round(x["cm"])})
    for day in out.values():
        for kind in ("high", "low"):
            day[kind].sort(key=lambda e: e["t"])
    return out


def main():
    now = datetime.now(JST)
    weather = jma_weather()
    tides, tsrc = {}, None
    try:
        tides, tsrc = tides_736(now), "736"
    except Exception as e:
        print("tide736 fetch failed:", e, file=sys.stderr)

    # Preferred: compute times with NAOJ's NAO.99Jb model (same method as surf-life.blue 久米島(仲里)).
    # Tide names (大潮 etc.) still come from tide736. On any error we keep tide736 (+offset) above.
    if os.environ.get("USE_NAO", "1") == "1":
        try:
            import nao_tide
            cms = [e["cm"] for d in tides.values() for k in ("high", "low") for e in d[k]]
            datum = sum(cms) / len(cms) if cms else 115.0
            nao = nao_tide.tides(now, datum_cm=datum)
            for d, v in nao.items():
                tides.setdefault(d, {"shio": None})
                tides[d]["high"], tides[d]["low"] = v["high"], v["low"]
            tsrc = "nao"
        except Exception as e:
            print("NAO.99Jb failed, using tide736:", e, file=sys.stderr)

    days = []
    for i in range(3):
        d = (now + timedelta(days=i)).strftime("%Y-%m-%d")
        w, x = weather.get(d), tides.get(d, {})
        if not w:
            continue
        days.append({"date": d, "icon": w.get("icon"), "ja": w.get("ja"), "en": w.get("en"),
                     "tmax": w.get("tmax"), "tmin": w.get("tmin"), "pop": w.get("pop"),
                     "shio": x.get("shio"), "high": x.get("high", []), "low": x.get("low", [])})
    if not days:
        sys.exit("no weather data")

    data = {"updated": now.isoformat(timespec="minutes"), "wsrc": "jma", "tsrc": tsrc, "days": days}
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    print("saved", os.path.normpath(OUT), data["updated"], "tides:", tsrc)


if __name__ == "__main__":
    main()
