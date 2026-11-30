import json
import os
import re
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

NY_TZ = ZoneInfo("America/New_York")
OUT_FILE = "news_combined.json"

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"

def norm_title(t):
    s = re.sub(r"\([^)]*\)", "", str(t or "")).lower()
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    return re.sub(r"\s+", " ", s).strip()

def to_ny_date(iso_str):
    dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
    return dt.astimezone(NY_TZ).strftime("%Y-%m-%d")

def fetch_tradingview():
    now = datetime.now(timezone.utc)
    start = urllib.parse.quote((now - timedelta(days=3)).strftime("%Y-%m-%dT00:00:00.000Z"), safe="")
    end = urllib.parse.quote((now + timedelta(days=21)).strftime("%Y-%m-%dT23:59:59.000Z"), safe="")
    url = f"https://tradingview.com{start}&to={end}&countries=US"
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "application/json",
        "Origin": "https://tradingview.com",
        "Referer": "https://tradingview.com/economic-calendar/"
    })
    with urllib.request.urlopen(req, timeout=25) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    items = payload.get("result", []) if isinstance(payload, dict) else (payload if isinstance(payload, list) else [])
    out = []
    for it in items:
        if str(it.get("country", "")).upper() != "US":
            continue
        imp_num = int(it.get("importance", 0) or 0)
        title = str(it.get("title", "")).strip()
        is_holiday = "holiday" in title.lower()
        # importance == 1 en TradingView equivale a Alto Impacto (3 toros / rojo)
        if imp_num != 1 and not is_holiday:
            continue
        date_str = str(it.get("date", "")).strip()
        if not title or not date_str:
            continue
        out.append({
            "title": title,
            "country": "USD",
            "date": date_str,
            "impact": "Holiday" if is_holiday else "High",
            "forecast": str(it.get("forecast", "") if it.get("forecast") is not None else ""),
            "previous": str(it.get("previous", "") if it.get("previous") is not None else ""),
            "actual": str(it.get("actual", "") if it.get("actual") is not None else ""),
            "source": "TradingView",
        })
    return out

def fetch_fxstreet():
    now = datetime.now(timezone.utc)
    start = urllib.parse.quote((now - timedelta(days=3)).strftime("%Y-%m-%dT00:00:00Z"), safe="")
    end = urllib.parse.quote((now + timedelta(days=21)).strftime("%Y-%m-%dT23:59:59Z"), safe="")
    url = f"https://fxstreet.com{start}/{end}?volatilities=HIGH&countries=US"
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "application/json",
        "Referer": "https://fxstreet.com",
        "Origin": "https://fxstreet.com"
    })
    with urllib.request.urlopen(req, timeout=25) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    out = []
    for it in (data if isinstance(data, list) else []):
        if str(it.get("countryCode", "")).upper() != "US":
            continue
        if str(it.get("volatility", "")).upper() != "HIGH":
            continue
        title = str(it.get("name", "")).strip()
        date_str = str(it.get("dateUtc", "")).strip()
        if not title or not date_str:
            continue
        out.append({
            "title": title,
            "country": "USD",
            "date": date_str,
            "impact": "High",
            "forecast": str(it.get("consensus", "") or ""),
            "previous": str(it.get("previous", "") or ""),
            "actual": str(it.get("actual", "") or ""),
            "source": "FXStreet",
        })
    return out

def main():
    events = []

    if os.path.exists(OUT_FILE):
        try:
            with open(OUT_FILE, "r", encoding="utf-8") as f:
                prev = json.load(f)
                if isinstance(prev, list):
                    events.extend(prev)
        except Exception as e:
            print("Prev file warning:", e)

    try:
        res = fetch_tradingview()
        print(f"TradingView: {len(res)} eventos")
        events.extend(res)
    except Exception as e:
        print("TradingView error:", e)

    try:
        res = fetch_fxstreet()
        print(f"FXStreet: {len(res)} eventos")
        events.extend(res)
    except Exception as e:
        print("FXStreet error:", e)

    dedup = {}
    for ev in events:
        try:
            ny_day = to_ny_date(ev["date"])
        except Exception:
            continue
        key = (ny_day, "Holiday" if ev["impact"] == "Holiday" else norm_title(ev["title"]))
        if key not in dedup:
            dedup[key] = ev
        else:
            for fld in ("forecast", "previous", "actual"):
                if ev.get(fld) and not dedup[key].get(fld):
                    dedup[key][fld] = ev[fld]

    final_list = sorted(dedup.values(), key=lambda x: x["date"])
    with open(OUT_FILE, "w", encoding="utf-8") as f:
        json.dump(final_list, f, ensure_ascii=False, indent=2)
    print(f"TOTAL GUARDADOS EN {OUT_FILE}: {len(final_list)}")

if __name__ == "__main__":
    main()
