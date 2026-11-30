import json
import os
import re
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

NY_TZ = ZoneInfo("America/New_York")
OUT_FILE = "news_combined.json"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "application/json, text/xml, application/xml, */*;q=0.9",
    "Accept-Language": "en-US,en;q=0.9",
    "Cache-Control": "no-cache",
}

def fetch_bytes(url, extra_headers=None):
    h = dict(HEADERS)
    if extra_headers:
        h.update(extra_headers)
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read()

def norm_title(t):
    s = re.sub(r"\([^)]*\)", "", str(t or "")).lower()
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    return re.sub(r"\s+", " ", s).strip()

def to_ny_date(iso_str):
    dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
    return dt.astimezone(NY_TZ).strftime("%Y-%m-%d")

def parse_ff_json(items, source_name):
    out = []
    for it in (items if isinstance(items, list) else []):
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
            "date": str(it.get("date", "")).strip(),
            "impact": imp,
            "forecast": str(it.get("forecast", "") or ""),
            "previous": str(it.get("previous", "") or ""),
            "actual": str(it.get("actual", "") or ""),
            "source": source_name,
        })
    return out

def parse_ff_xml(xml_bytes, source_name):
    out = []
    root = ET.fromstring(xml_bytes)
    for ev in root.findall(".//event"):
        country = (ev.findtext("country") or "").strip().upper()
        if country != "USD":
            continue
        imp = (ev.findtext("impact") or "").strip()
        title = (ev.findtext("title") or "").strip()
        if imp not in ("High", "Holiday") and "bank holiday" not in title.lower():
            continue
        if "bank holiday" in title.lower():
            imp = "Holiday"
        d_str = (ev.findtext("date") or "").strip()  # MM-DD-YYYY
        t_str = (ev.findtext("time") or "").strip()  # e.g. 10:00am
        if not d_str:
            continue
        try:
            dt_base = datetime.strptime(d_str, "%m-%d-%Y")
            if t_str and re.match(r"^\d{1,2}:\d{2}(am|pm)$", t_str.lower()):
                tm = datetime.strptime(t_str.lower(), "%I:%M%p")
                dt_base = dt_base.replace(hour=tm.hour, minute=tm.minute)
            dt_utc = dt_base.replace(tzinfo=timezone.utc)
            iso_date = dt_utc.isoformat().replace("+00:00", "Z")
        except Exception:
            continue
        out.append({
            "title": title,
            "country": "USD",
            "date": iso_date,
            "impact": imp,
            "forecast": (ev.findtext("forecast") or "").strip(),
            "previous": (ev.findtext("previous") or "").strip(),
            "actual": (ev.findtext("actual") or "").strip(),
            "source": source_name,
        })
    return out

def fetch_fxstreet():
    now = datetime.now(timezone.utc)
    start = (now - timedelta(days=3)).strftime("%Y-%m-%dT00:00:00Z")
    end = (now + timedelta(days=21)).strftime("%Y-%m-%dT23:59:59Z")
    url = f"https://fxstreet.com{start}/{end}?volatilities=HIGH&countries=US"
    raw = fetch_bytes(url, extra_headers={
        "Accept": "application/json",
        "Referer": "https://fxstreet.com",
        "Origin": "https://fxstreet.com"
    })
    data = json.loads(raw.decode("utf-8"))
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

    # Fuente 1A: ForexFactory JSON (Esta semana y proxima)
    for url, label in [
        ("https://faireconomy.media", "FF_JSON_ThisWeek"),
        ("https://faireconomy.media", "FF_JSON_NextWeek"),
    ]:
        try:
            res = parse_ff_json(json.loads(fetch_bytes(url).decode("utf-8")), label)
            print(f"{label}: {len(res)} eventos")
            events.extend(res)
        except Exception as e:
            print(f"{label} error:", e)

    # Fuente 1B: ForexFactory XML oficial (respaldo directo si bloquean JSON)
    for url, label in [
        ("https://faireconomy.media", "FF_XML_ThisWeek"),
        ("https://faireconomy.media", "FF_XML_NextWeek"),
    ]:
        try:
            res = parse_ff_xml(fetch_bytes(url), label)
            print(f"{label}: {len(res)} eventos")
            events.extend(res)
        except Exception as e:
            print(f"{label} error:", e)

    # Fuente 2: FXStreet API
    try:
        res = fetch_fxstreet()
        print(f"FXStreet: {len(res)} eventos")
        events.extend(res)
    except Exception as e:
        print("FXStreet error:", e)

    # Deduplicar por dia NY + titulo normalizado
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
