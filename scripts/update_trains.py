#!/usr/bin/env python3
"""Build trains.json: Renfe trains (Cercanias, Media y Larga Distancia) that stop at Castellon de la Plana.

Sources (Renfe Data, CC BY 4.0): the Cercanias GTFS (day by day) and the
Alta Velocidad / Larga y Media Distancia GTFS (used only for dates the first one
does not cover). The station is found by name, so the exact spelling Renfe uses
does not matter ("Castellon de la Plana" / "Castello de la Plana").
"""
import csv, datetime as dt, io, json, re, sys, unicodedata, urllib.request, zipfile

FEEDS = [
    ("cer", "https://ssl.renfe.com/ftransit/Fichero_CER_FOMENTO/fomento_transit.zip"),
    ("ld", "https://ssl.renfe.com/gtransit/Fichero_AV_LD/google_transit.zip"),
]
HOME = None  # canonical stop name, filled in by find_home()


def plain(name):
    return "".join(c for c in unicodedata.normalize("NFD", name.lower()) if unicodedata.category(c) != "Mn")


def is_home(name):
    p = plain(name)
    return p.startswith("castell") and "plana" in p
MIN_TRAINS = 4


def rows(z, name):
    if name not in z.namelist():
        return []
    reader = csv.DictReader(io.StringIO(z.read(name).decode("utf-8-sig")))
    return [{(k or "").strip(): (v or "").strip() for k, v in r.items()} for r in reader]


def tables_from_zip(z):
    return {n: rows(z, n + ".txt") for n in ["stops", "stop_times", "trips", "calendar", "calendar_dates", "routes"]}


def line(trip, routes):
    r = routes.get(trip.get("route_id", ""), {})
    return (r.get("route_short_name") or r.get("route_long_name") or "")[:14]


def day(s):
    return dt.datetime.strptime(s, "%Y%m%d").date()


def clock(s):
    h, m = s.split(":")[:2]
    return f"{int(h)}:{int(m):02d}"


def number(trip_id):
    m = re.search(r"(\d{5})R\d+$", trip_id)
    return m.group(1) if m else re.sub(r"\D", "", trip_id)[:5]


def trips_through_home(t):
    """Yield (number, [(stop_name, time)], set_of_dates), and station coordinates."""
    stops = {s["stop_id"]: s for s in t["stops"]}
    cam = {i for i, s in stops.items() if is_home(s["stop_name"])}
    by = {}
    for r in t["stop_times"]:
        by.setdefault(r["trip_id"], []).append(r)
    keep = {k: v for k, v in by.items() if any(r["stop_id"] in cam for r in v)}
    trips = {x["trip_id"]: x for x in t["trips"] if x["trip_id"] in keep}
    routes = {r["route_id"]: r for r in t["routes"]}
    cal = {c["service_id"]: c for c in t["calendar"]}
    add, rem = {}, {}
    for c in t["calendar_dates"]:
        (add if c["exception_type"] == "1" else rem).setdefault(c["service_id"], set()).add(day(c["date"]))
    names = "monday tuesday wednesday thursday friday saturday sunday".split()
    coords = {}
    out = []
    for trip_id, st in keep.items():
        trip = trips.get(trip_id)
        if not trip:
            continue
        sid = trip["service_id"]
        dates = set(add.get(sid, set()))
        c = cal.get(sid)
        if c:
            d, end = day(c["start_date"]), day(c["end_date"])
            while d <= end:
                if c[names[d.weekday()]] == "1" and d not in rem.get(sid, set()):
                    dates.add(d)
                d += dt.timedelta(days=1)
        st.sort(key=lambda r: int(r["stop_sequence"]))
        seq = []
        for r in st:
            s = stops.get(r["stop_id"])
            if not s:
                continue
            coords[s["stop_name"]] = [round(float(s["stop_lat"]), 6), round(float(s["stop_lon"]), 6)]
            seq.append((s["stop_name"], clock(r["departure_time"] or r["arrival_time"])))
        if dates:
            out.append((number(trip_id), seq, dates, line(trip, routes)))
    return out, coords


def build(feeds, today):
    """feeds: list of (name, tables). The first feed wins for the dates it covers."""
    services, coords, covered = [], {}, set()
    for name, t in feeds:
        trips, c = trips_through_home(t)
        coords.update({k: v for k, v in c.items() if k not in coords})
        feed_dates = set().union(*[x[2] for x in trips]) if trips else set()
        if trips:
            span = (min(feed_dates), max(feed_dates))
        for n, seq, dates, ln in trips:
            use = {d for d in dates if d not in covered}
            if use:
                services.append((n, seq, use, ln))
        if trips:
            d = span[0]
            while d <= span[1]:
                covered.add(d)
                d += dt.timedelta(days=1)
    last = max((max(d) for _, _, d, _ in services), default=today)
    days = max(1, (last - today).days + 1)
    merged = {}
    for n, seq, dates, ln in services:
        key = (n, ln, json.dumps(seq, ensure_ascii=False))
        mask = merged.setdefault(key, ["0"] * days)
        for d in dates:
            i = (d - today).days
            if 0 <= i < days:
                mask[i] = "1"
    trains = [{"n": n, "l": ln, "s": json.loads(seq), "m": "".join(m)} for (n, ln, seq), m in sorted(merged.items()) if "1" in m]
    used = {s for t in trains for s, _ in t["s"]}
    home = next((k for k in coords if is_home(k)), "")
    return {"home": home, "updated": today.isoformat(), "base": today.isoformat(), "days": days,
            "stations": {k: v for k, v in sorted(coords.items()) if k in used}, "trains": trains}


def validate(data):
    week = [t for t in data["trains"] if "1" in t["m"][:7]]
    if len(week) < MIN_TRAINS or not data.get("home"):
        sys.exit(f"Refusing to publish: {len(week)} trains in the next 7 days, station {data.get('home')!r}")


def main():
    today = dt.datetime.now(dt.timezone.utc).date()
    feeds = []
    for name, url in FEEDS:
        req = urllib.request.Request(url, headers={"User-Agent": "castellon-app/1.0"})
        with urllib.request.urlopen(req, timeout=180) as r:
            feeds.append((name, tables_from_zip(zipfile.ZipFile(io.BytesIO(r.read())))))
    data = build(feeds, today)
    validate(data)
    with open("trains.json", "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    print(f"{len(data['trains'])} trains, {data['days']} days from {data['base']}")


if __name__ == "__main__":
    main()
