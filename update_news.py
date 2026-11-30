#!/usr/bin/env python3
"""Build a USD high-impact/US bank-holiday calendar for Dashboard.html.

Sources:
  1) PipAtlas calendar (current week; no key)
  2) biquote calendar API (date-range; no key)

Output schema intentionally matches the Dashboard's existing news_combined.json.
"""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from urllib.parse import urlunparse
import json
import logging
import os
import re
import sys
import requests

NY = ZoneInfo("America/New_York")
UTC = timezone.utc
OUT_FILE = os.getenv("NEWS_OUTPUT", "news_combined.json")
UA = "TradingNewsLive/1.0 (economic-calendar updater; GitHub Actions)"
TIMEOUT = 25

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
log = logging.getLogger("news_updater")


def monday_ny(dt=None):
    dt = (dt or datetime.now(NY)).astimezone(NY)
    return (dt - timedelta(days=dt.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)


def date_window(dt=None, weeks_ahead=3):
    start = monday_ny(dt)
    # Include current week and 3 following weeks (28 days, exclusive end).
    end = start + timedelta(days=7 * (weeks_ahead + 1))
    return start, end


def parse_datetime(value):
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        # Calendar timestamps are occasionally unix seconds or milliseconds.
        value = value / 1000 if value > 10_000_000_000 else value
        return datetime.fromtimestamp(value, UTC)
    s = str(value).strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        # Sources may provide naive timestamps; interpret as UTC rather than local runner time.
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def ny_date(value):
    dt = parse_datetime(value)
    return dt.astimezone(NY).date() if dt else None


def normalize_title(value):
    text = re.sub(r"\([^)]*\)", " ", str(value or "")).lower()
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def is_holiday(title, impact=None, event_type=None):
    words = f"{title or ''} {impact or ''} {event_type or ''}".lower()
    return "holiday" in words or "bank holiday" in words or "public holiday" in words


def make_event(title, date_value, impact, forecast="", previous="", actual="", source=""):
    dt = parse_datetime(date_value)
    if not title or not dt:
        return None
    return {
        "title": str(title).strip(),
        "country": "USD",
        "date": dt.isoformat().replace("+00:00", "Z"),
        "impact": "Holiday" if impact == "Holiday" else "High",
        "forecast": "" if forecast is None else str(forecast),
        "previous": "" if previous is None else str(previous),
        "actual": "" if actual is None else str(actual),
        "source": source,
    }


def request_json(url, params=None):
    response = requests.get(
        url,
        params=params,
        headers={"User-Agent": UA, "Accept": "application/json"},
        timeout=TIMEOUT,
    )
    response.raise_for_status()
    return response.json()


def fetch_pipatlas(now=None):
    """PipAtlas publishes a current-week calendar feed, not arbitrary week ranges."""
    # Construct endpoint safely (no date concatenation into the hostname/path).
    url = urlunparse(("https", "pipatlas.com", "/api/calendar", "", "", ""))
    payload = request_json(url)
    if not isinstance(payload, dict):
        raise ValueError("PipAtlas response was not a JSON object")
    if payload.get("stale") is True:
        raise ValueError("PipAtlas marked its calendar feed stale")
    rows = payload.get("events")
    if not isinstance(rows, list):
        raise ValueError("PipAtlas response has no events array")
    start, end = date_window(now)
    results = []
    for item in rows:
        if not isinstance(item, dict):
            continue
        currency = str(item.get("currency", "")).upper()
        impact = str(item.get("impact", "")).strip().lower()
        title = str(item.get("name") or item.get("title") or "").strip()
        date_value = item.get("date") or item.get("timestamp")
        dt = parse_datetime(date_value)
        holiday = is_holiday(title, impact)
        if currency not in ("USD", "ALL") and not holiday:
            continue
        if impact != "high" and not holiday:
            continue
        if not dt or not (start.astimezone(UTC) <= dt < end.astimezone(UTC)):
            continue
        ev = make_event(title, date_value, "Holiday" if holiday else "High", item.get("forecast"), item.get("previous"), item.get("actual"), "PipAtlas")
        if ev:
            results.append(ev)
    log.info("PipAtlas: %d qualifying events (current-week source)", len(results))
    return results


def fetch_biquote(now=None):
    """Biquote date-range calendar: high-impact US releases and holiday rows."""
    start, end = date_window(now)
    base_url = urlunparse(("https", "biquote.io", "/api/calendar", "", "", ""))
    params_base = {
        "countries": "US",
        "from": start.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "to": end.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "limit": 500,
    }
    events = []
    for params in ({**params_base, "importance": "high"}, {**params_base, "type": "holiday"}):
        payload = request_json(base_url, params=params)
        if not isinstance(payload, list):
            raise ValueError("biquote response was not a JSON array")
        for item in payload:
            if not isinstance(item, dict):
                continue
            title = str(item.get("name") or item.get("title") or "").strip()
            date_value = item.get("time") or item.get("date") or item.get("timestamp")
            impact_text = str(item.get("importance") or item.get("impact") or "").lower()
            event_type = str(item.get("type") or "").lower()
            holiday = is_holiday(title, impact_text, event_type) or event_type == "holiday"
            currency = str(item.get("currency") or item.get("countryCode") or item.get("country") or "").upper()
            if currency not in ("USD", "US") and not holiday:
                continue
            if not holiday and impact_text not in ("high", "3", "3.0"):
                continue
            dt = parse_datetime(date_value)
            if not dt or not (start.astimezone(UTC) <= dt < end.astimezone(UTC)):
                continue
            ev = make_event(title, date_value, "Holiday" if holiday else "High", item.get("forecast") or item.get("estimate"), item.get("previous"), item.get("actual"), "biquote")
            if ev:
                events.append(ev)
    log.info("biquote: %d qualifying events (range source)", len(events))
    return events


def deduplicate(events):
    """Deduplicate matching title/day in New York, merging populated numeric fields."""
    grouped = {}
    for ev in events:
        day = ny_date(ev.get("date"))
        title_key = normalize_title(ev.get("title"))
        if not day or not title_key:
            continue
        # Do not collapse distinct named holidays on the same date.
        key_title = title_key
        key = (day.isoformat(), key_title)
        if key not in grouped:
            grouped[key] = dict(ev)
        else:
            existing = grouped[key]
            for field in ("forecast", "previous", "actual"):
                if ev.get(field) not in (None, "") and existing.get(field) in (None, ""):
                    existing[field] = str(ev[field])
            # Preserve source provenance if both feeds contributed.
            sources = set(str(existing.get("source", "")).split("+")) | set(str(ev.get("source", "")).split("+"))
            existing["source"] = "+".join(sorted(s for s in sources if s))
    return sorted(grouped.values(), key=lambda ev: parse_datetime(ev["date"]) or datetime.max.replace(tzinfo=UTC))


def main():
    now = datetime.now(NY)
    start, end = date_window(now)
    log.info("Fetching calendar window %s through %s (NY)", start.date(), (end - timedelta(days=1)).date())
    fetched = []
    successes = 0
    for source_name, fetcher in (("PipAtlas", fetch_pipatlas), ("biquote", fetch_biquote)):
        try:
            rows = fetcher(now)
            fetched.extend(rows)
            successes += 1
        except Exception as exc:
            log.error("%s fetch failed: %s", source_name, exc)
    if successes == 0:
        raise RuntimeError("All calendar sources failed; refusing to overwrite output with empty data")
    final = deduplicate(fetched)
    # No stale events from old JSON are carried forward; the output is rebuilt each run.
    with open(OUT_FILE, "w", encoding="utf-8") as file:
        json.dump(final, file, ensure_ascii=False, indent=2)
        file.write("\n")
    log.info("Saved %d events to %s from %d/%d sources", len(final), OUT_FILE, successes, 2)
    if successes < 2:
        log.warning("Only one source succeeded this run; JSON is partial")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        log.exception("Update failed: %s", error)
        sys.exit(1)
