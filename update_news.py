import json
import os
import re
import urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

NY_TZ = ZoneInfo("America/New_York")
OUT_FILE = "news_combined.json"

URLS = {
    "history": "https://githubusercontent.com",
    "ff_this": "https://faireconomy.media",
    "ff_next": "https://faireconomy.media",
}

def fetch_json(url, headers=None):
    req = urllib.request.Request(
        url,
        headers=headers or {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
    )
    with urllib.request.urlopen(req, timeout=25) as resp:
        return json.loads(resp.read().decode("utf-8"))

def norm_title(t):
    s = re.sub(r"\([^)]*\)", "", str(t or "")).lower()
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    return re.sub(r"\s+", " ", s).strip()

def to_ny_date(iso_str):
    dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
    return dt.astimezone(NY_TZ).strftime("%Y-%m-%d")

def parse_ff(items, source_name):
    out = []
    for it in items:
        if str(it.get("country", "")).upper() != "USD":
            continue
        imp = str(it.get("impact", "")).strip()
        title = str(it.get("title", "")).strip()
        if imp not in ("High", "Holiday") and "bank holiday" not in title.lower():
            continue
        if "bank holiday" in title.lower():
            imp = "Holiday"
        out.append({
            "title": title,
            "country": "USD",
            "date": it.get("date", ""),
            "impact": imp,
            "forecast": str(it.get("forecast", "") or ""),
            "previous": str(it.get("previous", "") or ""),
            "actual": str(it.get("actual", "") or ""),
            "source": source_name,
        })
    return out

def fetch_fxstreet():
    now = datetime.now(timezone.utc)
    start = (now - timedelta(days=2)).strftime("%Y-%m-%dT00:00:00Z")
    end = (now + timedelta(days=21)).strftime("%Y-%m-%dT23:59:59Z")
    url = f"https://fxstreet.com{start}/{end}?&volatilities=HIGH&countries=US"
    data = fetch_json(url, headers={
        "User-Agent": "Mozilla/5.0",
        "Accept": "application/json",
        "Referer": "https://fxstreet.com",
        "Origin": "https://fxstreet.com"
    })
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

    # 1. Cargar archivo local previo si existe (para acumular historico propio)
    if os.path.exists(OUT_FILE):
        with open(OUT_FILE, "r", encoding="utf-8") as f:
            events.extend(json.load(f))

    # 2. Historico base
    try:
        events.extend(parse_ff(fetch_json(URLS["history"]), "History"))
    except Exception as e:
        print("History warning:", e)

    # 3. ForexFactory semana actual y proxima
    for key, label in [("ff_this", "FF_ThisWeek"), ("ff_next", "FF_NextWeek")]:
        try:
            events.extend(parse_ff(fetch_json(URLS[key]), label))
        except Exception as e:
            print(f"{label} warning:", e)

    # 4. Segunda fuente: FXStreet
    try:
        events.extend(fetch_fxstreet())
    except Exception as e:
        print("FXStreet warning:", e)

    # 5. Deduplicar por dia NY + titulo normalizado (sin repetir en el mismo dia)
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
            # Completar forecast/previous/actual si el segundo trae datos mas frescos
            for fld in ("forecast", "previous", "actual"):
                if ev.get(fld) and not dedup[key].get(fld):
                    dedup[key][fld] = ev[fld]

    final_list = sorted(dedup.values(), key=lambda x: x["date"])
    with open(OUT_FILE, "w", encoding="utf-8") as f:
        json.dump(final_list, f, ensure_ascii=False, indent=2)
    print(f"Guardados {len(final_list)} eventos unicos en {OUT_FILE}")

if __name__ == "__main__":
    main()
