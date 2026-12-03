"""Fetch today's/tomorrow's weather and tides for Kume Island and save data/weather.json.
Run daily by GitHub Actions (.github/workflows/update-weather.yml). Standard library only."""
import json, os, sys, urllib.request
from datetime import datetime, timedelta, timezone

JST = timezone(timedelta(hours=9))
LAT, LON = 26.336, 126.818              # EEF Beach
TIDE_PC, TIDE_HC = 47, 11               # tide736.net: Okinawa / Gima (Kume Island)
OUT = os.path.join(os.path.dirname(__file__), "..", "data", "weather.json")


def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "en-resort-hotel-guide/1.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def main():
    now = datetime.now(JST)
    w = get("https://api.open-meteo.com/v1/forecast?latitude=%s&longitude=%s"
            "&daily=weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max"
            "&timezone=Asia%%2FTokyo&forecast_days=3" % (LAT, LON))["daily"]

    tides, tsrc = {}, None
    try:
        t = get("https://tide736.net/api/get_tide.php?pc=%d&hc=%d&yr=%d&mn=%d&dy=%d&rg=week"
                % (TIDE_PC, TIDE_HC, now.year, now.month, now.day))
        for d, v in t["tide"]["chart"].items():
            tides[d] = {
                "shio": (v.get("moon") or {}).get("title"),
                "high": [{"t": x["time"], "cm": round(x["cm"])} for x in v.get("flood") or []],
                "low": [{"t": x["time"], "cm": round(x["cm"])} for x in v.get("edd") or []],
            }
        tsrc = "736"
    except Exception as e:  # weather is still saved without tides
        print("tide fetch failed:", e, file=sys.stderr)

    days = []
    for i, d in enumerate(w["time"]):
        x = tides.get(d, {})
        days.append({"date": d, "code": w["weather_code"][i],
                     "tmax": w["temperature_2m_max"][i], "tmin": w["temperature_2m_min"][i],
                     "pop": w["precipitation_probability_max"][i],
                     "shio": x.get("shio"), "high": x.get("high", []), "low": x.get("low", [])})

    data = {"updated": now.isoformat(timespec="minutes"), "tsrc": tsrc, "days": days}
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    print("saved", OUT, data["updated"])


if __name__ == "__main__":
    main()
