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
tidy = lambda land, place: place if land == "Caribbean Netherlands" else land.replace("St. ", "Saint ")  # one spelling per country



def sane(a, b, minutes):
    """False when flying there takes more than a quarter of the whole trip."""
    return (minutes or 0) <= (day(b) - day(a)).days * 1440 / 4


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
    if "returned any results" in str(d.get("error")) or "mpty results" in str(d.get("error")):
        raise Empty("no results")
    if d.get("error") and not any(d.get(x) for x in ("deals", "destinations", "properties")):
        raise RuntimeError(str(d["error"])[:200])
    return d


class Empty(RuntimeError):
    """The search worked but listed nothing."""


def fare(x, a, b, price, regions, area, today):
    if not (isinstance(price, (int, float)) and price > 0 and a and b and today.isoformat() < a < b and sane(a, b, x.get("flight_duration"))):
        return None
    land, usual = tidy(x.get("country") or x["name"], x["name"]), x.get("average_price")
    return {"place": x["name"], "country": land, "region": regions.get(norm(land), area or "Other"), "dep": a, "ret": b,
            "price": price, "usual": usual if usual and usual <= 2.5 * price else None, "stops": x.get("stops", x.get("number_of_stops")),
            "minutes": x.get("flight_duration"), "airline": x.get("airline"), "src": "Google Flights", "checked": today.isoformat()}


def deals(short, origin, c, k, regions, today):
    """Worldwide deals with Google's usual price, for trips of a week or of 2 to 5 days."""
    d = get("search.json", k, engine="google_flights_deals", departure_id=origin, currency=c["currency"], gl=c["gl"], hl="en",
            **({"trip_length": "2,5"} if short else {"travel_duration": 1}))
    return [fare(x, x.get("outbound_date"), x.get("return_date"), x.get("price"), regions, None, today) for x in d.get("deals", [])]


def explore(area, origin, c, k, regions, today):
    """Cheapest dates in the next six months for every city Google lists in one region."""
    d = get("search.json", k, engine="google_travel_explore", departure_id=origin, arrival_area_id=c["areas"][area], travel_duration=2,
            travel_mode=1, currency=c["currency"], gl=c["gl"], hl="en")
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

    regions = {norm(tidy(n, n)): r for r, names in load(ROOT / "regions.json").items() for n in names}
    done, use, rest = old.get("areas_checked", {}), old.get("origin_used", {}), old.get("resting", {})
    ago = lambda n: (today - dt.timedelta(n)).isoformat()
    wide = [n for n in ("week deals", "short deals") if rest.get(n, "") <= ago(7)]  # a deals search that found nothing rests for a week
    turn = sorted(c["areas"], key=lambda a: done.get(a, ""))[:c["areas_per_run"] + 2 - len(wide)]  # regions take turns, oldest first

    best = {norm(t["place"] + t["country"]): t for t in old["trips"]
            if t["dep"] > today.isoformat() and t.get("checked", "") >= ago(c["forget_after_days"]) and sane(t["dep"], t["ret"], t["minutes"])}
    origins, notes, ok, fresh = [c["departure_id"], c["airports"]], [], 0, {}
    for name in wide + turn:
        rows, why, first = [], "not searched, monthly limit is close", use.get(name, 0)
        for i in (first, 1 - first):  # the same place by its other name, only if the first finds nothing
            if budget < 1:
                break
            budget -= 1
            try:
                a = (origins[i], c, k, regions, today)
                rows = [t for t in (explore(name, *a) if name in c["areas"] else deals(name == "short deals", *a)) if t]
                why = "no results"
            except Empty:
                why = "no results"
            except RuntimeError as e:
                why = str(e)
                break
            if rows:
                use[name] = i
                break
        if rows or why == "no results":
            (done if name in c["areas"] else rest)[name] = "" if rows and name not in c["areas"] else today.isoformat()
        if not rows:
            notes.append(f"{name}: {why}")
            continue
        ok += 1
        for t in rows:
            n = norm(t["place"] + t["country"])
            f = fresh.get(n)
            if not f or t["price"] < f["price"]:
                fresh[n] = {**t, "usual": t["usual"] or (f or {}).get("usual")}
            else:
                f["usual"] = f["usual"] or t["usual"]
    for n, t in fresh.items():  # a cheaper fare seen in the last 3 days stays, on its own dates
        o = best.get(n)
        if not (o and o["price"] < t["price"] and o["checked"] >= ago(3)):
            best[n] = {**t, "usual": t["usual"] or (o["usual"] if o and o["dep"] == t["dep"] else None)}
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
           "currency": c["currency"], "ground_from": tue.isoformat(), "areas_checked": done, "origin_used": use, "resting": rest, "ground": g, "trips": trips,
           "stays": stays, "notes": notes}
    tmp = OUT.with_suffix(".tmp")
    tmp.write_text(json.dumps(new, ensure_ascii=False, indent=1), "utf-8")
    tmp.replace(OUT)
    head = not LOG.exists()
    with LOG.open("a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if head:
            w.writerow(["checked", "place", "country", "depart", "return", "price", "currency", "stops", "airline"])
        w.writerows([today, t["place"], t["country"], t["dep"], t["ret"], t["price"], c["currency"], t["stops"], t["airline"]] for t in fresh.values())
    print(f"{len(fresh)} fares refreshed, {len(trips)} places listed, {ok} of {len(wide) + len(turn)} fare searches worked. " + "; ".join(notes))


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
