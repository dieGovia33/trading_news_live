#!/usr/bin/env python3
"""Build a USD high-impact / bank-holiday calendar for Dashboard.html.

Sources:
  1) PipAtlas calendar (current week; no key)
  2) Optional secondary JSON calendar feed via FALLBACK_CALENDAR_URL (no manual title filters)

Output schema intentionally matches the Dashboard's existing news_combined.json.
"""
from datetime import datetime, timedelta, timezone
from urllib.parse import urlunparse
from zoneinfo import ZoneInfo
import json
import logging
import os
import re
import sys
import requests

NY = ZoneInfo("America/New_York")
UTC = timezone.utc
OUT_FILE = os.getenv("NEWS_OUTPUT", "news_combined.json")
FALLBACK_URL = os.getenv("FALLBACK_CALENDAR_URL", "").strip()
FALLBACK_SOURCE_NAME = os.getenv("FALLBACK_SOURCE_NAME", "SecondaryFeed").strip() or "SecondaryFeed"
UA = "TradingNewsLive/1.0 (economic-calendar updater; GitHub Actions)"
TIMEOUT = 25

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
log = logging.getLogger("news_updater")


def monday_ny(dt=None):
    dt = (dt or datetime.now(NY)).astimezone(NY)
    return (dt - timedelta(days=dt.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)


def date_window(dt=None, weeks_ahead=3):
    start = monday_ny(dt)
    # Include current week and following weeks (exclusive end).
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


def classify_source_impact(impact_value=None, event_type=None):
    """Return 'Holiday' or 'High' strictly from source-provided impact/type fields."""
    raw_impact = str(impact_value or "").strip().lower()
    raw_type = str(event_type or "").strip().lower()
    if raw_impact == "holiday" or raw_type == "holiday":
        return "Holiday"
    if raw_impact in ("high", "3", "3.0"):
        return "High"
    return None


def make_event(title, date_value, impact, forecast="", previous="", actual="", source=""):
    if impact not in ("High", "Holiday"):
        return None
    if str(source or "").strip().lower() == "biquote":
        return None
    dt = parse_datetime(date_value)
    if not title or not dt:
        return None
    return {
        "title": str(title).strip(),
        "country": "USD",
        "date": dt.isoformat().replace("+00:00", "Z"),
        "impact": impact,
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
    """PipAtlas calendar feed: take High and Holiday USD events as classified by source."""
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
    start_utc = start.astimezone(UTC)
    end_utc = end.astimezone(UTC)

    results = []
    for item in rows:
        if not isinstance(item, dict):
            continue
        currency = str(item.get("currency", "")).strip().upper()
        classified = classify_source_impact(item.get("impact"), item.get("type"))
        if classified is None:
            continue
        if currency not in ("USD", "ALL"):
            continue
        title = str(item.get("name") or item.get("title") or "").strip()
        date_value = item.get("date") or item.get("timestamp")
        dt = parse_datetime(date_value)
        if not dt or not (start_utc <= dt < end_utc):
            continue
        ev = make_event(
            title=title,
            date_value=date_value,
            impact=classified,
            forecast=item.get("forecast"),
            previous=item.get("previous"),
            actual=item.get("actual"),
            source="PipAtlas",
        )
        if ev:
            results.append(ev)

    log.info("PipAtlas: %d qualifying events", len(results))
    return results

def fetch_fxstreet(now=None):
    """FXStreet public calendar API: US high-impact events."""
    start, end = date_window(now)
    start_str = start.astimezone(UTC).strftime("%Y-%m-%dT00:00:00Z")
    end_str = end.astimezone(UTC).strftime("%Y-%m-%dT23:59:59Z")
    url = urlunparse((
        "https",
        "://fxstreet.com",
        f"/en/api/v1/eventDates/{start_str}/{end_str}",
        "",
        "",
        ""
    ))
    response = requests.get(
        url,
        params={"volatilities": "HIGH", "countries": "US"},
        headers={
            "User-Agent": UA,
            "Accept": "application/json",
            "Referer": "https://fxstreet.com",
            "Origin": "https://fxstreet.com",
        },
        timeout=TIMEOUT,
    )
    response.raise_for_status()
    rows = response.json()
    if not isinstance(rows, list):
        raise ValueError("FXStreet response was not a JSON array")

    results = []
    for item in rows:
        if not isinstance(item, dict):
            continue
        if str(item.get("countryCode", "")).strip().upper() != "US":
            continue
        if str(item.get("volatility", "")).strip().upper() != "HIGH":
            continue
        ev = make_event(
            title=item.get("name"),
            date_value=item.get("dateUtc"),
            impact="High",
            forecast=item.get("consensus"),
            previous=item.get("previous"),
            actual=item.get("actual"),
            source="FXStreet",
        )
        if ev:
            results.append(ev)

    log.info("FXStreet: %d qualifying events", len(results))
    return results

def fetch_fallback_json(now=None):
    """Optional secondary JSON source configured via FALLBACK_CALENDAR_URL."""
    if not FALLBACK_URL:
        return []
    payload = request_json(FALLBACK_URL)
    if isinstance(payload, dict):
        rows = payload.get("events") or payload.get("data") or []
    elif isinstance(payload, list):
        rows = payload
    else:
        raise ValueError("Fallback calendar response had unexpected JSON structure")
    if not isinstance(rows, list):
        raise ValueError("Fallback calendar response has no events list")

    start, end = date_window(now)
    start_utc = start.astimezone(UTC)
    end_utc = end.astimezone(UTC)

    results = []
    for item in rows:
        if not isinstance(item, dict):
            continue
        currency = str(
            item.get("currency") or item.get("countryCode") or item.get("country") or ""
        ).strip().upper()
        if currency not in ("USD", "US", "ALL"):
            continue
        classified = classify_source_impact(
            item.get("impact") or item.get("importance"),
            item.get("type"),
        )
        if classified is None:
            continue
        title = str(item.get("name") or item.get("title") or "").strip()
        date_value = item.get("date") or item.get("time") or item.get("timestamp")
        dt = parse_datetime(date_value)
        if not dt or not (start_utc <= dt < end_utc):
            continue
        ev = make_event(
            title=title,
            date_value=date_value,
            impact=classified,
            forecast=item.get("forecast") or item.get("estimate"),
            previous=item.get("previous"),
            actual=item.get("actual"),
            source=FALLBACK_SOURCE_NAME,
        )
        if ev:
            results.append(ev)

    log.info("%s: %d qualifying events", FALLBACK_SOURCE_NAME, len(results))
    return results


def purge_biquote_events(events):
    """Ensure no legacy or injected biquote records ever survive."""
    if not isinstance(events, list):
        return []
    cleaned = []
    for ev in events:
        if not isinstance(ev, dict):
            continue
        sources = [s.strip() for s in str(ev.get("source", "")).split("+") if s.strip()]
        if any(s.lower() == "biquote" for s in sources):
            continue
        if ev.get("impact") not in ("High", "Holiday"):
            continue
        cleaned.append(ev)
    return cleaned


def deduplicate(events):
    """Deduplicate matching title/day in New York, merging populated numeric fields."""
    grouped = {}
    for ev in purge_biquote_events(events):
        day = ny_date(ev.get("date"))
        title_key = normalize_title(ev.get("title"))
        if not day or not title_key:
            continue
        key = (day.isoformat(), title_key)
        if key not in grouped:
            grouped[key] = dict(ev)
        else:
            existing = grouped[key]
            for field in ("forecast", "previous", "actual"):
                if ev.get(field) not in (None, "") and existing.get(field) in (None, ""):
                    existing[field] = str(ev[field])
            if existing.get("impact") != "Holiday" and ev.get("impact") == "Holiday":
                existing["impact"] = "Holiday"
            sources = set(str(existing.get("source", "")).split("+")) | set(str(ev.get("source", "")).split("+"))
            existing["source"] = "+".join(sorted(s for s in sources if s and s.lower() != "biquote"))
    return sorted(grouped.values(), key=lambda ev: parse_datetime(ev["date"]) or datetime.max.replace(tzinfo=UTC))


def main():
    now = datetime.now(NY)
    start, end = date_window(now)
    log.info("Fetching calendar window %s through %s (NY)", start.date(), (end - timedelta(days=1)).date())

    sources = [("PipAtlas", fetch_pipatlas), ("FXStreet", fetch_fxstreet)]
    if FALLBACK_URL:
        sources.append((FALLBACK_SOURCE_NAME, fetch_fallback_json))

    fetched = []
    successes = 0
    for source_name, fetcher in sources:
        try:
            rows = fetcher(now)
            fetched.extend(rows)
            successes += 1
        except Exception as exc:
            log.error("%s fetch failed: %s", source_name, exc)

    if successes == 0:
        raise RuntimeError("All calendar sources failed; refusing to overwrite output with empty data")

    final = deduplicate(fetched)
    # Rebuild output cleanly without reusing any old or biquote events.
    with open(OUT_FILE, "w", encoding="utf-8") as file:
        json.dump(final, file, ensure_ascii=False, indent=2)
        file.write("\n")

    log.info("Saved %d events to %s from %d/%d sources", len(final), OUT_FILE, successes, len(sources))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        log.exception("Update failed: %s", error)
        sys.exit(1)
