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

def fetch_babypips():
    # API JSON publica del calendario economico de BabyPips (sin Cloudflare ni redirecciones rotas)
    now = datetime.now(timezone.utc)
    out = []
    # Consultar la semana actual y las proximas 3 semanas
    for w in range(-1, 4):
        monday = (now - timedelta(days=now.weekday()) + timedelta(weeks=w)).strftime("%Y-%m-%d")
        url = f"https://babypips.com{monday}"
        resp = requests.get(
            url,
            headers={"User-Agent": UA, "Accept": "application/json", "Referer": "https://babypips.com"},
            timeout=25
        )
        if resp.status_code != 200:
            continue
        payload = resp.json()
        days = payload.get("events", []) if isinstance(payload, dict) else []
        for day_obj in days:
            ev_list = day_obj.get("events", []) if isinstance(day_obj, dict) else []
            for it in ev_list:
                if str(it.get("currency", "")).upper() != "USD":
                    continue
                imp = str(it.get("impact", "")).lower()
                title = str(it.get("name", "") or it.get("title", "")).strip()
                is_holiday = "holiday" in title.lower() or "holiday" in imp
                if imp != "high" and not is_holiday:
                    continue
                date_str = str(it.get("date", "") or it.get("timestamp", "")).strip()
                if not title or not date_str:
                    continue
                out.append({
                    "title": title,
                    "country": "USD",
                    "date": date_str,
                    "impact": "Holiday" if is_holiday else "High",
                    "forecast": str(it.get("forecast", "") or ""),
                    "previous": str(it.get("previous", "") or ""),
                    "actual": str(it.get("actual", "") or ""),
                    "source": "BabyPips",
                })
    return out

def fetch_jblanked_mirror():
    # Mirror publico comunitario de calendario economico sin Cloudflare
    resp = requests.get(
        "https://githubusercontent.com",
        headers={"User-Agent": UA},
        timeout=25
    )
    if resp.status_code != 200:
        return []
    data = resp.json()
    out = []
    for it in (data if isinstance(data, list) else []):
        if str(it.get("country", "")).upper() != "USD":
            continue
        imp = str(it.get("impact", "")).strip()
        title = str(it.get("title", "")).strip()
        if imp not in ("High", "Holiday") and "bank holiday" not in title.lower():
            continue
        out.append({
            "title": title,
            "country": "USD",
            "date": str(it.get("date", "")).strip(),
            "impact": "Holiday" if "bank holiday" in title.lower() else imp,
            "forecast": str(it.get("forecast", "") or ""),
            "previous": str(it.get("previous", "") or ""),
            "actual": str(it.get("actual", "") or ""),
            "source": "FF_Mirror",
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
        res = fetch_babypips()
        print(f"BabyPips: {len(res)} eventos")
        events.extend(res)
    except Exception as e:
        print("BabyPips error:", e)

    try:
        res = fetch_jblanked_mirror()
        print(f"FF_Mirror: {len(res)} eventos")
        events.extend(res)
    except Exception as e:
        print("FF_Mirror error:", e)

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
