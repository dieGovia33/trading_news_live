#!/usr/bin/env python3
"""Build a USD high-impact / bank-holiday calendar for Dashboard.html.

Sources:
  1) PipAtlas calendar (current week; no key)
  2) TradingView economic calendar API (date-range; US importance==1 or holiday)

Output schema intentionally matches the Dashboard's existing news_combined.json.
"""
from datetime import datetime, timedelta, timezone
from urllib.parse import urlunparse, quote
from concurrent.futures import ThreadPoolExecutor, as_completed
from difflib import SequenceMatcher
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
TIMEOUT = 30
FXSTREET_BASE_URL = "https://calendar-api.fxstreet.com/en/api/v1/eventDates"
FXSTREET_HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Accept": "application/json",
    "Origin": "https://www.fxstreet.com",
    "Referer": "https://www.fxstreet.com/",
}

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
    if raw_impact in ("high", "1", "3", "3.0"):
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


def _is_tv_high_importance(importance_value):
    if isinstance(importance_value, bool):
        return False
    if isinstance(importance_value, (int, float)):
        return importance_value == 1
    raw = str(importance_value or "").strip().lower()
    return raw in ("1", "1.0", "high")


def fetch_tradingview(now=None):
    """TradingView economic calendar API: US events with importance==1 or 'holiday' in title."""
    start, end = date_window(now)
    start_utc = start.astimezone(UTC)
    end_utc = end.astimezone(UTC)

    url = "https://economic-calendar.tradingview.com/events"
    params = {
        "from": start_utc.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        "to": end_utc.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        "countries": "US",
    }
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        ),
        "Accept": "application/json, text/plain, */*",
        "Origin": "https://www.tradingview.com",
        "Referer": "https://www.tradingview.com/economic-calendar/",
    }

    response = requests.get(url, params=params, headers=headers, timeout=TIMEOUT)
    response.raise_for_status()
    payload = response.json()

    if isinstance(payload, list):
        rows = payload
    elif isinstance(payload, dict):
        rows = payload.get("result") or payload.get("events") or payload.get("data") or []
    else:
        raise ValueError("TradingView response had unexpected JSON structure")

    if not isinstance(rows, list):
        raise ValueError("TradingView response has no events list")

    results = []
    for item in rows:
        if not isinstance(item, dict):
            continue
        country = str(item.get("country") or item.get("countryCode") or "").strip().upper()
        if country != "US":
            continue

        title = str(item.get("title") or item.get("name") or "").strip()
        if not title:
            continue

        has_holiday_word = "holiday" in title.lower()
        is_high = _is_tv_high_importance(item.get("importance"))
        if not (is_high or has_holiday_word):
            continue

        date_value = item.get("date") or item.get("dateUtc") or item.get("timestamp")
        dt = parse_datetime(date_value)
        if not dt or not (start_utc <= dt < end_utc):
            continue

        impact = "Holiday" if has_holiday_word else "High"
        ev = make_event(
            title=title,
            date_value=date_value,
            impact=impact,
            forecast=item.get("forecast"),
            previous=item.get("previous"),
            actual=item.get("actual"),
            source="TradingView",
        )
        if ev:
            results.append(ev)

    log.info("TradingView: %d qualifying events", len(results))
    return results



def fxstreet_date_window(now=None):
    """FXStreet range: seven days back through sixty days ahead, in UTC."""
    current = now or datetime.now(UTC)
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)
    current = current.astimezone(UTC)
    return current - timedelta(days=7), current + timedelta(days=60)


def _fx_value(item, *keys):
    lowered = {str(k).lower(): v for k, v in item.items()}
    for key in keys:
        value = lowered.get(key.lower())
        if value is not None:
            return value
    return None


def fetch_fxstreet(now=None):
    """Fetch US high-impact occurrences from the FXStreet calendar API."""
    start_utc, end_utc = fxstreet_date_window(now)
    start_iso = start_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    end_iso = end_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    url = (
        f"{FXSTREET_BASE_URL}/"
        f"{quote(start_iso, safe='-:TZ')}/"
        f"{quote(end_iso, safe='-:TZ')}"
    )
    params = {"volatilities": "HIGH", "countries": "US"}
    response = requests.get(
        url, params=params, headers=FXSTREET_HEADERS, timeout=TIMEOUT
    )
    response.raise_for_status()
    payload = response.json()

    if isinstance(payload, list):
        rows = payload
    elif isinstance(payload, dict):
        rows = (
            payload.get("eventDates") or payload.get("EventDates")
            or payload.get("result") or payload.get("data")
            or payload.get("events") or []
        )
    else:
        raise ValueError("FXStreet response had unexpected JSON structure")
    if not isinstance(rows, list):
        raise ValueError("FXStreet response has no event dates list")

    results = []
    for item in rows:
        if not isinstance(item, dict):
            continue
        country_code = str(
            _fx_value(item, "CountryCode", "countryCode", "Country") or ""
        ).strip().upper()
        currency = str(
            _fx_value(item, "CurrencySymbol", "currencySymbol", "Currency") or ""
        ).strip().upper()
        if country_code not in ("US", "USA") and currency not in ("USD", "$"):
            continue

        title = str(_fx_value(item, "Name", "name", "Title", "title") or "").strip()
        date_value = _fx_value(item, "DateUtc", "dateUtc", "Date", "date")
        dt = parse_datetime(date_value)
        if not title or not dt or not (start_utc <= dt <= end_utc):
            continue

        event_type = str(
            _fx_value(item, "EventTypeDescription", "eventTypeDescription", "Type", "type")
            or ""
        ).strip()
        impact = (
            "Holiday"
            if "holiday" in title.lower() or "holiday" in event_type.lower()
            else "High"
        )
        event = make_event(
            title=title,
            date_value=date_value,
            impact=impact,
            forecast=_fx_value(item, "Consensus", "consensus", "Forecast", "forecast"),
            previous=_fx_value(item, "Previous", "previous"),
            actual=_fx_value(item, "Actual", "actual"),
            source="FXStreet",
        )
        if event:
            results.append(event)

    log.info(
        "FXStreet: %d qualifying events (%s to %s UTC)",
        len(results), start_iso, end_iso
    )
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


def _event_datetime_key(event):
    dt = parse_datetime(event.get("date"))
    if not dt:
        return None
    return dt.replace(microsecond=0).isoformat()


def _titles_equivalent(left, right):
    a = normalize_title(left)
    b = normalize_title(right)
    if not a or not b:
        return False
    if a == b:
        return True
    if min(len(a), len(b)) >= 8 and (a in b or b in a):
        shorter, longer = (a, b) if len(a) <= len(b) else (b, a)
        if len(shorter.split()) >= 2 and len(longer) - len(shorter) <= 24:
            return True
    return SequenceMatcher(None, a, b).ratio() >= 0.88


def _merge_event(existing, incoming):
    fields = ("forecast", "previous", "actual")
    existing_score = sum(existing.get(field) not in (None, "") for field in fields)
    incoming_score = sum(incoming.get(field) not in (None, "") for field in fields)
    if incoming_score > existing_score:
        preferred, secondary = dict(incoming), existing
    else:
        preferred, secondary = dict(existing), incoming

    for field in fields:
        if preferred.get(field) in (None, "") and secondary.get(field) not in (None, ""):
            preferred[field] = str(secondary[field])
    if preferred.get("impact") != "Holiday" and secondary.get("impact") == "Holiday":
        preferred["impact"] = "Holiday"

    source_names = set()
    for record in (existing, incoming):
        for name in str(record.get("source", "")).split("+"):
            name = name.strip()
            if name and name.lower() != "biquote":
                source_names.add(name)
    preferred["source"] = "+".join(sorted(source_names))
    preferred["country"] = "USD"
    return preferred


def deduplicate(events):
    """Deduplicate equivalent titles only when their UTC date/time is identical."""
    unique = []
    for event in purge_biquote_events(events):
        timestamp_key = _event_datetime_key(event)
        if not timestamp_key or not normalize_title(event.get("title")):
            continue

        match_index = None
        for index, existing in enumerate(unique):
            if _event_datetime_key(existing) == timestamp_key and _titles_equivalent(
                existing.get("title"), event.get("title")
            ):
                match_index = index
                break

        if match_index is None:
            normalized = dict(event)
            normalized["country"] = "USD"
            normalized["source"] = str(normalized.get("source") or "Unknown")
            for field in ("forecast", "previous", "actual"):
                normalized[field] = (
                    "" if normalized.get(field) is None else str(normalized[field])
                )
            unique.append(normalized)
        else:
            unique[match_index] = _merge_event(unique[match_index], event)

    return sorted(
        unique,
        key=lambda ev: parse_datetime(ev["date"]) or datetime.max.replace(tzinfo=UTC)
    )


def main():
    now_utc = datetime.now(UTC)
    start, end = date_window(now_utc.astimezone(NY))
    log.info(
        "Fetching calendar sources for %s through %s (NY)",
        start.date(), (end - timedelta(days=1)).date()
    )

    sources = [
        ("PipAtlas", fetch_pipatlas),
        ("TradingView", fetch_tradingview),
        ("FXStreet", fetch_fxstreet),
    ]
    if FALLBACK_URL:
        sources.append((FALLBACK_SOURCE_NAME, fetch_fallback_json))

    fetched = []
    successes = 0
    failures = []

    with ThreadPoolExecutor(max_workers=len(sources)) as executor:
        future_to_name = {
            executor.submit(fetcher, now_utc): source_name
            for source_name, fetcher in sources
        }
        for future in as_completed(future_to_name):
            source_name = future_to_name[future]
            try:
                rows = future.result()
                fetched.extend(rows)
                successes += 1
                log.info("%s fetch completed: %d events", source_name, len(rows))
            except Exception as exc:
                failures.append(source_name)
                log.error("%s fetch failed: %s", source_name, exc)

    if successes == 0:
        raise RuntimeError(
            "All calendar sources failed; refusing to overwrite output with empty data"
        )

    final = deduplicate(fetched)
    with open(OUT_FILE, "w", encoding="utf-8") as file:
        json.dump(final, file, ensure_ascii=False, indent=2)
        file.write("\n")

    log.info(
        "Saved %d unique events to %s (%d/%d sources succeeded; failed: %s)",
        len(final), OUT_FILE, successes, len(sources),
        ", ".join(failures) if failures else "none"
    )


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        log.exception("Update failed: %s", error)
        sys.exit(1)
