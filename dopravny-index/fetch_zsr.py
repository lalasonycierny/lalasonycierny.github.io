#!/usr/bin/env python3
"""Stiahne ŽSR GTFS-Realtime feedy a uloží súhrn do zsr-realtime.json.

Feed (jbb.ghsq.de) neposiela CORS hlavičky, preto ho prehliadač z
lalasonycierny.github.io nevie načítať priamo. Tento skript beží
v GitHub Actions (pozri zsr-realtime.workflow.yml), dekóduje protobuf
len štandardnou knižnicou a výsledok commitne ako JSON vedľa stránky.

Meškanie vlaku = delay prvého (najbližšieho) StopTimeUpdate v TripUpdate.
Skóre zložky Vlaky: 100 - orezaný_priemer_min * 100/60 (0 min = 100,
60 min = 0), rovnaká škála ako denná zložka z idos-meskanie.
"""
import datetime
import json
import statistics
import sys
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

BASE = "https://jbb.ghsq.de/gtfs/zsr"
OUT = Path(__file__).with_name("zsr-realtime.json")


def _varint(buf, i):
    result = shift = 0
    while True:
        byte = buf[i]
        i += 1
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return result, i
        shift += 7


def fields(buf):
    """Minimálny protobuf wire-format dekodér: [(číslo_poľa, wire_type, hodnota)]."""
    i, out = 0, []
    while i < len(buf):
        tag, i = _varint(buf, i)
        num, wire = tag >> 3, tag & 7
        if wire == 0:
            value, i = _varint(buf, i)
        elif wire == 2:
            size, i = _varint(buf, i)
            value, i = buf[i:i + size], i + size
        elif wire == 5:
            value, i = buf[i:i + 4], i + 4
        elif wire == 1:
            value, i = buf[i:i + 8], i + 8
        else:
            raise ValueError(f"neznámy wire type {wire}")
        out.append((num, wire, value))
    return out


def i32(value):
    value &= (1 << 64) - 1
    return value - (1 << 64) if value >= (1 << 63) else value


def fetch(name):
    req = urllib.request.Request(
        f"{BASE}/{name}",
        headers={"User-Agent": "lalasonycierny-dopravny-index/1.0"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read()


def parse_feed(data):
    """Vráti (timestamp hlavičky, zoznam entít ako surové bytes)."""
    timestamp, entities = None, []
    for num, _wire, value in fields(data):
        if num == 1:  # FeedHeader
            for n, _w, v in fields(value):
                if n == 3:
                    timestamp = v
        elif num == 2:  # FeedEntity
            entities.append(value)
    return timestamp, entities


def trip_delays(entities):
    """Prvé meškanie (sekundy) každého vlaku z TripUpdates entít."""
    delays = []
    for entity in entities:
        for num, _w, value in fields(entity):
            if num != 3:  # TripUpdate
                continue
            delay = None
            for n, _w2, v in fields(value):
                if n != 2 or delay is not None:  # prvý StopTimeUpdate
                    continue
                for n2, _w3, v2 in fields(v):
                    if n2 in (2, 3):  # arrival / departure StopTimeEvent
                        for n3, _w4, v3 in fields(v2):
                            if n3 == 1:  # delay
                                delay = i32(v3)
                                break
                    if delay is not None:
                        break
            if delay is not None:
                delays.append(delay)
    return delays


def count_entities(entities, field):
    return sum(1 for e in entities if any(n == field for n, _w, _v in fields(e)))


def main():
    ts, trip_entities = parse_feed(fetch("TripUpdates"))
    delays = trip_delays(trip_entities)
    if not delays:
        print("Žiadne meškania vo feede, JSON sa neprepíše.", file=sys.stderr)
        return 1
    try:
        _ts, alert_entities = parse_feed(fetch("Alerts"))
        alerts = count_entities(alert_entities, 5)
    except Exception as exc:  # Alerts sú doplnkové
        print(f"Alerts nedostupné: {exc}", file=sys.stderr)
        alerts = None
    try:
        _ts, vehicle_entities = parse_feed(fetch("VehiclePositions"))
        vehicles = count_entities(vehicle_entities, 4)
    except Exception as exc:
        print(f"VehiclePositions nedostupné: {exc}", file=sys.stderr)
        vehicles = None

    delays_sorted = sorted(delays)
    capped_mean_min = statistics.mean(min(max(d, 0), 3600) for d in delays) / 60
    now = datetime.datetime.now(datetime.timezone.utc)
    summary = {
        "source": f"{BASE}/TripUpdates",
        "feed_timestamp": ts,
        "fetched_at": now.isoformat(timespec="seconds"),
        "date_local": now.astimezone(ZoneInfo("Europe/Bratislava")).date().isoformat(),
        "trains": len(delays),
        "median_delay_min": round(statistics.median(delays) / 60, 2),
        "mean_delay_min": round(statistics.mean(delays) / 60, 2),
        "capped_mean_delay_min": round(capped_mean_min, 2),
        "p90_delay_min": round(delays_sorted[int(len(delays) * 0.9)] / 60, 2),
        "max_delay_min": round(max(delays) / 60, 2),
        "on_time_share": round(sum(1 for d in delays if d <= 300) / len(delays), 3),
        "delayed_over_15_share": round(sum(1 for d in delays if d > 900) / len(delays), 3),
        "score": round(max(0.0, min(100.0, 100 - capped_mean_min * 100 / 60)), 1),
        "alerts": alerts,
        "vehicle_positions": vehicles,
    }
    OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
