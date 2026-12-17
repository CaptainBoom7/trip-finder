#!/usr/bin/env python3
"""Refresh prices.json from Google Flights and Google Hotels through SerpApi. Standard library only.

  SERPAPI_KEY=... python3 update.py     refresh once
  python3 update.py --serve             refresh if older than 20 hours, then open the site on this computer

The key is read from SERPAPI_KEY or from ~/.trip-finder-key, never from this folder.
"""
import csv, datetime as dt, json, os, pathlib, statistics, sys, time, unicodedata, urllib.error, urllib.parse, urllib.request

ROOT = pathlib.Path(__file__).resolve().parent
API = os.environ.get("SERPAPI_URL", "https://serpapi.com")
OUT, LOG = ROOT / "prices.json", ROOT / "history.csv"
load = lambda p: json.loads(p.read_text("utf-8"))
norm = lambda s: "".join(c for c in unicodedata.normalize("NFKD", s.lower()) if c.isalnum())
day = dt.date.fromisoformat


def key():
    f = pathlib.Path.home() / ".trip-finder-key"
    k = os.environ.get("SERPAPI_KEY", "").strip() or (f.read_text().strip() if f.exists() else "")
    if not k:
        sys.exit("No SerpApi key. Add the SERPAPI_KEY secret on GitHub, or save the key in ~/.trip-finder-key.")
    return k


def get(path, k, **q):
    """One request. Errors never include the URL, because the URL holds the key."""
    url = f"{API}/{path}?{urllib.parse.urlencode({**q, 'api_key': k})}"
    for n in range(2):
        try:
            with urllib.request.urlopen(url, timeout=90) as r:
                d = json.load(r)
            break
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise RuntimeError("SerpApi rejected the key") from None
            err = f"HTTP {e.code}"
        except (OSError, ValueError) as e:
            err = type(e).__name__
        if n:
            raise RuntimeError(err)
        time.sleep(3)
    if d.get("error") and not any(d.get(x) for x in ("deals", "destinations", "properties")):
        raise RuntimeError(str(d["error"])[:200])
    return d


def base(c):
    return dict(departure_id=c["departure_id"], currency=c["currency"], gl=c["gl"], hl="en")


def fare(x, a, b, price, regions, area, today):
    if not (isinstance(price, (int, float)) and price > 0 and a and b and today.isoformat() < a < b):
        return None
    land = x.get("country") or x["name"]
    return {"place": x["name"], "country": land, "region": regions.get(norm(land), area or "Other"), "dep": a, "ret": b,
            "price": price, "usual": x.get("average_price"), "stops": x.get("stops", x.get("number_of_stops")),
            "minutes": x.get("flight_duration"), "airline": x.get("airline"), "src": "Google Flights", "checked": today.isoformat()}


def deals(weekend, c, k, regions, today):
    """Worldwide deals with Google's usual price, for trips of a week or a weekend."""
    d = get("search.json", k, engine="google_flights_deals", travel_duration=2 if weekend else 1, **base(c))
    return [fare(x, x.get("outbound_date"), x.get("return_date"), x.get("price"), regions, None, today) for x in d.get("deals", [])]


def explore(area, c, k, regions, today):
    """Cheapest dates in the next six months for every city Google lists in one region."""
    d = get("search.json", k, engine="google_travel_explore", arrival_area_id=c["areas"][area], travel_duration=2, travel_mode=1, **base(c))
    return [fare(x, x.get("start_date"), x.get("end_date"), x.get("flight_price"), regions, area, today) for x in d.get("destinations", [])]


def usual_from_history(today):
    """Median price per place over the last 180 days, for places seen on at least 10 different days."""
    seen = {}
    if LOG.exists():
        with LOG.open(encoding="utf-8", newline="") as f:
            for r in csv.DictReader(f):
                if (today - day(r["checked"])).days <= 180:
                    seen.setdefault(norm(r["place"] + r["country"]), {}).setdefault(r["checked"], []).append(float(r["price"]))
    return {p: statistics.median(min(v) for v in d.values()) for p, d in seen.items() if len(d) >= 10}


def stay(place, country, a, b, c, k):
    """Cheapest stay rated 3.5+ with at least 20 reviews. Totals under a quarter of the median are treated as listing errors."""
    d = get("search.json", k, engine="google_hotels", q=f"{place}, {country}", check_in_date=a, check_out_date=b,
            adults=1, currency=c["currency"], gl=c["gl"], hl="en", sort_by=3, rating=7)
    rows = []
    for x in d.get("properties", []):
        t = x.get("total_rate") or {}
        v = t.get("extracted_after_taxes_fees") or t.get("extracted_lowest")
        if v and (x.get("reviews") or 0) >= 20 and (x.get("overall_rating") or 0) >= 3.5:
            rows.append((v, x))
    if not rows:
        return None
    floor = statistics.median(v for v, _ in rows) / 4
    v, x = min((r for r in rows if r[0] >= floor), key=lambda r: r[0])
    return {"name": x["name"], "rating": x["overall_rating"], "night": round(v / (day(b) - day(a)).days, 2),
            "taxes": bool((x.get("total_rate") or {}).get("extracted_after_taxes_fees"))}


def next_tuesday(today):
    d = today + dt.timedelta(21)
    return d + dt.timedelta((1 - d.weekday()) % 7)


def refresh():
    c, g, k = load(ROOT / "config.json"), load(ROOT / "ground.json"), key()
    old = load(OUT) if OUT.exists() else {"trips": [], "stays": {}}
    today = dt.date.today()
    try:
        left = get("account.json", k).get("total_searches_left")
    except RuntimeError as e:
        if "rejected" in str(e):
            sys.exit(str(e))
        left = None
    budget = (left if left is not None else 10**6) - c["keep_searches_in_reserve"]
    if budget < 1:
        sys.exit(f"Only {left} searches left this month, so prices were not refreshed.")

    regions = {norm(n): r for r, names in load(ROOT / "regions.json").items() for n in names}
    done = old.get("areas_checked", {})
    turn = sorted(c["areas"], key=lambda a: done.get(a, ""))[:c["areas_per_run"]]  # regions take turns, oldest first
    jobs = [("deals", lambda: deals(False, c, k, regions, today)), ("weekend deals", lambda: deals(True, c, k, regions, today))]
    jobs += [(a, lambda a=a: explore(a, c, k, regions, today)) for a in turn]

    stale = (today - dt.timedelta(c["forget_after_days"])).isoformat()
    best = {norm(t["place"] + t["country"]): t for t in old["trips"] if t["dep"] > today.isoformat() and t.get("checked", "") >= stale}
    notes, ok, fresh = [], 0, set()
    for name, job in jobs[:budget]:
        budget -= 1
        try:
            rows = [t for t in job() if t]
            if not rows:
                raise RuntimeError("no fares returned")
        except RuntimeError as e:
            notes.append(f"{name}: {e}")
            continue
        ok += 1
        if name in c["areas"]:
            done[name] = today.isoformat()
        for t in rows:
            n = norm(t["place"] + t["country"])
            o = best.get(n)
            if n in fresh and o["price"] <= t["price"]:
                o["usual"] = o.get("usual") or t["usual"]
                continue
            best[n] = {**t, "usual": t["usual"] or (o["usual"] if o and (n in fresh or o["dep"] == t["dep"]) else None)}
            fresh.add(n)
    if not ok:
        sys.exit("Nothing could be refreshed, so the old prices stay. " + "; ".join(notes))
    own = usual_from_history(today)
    for n, t in best.items():
        t["usual"] = t.get("usual") or own.get(n)
    trips = sorted(best.values(), key=lambda t: t["price"])

    stays, home = old.get("stays", {}), c["home_country"]
    tue = next_tuesday(today)
    want = [(x["place"], x["country"], tue.isoformat(), (tue + dt.timedelta(g["nights"])).isoformat()) for x in g["trips"]]
    for local in (True, False):
        want += [(t["place"], t["country"], t["dep"], t["ret"])
                 for t in [t for t in trips if (t["country"] == home) == local][:c["keep_per_group"]]]
    want = list({norm(w[0] + w[1]): w for w in want}.values())
    want.sort(key=lambda w: stays.get(norm(w[0] + w[1]), {}).get("checked", ""))  # never checked first, then oldest
    for place, country, a, b in want[:max(0, min(c["hotels_per_run"], budget))]:
        try:
            s = stay(place, country, a, b, c, k)
            prev = stays.get(norm(place + country), {})
            stays[norm(place + country)] = {**(s or prev), "checked": today.isoformat()}
        except RuntimeError as e:
            notes.append(f"stay in {place}: {e}")

    new = {"updated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes"), "home": c["home"], "home_country": home,
           "currency": c["currency"], "ground_from": tue.isoformat(), "areas_checked": done, "ground": g, "trips": trips,
           "stays": stays, "notes": notes}
    tmp = OUT.with_suffix(".tmp")
    tmp.write_text(json.dumps(new, ensure_ascii=False, indent=1), "utf-8")
    tmp.replace(OUT)
    head = not LOG.exists()
    with LOG.open("a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if head:
            w.writerow(["checked", "place", "country", "depart", "return", "price", "currency", "stops", "airline"])
        w.writerows([today, t["place"], t["country"], t["dep"], t["ret"], t["price"], c["currency"], t["stops"], t["airline"]] for t in trips if norm(t["place"] + t["country"]) in fresh)
    print(f"{len(fresh)} fares refreshed, {len(trips)} places listed, {ok} of {len(jobs)} fare searches worked. " + "; ".join(notes))


def serve():
    import functools, http.server, webbrowser
    if not OUT.exists() or time.time() - dt.datetime.fromisoformat(load(OUT)["updated"]).timestamp() > 20 * 3600:
        try:
            refresh()
        except SystemExit as e:
            print(e)
    h = functools.partial(http.server.SimpleHTTPRequestHandler, directory=ROOT)
    with http.server.ThreadingHTTPServer(("127.0.0.1", 8000), h) as s:
        print("Open http://localhost:8000  (Ctrl+C to stop)")
        webbrowser.open("http://localhost:8000")
        s.serve_forever()


if __name__ == "__main__":
    serve() if "--serve" in sys.argv else refresh()
