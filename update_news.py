import json
import os
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import requests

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

def fetch_fxstreet():
    now = datetime.now(timezone.utc)
    start = (now - timedelta(days=3)).strftime("%Y-%m-%dT00:00:00Z")
    end = (now + timedelta(days=21)).strftime("%Y-%m-%dT23:59:59Z")
    url = "https://fxstreet.com" + start + "/" + end
    resp = requests.get(
        url,
        params={"volatilities": "HIGH", "countries": "US"},
        headers={
            "User-Agent": UA,
            "Accept": "application/json",
            "Referer": "https://fxstreet.com",
            "Origin": "https://fxstreet.com"
        },
        timeout=25
    )
    resp.raise_for_status()
    data = resp.json()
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

def fetch_myfxbook_rss():
    # Calendario XML oficial publico de Myfxbook (sin Cloudflare)
    resp = requests.get(
        "https://myfxbook.com",
        headers={"User-Agent": UA},
        timeout=25
    )
    resp.raise_for_status()
    text = resp.text
    out = []
    for m in re.finditer(r"<event>(.*?)</event>", text, re.S | re.I):
        ev = m.group(1)
        def tag(t):
            r = re.search(rf"<{t}[^>]*>(.*?)</{t}>", ev, re.S | re.I)
            return re.sub(r"^<!\[CDATA\[|\]\]>$", "", r.group(1).strip()).strip() if r else ""
        if tag("country").upper() not in ("UNITED STATES", "US", "USD"):
            continue
        imp = tag("impact").capitalize()
        title = tag("title")
        if imp != "High" and "holiday" not in title.lower():
            continue
        d_str = tag("date")  # e.g. 2026-12-01 15:00:00
        if not d_str or not title:
            continue
        try:
            dt = datetime.strptime(d_str[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
            iso_date = dt.isoformat().replace("+00:00", "Z")
        except Exception:
            continue
        out.append({
            "title": title,
            "country": "USD",
            "date": iso_date,
            "impact": "Holiday" if "holiday" in title.lower() else "High",
            "forecast": tag("consensus"),
            "previous": tag("previous"),
            "actual": tag("actual"),
            "source": "Myfxbook",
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
        res = fetch_fxstreet()
        print(f"FXStreet: {len(res)} eventos")
        events.extend(res)
    except Exception as e:
        print("FXStreet error:", e)

    try:
        res = fetch_myfxbook_rss()
        print(f"Myfxbook: {len(res)} eventos")
        events.extend(res)
    except Exception as e:
        print("Myfxbook error:", e)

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
