import json
import os
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from playwright.sync_api import sync_playwright

NY_TZ = ZoneInfo("America/New_York")
OUT_FILE = "news_combined.json"

def norm_title(t):
    s = re.sub(r"\([^)]*\)", "", str(t or "")).lower()
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    return re.sub(r"\s+", " ", s).strip()

def to_ny_date(iso_str):
    dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
    return dt.astimezone(NY_TZ).strftime("%Y-%m-%d")

def parse_ff(items, source_name):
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

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            locale="en-US"
        )
        page = context.new_page()

        # Fuente 1: ForexFactory JSON (Esta semana y proxima semana)
        for url, label in [
            ("https://faireconomy.media", "FF_ThisWeek"),
            ("https://faireconomy.media", "FF_NextWeek"),
        ]:
            try:
                page.goto(url, wait_until="networkidle", timeout=30000)
                raw_txt = page.inner_text("body")
                data = json.loads(raw_txt)
                res = parse_ff(data, label)
                print(f"{label}: {len(res)} eventos")
                events.extend(res)
            except Exception as e:
                print(f"{label} error:", e)

        # Fuente 2: FXStreet API via navegador real
        try:
            now = datetime.now(timezone.utc)
            start = (now - timedelta(days=3)).strftime("%Y-%m-%dT00:00:00Z")
            end = (now + timedelta(days=21)).strftime("%Y-%m-%dT23:59:59Z")
            page.goto("https://fxstreet.com", wait_until="domcontentloaded", timeout=30000)
            fxs_data = page.evaluate("""async ({start, end}) => {
                const u = `https://fxstreet.com{start}/${end}?volatilities=HIGH&countries=US`;
                const r = await fetch(u, { headers: { 'Accept': 'application/json' } });
                return await r.json();
            }""", {"start": start, "end": end})
            fxs_out = []
            for it in (fxs_data if isinstance(fxs_data, list) else []):
                if str(it.get("countryCode", "")).upper() != "US":
                    continue
                if str(it.get("volatility", "")).upper() != "HIGH":
                    continue
                title = str(it.get("name", "")).strip()
                date_str = str(it.get("dateUtc", "")).strip()
                if not title or not date_str:
                    continue
                fxs_out.append({
                    "title": title,
                    "country": "USD",
                    "date": date_str,
                    "impact": "High",
                    "forecast": str(it.get("consensus", "") or ""),
                    "previous": str(it.get("previous", "") or ""),
                    "actual": str(it.get("actual", "") or ""),
                    "source": "FXStreet",
                })
            print(f"FXStreet: {len(fxs_out)} eventos")
            events.extend(fxs_out)
        except Exception as e:
            print("FXStreet error:", e)

        browser.close()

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
