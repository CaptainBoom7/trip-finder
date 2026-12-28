#!/usr/bin/env python3
"""Refresh prices.json from Google Flights and Google Hotels through SerpApi. Standard library only.

  SERPAPI_KEY=... python3 update.py     refresh once
  UNSPLASH_KEY=... python3 update.py --photos add Unsplash photos (5 to 8 a place) for places that have too few, or old ones
  python3 update.py --tags                    score each place for beaches, nightlife, nature and more, from Wikivoyage
  python3 update.py --places                  write places.json: every city with an airport, for "leaving from"
  python3 update.py --card                    make card.png and caption.txt: today's best trip, ready to post
  python3 update.py --serve             refresh if older than 20 hours, then open the site on this computer

The keys are read from SERPAPI_KEY and UNSPLASH_KEY, or from ~/.trip-finder-key and ~/.trip-finder-unsplash, never from this folder.
"""
import csv, re, datetime as dt, json, os, pathlib, statistics, sys, time, unicodedata, urllib.error, urllib.parse, urllib.request

ROOT = pathlib.Path(__file__).resolve().parent
API = os.environ.get("SERPAPI_URL", "https://serpapi.com")
OUT, LOG, PHOTOS = ROOT / "prices.json", ROOT / "history.csv", ROOT / "photos.json"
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


def stay(place, country, a, b, c, k, inclusive=False):
    """Cheapest stay, or all-inclusive resort per person with two sharing, rated 3.5+ with at least 20 reviews. Totals under a quarter of the median are treated as listing errors."""
    d = get("search.json", k, engine="google_hotels", q=f"{place}, {country}", check_in_date=a, check_out_date=b,
            adults=2 if inclusive else 1, currency=c["currency"], gl=c["gl"], hl="en", sort_by=3, rating=7, **({"amenities": 52} if inclusive else {}))
    rows = []
    for x in d.get("properties", []):
        t = x.get("total_rate") or {}
        v = t.get("extracted_after_taxes_fees") or t.get("extracted_lowest")
        if v and (x.get("reviews") or 0) >= 20 and (x.get("overall_rating") or 0) >= 3.5 and not re.search(r"\b(women|woman|female|ladies|girls)\b", x.get("name") or "", re.I):  # not a women-only hostel as everyone's default
            rows.append((v / (2 if inclusive else 1), x))
    if not rows:
        return None
    floor = statistics.median(v for v, _ in rows) / 4
    v, x = min((r for r in rows if r[0] >= floor), key=lambda r: r[0])
    return {"name": x["name"], "rating": x["overall_rating"], "night": round(v / (day(b) - day(a)).days, 2),
            "source": next((p.get("source") for p in x.get("prices") or []), None),
            "taxes": bool((x.get("total_rate") or {}).get("extracted_after_taxes_fees"))}


def next_tuesday(today):
    d = today + dt.timedelta(21)
    return d + dt.timedelta((1 - d.weekday()) % 7)


def fx(base):
    """Daily reference exchange rates (free, no key) so visitors can see prices in their own currency."""
    try:
        req = urllib.request.Request(f"https://api.frankfurter.dev/v1/latest?base={urllib.parse.quote(base)}", headers={"User-Agent": "ElectiveTravels/1.0"})
        with urllib.request.urlopen(req, timeout=30) as r:
            d = json.load(r)
        rates = {k: v for k, v in d["rates"].items() if re.fullmatch(r"[A-Z]{3}", k) and isinstance(v, (int, float)) and v > 0}
        return {"base": base, "date": d.get("date"), "rates": rates} if rates else None
    except (urllib.error.URLError, TimeoutError, ValueError, KeyError, TypeError) as e:
        print("Exchange rates not updated:", e)
        return None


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
        budget -= 1
        try:
            s = stay(place, country, a, b, c, k)
            prev = stays.get(norm(place + country), {})
            stays[norm(place + country)] = {**(s or prev), "checked": today.isoformat()}
        except RuntimeError as e:
            notes.append(f"stay in {place}: {e}")

    # all-inclusive: the cheapest sunny flights of 4 to 10 nights, each with a resort for the same dates
    packs = {n: p for n, p in old.get("packs", {}).items() if p.get("dep", "9") > today.isoformat() and p["checked"] >= ago(c["forget_after_days"])}
    sun = [t for t in trips if t["region"] in c["package_regions"] and 4 <= (day(t["ret"]) - day(t["dep"])).days <= 10][:c["package_places"]]
    sun.sort(key=lambda t: packs.get(norm(t["place"] + t["country"]), {}).get("checked", ""))
    for t in sun[:max(0, min(c["packages_per_run"], budget))]:
        try:
            s = stay(t["place"], t["country"], t["dep"], t["ret"], c, k, True)
        except Empty:
            s = None
        except RuntimeError as e:
            notes.append(f"resort in {t['place']}: {e}")
            continue
        seen = {"place": t["place"], "country": t["country"], "checked": today.isoformat()}
        packs[norm(t["place"] + t["country"])] = {**seen, "hotel": s["name"], "rating": s["rating"], "source": s["source"], "dep": t["dep"], "ret": t["ret"],
                                                  "flight": t["price"], "stay": round(s["night"] * (day(t["ret"]) - day(t["dep"])).days, 2)} if s else seen
    sellers = [x for x in old.get("sellers", []) if x["dep"] > today.isoformat() and x["checked"] >= ago(10)]

    new = {"updated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes"), "home": c["home"], "home_country": home,
           "currency": c["currency"], "ground_from": tue.isoformat(), "areas_checked": done, "origin_used": use, "resting": rest, "ground": g, "trips": trips,
           "stays": stays, "packs": packs, "sellers": sellers, "photos": old.get("photos", {}), "notes": notes,
           "fx": fx(c["currency"]) or old.get("fx")}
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


UX = os.environ.get("UNSPLASH_URL", "https://api.unsplash.com")
PARTY = set("cancun puntacana miami lasvegas neworleans nashville montreal barcelona berlin amsterdam eivissa ibiza mykonos budapest prague lisbon madrid "
            "london dublin playadelcarmen tulum puertovallarta cabosanlucas sanjosedelcabo montegobay negril nassau havana panamacity cartagena medellin "
            "riodejaneiro buenosaires saopaulo bangkok phuket denpasar seoul tokyo dubai telaviv belgrade split krakow athens newyork losangeles chicago "
            "austin fortlauderdale orlando sanjuan santodomingo mexicocity guadalajara bogota manila singapore hongkong paris malaga valencia seville "
            "sevilla palma zagreb sofia bucharest riga tallinn reykjavik edinburgh manchester liverpool glasgow quebeccity vancouver halifax".split())
SAME_NAME = set("london windsor kingston paris hamilton cambridge sydney victoria perth birmingham manchester dover athens rome florence waterloo "
                "brunswick richmond berlin dublin toledo valencia cordoba stjohns saintjohn portland worcester montrose".split())  # places in Canada/US that share a famous name
AMBIG = set("manta liberia regina victoria nice split bath reading mobile orange phoenix montrose worcester kingston hamilton florence santiago "
            "georgetown concepcion salvador colon cordoba valencia trinidad".split())  # names that are also common words or other places: the photo must name the country too
SCENE = re.compile(r"beach|night|skyline|cityscape|aerial|drone|sunset|sunrise|dusk|panoram|view|coast|bay\b|harbou?r|marina|old town|street|plaza|square|island|"
                   r"mountain|lake|waterfall|cliff|ocean|sea\b|lagoon|resort|pool|neon|lights|bridge|downtown|tower|castle|palace|temple|ruins|market", re.I)
PEOPLE = re.compile(r"\b(woman|women|man|men|girl|boy|couple|portrait|selfie|model|posing|bride|groom|child|kid|baby|person|people)\b", re.I)
BAD = re.compile(r"airport|terminal|airplane|aeroplane|\bplanes?\b|aircraft|runway|(?<!neon )\bsigns?\b|signage|logo|\bmaps?\b|menu|document|passport|ticket|screenshot|\btext\b|poster|flag\b|"
                 r"underwater|turtle|stingray|manta ray|\bfish|close-?up|macro|\bcranes?\b|construction|parking|\bcars?\b|vehicle|cadillac|truck|portrait|selfie|"
                 r"\bfood\b|\bdish\b|plate|coffee|\bcups?\b|\bdogs?\b|\bcats?\b|\bbirds?\b|insect|flower|\bleaf\b|texture|pattern|abstract|toy|pi[ñn]ata", re.I)  # not what sells a trip
NIGHT = re.compile(r"night|club|\bbars?\b|\bpubs?\b|party|neon|concert|festival|\bdj\b|disco|crowd|lights", re.I)


def unsplash(q, k, page=1):
    """One Unsplash search: (results, searches left this hour, hourly limit)."""
    req = urllib.request.Request(f"{UX}/search/photos?" + urllib.parse.urlencode({"query": q, "orientation": "landscape", "per_page": 30, "content_filter": "high", "page": page}),
                                 headers={"Authorization": f"Client-ID {k}", "Accept-Version": "v1", "User-Agent": "trip-finder/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=40) as r:
            h = r.headers
            return json.load(r).get("results", []), int(h.get("X-Ratelimit-Remaining") or 99), int(h.get("X-Ratelimit-Limit") or 50)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Unsplash said {e.code}" + (" (check the UNSPLASH_KEY secret)" if e.code in (401, 403) else " (hourly limit)" if e.code == 429 else ""))
    except (OSError, ValueError) as e:  # dropped connection or bad reply: stop searching this run, keep what was found
        raise RuntimeError(f"Unsplash could not be reached: {e}")


CANDS = ROOT / "candidates.json"
pid = lambda u: (re.search(r"/photo-([\w-]+)", u or "") or [0, ""])[1]  # a photo's id, taken from its address


def picks(c):
    """Your yes and no votes from the photo review page, kept by the Cloudflare helper: {place: {"y": [[url, name, colour, user, id]], "n": [ids]}}."""
    api = str((c.get("site") or {}).get("api") or "").rstrip("/")
    if not re.match(r"https://|http://127\.0\.0\.1[:/]", api):
        return {}
    try:
        with urllib.request.urlopen(urllib.request.Request(api + "/picks", headers={"User-Agent": "trip-finder/1.0"}), timeout=30) as r:
            d = json.load(r)
        return {k: v for k, v in d.items() if isinstance(v, dict)} if isinstance(d, dict) else {}
    except (urllib.error.URLError, TimeoutError, ValueError) as e:
        print("Photo votes not read:", e)
        return {}


def photos():
    """At least 5 professional, free-to-use photos from Unsplash per place: scenery first, a nightlife shot for party cities."""
    f = pathlib.Path.home() / ".trip-finder-unsplash"
    k = os.environ.get("UNSPLASH_KEY", "").strip() or (f.read_text().strip() if f.exists() else "")
    if not k:
        sys.exit("No Unsplash key. Add the UNSPLASH_KEY secret on GitHub, or save the key in ~/.trip-finder-unsplash.")
    c, d, today = load(ROOT / "config.json"), load(OUT), dt.date.today()
    have = load(PHOTOS) if PHOTOS.exists() else d.get("photos", {})  # photos live in their own file, so the hourly photo run never touches prices
    block = {str(b).strip() for b in c.get("photo_block", []) if str(b).strip()}
    blocked = lambda u: "/flagged/" in u or any(b in u for b in block)
    for v in have.values():  # photos someone marked as not showing the place go for good
        keep = [x for x in v.get("p", []) if not blocked(x[0])]
        if len(keep) < len(v.get("p", [])):
            v["p"], v["n"] = keep, 0
    votes, cands = picks(c), (load(CANDS) if CANDS.exists() else {})
    reviewed = lambda kk: bool((votes.get(kk) or {}).get("y") or (votes.get(kk) or {}).get("n"))
    voted = lambda kk: {str(x[4]) for x in (votes.get(kk) or {}).get("y", []) if len(x) > 4} | {str(i) for i in (votes.get(kk) or {}).get("n", [])}
    approve = c.get("photos_need_approval", True)
    if approve:  # nothing goes on the site until you say yes: earlier automatic picks become photos to review instead
        for kk in [x for x in have if not reviewed(x)]:
            cc = cands.setdefault(kk, {"pg": 1, "c": []})
            ids = {pid(x[0]) for x in cc["c"]}
            cc["c"] = ([(list(x[:4]) + ["", "", "", ""])[:4] + ["", ""] for x in have[kk].get("p", []) if pid(x[0]) not in ids] + cc["c"])[:30]
            del have[kk]
    ap = json.loads(re.search(r"const AP=(\{.*?\});", (ROOT / "index.html").read_text("utf-8")).group(1))
    lum = lambda h: (lambda r, g, b: (.299 * r + .587 * g + .114 * b) / 255)(*[int(h[i:i + 2], 16) for i in (1, 3, 5)]) if re.fullmatch(r"#[0-9a-fA-F]{6}", h or "") else .5
    old, retry = (today - dt.timedelta(c.get("photos_refresh_days", 90))).isoformat(), (today - dt.timedelta(7)).isoformat()
    want_n, keep_n = c.get("photos_min", 5), c.get("photos_max", 8)
    off = lambda t: 1 - t["price"] / t["usual"] if t.get("usual") else 0
    places = [(t["place"], t["country"], "") for t in sorted(d["trips"], key=lambda t: (-(off(t) >= .15), t["price"]))]
    places += [(t["place"], t["country"], t.get("where", "")) for t in d.get("ground", {}).get("trips", [])]
    places += [(x["place"], x["country"], "") for x in d.get("sellers", []) + list(d.get("packs", {}).values())]
    todo, seen = [], set()
    for p, co, where in places:
        kk, h = norm(p + co), have.get(norm(p + co))
        if kk in seen:
            continue
        seen.add(kk)
        auto = not approve and not reviewed(kk) and (not h or h.get("n") != 3 or h["checked"] < old or (len(h["p"]) < want_n and h["checked"] < retry))
        cc = cands.get(kk)  # photos for you to review: needed once per place, and again when you have voted on them all without 5 yeses
        more = cc is None or (not cc.get("c") and cc.get("pg", 1) < 8) or (reviewed(kk) and len(votes[kk].get("y", [])) < want_n and all(pid(x[0]) in voted(kk) for x in cc.get("c", [])))
        if auto or more:
            todo.append((p, co, where, auto))
    todo.sort(key=lambda x: (not reviewed(norm(x[0] + x[1])), bool((cands.get(norm(x[0] + x[1])) or {}).get("c")) or len((have.get(norm(x[0] + x[1])) or {}).get("p", [])) >= 3, not x[3]))  # places you are reviewing, then places with nothing to show
    cap, calls, left, limit, done = c.get("photo_searches_per_run", 4000), 0, 99, 50, 0
    text = lambda x: " ".join([x.get("description") or "", x.get("alt_description") or "", x.get("slug") or "",
                               *[t.get("title", "") for t in x.get("tags") or []]])
    bare = sum(1 for p, co, _, _ in todo if not (have.get(norm(p + co)) or {}).get("p"))
    for p, co, where, auto in todo:
        if calls >= cap or left <= 1:
            break
        had = bool((have.get(norm(p + co)) or {}).get("p"))
        bare -= 0 if had else 1
        name = p.split(",")[0].strip()
        want, home = norm(name), co in ("Canada", "United States")
        state = ((ap.get(norm(p + co)) or "").split(":") + ["", ""])[1].split(", ")[1:2]
        hint = norm(state[0] if state else where or co) if want in SAME_NAME | AMBIG and (home or want in AMBIG) else ""
        fits = lambda x: want in norm(text(x)) and (not hint or hint in norm(text(x))) and 1.3 <= x["width"] / max(x["height"], 1) <= 2.4 \
            and str((x.get("urls") or {}).get("raw", "")).startswith("https://images.unsplash.com/photo-") and not BAD.search(text(x)) \
            and not blocked(x["urls"]["raw"]) and lum(x.get("color")) >= .06
        party = want in PARTY and not (home and want in SAME_NAME)
        queries = [f"{name} {where or co}"] + ([f"{name} nightlife"] if party else []) + [f"{name} {hint or 'city'}", f"{name} {hint} travel".replace("  ", " ")]
        got, night, ids, kk = [], [], set(), norm(p + co)
        n = 1 if auto or kk not in cands else cands[kk].get("pg", 1) + 1  # how many times this place has been searched for review photos
        page = 1 if n == 1 else (n - 1) // len(queries) + 1
        if not auto:
            queries = [queries[(n - 1) % len(queries)]]  # one search: each new try uses the next wording, then the next page of results
        try:
            for i, q in enumerate(queries):
                if (i and len(got) + len(night) >= keep_n and "nightlife" not in q) or calls >= cap or left <= 1:
                    break
                if i and left - 1 <= min(bare, cap - calls):  # more searches here would leave places with no photo at all
                    break
                calls += 1
                res, left, limit = unsplash(q, k, page)
                for x in res:
                    if x["id"] in ids or not fits(x):
                        continue
                    ids.add(x["id"])
                    (night if "nightlife" in q and NIGHT.search(text(x)) else got).append(x)
        except RuntimeError as e:
            print(f"Photos stopped after {done} places: {e}")
            break
        except (urllib.error.URLError, TimeoutError, ValueError) as e:
            print(f"Photos for {p}: {e}")
            continue
        got.sort(key=lambda x: (2 if SCENE.search(text(x)) else 0) - (3 if PEOPLE.search(text(x)) else 0), reverse=True)
        no = {str(i) for i in (votes.get(kk) or {}).get("n", [])}
        old_c = [x for x in (cands.get(kk) or {}).get("c", []) if pid(x[0]) not in no]
        new_c = [[x["urls"]["raw"], ((x.get("user") or {}).get("name") or "")[:40], x.get("color") or "", (x.get("user") or {}).get("username") or "",
                  (x.get("links") or {}).get("download_location", ""), (x.get("alt_description") or x.get("description") or "")[:90]] for x in night + got]
        have_ids = {pid(x[0]) for x in old_c}
        cands[kk] = {"pg": n, "c": (old_c + [x for x in new_c if pid(x[0]) not in have_ids and pid(x[0]) not in no])[:30]}
        if not auto:
            done += 1
            continue
        pick, by = [], {}
        for x in [y for y in got if SCENE.search(text(y)) and not PEOPLE.search(text(y)) and lum(y.get("color")) >= .1]:  # only views of the place itself
            u = (x.get("user") or {}).get("username", "")
            if by.get(u, 0) < 2:  # no more than 2 photos from one photographer, so they are not near-copies
                by[u] = by.get(u, 0) + 1
                pick.append(x)
        pick[1:1] = night[:2]
        pick = pick[:keep_n]
        if limit > 50:  # production keys: tell Unsplash each photo is used, as its API guidelines ask
            for x in pick:
                if calls >= cap or left <= 1:
                    break
                try:
                    calls += 1
                    urllib.request.urlopen(urllib.request.Request((x.get("links") or {}).get("download_location", ""),
                                           headers={"Authorization": f"Client-ID {k}", "User-Agent": "trip-finder/1.0"}), timeout=20).close()
                except (OSError, ValueError):  # any network hiccup: skip it, never stop the run
                    pass
        have[norm(p + co)] = {"checked": today.isoformat(), "n": 3, "p": [[x["urls"]["raw"], ((x.get("user") or {}).get("name") or "")[:40], x.get("color") or "",
                                                           (x.get("user") or {}).get("username") or ""] for x in pick]}
        done += 1
    for kk, v in votes.items():  # once you have voted on a place, only your yes photos show, in the order you chose them
        if reviewed(kk):
            ys = [x[:4] for x in v.get("y", []) if str(x[0]).startswith("https://images.unsplash.com/photo-") and not blocked(x[0])][:keep_n]
            used = set((have.get(kk) or {}).get("dl", []))
            if limit > 50:  # production keys: tell Unsplash each newly chosen photo is used, as its API guidelines ask
                for x in ys:
                    i, dl = pid(x[0]), next((y[4] for y in (cands.get(kk) or {}).get("c", []) if pid(y[0]) == pid(x[0]) and len(y) > 4), "")
                    if i not in used and str(dl).startswith("https://api.unsplash.com/") and calls < cap and left > 1:
                        try:
                            calls += 1
                            urllib.request.urlopen(urllib.request.Request(dl, headers={"Authorization": f"Client-ID {k}", "User-Agent": "trip-finder/1.0"}), timeout=20).close()
                            used.add(i)
                        except (OSError, ValueError):  # any network hiccup: skip it, never stop the run
                            pass
            have[kk] = {"checked": today.isoformat(), "n": 3, "p": ys, "r": 1, "dl": sorted(used)}
    tmp = PHOTOS.with_suffix(".tmp")
    tmp.write_text(json.dumps(have, ensure_ascii=False, separators=(",", ":")), "utf-8")
    tmp.replace(PHOTOS)
    tmp = CANDS.with_suffix(".tmp")
    tmp.write_text(json.dumps(cands, ensure_ascii=False, separators=(",", ":")), "utf-8")
    tmp.replace(CANDS)
    full = sum(1 for v in have.values() if len(v["p"]) >= want_n)
    print(f"Photos: {done} places checked with {calls} calls ({left} left this hour). {full} of {len(have)} places have {want_n}+ photos.")


TAGS = {"beach": r"beach|snorkel|surf|lagoon|coral reef|seaside",
        "night": r"nightlife|nightclub|\bclubs?\b|\bbars?\b|\bpubs?\b|party|cocktail|rooftop|dj\b",
        "nature": r"national park|waterfall|\blakes?\b|forest|wildlife|scenic|canyon|volcano|glacier|botanical",
        "adventure": r"hik(?:e|ing)|trek|zip.?line|rafting|kayak|scuba|div(?:e|ing)\b|climb|paraglid|bungee|canyoning|\bski|snowboard|surf lesson",
        "food": r"street food|food market|cuisine|tapas|taco|bakery|food tour|winery|brewery|night market",
        "fashion": r"shopping|boutique|fashion|designer|\bmalls?\b|outlet|vintage|department store",
        "history": r"histor|ruins|castle|ancient|colonial|old town|cathedral|unesco|palace|fortress",
        "arts": r"museum|galler|live music|concert|festival|theatre|theater|street art|opera",
        "sports": r"stadium|football|soccer|baseball|hockey|basketball|\bgolf|tennis|\barena\b",
        "chill": r"\bspa\b|hot spring|yoga|relax|wellness|thermal|massage|hammock"}


def interest(w):
    """How much a Wikivoyage guide talks about each interest: hits per 10,000 characters (index.html, tagsOf, does the same)."""
    w = re.sub(r"<!--.*?-->", "", w, flags=re.S).lower()
    n = max(len(w), 4000) / 1e4
    return {t: round(len(re.findall(rx, w)) / n, 1) for t, rx in TAGS.items()}


def tags():
    """Interest scores (beaches, nightlife, nature...) for every place, from its Wikivoyage guide. No key needed."""
    d, today = load(OUT), dt.date.today()
    have, old = d.get("tags", {}), (today - dt.timedelta(120)).isoformat()
    ap = json.loads(re.search(r"const AP=(\{.*?\});", (ROOT / "index.html").read_text("utf-8")).group(1))
    seen, todo = set(), []
    for t in d["trips"] + d.get("ground", {}).get("trips", []):
        kk = norm(t["place"] + t["country"])
        h = have.get(kk) or {}
        if kk in seen or (h.get("n") == 2 and h.get("checked", "") >= (old if "v" in h else (today - dt.timedelta(14)).isoformat())):
            continue
        seen.add(kk)
        a = (ap.get(kk) or "").split(":")
        city, st = ((a[1] if len(a) > 1 else "").split(", ") + [""])[:2]
        p = re.sub(r" (Municipality|Province)$", "", t["place"].split(",")[0])
        home = t["country"] in ("Canada", "United States")
        shared = home and norm(p) in SAME_NAME  # London, Ontario must not get London, England's guide
        cand = ([f"{city} ({st})"] if st else []) + ([city] if city and city != p and not (home and norm(city) in SAME_NAME) else [])
        cand += ([f"{p} ({t.get('where')})"] if t.get("where") else []) + [f"{p} ({t['country']})"] + ([] if shared else [p])
        todo.append((kk, cand))
    done = 0
    for i in range(0, min(len(todo), 400), 10):
        part = todo[i:i + 10]
        names = sorted({n for _, c in part for n in c})
        q = urllib.parse.urlencode({"action": "query", "format": "json", "formatversion": 2, "redirects": 1, "prop": "revisions|pageprops",
                                    "rvprop": "content", "rvslots": "main", "ppprop": "disambiguation", "titles": "|".join(names)})
        try:
            with urllib.request.urlopen(urllib.request.Request(f"https://en.wikivoyage.org/w/api.php?{q}", headers={"User-Agent": "trip-finder/1.0 (Elective Travels)"}), timeout=60) as r:
                j = json.load(r)["query"]
        except (urllib.error.URLError, TimeoutError, ValueError, KeyError) as e:
            print(f"Tags stopped: {e}")
            break
        go = {x["from"]: x["to"] for x in j.get("normalized", []) + j.get("redirects", [])}
        page = {x["title"]: x for x in j.get("pages", [])}
        for kk, cand in part:
            cut_off = False
            for n in cand:
                for _ in range(4):
                    n = go.get(n, n)
                x = page.get(n)
                if not x or x.get("missing") or x.get("pageprops"):
                    continue
                body = (x.get("revisions") or [{}])[0].get("slots", {}).get("main", {}).get("content", "")
                if not x.get("revisions"):
                    cut_off = True  # the answer was too big and left this page out: try again next run
                elif len(body) > 3000:
                    have[kk] = {"checked": today.isoformat(), "n": 2, "v": x["title"], **interest(body)}
                    done += 1
                    break
            else:
                if not cut_off:
                    have[kk] = {"checked": today.isoformat(), "n": 2}
        time.sleep(1)
    d["tags"] = have
    tmp = OUT.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), "utf-8")
    tmp.replace(OUT)
    print(f"Tags: {done} places scored, {sum(1 for v in have.values() if 'v' in v)} of {len(have)} have a guide.")


def places():
    """places.json: every city with an airport, so people can leave from anywhere. From Travelpayouts' free data files, no key needed."""
    if (ROOT / "places.json").exists() and time.time() - (ROOT / "places.json").stat().st_mtime < 25 * 86400 and "--force" not in sys.argv:
        return print("places.json is recent.")
    grab = lambda n: json.load(urllib.request.urlopen(urllib.request.Request(f"https://api.travelpayouts.com/data/en/{n}.json", headers={"User-Agent": "trip-finder/1.0"}), timeout=120))
    cities, countries = grab("cities"), grab("countries")
    same = lambda s: norm(s.replace("&", "and").replace("’", "'"))
    reg = {same(n): r for r, names in load(ROOT / "regions.json").items() for n in names}
    reg.update({same(n): r for n, r in [("Turkey", "Middle East"), ("Russia", "Europe"), ("Belarus", "Europe"), ("Myanmar", "Asia"), ("Macau", "Asia"),
                                       ("Czech Republic", "Europe"), ("Bosnia and Herzegovina", "Europe"), ("Ivory Coast", "Africa"), ("Cote d'Ivoire", "Africa"),
                                       ("Andorra", "Europe"), ("Monaco", "Europe"), ("Cabo Verde", "Africa"), ("Republic of the Congo", "Africa"),
                                       ("Democratic Republic of the Congo", "Africa"), ("Afghanistan", "Asia"), ("North Korea", "Asia"), ("Timor-Leste", "Asia")]})
    cn = {x["code"]: ((x.get("name_translations") or {}).get("en") or x.get("name") or x["code"]) for x in countries}
    out = []
    for x in cities:
        if not x.get("has_flightable_airport") or not x.get("code"):
            continue
        co = cn.get(x.get("country_code"), x.get("country_code") or "")
        g = x.get("coordinates") or {}
        out.append([x["code"], (x.get("name_translations") or {}).get("en") or x.get("name") or x["code"], co, reg.get(same(co), ""),
                    round(g.get("lat") or 0, 2), round(g.get("lon") or 0, 2)])
    out.sort(key=lambda r: r[1])
    (ROOT / "places.json").write_text(json.dumps({"updated": dt.date.today().isoformat(), "fields": ["code", "name", "country", "region", "lat", "lon"], "c": out},
                                                 ensure_ascii=False, separators=(",", ":")), "utf-8")
    print(f"places.json: {len(out)} cities with airports.")


KNOWN = {"New York": "NYC", "Los Angeles": "LAX", "San Francisco": "SFO", "Fort Lauderdale": "FLL", "West Palm Beach": "PBI",
         "Hong Kong": "HKG", "Rio de Janeiro": "RIO", "Punta Cana": "PUJ", "Kuala Lumpur": "KUL"}


def abbr(place):
    """The same three letters the site shows (index.html, abbr)."""
    p = place.split(",")[0]
    if p in KNOWN:
        return KNOWN[p]
    p = re.sub(r"[.'’]", "", "".join(ch for ch in unicodedata.normalize("NFKD", p) if not unicodedata.combining(ch)))
    p = re.sub(r" (City|Island|Islands|Municipality)$", "", p)
    w = [x for x in re.split(r"[^\w]+|[\d_]+", p) if x]
    c = (w[0][0] + w[-1][:2] if len(w) > 1 else w[0]).upper().ljust(3, "X")
    return c[0] + c[2:4].ljust(2, "X") if re.match(r"(ASS|SEX|TIT|CUM|FAG|NIG|KKK|POO|PIS|GAS)", c) else c[:3]


def newsletter():
    """newsletter.html: this week's email, ready to copy into the newsletter service (one click to select, then paste)."""
    import html
    d, today = load(OUT), dt.date.today().isoformat()
    site = load(ROOT / "config.json").get("site", {})
    url = (site.get("url") or "https://captainboom7.github.io/trip-finder/").rstrip("/") + "/"
    photos = load(PHOTOS) if PHOTOS.exists() else d.get("photos", {})
    block = [str(b) for b in load(ROOT / "config.json").get("photo_block", []) if str(b).strip()]
    rate = ((d.get("fx") or {}).get("rates") or {}).get("USD") if d.get("currency") != "USD" else 1
    cur, k = ("USD", rate) if rate else (d.get("currency", "CAD"), 1)
    money = lambda v: ("$" if cur in ("USD", "CAD") else cur + " ") + f"{round(v * k):,}"
    off = lambda t: round((1 - t["price"] / t["usual"]) * 100) if t.get("usual") else 0
    pic = lambda t: next((x for x in ((photos.get(norm(t["place"] + t["country"])) or {}).get("p") or []) if "/flagged/" not in x[0] and not any(b in x[0] for b in block)), None)
    day = lambda s: dt.date.fromisoformat(s).strftime("%b %-d")
    soon = (dt.date.today() + dt.timedelta(6)).isoformat()  # the email is read over a week, so skip trips leaving in the next few days
    trips = [t for t in d.get("trips", []) if t["dep"] > soon and t["country"] != d.get("home_country")]
    sale = sorted([t for t in trips if off(t) >= 15 and pic(t)], key=lambda t: -off(t))[:4]
    cheap = sorted([t for t in trips if t not in sale and pic(t)], key=lambda t: t["price"])[:4]
    if not sale + cheap:
        return
    e = html.escape
    def item(t):
        p = pic(t)
        at = "@" + p[3] if len(p) > 3 and re.fullmatch(r"[\w-]+", p[3] or "") else ""
        usual = f" (usually {money(t['usual'])})" if off(t) >= 15 else ""
        who = f'<a href="https://unsplash.com/{at}?utm_source=elective_travels&utm_medium=referral">{e(p[1] or "Unsplash")}</a>'
        link = f'{url}#/trip/{norm(t["place"] + t["country"])}'
        return (f'<h2 style="font:700 22px Arial,sans-serif;margin:28px 0 8px">{e(t["place"])}, {e(t["country"])}'
                f'{f" <span style=color:#b3261e>{off(t)}% off</span>" if off(t) >= 15 else ""}</h2>'
                f'<a href="{e(link)}"><img src="{e(p[0])}&w=1200&h=720&fit=crop&auto=format&q=70" width="560" alt="{e(t["place"])}" style="width:100%;max-width:560px;border-radius:12px;display:block"></a>'
                f'<p style="font:12px Arial,sans-serif;color:#777;margin:4px 0 8px">Photo: {who} / Unsplash</p>'
                f'<p style="font:16px/1.5 Arial,sans-serif;margin:0 0 10px"><b>{money(t["price"])} return</b>{usual}, {day(t["dep"])} to {day(t["ret"])}{", nonstop" if t.get("stops") == 0 else ""}</p>'
                f'<p style="margin:0 0 6px"><a href="{e(link)}" style="display:inline-block;background:#ffd500;color:#161513;font:700 15px Arial,sans-serif;padding:11px 18px;border-radius:10px;text-decoration:none">See the trip</a></p>')
    top = (sale or cheap)[0]
    subject = f'{top["place"]} for {money(top["price"])} return, and {len(sale + cheap) - 1} more cheap trips'
    body = ('<h1 style="font:700 28px Arial,sans-serif;margin:0 0 8px">This week\'s cheapest trips</h1>'
            f'<p style="font:16px/1.5 Arial,sans-serif;margin:0">The biggest fare drops and lowest prices we found this week. Prices are return fares from {e(d.get("home", "Toronto"))} in {cur}, checked {dt.date.today().strftime("%B %-d")}. '
            f'Leaving from somewhere else? <a href="{e(url)}">See prices from your city</a>.</p>'
            + (f'<h2 style="font:700 14px Arial,sans-serif;letter-spacing:.08em;text-transform:uppercase;color:#777;margin:30px 0 0">On sale</h2>' + "".join(map(item, sale)) if sale else "")
            + (f'<h2 style="font:700 14px Arial,sans-serif;letter-spacing:.08em;text-transform:uppercase;color:#777;margin:34px 0 0">Cheapest right now</h2>' + "".join(map(item, cheap)) if cheap else "")
            + f'<p style="font:14px/1.5 Arial,sans-serif;color:#555;margin:30px 0 0">Prices change fast and are not guaranteed. You book and pay with the airline or booking site. Some links earn us a commission at no extra cost to you. <a href="{e(url)}#/catalogue">Browse every trip</a>.</p>')
    page = ('<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex">'
            '<title>Weekly email</title></head><body style="margin:0;background:#f3f1ea">'
            '<div style="max-width:600px;margin:0 auto;padding:20px;font:15px/1.5 Arial,sans-serif">'
            '<div style="background:#161513;color:#fff;border-radius:12px;padding:16px 18px;margin-bottom:18px">'
            f'<b>This week\'s email</b> (this dark box is not part of it)<br>Subject: <b id="subj">{e(subject)}</b><br>'
            '<button onclick="var r=document.createRange();r.selectNodeContents(document.getElementById(\'mail\'));var s=getSelection();s.removeAllRanges();s.addRange(r)" '
            'style="margin-top:10px;font:700 15px Arial;padding:9px 14px;border:0;border-radius:8px;background:#ffd500">Select the email</button> then copy it and paste it into a new post.</div>'
            f'<div id="mail" style="background:#fff;border-radius:12px;padding:24px">{body}</div></div></body></html>')
    (ROOT / "newsletter.html").write_text(page, "utf-8")
    print("Weekly email:", subject)


def card():
    """card.png (1080 x 1350) and caption.txt for the day's best trip, to post on Instagram, TikTok or Shorts."""
    from PIL import Image, ImageDraw, ImageFont, ImageOps
    try:
        newsletter()
    except Exception as e:  # the email page is a bonus; never stop the social card for it
        print("Weekly email not made:", e)
    d, today = load(OUT), dt.date.today().isoformat()
    photos, home = (load(PHOTOS) if PHOTOS.exists() else d.get("photos", {})), d.get("home", "Toronto")
    off = lambda t: round((1 - t["price"] / t["usual"]) * 100) if t.get("usual") else 0
    block = [str(b) for b in load(ROOT / "config.json").get("photo_block", []) if str(b).strip()]
    pic = lambda t: [x for x in ((photos.get(norm(t["place"] + t["country"])) or {}).get("p") or []) if "/flagged/" not in x[0] and not any(b in x[0] for b in block)]
    trips = [t for t in d["trips"] if t["dep"] > today and t["country"] != d.get("home_country", "Canada")]
    pick = sorted([t for t in trips if off(t) >= 15 and pic(t)], key=lambda t: -off(t)) or sorted([t for t in trips if pic(t)], key=lambda t: t["price"]) \
        or sorted(trips, key=lambda t: t["price"])
    if not pick:
        sys.exit("No trips to put on a card.")
    t = pick[0]
    W, H, gold, ink, white = 1080, 1350, (255, 213, 0), (22, 21, 19), (255, 255, 255)
    img, credit = Image.new("RGB", (W, H), ink), ""
    if pic(t):
        pid, credit = pic(t)[0][0], pic(t)[0][1]
        try:
            req = urllib.request.Request(f"{pid}&w=1600&q=80&fm=jpg",
                                         headers={"User-Agent": "trip-finder/1.0"})
            with urllib.request.urlopen(req, timeout=40) as r:
                photo = Image.open(__import__("io").BytesIO(r.read()))
            img = ImageOps.fit(ImageOps.exif_transpose(photo).convert("RGB"), (W, H), Image.LANCZOS, centering=(0.5, 0.4))
        except Exception as e:
            print(f"Card photo not loaded: {e}")
            credit = ""
    shade = Image.new("L", (1, H))
    for y in range(H):  # dark at the bottom where the words go, light at the top
        shade.putpixel((0, y), min(255, int(235 * max(0, (y - H * 0.38) / (H * 0.62)) ** 1.2 + 110 * max(0, 1 - y / 300) ** 2)))
    img = Image.composite(Image.new("RGB", (W, H), ink), img, shade.resize((W, H)))
    dr = ImageDraw.Draw(img)
    font = lambda name, size: ImageFont.truetype(str(ROOT / name), size) if (ROOT / name).exists() else ImageFont.load_default(size)
    bold, text = (lambda n: font("card-bold.ttf", n)), (lambda n: font("card-text.ttf", n))
    pill = lambda x, y, words, f, bg, fg: (dr.rounded_rectangle((x, y, x + dr.textlength(words, font=f) + 40, y + f.size + 26), 14, fill=bg),
                                           dr.text((x + 20, y + 11), words, font=f, fill=fg))
    pill(60, 60, "ELECTIVE TRAVELS", bold(34), gold, ink)
    if off(t) >= 15:
        f = bold(40)
        w = dr.textlength(f"{off(t)}% OFF", font=f) + 40
        pill(W - 60 - w, 56, f"{off(t)}% OFF", f, (200, 16, 46), white)
    place, size = t["place"].split(",")[0], 150
    while dr.textlength(place, font=bold(size)) > W - 120 and size > 70:
        size -= 6
    md = lambda s: dt.date.fromisoformat(s).strftime("%b ") + str(int(s[8:]))
    nights = (dt.date.fromisoformat(t["ret"]) - dt.date.fromisoformat(t["dep"])).days
    sub = f"{md(t['dep'])} to {md(t['ret'])}, {nights} nights" + (f"  ·  usually ${round(t['usual']):,}" if off(t) >= 15 else "")
    y_sub = H - 168
    y_price = y_sub - 124
    y_place = y_price - size - 18
    dr.text((60, y_sub), sub, font=text(40), fill=(236, 232, 220))
    dr.text((60, y_price), f"${round(t['price']):,} return", font=bold(100), fill=gold)
    dr.text((60, y_place), place, font=bold(size), fill=white)
    dr.text((60, y_place - 58), f"{home} to".upper(), font=bold(44), fill=(230, 226, 214))
    pill(60, y_place - 150, abbr(t["place"]), bold(40), gold, ink)
    dr.text((60, H - 82), "electivetravels.com", font=bold(38), fill=white)
    if credit:
        f = text(26)
        dr.text((W - 60 - dr.textlength(f"Photo: {credit} / Unsplash", font=f), H - 74), f"Photo: {credit} / Unsplash", font=f, fill=(200, 196, 186))
    img.save(ROOT / "card.png")
    deal = f" That's {off(t)}% below the usual ${round(t['usual']):,}." if off(t) >= 15 else ""
    cap = (f"{home} to {place}, ${round(t['price']):,} return ({md(t['dep'])} to {md(t['ret'])}, {nights} nights).{deal}\n\n"
           f"The cheapest trip of the day, with where to stay and what to do there: electivetravels.com (link in bio). "
           f"Prices change fast; this one was seen {md(t.get('checked', today))}.\n\n"
           + (f"Photo: {credit} / Unsplash\n" if credit else "") + "#studenttravel #readingweek #cheapflights #toronto")
    (ROOT / "caption.txt").write_text(cap, "utf-8")
    print(f"Card made: {place}, ${round(t['price'])}")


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
    {"--photos": photos, "--card": card, "--serve": serve, "--tags": tags, "--places": places}.get(next((x for x in sys.argv[1:] if x.startswith("--") and x != "--force"), ""), refresh)()
