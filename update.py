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
import csv, re, datetime as dt, json, math, os, pathlib, statistics, struct, sys, time, unicodedata, urllib.error, urllib.parse, urllib.request, zlib

ROOT = pathlib.Path(__file__).resolve().parent
API = os.environ.get("SERPAPI_URL", "https://serpapi.com")
OUT, LOG, PHOTOS = ROOT / "prices.json", ROOT / "history.csv", ROOT / "photos.json"
load = lambda p: json.loads(p.read_text("utf-8"))
norm = lambda s: "".join(c for c in unicodedata.normalize("NFKD", s.lower()) if c.isalnum())
_PRE = re.compile(r"^(?:Federal Territory of|Heroica|Krong|Mount|Santiago de|City of|Municipality of) ", re.I)
_SUF = re.compile(r"(?:,\s*(?:Ontario|Quebec|Nova Scotia|New Brunswick|Manitoba|Saskatchewan|Alberta|British Columbia|Newfoundland and Labrador|Prince Edward Island|[A-Z][a-z]+ [A-Z][a-z]+ State)| City| Island|-Yafo| Municipality| Province)$")


KEEP = {"Québec City", "Quebec City"}  # better known by the longer name
FIX = {"Samana": "Samaná", "Leon": "León", "Merida": "Mérida", "Tromsø Municipality": "Tromsø"}  # the local spelling travellers search for


def namer(*lists):
    """canon(place, country): one name per place, so 'Taipei City' and 'Taipei', or 'Mauritius Island' and 'Mauritius', are one trip.
    A word is dropped only when the shorter name is itself a place we know in that country, so 'Sioux City' or 'Mexico City' keep theirs.
    When the shorter name is also a place in another country (London, Sydney), the longer one ('London, Ontario') is kept instead."""
    known = {(p.strip(), c) for rows in lists for p, c in rows}
    keys = {norm(p + c) for p, c in known}
    where = {}
    for p, c in known:
        where.setdefault(norm(p), set()).add(c)
    alias = {}
    for p, c in known:
        q = p
        for _ in range(2):
            r = _PRE.sub("", _SUF.sub("", q)).strip()
            if r == q or len(r) < 3 or norm(r + c) not in keys or q in KEEP:
                break
            q = r
        if q != p:
            if where.get(norm(q), set()) - {c}:
                alias.setdefault(norm(q + c), p)  # 'London' in Canada becomes 'London, Ontario'
            else:
                alias[norm(p + c)] = q
    fix = lambda n: FIX.get(n, n)
    return lambda place, country: fix(alias.get(norm(place.strip() + country), place.strip()))


def known_names(old):
    rows = [(t["place"], t["country"]) for t in old.get("trips", [])]
    if (ROOT / "places.json").exists():
        rows += [(c[1], c[2]) for c in load(ROOT / "places.json").get("c", [])]
    if LOG.exists():
        with LOG.open(encoding="utf-8", newline="") as f:
            rows += [(r["place"], r["country"]) for r in csv.DictReader(f)]
    return rows


def outlier(t, med):
    """Fares nobody would call cheap: 3 or more stops, or far above what the region usually costs."""
    m = med.get(t.get("region") or "Other")
    return (t.get("stops") or 0) >= 3 or t["price"] > 6000 or bool(m and t["price"] > 2.5 * m)


def region_medians(trips):
    by = {}
    for t in trips:
        by.setdefault(t.get("region") or "Other", []).append(t["price"])
    return {r: statistics.median(v) for r, v in by.items() if len(v) >= 5}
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


def usual_from_history(today, cn=lambda p, c: p):
    """Median price per place over the last 180 days, for places seen on at least 10 different days."""
    seen = {}
    if LOG.exists():
        with LOG.open(encoding="utf-8", newline="") as f:
            for r in csv.DictReader(f):
                if (today - day(r["checked"])).days <= 180:
                    seen.setdefault(norm(cn(r["place"], r["country"]) + r["country"]), {}).setdefault(r["checked"], []).append(float(r["price"]))
    return {p: statistics.median(min(v) for v in d.values()) for p, d in seen.items() if len(d) >= 10}


def lows_from_history(today, days=60, cn=lambda p, c: p):
    """Lowest daily price per place over the last 60 days, and on how many days it was seen (today not included)."""
    seen = {}
    if LOG.exists():
        with LOG.open(encoding="utf-8", newline="") as f:
            for r in csv.DictReader(f):
                age = (today - day(r["checked"])).days
                if 0 < age <= days:
                    d = seen.setdefault(norm(cn(r["place"], r["country"]) + r["country"]), {})
                    d[r["checked"]] = min(d.get(r["checked"], 1e9), float(r["price"]))
    return {p: (min(d.values()), len(d)) for p, d in seen.items()}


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
    for src in (f"https://api.frankfurter.dev/v1/latest?base={urllib.parse.quote(base)}", f"https://open.er-api.com/v6/latest/{urllib.parse.quote(base)}"):
        try:  # the second is a free backup source, used only if the first is down
            req = urllib.request.Request(src, headers={"User-Agent": "ElectiveTravels/1.0"})
            with urllib.request.urlopen(req, timeout=30) as r:
                d = json.load(r)
            rates = {k: v for k, v in d["rates"].items() if re.fullmatch(r"[A-Z]{3}", k) and isinstance(v, (int, float)) and v > 0}
            if rates:
                return {"base": base, "date": d.get("date") or str(d.get("time_last_update_utc", ""))[:16], "rates": rates}
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            print("Exchange rates not updated from", src.split("/")[2] + ":", e)
    return None


def refresh():
    c, g, k = load(ROOT / "config.json"), load(ROOT / "ground.json"), key()
    old = load(OUT) if OUT.exists() else {"trips": [], "stays": {}}
    today = dt.date.today()
    cn = namer(known_names(old))
    for t in old["trips"]:
        n = cn(t["place"], t["country"])
        if n != t["place"]:  # move what we know under the old name (Wikivoyage text, stays) to the one name
            a, b = norm(t["place"] + t["country"]), norm(n + t["country"])
            for part in ("tags", "stays", "packs"):
                box = old.get(part) or {}
                if a in box and b not in box:
                    box[b] = box.pop(a)
            t["place"] = n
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

    best = {}
    for t in sorted(old["trips"], key=lambda t: (t.get("checked", ""), -t["price"])):  # one trip per place: the most recently checked wins
        if t["dep"] > today.isoformat() and t.get("checked", "") >= ago(c["forget_after_days"]) and sane(t["dep"], t["ret"], t["minutes"]):
            best[norm(t["place"] + t["country"])] = t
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
            t["place"] = cn(t["place"], t["country"])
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
    own, low = usual_from_history(today, cn), lows_from_history(today, cn=cn)
    for n, t in best.items():
        t["usual"] = t.get("usual") or own.get(n)
        lo = low.get(n)
        t.pop("low60", None)
        if lo and lo[1] >= 7 and t["price"] <= lo[0]:
            t["low60"] = 1  # as cheap as or cheaper than any day in the last 60 (seen on at least 7 days)
    med = region_medians(best.values())
    gone = [t["place"] for t in best.values() if outlier(t, med)]
    trips = sorted((t for t in best.values() if not outlier(t, med)), key=lambda t: t["price"])
    if gone:
        notes.append(f"left out {len(gone)} fares that are not cheap (3+ stops or far above their region): " + ", ".join(gone[:12]))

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
            "georgetown concepcion salvador colon cordoba valencia trinidad "
            "terrace brandon charlotte cork david darwin deerlake flores gan goa augusta austin knock leon lima male palma savannah sal saba van "
            "washington wellington windsor santafe princegeorge princerupert thunderbay grandeprairie whitehorse yellowknife goldcoast keywest "
            "longbeach palmsprings portland perth naples venice granada merida durango colima nevis dominica grenada guam cairns queenstown "
            "tours nancy side bend eagle aspen jackson buffalo columbus lincoln madison bristol derby hull jersey cochin kandy hue bologna kobe "
            "midland amarillo eugene anchorage kodiak nelson napier adelaide mackay newcastle lancaster plymouth durham brest sunshinecoast".split())  # names that are also common words or other places: the photo must name the country too
SCENE = re.compile(r"beach|night|skyline|cityscape|aerial|drone|sunset|sunrise|dusk|panoram|view|coast|bay\b|harbou?r|marina|old town|street|plaza|square|island|"
                   r"mountain|lake|waterfall|cliff|ocean|sea\b|lagoon|resort|pool|neon|lights|bridge|downtown|tower|castle|palace|temple|ruins|market", re.I)
PEOPLE = re.compile(r"\b(woman|women|man|men|girl|boy|couple|portrait|selfie|model|posing|bride|groom|child|kid|baby|person|people)\b", re.I)
BAD = re.compile(r"airport|terminal|airplane|aeroplane|\bplanes?\b|aircraft|runway|(?<!neon )\bsigns?\b|signage|logo|\bmaps?\b|menu|document|passport|ticket|screenshot|\btext\b|poster|flag\b|"
                 r"underwater|turtle|stingray|manta ray|\bfish|close-?up|macro|\bcranes?\b|construction|parking|\bcars?\b|vehicle|cadillac|truck|portrait|selfie|"
                 r"\bfood\b|\bdish\b|plate|coffee|\bcups?\b|\bdogs?\b|\bcats?\b|\bbirds?\b|insect|flower|\bleaf\b|texture|pattern|abstract|toy|pi[ñn]ata|parrot|iguana|lizard|monkey|\bhorses?\b|\bcows?\b|goat|sheep|\banimals?\b|statue of a|graffiti|\bwall\b|\bdoor\b|window|ceiling|interior|indoor|\broom\b|bedroom|hotel room|hospital|office|\bdesk\b|laptop|\bphone\b|mannequin|\bshoes?\b|\bbottles?\b|\bbeer\b|\bwine\b|cocktail glass|\bbooks?\b|\bmoney\b|coin|\bsnow-covered car|black and white|monochrome|grayscale|tattoo|\bhands?\b|\bfeet\b|\blegs?\b|silhouette of a (?:man|woman|person)", re.I)  # not what sells a trip
NIGHT = re.compile(r"night|club|\bbars?\b|\bpubs?\b|party|neon|concert|festival|\bdj\b|disco|crowd|lights", re.I)


def unsplash(q, k, page=1):
    """One Unsplash search: (results, searches left this hour, hourly limit, pages of results Unsplash has for it)."""
    req = urllib.request.Request(f"{UX}/search/photos?" + urllib.parse.urlencode({"query": q, "orientation": "landscape", "per_page": 30, "content_filter": "high", "page": page}),
                                 headers={"Authorization": f"Client-ID {k}", "Accept-Version": "v1", "User-Agent": "trip-finder/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=40) as r:
            h = r.headers
            j = json.load(r)
            return j.get("results", []), int(h.get("X-Ratelimit-Remaining") or 99), int(h.get("X-Ratelimit-Limit") or 50), int(j.get("total_pages") or 1)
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


def away(c, have, n=8):
    """Places people see when the site is set to another city (Los Angeles, London, Sydney...): asked from the Cloudflare helper, a few cities each run, in turn."""
    api = str((c.get("site") or {}).get("api") or "").rstrip("/")
    tz = re.search(r"const TZC=(\{.*?\});", (ROOT / "index.html").read_text("utf-8"))
    if not re.match(r"https://|http://127\.0\.0\.1[:/]", api) or not tz or not (ROOT / "places.json").exists():
        return []
    cities = sorted(set(re.findall(r"'([A-Z]{3})'", tz.group(1))) - set(str(c.get("airports", "")).split(",")))
    start = (int(time.time() // 3600) * n) % max(1, len(cities))
    turn = (cities + cities)[start:start + n]
    code = {r[0]: (r[1], r[2]) for r in load(ROOT / "places.json").get("c", []) if len(r) > 2}
    count, cheap = {}, {}
    for city in turn:
        try:
            with urllib.request.urlopen(urllib.request.Request(f"{api}/prices?" + urllib.parse.urlencode({"from": city, "cur": "usd"}),
                                                               headers={"User-Agent": "trip-finder/1.0"}), timeout=30) as r:
                rows = json.load(r)
        except (OSError, ValueError) as e:
            print(f"Places from {city} not read: {e}")
            continue
        for x in rows if isinstance(rows, list) else rows.get("prices", []) if isinstance(rows, dict) else []:
            pl = code.get(str((x or {}).get("to", "")).upper())
            if pl:
                count[pl] = count.get(pl, 0) + 1
                cheap[pl] = min(cheap.get(pl, 10**9), float(x.get("p") or 10**9))
    out = [pl for pl in count if not (have.get(norm(pl[0] + pl[1])) or {}).get("p")]
    out.sort(key=lambda pl: (-count[pl], cheap[pl]))  # seen from more cities first, then the cheapest
    print(f"Places from other cities: {len(count)} seen from {', '.join(turn)}, {len(out)} without photos.")
    return [(p, co, "") for p, co in out]


UA = {"User-Agent": "trip-finder/1.0"}
PLACEISH = re.compile(r"city|building|architecture|church|mosque|landscape|river|park|garden|hill|valley|boat|water|\bsky|skyscraper|houses?\b|town|village|road|canal|forest|field|desert|sand|shore|rock formation|monument|fort\b", re.I)
LANDMARK = re.compile(r"aerial|drone|skyline|cityscape|panoram|old town|landmark|cathedral|basilica|castle|palace|temple|ruins|harbou?r|bay\b|beach|coast|waterfront|promenade", re.I)


def png(b):
    """(width, height, [(r, g, b)]) of a small PNG, read with Python alone, so the photo check needs no extra package."""
    if b[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    i, idat, pal, w = 8, b"", b"", 0
    while i + 8 <= len(b):
        n, t = int.from_bytes(b[i:i + 4], "big"), b[i + 4:i + 8]
        d, i = b[i + 8:i + 8 + n], i + 12 + n
        if t == b"IHDR":
            w, h, bd, ct, _, _, il = struct.unpack(">IIBBBBB", d)
        elif t == b"PLTE":
            pal = d
        elif t == b"IDAT":
            idat += d
        elif t == b"IEND":
            break
    if not w or bd != 8 or il or ct not in (0, 2, 3, 4, 6):
        return None
    ch = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[ct]
    raw, st, p, prev, px = zlib.decompress(idat), w * ch, 0, bytearray(w * ch), []
    for _ in range(h):
        f, line = raw[p], bytearray(raw[p + 1:p + 1 + st])
        p += 1 + st
        for x in range(st):
            a, up = line[x - ch] if x >= ch else 0, prev[x]
            c = prev[x - ch] if x >= ch else 0
            if f == 1:
                line[x] = (line[x] + a) & 255
            elif f == 2:
                line[x] = (line[x] + up) & 255
            elif f == 3:
                line[x] = (line[x] + (a + up) // 2) & 255
            elif f == 4:
                pa, pb, pc = abs(up - c), abs(a - c), abs(a + up - 2 * c)
                line[x] = (line[x] + (a if pa <= pb and pa <= pc else up if pb <= pc else c)) & 255
        for x in range(0, st, ch):
            v = line[x:x + ch]
            px.append(tuple(pal[3 * v[0]:3 * v[0] + 3]) if ct == 3 else (v[0],) * 3 if ct in (0, 4) else tuple(v[:3]))
        prev = line
    return w, h, px


def look(u, cache):
    """Free check of a photo's pixels from a tiny copy on Unsplash's image server (this is not an API search, so it uses no searches):
    (ok, fingerprint). Too dark, washed out, flat (fog, blank sky) or blurry photos fail. The fingerprint spots near-copies."""
    i = pid(u)
    if i in cache:
        return cache[i] != "x", cache[i]
    try:
        with urllib.request.urlopen(urllib.request.Request(u + "&w=48&h=32&fit=crop&crop=entropy&fm=png", headers=UA), timeout=15) as r:
            got = png(r.read(64000))
    except (OSError, ValueError, zlib.error, struct.error):
        return True, ""  # could not check: keep the photo, try again next run
    if not got:
        return True, ""
    w, h, px = got
    lum = [(.299 * r + .587 * g + .114 * b) / 255 for r, g, b in px]
    n = len(lum)
    m = sum(lum) / n
    sd = (sum((x - m) ** 2 for x in lum) / n) ** .5
    detail = sum(abs(lum[y * w + x] - lum[y * w + x + 1]) for y in range(h) for x in range(w - 1)) / (h * (w - 1))
    cell = [sum(lum[y * w + x] for y in range(r * h // 8, (r + 1) * h // 8) for x in range(c * w // 9, (c + 1) * w // 9)) for r in range(8) for c in range(9)]
    fp = "%016x" % int("".join("1" if cell[r * 9 + c] > cell[r * 9 + c + 1] else "0" for r in range(8) for c in range(8)), 2)
    cache[i] = fp if .1 <= m <= .93 and sd >= .06 and detail >= .012 and (detail >= .018 or sd >= .1) else "x"
    return cache[i] != "x", cache[i]


near = lambda a, b: bool(a and b) and "x" not in (a, b) and bin(int(a, 16) ^ int(b, 16)).count("1") <= 10  # two fingerprints this close are the same shot


def rank(x):
    """How good a saved candidate is: index 6 is its score from the search, or worked out again from its description."""
    if len(x) > 6 and isinstance(x[6], (int, float)):
        return x[6]
    t = x[5] if len(x) > 5 else ""
    return -99 if BAD.search(t) or PEOPLE.search(t) or not SCENE.search(t) else 2 + (1 if LANDMARK.search(t) else 0)


def choose(items, n, cache, keep=(), checks=None):
    """Best candidates first, up to n: each passes the pixel check, is not a near-copy of one already chosen, and at most 2 come from one photographer."""
    out, fps, by = [], [look(x[0], cache)[1] for x in keep], {}
    for x in keep:
        by[x[3]] = by.get(x[3], 0) + 1
    for x in sorted(items, key=rank, reverse=True):
        if len(out) >= n or rank(x) < 0:
            break
        if by.get(x[3], 0) >= 2 or any(pid(y[0]) == pid(x[0]) for y in list(keep) + out):
            continue
        if checks is not None:
            if checks[0] <= 0:
                break
            checks[0] -= pid(x[0]) not in cache
        ok, fp = look(x[0], cache)
        if not ok or any(near(fp, f) for f in fps):
            continue
        fps.append(fp)
        by[x[3]] = by.get(x[3], 0) + 1
        out.append(x)
    return out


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
    off = lambda t: 1 - t["price"] / t["usual"] if t.get("usual") else 0
    places = [(t["place"], t["country"], "") for t in sorted(d["trips"], key=lambda t: (-(off(t) >= .15), t["price"]))]
    places += [(t["place"], t["country"], t.get("where", "")) for t in d.get("ground", {}).get("trips", [])]
    places += [(x["place"], x["country"], "") for x in d.get("sellers", []) + list(d.get("packs", {}).values())]
    main = {norm(p + co) for p, co, _ in places}  # the home city's trips: these wait for your yes on the review page
    if approve:  # nothing goes on the site until you say yes: earlier automatic picks become photos to review instead
        for kk in [x for x in have if not reviewed(x) and x in main]:
            cc = cands.setdefault(kk, {"pg": 1, "c": []})
            ids = {pid(x[0]) for x in cc["c"]}
            cc["c"] = ([(list(x[:4]) + ["", "", "", ""])[:4] + ["", ""] for x in have[kk].get("p", []) if pid(x[0]) not in ids] + cc["c"])[:30]
            del have[kk]
    ap = json.loads(re.search(r"const AP=(\{.*?\});", (ROOT / "index.html").read_text("utf-8")).group(1))
    lum = lambda h: (lambda r, g, b: (.299 * r + .587 * g + .114 * b) / 255)(*[int(h[i:i + 2], 16) for i in (1, 3, 5)]) if re.fullmatch(r"#[0-9a-fA-F]{6}", h or "") else .5
    old, retry = (today - dt.timedelta(c.get("photos_refresh_days", 90))).isoformat(), (today - dt.timedelta(7)).isoformat()
    want_n, keep_n = c.get("photos_min", 5), c.get("photos_max", 8)
    tries = c.get("photo_tries", 12)  # after this many searches Unsplash has nothing new for a place: stop, so it can't use up every hour's searches
    if c.get("photos_for_other_cities", True):  # places only other cities see get the site's own picks, so no card is left blank; your votes still win
        places += away(c, have)
    state = cands.setdefault("_s", {})  # searches per place: each wording's next page (0 when Unsplash has no more), searches since the last reset
    px = cands.setdefault("_px", {})  # pixel check results by photo id, so no photo is downloaded twice
    checks = [c.get("photo_checks_per_run", 2500)]
    idx = (ROOT / "index.html").read_text("utf-8")
    seg = re.search(r"LOVED0=\{(.*?)\},LOVE", idx, re.S)
    loved = {norm(p + co) for p, co in re.findall(r"([^';|{}:,]+)\|([^';|{}]+)", seg.group(1) if seg else "")}  # the "most loved" places in index.html get photos first
    listed = {norm(t["place"] + t["country"]) for t in d["trips"]}
    region = {norm(t["place"] + t["country"]): t.get("region", "") for t in d["trips"]}
    fill = not approve and c.get("photos_fill_after_votes", True)  # a place you voted on with fewer than 5 yeses is topped up with the best photos you have not said no to
    eligible = lambda kk: [x for x in (cands.get(kk) or {}).get("c", []) if pid(x[0]) not in voted(kk) and rank(x) >= 0 and px.get(pid(x[0])) != "x"]  # not voted on, a wide view, not failed the pixel check
    todo, seen = [], set()
    for p, co, where in places:
        kk = norm(p + co)
        if kk in seen:
            continue
        seen.add(kk)
        if norm(p.split(",")[0]) in AMBIG and not (cands.get(kk) or {}).get("a") and not (have.get(kk) or {}).get("a"):  # a common-word name searched before the stricter rule: drop photos nobody voted on, look again
            if kk in cands or kk in main:
                cc = cands.setdefault(kk, {"pg": 0, "c": []})
                cc["c"], cc["pg"], cc["a"] = [x for x in cc.get("c", []) if pid(x[0]) in voted(kk)], 0, 1
            if not reviewed(kk):
                have.pop(kk, None)
        h, sk = have.get(kk), state.setdefault(kk, {})
        if sk.get("r", "") < old:  # a fresh start every photos_refresh_days: Unsplash has new photos by then
            sk.clear()
            sk["r"] = today.isoformat()
        if sk.get("s", 0) >= tries or sk.get("x"):
            continue  # searched enough, or every wording has run out of results: no more searches until the next fresh start
        if reviewed(kk):
            ys = len((votes.get(kk) or {}).get("y", []))
            need = ys < want_n and (len(eligible(kk)) < (want_n - ys if fill else 1) or bool(sk.get("m")))  # more photos to vote on (or to top up with) only when the ones saved are used up
            auto = False
        else:
            short = not h or h.get("n") != 3 or len(h.get("p", [])) < want_n
            auto = (not approve or kk not in main) and short and (not h or h.get("n") != 3 or h.get("checked", "") < retry)
            need = auto or ((kk in main or kk in cands) and not eligible(kk) and (kk in main or cands.get(kk, {}).get("pg", 0) < 8))
        if need:
            todo.append((p, co, where, auto))
    nph = lambda kk: len((have.get(kk) or {}).get("p", []))
    todo.sort(key=lambda x: (norm(x[0] + x[1]) not in loved, norm(x[0] + x[1]) not in listed, min(nph(norm(x[0] + x[1])), want_n), not x[3]))  # loved places first, then places on the site now, fewest photos first
    cap, calls, left, limit, done = c.get("photo_searches_per_run", 4000), 0, 99, 50, 0
    text = lambda x: " ".join([x.get("description") or "", x.get("alt_description") or "", x.get("slug") or "",
                               *[t.get("title", "") for t in x.get("tags") or []]])
    bare = sum(1 for p, co, _, _ in todo if not (have.get(norm(p + co)) or {}).get("p"))
    for p, co, where, auto in todo:
        if calls >= cap or left <= 1:
            break
        kk = norm(p + co)
        had = bool((have.get(kk) or {}).get("p"))
        bare -= 0 if had else 1
        name = p.split(",")[0].strip()
        want, home = norm(name), co in ("Canada", "United States")
        state_name = ((ap.get(kk) or "").split(":") + ["", ""])[1].split(", ")[1:2]
        hint_txt = state_name[0] if state_name else where or co
        hint = norm(hint_txt) if want in SAME_NAME | AMBIG and (home or want in AMBIG) else ""
        hints = {h for h in (hint, norm(co), "usa" if co == "United States" else "") if h} if want in AMBIG else {hint} - {""}  # a common-word name: the photo must also name the state or country
        small = region.get(kk) == "Caribbean" or want == norm(co)  # an island: a photo naming the country shows the place well enough
        named = lambda x: want in norm(text(x)) and (not hints or any(h in norm(text(x)) for h in hints))
        shape = lambda x: 1.3 <= x["width"] / max(x["height"], 1) <= 2.4 and x["width"] >= 2000 and str((x.get("urls") or {}).get("raw", "")).startswith("https://images.unsplash.com/photo-") \
            and not BAD.search(text(x)) and not blocked(x["urls"]["raw"]) and lum(x.get("color")) >= .06
        party = want in PARTY and not (home and want in SAME_NAME)
        beachy = region.get(kk) in ("Caribbean", "Mexico", "Central America", "Oceania") or "beach" in want
        queries = list(dict.fromkeys(q for q in [name if want == norm(co) else f"{name} {where or co}", f"{name} nightlife" if party else "",
                                                  f"{name} {hint_txt}" if hint and hint != norm(co) else "", name if want not in AMBIG | SAME_NAME else "",
                                                  f"{name} beach" if beachy else f"{name} skyline", f"{name} aerial"] if q))
        sk = state[kk]
        sk.setdefault("q", {})
        todo_q = [q for q in queries if sk["q"].get(q, 1)]
        if not todo_q:
            sk["x"] = 1  # every wording has run out: skipped until the next fresh start
            continue
        got, ids, n = [], set(), (cands.get(kk) or {}).get("pg", 0) + 1
        try:
            for i, q in enumerate(todo_q[:3 if auto else 1]):  # a place with no votes gets up to 3 searches this run, one you voted on gets 1
                if i and (sum(1 for x in got if x[6] >= 0) >= keep_n or calls >= cap or left <= 1 or left - 1 <= min(bare, cap - calls)):
                    break  # enough good photos, or more searches here would leave places with no photo at all
                page = sk["q"].get(q, 1)
                calls += 1
                sk["s"] = sk.get("s", 0) + 1
                res, left, limit, pages = unsplash(q, k, page)
                before = len(got)
                for rk, x in enumerate(res):
                    if x["id"] in ids or not shape(x):
                        continue
                    t = text(x)
                    tier = 3 if named(x) else 0 if small and want not in AMBIG and norm(co) in norm(t) and rk < 12 and "nightlife" not in q else -1
                    if tier < 0:
                        continue
                    ids.add(x["id"])
                    night = "nightlife" in q and NIGHT.search(t)
                    sc = -99 if PEOPLE.search(t) and not night or not (SCENE.search(t) or night) or lum(x.get("color")) < .1 else \
                        round(tier + 2 + (1 if LANDMARK.search(t) else 0) + min(2.0, math.log10((x.get("likes") or 0) + 1)) + (.5 if night else 0), 2)
                    got.append([x["urls"]["raw"], ((x.get("user") or {}).get("name") or "")[:40], x.get("color") or "", (x.get("user") or {}).get("username") or "",
                                (x.get("links") or {}).get("download_location", ""), (x.get("alt_description") or x.get("description") or "")[:90], sc])
                sk["q"][q] = page + 1 if page < pages and len(res) >= 30 and (len(got) > before or page < 2) else 0  # never ask for a page Unsplash does not have
        except RuntimeError as e:
            print(f"Photos stopped after {done} places: {e}")
            break
        except (urllib.error.URLError, TimeoutError, ValueError, KeyError) as e:
            print(f"Photos for {p}: {e}")
            continue
        no = {str(i) for i in (votes.get(kk) or {}).get("n", [])}
        old_c = [x for x in (cands.get(kk) or {}).get("c", []) if pid(x[0]) not in no]
        have_ids = {pid(x[0]) for x in old_c}
        if kk in main or kk in cands:  # other cities' places stay off your review list unless you started reviewing them
            merged = old_c + [x for x in got if pid(x[0]) not in have_ids and pid(x[0]) not in no]
            merged.sort(key=lambda x: (pid(x[0]) in voted(kk), rank(x)), reverse=True)  # photos you voted on stay, then the best new ones
            cands[kk] = {"pg": n, "c": merged[:30], **({"a": 1} if want in AMBIG else {})}
        done += 1
        if not auto:
            continue
        pick = choose(got + [x for x in old_c if pid(x[0]) not in no], keep_n, px, checks=checks)
        if not pick and had:
            continue  # nothing better found: keep the photos the place has
        if limit > 50:  # production keys: tell Unsplash each photo is used, as its API guidelines ask
            for x in pick:
                if calls >= cap or left <= 1:
                    break
                try:
                    calls += 1
                    urllib.request.urlopen(urllib.request.Request(x[4], headers={"Authorization": f"Client-ID {k}", **UA}), timeout=20).close()
                except (OSError, ValueError):  # any network hiccup: skip it, never stop the run
                    pass
        have[kk] = {**({"a": 1} if want in AMBIG else {}), "checked": today.isoformat(), "n": 3, "v": 1, "p": [x[:4] for x in pick]}
    for kk, v in list(have.items()):  # photos the site picked before this check: drop dark, blank, blurry and near-copy ones (free, once per place)
        if v.get("r") or v.get("v") or reviewed(kk) or checks[0] <= 0:
            continue
        alt = {pid(x[0]): x[5] for x in (cands.get(kk) or {}).get("c", []) if isinstance(x, list) and len(x) > 5}  # what Unsplash says each photo shows
        wrong = lambda t: bool(t) and (BAD.search(t) or PEOPLE.search(t) or not (SCENE.search(t) or PLACEISH.search(t)))  # a pug or a basket is not a view of the place
        items = [list(x[:4]) + ["", "", -99 if wrong(alt.get(pid(x[0]), "")) else 3] for x in v.get("p", [])]
        ok = choose(items, keep_n, px, checks=checks)
        if checks[0] > 0 and all(x[6] < 0 or pid(x[0]) in px for x in items):  # only once every photo was really checked
            v["p"], v["v"] = [x[:4] for x in ok], 1
    for kk, v in votes.items():  # once you have voted on a place, your yes photos show first, in the order you chose them
        if reviewed(kk):
            ys = [x[:4] for x in v.get("y", []) if str(x[0]).startswith("https://images.unsplash.com/photo-") and not blocked(x[0])][:keep_n]
            top = choose([x for x in eligible(kk) if not blocked(x[0])], want_n - len(ys), px, keep=ys, checks=checks) if fill and len(ys) < want_n else []
            used = set((have.get(kk) or {}).get("dl", []))
            if limit > 50:  # production keys: tell Unsplash each newly chosen photo is used, as its API guidelines ask
                for x in ys + top:
                    i, dl = pid(x[0]), next((y[4] for y in (cands.get(kk) or {}).get("c", []) if pid(y[0]) == pid(x[0]) and len(y) > 4), "")
                    if i not in used and str(dl).startswith("https://api.unsplash.com/") and calls < cap and left > 1:
                        try:
                            calls += 1
                            urllib.request.urlopen(urllib.request.Request(dl, headers={"Authorization": f"Client-ID {k}", **UA}), timeout=20).close()
                            used.add(i)
                        except (OSError, ValueError):  # any network hiccup: skip it, never stop the run
                            pass
            if fill:
                state.setdefault(kk, {})["m"] = int(len(ys) + len(top) < want_n)  # still short after topping up: search for more next run
            have[kk] = {"checked": today.isoformat(), "n": 3, "p": ys + [x[:4] for x in top], "r": 1, "dl": sorted(used), **({"f": len(top)} if top else {})}
    keep_px = {pid(x[0]) for v in have.values() for x in v.get("p", [])} | {pid(x[0]) for cc in cands.values() if isinstance(cc, dict) for x in cc.get("c", []) if isinstance(x, list)}
    cands["_px"] = {i: f for i, f in px.items() if i in keep_px}  # forget checks of photos no longer kept anywhere
    tmp = PHOTOS.with_suffix(".tmp")
    tmp.write_text(json.dumps(have, ensure_ascii=False, separators=(",", ":")), "utf-8")
    tmp.replace(PHOTOS)
    tmp = CANDS.with_suffix(".tmp")
    tmp.write_text(json.dumps(cands, ensure_ascii=False, separators=(",", ":")), "utf-8")
    tmp.replace(CANDS)
    full = sum(1 for v in have.values() if len(v["p"]) >= want_n)
    print(f"Photos: {done} places searched with {calls} calls ({left} left this hour), {len(px)} photos pixel-checked. {full} of {len(have)} places have {want_n}+ photos.")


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


def wikitext(x):
    """Wikitext to plain text: no templates, files, refs or markup."""
    x = re.sub(r"<!--.*?-->|<ref[^>]*/>|<ref.*?</ref>", "", x, flags=re.S)
    for _ in range(6):
        x = re.sub(r"\{\{[^{}]*\}\}", "", x)
    x = re.sub(r"\[\[(?:File|Image|Category|[a-z]{2,3}):[^\]]*\]\]", "", x, flags=re.I)
    x = re.sub(r"\[\[(?:[^|\]]*\|)?([^\]]*)\]\]", r"\1", x)
    x = re.sub(r"\[https?://\S+ ([^\]]+)\]|\[https?://\S+\]", r"\1", x)
    x = re.sub(r"'{2,}|<[^>]+>|__\w+__", "", x)
    return re.sub(r"[ \t]+", " ", __import__("html").unescape(x).replace("\xa0", " "))  # &ntilde; -> ñ, &nbsp; -> space


def lead(body):
    """The guide's opening paragraphs (up to about 700 characters) and up to 8 named sights, activities and bars."""
    top = re.split(r"(?m)^==", body, 1)[0]
    paras = [p.strip() for p in wikitext(top).split("\n") if len(p.strip()) > 60 and not p.strip().startswith(("|", "{", "!", "*", "#", ":"))]
    text = ""
    for p in paras:
        if len(text) + len(p) > 700:
            if not text:
                cut = p[:700]
                text = cut[:cut.rfind(". ") + 1] or cut
            break
        text = (text + " " + p).strip()
    names = []
    for kind, name in re.findall(r"\{\{\s*(see|do|drink)\s*\|[^}]*?\bname\s*=\s*([^|}\n]+)", body, flags=re.I):
        n = wikitext(name).strip()
        if 2 < len(n) < 60 and n not in [x[1] for x in names]:
            names.append([kind.lower(), n])
    order = {"see": 0, "do": 1, "drink": 2}
    pick = []
    for k in order:  # a mix: up to 4 sights, 3 things to do, 2 bars
        pick += [x for x in names if x[0] == k][:{"see": 4, "do": 3, "drink": 2}[k]]
    return text, pick[:9]


def tags():
    """Interest scores (beaches, nightlife, nature...) for every place, from its Wikivoyage guide. No key needed."""
    d, today = load(OUT), dt.date.today()
    have, old = d.get("tags", {}), (today - dt.timedelta(120)).isoformat()
    ap = json.loads(re.search(r"const AP=(\{.*?\});", (ROOT / "index.html").read_text("utf-8")).group(1))
    seen, todo = set(), []
    for t in d["trips"] + d.get("ground", {}).get("trips", []):
        kk = norm(t["place"] + t["country"])
        h = have.get(kk) or {}
        if kk in seen or (h.get("n") == 2 and "intro" in h and h.get("checked", "") >= (old if "v" in h else (today - dt.timedelta(14)).isoformat())) \
                or (h.get("n") == 2 and "v" not in h and h.get("checked", "") >= (today - dt.timedelta(14)).isoformat()):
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
                    intro, sights = lead(body)
                    have[kk] = {"checked": today.isoformat(), "n": 2, "v": x["title"], **interest(body), "intro": intro, "sights": sights}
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


WOMEN = re.compile(r"\b(women|woman|female|ladies|girls)\b", re.I)


def page_list(name):
    m = re.search(r"const %s=\[(.*?)\]" % name, (ROOT / "index.html").read_text("utf-8"))
    return re.findall(r"'([^']+)'", m.group(1)) if m else []


def pitches():
    """the sales line for each place, kept in index.html (const PITCH)."""
    m = re.search(r"const PITCH=(\{.*?\});\n", (ROOT / "index.html").read_text("utf-8"))
    return json.loads(m.group(1)) if m else {}


def shown():
    """enough(key): has this place enough photos to be on the site? Same rule as the page: site.photos_to_show in config.json, 5 if not set."""
    c = load(ROOT / "config.json")
    ph = {**(load(OUT).get("photos") or {}), **(load(PHOTOS) if PHOTOS.exists() else {})}
    block, least = [str(b) for b in c.get("photo_block", []) if str(b).strip()], c.get("site", {}).get("photos_to_show", 5)
    return lambda k: sum(1 for x in ((ph.get(k) or {}).get("p") or []) if x[0].startswith("https://images.unsplash.com/photo-") and not any(b in x[0] for b in block)) >= least


def live():
    """prices.json as visitors see it: only places with enough photos, none under an official do-not-travel warning (AVOID0 in index.html, or site.avoid_countries in config.json), and no women-only stays."""
    d = load(OUT)
    avoid = load(ROOT / "config.json").get("site", {}).get("avoid_countries")
    avoid = avoid if isinstance(avoid, list) else page_list("AVOID0")
    ok = shown()
    d["trips"] = [t for t in d.get("trips", []) if t["country"] not in avoid and ok(norm(t["place"] + t["country"]))]
    d["stays"] = {k: v for k, v in d.get("stays", {}).items() if not WOMEN.search(v.get("name") or "")}
    return d


# the cities whose cheapest trips go in the weekly email
EMAIL_FROM = [("NYC", "New York"), ("LAX", "Los Angeles"), ("CHI", "Chicago"), ("MIA", "Miami"), ("YTO", "Toronto"), ("YVR", "Vancouver"), ("LON", "London"), ("DUB", "Dublin"), ("SYD", "Sydney")]


def city_fares(api, cur):
    """the 40 cheapest trips from each EMAIL_FROM city, only to places on the site: {code: {"n": name, "t": {place key: [price, leave, return]}}}"""
    pl, ok, avoid, out = {c[0]: c for c in load(ROOT / "places.json").get("c", [])}, shown(), page_list("AVOID0"), {}
    ap = {v.split(":")[0]: k for k, v in json.loads(re.search(r"const AP=(\{.*?\});", (ROOT / "index.html").read_text("utf-8")).group(1)).items()}
    soon = (dt.date.today() + dt.timedelta(8)).isoformat()
    for code, name in EMAIL_FROM:
        try:
            with urllib.request.urlopen(urllib.request.Request(f"{api}/prices?from={code}&cur={cur.lower()}", headers={"User-Agent": "trip-finder/1.0"}), timeout=60) as r:
                rows = json.load(r).get("t", [])
        except (OSError, ValueError) as x:
            print(f"Email fares from {name} skipped: {x}")
            continue
        best = {}
        for x in rows:
            c = pl.get(x.get("to"))
            if not c or x["to"] == code or c[2] in avoid or not x.get("p") or str(x.get("dep", "")) < soon or str(x.get("ret", "")) <= str(x.get("dep", "")):
                continue
            k = ap.get(x["to"]) or norm(c[1] + c[2])
            if ok(k) and (k not in best or x["p"] < best[k][0]):
                best[k] = [x["p"], x["dep"], x["ret"]]
        out[code] = {"n": name, "t": dict(sorted(best.items(), key=lambda z: z[1][0])[:40])}
    return out


NOT_FOUND = """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex"><title>Page not found, Elective Travels</title><link rel="icon" href="/favicon.svg"><style>body{margin:0;min-height:100vh;display:grid;place-items:center;background:#ffd500;color:#161513;font:18px/1.5 "Helvetica Neue",Arial,sans-serif;text-align:center;padding:24px;box-sizing:border-box}h1{font-size:clamp(38px,9vw,72px);line-height:1.05;margin:0 0 12px}a{display:inline-block;margin:18px 6px 0;background:#161513;color:#fff;text-decoration:none;font-weight:700;padding:13px 22px;border-radius:12px}</style></head><body><main><h1>Wrong classroom.</h1><p>This page does not exist, but plenty of cheap trips do.</p><a href="/">Find a trip</a><a href="/guides/">Destination guides</a></main></body></html>
"""


def newsletter():
    """newsletter.html: this week's email in the house format, ready to copy into beehiiv. issue.json, if there is one, overrides any of the words or picks:
    {"subject", "preview", "headline", "open", "top": key, "more": [keys], "blurbs": {key: text}, "group_title", "group_text", "plan": "spring|grad|summer|winter", "question"}"""
    import html
    d, today = live(), dt.date.today()
    site, pit = load(ROOT / "config.json").get("site", {}), pitches()
    url = (site.get("url") or "https://electivetravels.com/").rstrip("/") + "/"
    my = load(ROOT / "issue.json") if (ROOT / "issue.json").exists() else {}
    multi_ = load(ROOT / "multi.json") if (ROOT / "multi.json").exists() else {}
    photos = {**(d.get("photos") or {}), **(load(PHOTOS) if PHOTOS.exists() else {})}
    block = [str(b) for b in load(ROOT / "config.json").get("photo_block", []) if str(b).strip()]
    rate = ((d.get("fx") or {}).get("rates") or {}).get("USD") if d.get("currency") != "USD" else 1
    money = lambda v: f"${round(v * rate):,}" if rate else f"CA${round(v):,}"
    off = lambda t: round((1 - t["price"] / t["usual"]) * 100) if t.get("usual") else 0
    day = lambda x: dt.date.fromisoformat(x).strftime("%b %-d")
    key = lambda t: norm(t["place"] + t["country"])
    soon = (today + dt.timedelta(6)).isoformat()  # the email is read over a week, so skip trips leaving in the next few days
    home = {key(t): t for t in d["trips"] if t["dep"] > soon and t["country"] != d.get("home_country")}
    names = {key(t): (t["place"].split(",")[0], t["country"]) for t in d["trips"]}
    for c in load(ROOT / "places.json").get("c", []) if (ROOT / "places.json").exists() else []:
        names.setdefault(norm(c[1] + c[2]), (c[1], c[2]))
    got, api = multi_.get("city_fares") or {}, (site.get("api") or "").rstrip("/")
    if not got and api.startswith("https://"):
        got = city_fares(api, d.get("currency", "CAD"))
    city = {c: v for c, v in got.items() if v.get("t")}
    for c, v in city.items():
        v["t"] = {k: x for k, x in v["t"].items() if x[1] > soon and k in names}
    fares = lambda k: [(v["n"], c, *v["t"][k]) for c, v in city.items() if k in v["t"]]
    fresh = lambda t: t.get("checked", "") >= (today - dt.timedelta(7)).isoformat()
    sale = sorted([t for t in home.values() if off(t) >= 15 and fresh(t) and key(t) in pit], key=lambda t: -off(t))
    wide = sorted({k for v in city.values() for k in v["t"] if k in pit and len(fares(k)) >= 4}, key=lambda k: statistics.median(f[2] for f in fares(k)))[:8]
    top = my.get("top") or (wide[today.isocalendar()[1] % len(wide)] if wide else key(sale[0]) if sale else None)
    if not top or top not in names:
        return print("Weekly email not made: no trip to lead with")
    more = [k for k in my.get("more", []) if k in names and k != top] or [key(t) for t in sale if key(t) != top][:3]
    say = {**pit, **my.get("blurbs", {})}
    e, F = html.escape, "font-family:Arial,Helvetica,sans-serif"
    link = lambda k, c="": f"{url}#/trip/{k}" if not c else f"{url}#/trip/{k}/YTO" if c == "YTO" else f"{url}?from={c}#/trip/{k}"
    btn = lambda u, t: f'<p style="margin:14px 0 0"><a href="{e(u)}" style="display:inline-block;background:#ffd500;color:#161513;{F};font-size:16px;font-weight:700;padding:13px 22px;border-radius:10px;text-decoration:none">{e(t)}</a></p>'
    kick = lambda t: f'<p style="{F};font-size:13px;font-weight:700;letter-spacing:1px;text-transform:uppercase;color:#8a6d00;margin:36px 0 6px">{e(t)}</p>'
    h2 = lambda t: f'<h2 style="{F};font-size:24px;line-height:1.2;margin:0 0 8px;color:#161513">{e(t)}</h2>'
    para = lambda t, x="": f'<p style="{F};font-size:16px;line-height:1.5;margin:0 0 8px;color:#161513;{x}">{t}</p>'
    def pic(k, w=1200, h=720, src=""):
        p = next((x for x in ((photos.get(k) or {}).get("p") or []) if "/flagged/" not in x[0] and not any(b in x[0] for b in block)), None)
        if not p:
            return ""
        at = "@" + p[3] if len(p) > 3 and re.fullmatch(r"[\w-]+", p[3] or "") else ""
        return (f'<a href="{e(link(k, src))}"><img src="{e(p[0])}&w={w}&h={h}&fit=crop&auto=format&q=70" width="552" alt="{e(names[k][0])}" style="width:100%;max-width:552px;border-radius:12px;display:block;margin:0 0 4px"></a>'
                f'<p style="{F};font-size:11px;color:#888;margin:0 0 12px">Photo: <a style="color:#888" href="https://unsplash.com/{at}?utm_source=elective_travels&utm_medium=referral">{e(p[1] or "Unsplash")}</a> / Unsplash</p>')
    def prices(k):
        """where you can go from, cheapest first, each one a link to that exact fare"""
        f = sorted(fares(k), key=lambda x: x[2])
        if k in home and not any(x[1] == "YTO" for x in f):
            f.append((d.get("home", "Toronto"), "YTO", home[k]["price"], home[k]["dep"], home[k]["ret"]))
        return para(" &nbsp;·&nbsp; ".join(f'<a href="{e(link(k, c))}" style="color:#161513">{e(n)}</a> <b>{money(p)}</b>' for n, c, p, a, b in f[:6]), "line-height:1.9")
    lo = min([x[2] for x in fares(top)] + ([home[top]["price"]] if top in home else []))
    steals, used = [], {top}
    for c, v in city.items():  # the cheapest trip from each city, a different place each time where possible
        k = next((k for k in v["t"] if k not in used and k in pit), None) or next(iter(v["t"]), None)
        if k:
            used.add(k); steals.append((v["n"], c, k, *v["t"][k]))
    wk = today.month * 100 + today.day
    plan = my.get("plan") or ("spring" if wk < 315 else "grad" if wk < 601 else "summer" if wk < 815 else "winter")
    gt, gx = {"spring": ("Spring break won't plan itself", "Somebody has to be the friend who makes it happen. Send one link, everyone adds their city, budget and vibe, and the plan builds itself."),
              "grad": ("Grad trip. No excuses.", "Years of work deserve more than a group photo. Send one link and get one plan the whole crew can afford."),
              "summer": ("Summer is shorter than you think", "Lock in the dates before everyone flakes. One link, one plan, zero group chat meltdowns."),
              "winter": ("Get out of the cold", "Send one link to the group chat. Everyone adds their city and budget. You get a beach.")}[plan]
    subject = my.get("subject") or f"{names[top][0]} for {money(lo)}?!"
    preview = my.get("preview") or "Plus the cheapest trip out of your city, and one to send the group chat."
    body = (f'<p style="{F};font-size:14px;font-weight:700;margin:0 0 18px;color:#161513"><span style="background:#ffd500;padding:5px 9px;border-radius:6px">ELECTIVE TRAVELS</span> &nbsp; Cheap trips, every Tuesday</p>'
            f'<h1 style="{F};font-size:32px;line-height:1.1;margin:0 0 12px;color:#161513">{e(my.get("headline") or "Your week needs a boarding pass.")}</h1>'
            + para(e(my.get("open") or "We dug through the fares so you don't have to. Here's where your money goes furthest this week. Prices are return, per person, in US dollars."))
            + kick("Trip of the week") + pic(top) + h2(f"{names[top][0]}, from {money(lo)} return") + para(e(say.get(top, ""))) + prices(top) + btn(link(top), f"Take me to {names[top][0]}")
            + (kick("Steal one from your city") + h2("The cheapest way out, city by city") + '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse">' + "".join(
                f'<tr><td style="{F};font-size:16px;padding:11px 0;border-bottom:1px solid #e6e2d6;color:#161513">{e(n)} &rarr; <a href="{e(link(k, c))}" style="color:#161513;font-weight:700">{e(names[k][0])}</a><br><span style="font-size:13px;color:#777">{e(names[k][1])} &middot; {day(a)} to {day(b)}</span></td>'
                f'<td align="right" style="{F};font-size:20px;font-weight:700;padding:11px 0;border-bottom:1px solid #e6e2d6;color:#161513">{money(p)}</td></tr>' for n, c, k, p, a, b in steals) + "</table>"
               + para(f'Somewhere else? <a href="{e(url)}" style="color:#161513;font-weight:700">Get prices from your city</a>.', "margin-top:12px") if steals else "")
            + (kick("Worth skipping class for") + "".join(pic(k, 1100, 560, "YTO" if k in home else "") + h2(names[k][0] + (f", {money(home[k]['price'])} return" if k in home else "")) + para(e(say.get(k, "")))
               + (para(f'{off(home[k])}% below the usual {money(home[k]["usual"])} from {e(d.get("home", "Toronto"))}, {day(home[k]["dep"])} to {day(home[k]["ret"])}.', "font-size:14px;color:#555") if k in home and off(home[k]) >= 15 else "")
               + f'<p style="margin:0 0 26px"><a href="{e(link(k, "YTO" if k in home else ""))}" style="{F};font-size:16px;font-weight:700;color:#161513">See the trip &rarr;</a></p>' for k in more) if more else "")
            + f'<div style="background:#161513;border-radius:14px;padding:24px;margin:30px 0 0"><h2 style="{F};font-size:24px;line-height:1.2;margin:0 0 8px;color:#ffd500">{e(my.get("group_title") or gt)}</h2><p style="{F};font-size:16px;line-height:1.5;margin:0;color:#fff">{e(my.get("group_text") or gx)}</p>{btn(f"{url}#/group/new/{plan}", "Start the group trip")}</div>'
            + kick("Your turn") + para(e(my.get("question") or "If you could wake up anywhere tomorrow, where would it be? Hit reply and tell us.")) + para("Know someone who needs to get out more? Forward this. You're basically a hero.")
            + f'<p style="{F};font-size:12px;line-height:1.5;color:#777;margin:30px 0 0">Fares found {dt.date.fromisoformat(str(multi_.get("updated") if multi_.get("city_fares") else d.get("updated"))[:10]).strftime("%B %-d")} and they move fast, so the price at checkout is the one that counts. You book with the airline or booking site. Some links earn us a commission, at no extra cost to you.</p>')
    page = ('<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex"><title>Weekly email</title></head>'
            '<body style="margin:0;background:#f3f1ea"><div style="max-width:600px;margin:0 auto;padding:20px;font:15px/1.5 Arial,sans-serif">'
            f'<div style="background:#fff3c2;border-radius:12px;padding:16px 18px;margin-bottom:18px"><b>Not part of the email</b><br>Subject: <b>{e(subject)}</b><br>Preview text: <b>{e(preview)}</b><br>'
            '<button onclick="var r=document.createRange();r.selectNodeContents(document.getElementById(\'mail\'));var s=getSelection();s.removeAllRanges();s.addRange(r);document.execCommand(\'copy\');this.textContent=\'Copied. Paste it into beehiiv\'" '
            'style="margin-top:10px;font:700 15px Arial;padding:10px 16px;border:0;border-radius:8px;background:#161513;color:#ffd500">Copy the email</button></div>'
            f'<div id="mail" style="background:#fff;border-radius:12px;padding:24px">{body}</div></div></body></html>')
    (ROOT / "newsletter.html").write_text(page, "utf-8")
    print("Weekly email:", subject, "| lead", names[top][0], "|", len(steals), "city steals |", len(more), "more")


# extra departure cities for guide pages: (Travelpayouts city code, name). Toronto's guides come from the nightly prices.
GUIDE_FROM = [("NYC", "New York"), ("LON", "London"), ("LAX", "Los Angeles"), ("CHI", "Chicago"), ("YVR", "Vancouver"),
              ("YMQ", "Montreal"), ("BOS", "Boston"), ("SFO", "San Francisco"), ("SYD", "Sydney")]
FONT_CSS = """@font-face{font-family:'Barlow';font-style:normal;font-weight:400;font-display:swap;src:url(FONTSbarlow-latin-ext-400-normal.woff2) format('woff2');unicode-range:U+0100-02BA,U+02BD-02C5,U+02C7-02CC,U+02CE-02D7,U+02DD-02FF,U+0304,U+0308,U+0329,U+1D00-1DBF,U+1E00-1E9F,U+1EF2-1EFF,U+2020,U+20A0-20AB,U+20AD-20C0,U+2113,U+2C60-2C7F,U+A720-A7FF}
@font-face{font-family:'Barlow';font-style:normal;font-weight:400;font-display:swap;src:url(FONTSbarlow-latin-400-normal.woff2) format('woff2');unicode-range:U+0000-00FF,U+0131,U+0152-0153,U+02BB-02BC,U+02C6,U+02DA,U+02DC,U+0304,U+0308,U+0329,U+2000-206F,U+20AC,U+2122,U+2191,U+2193,U+2212,U+2215,U+FEFF,U+FFFD}
@font-face{font-family:'Barlow';font-style:normal;font-weight:500;font-display:swap;src:url(FONTSbarlow-latin-ext-500-normal.woff2) format('woff2');unicode-range:U+0100-02BA,U+02BD-02C5,U+02C7-02CC,U+02CE-02D7,U+02DD-02FF,U+0304,U+0308,U+0329,U+1D00-1DBF,U+1E00-1E9F,U+1EF2-1EFF,U+2020,U+20A0-20AB,U+20AD-20C0,U+2113,U+2C60-2C7F,U+A720-A7FF}
@font-face{font-family:'Barlow';font-style:normal;font-weight:500;font-display:swap;src:url(FONTSbarlow-latin-500-normal.woff2) format('woff2');unicode-range:U+0000-00FF,U+0131,U+0152-0153,U+02BB-02BC,U+02C6,U+02DA,U+02DC,U+0304,U+0308,U+0329,U+2000-206F,U+20AC,U+2122,U+2191,U+2193,U+2212,U+2215,U+FEFF,U+FFFD}
@font-face{font-family:'Barlow';font-style:normal;font-weight:600;font-display:swap;src:url(FONTSbarlow-latin-ext-600-normal.woff2) format('woff2');unicode-range:U+0100-02BA,U+02BD-02C5,U+02C7-02CC,U+02CE-02D7,U+02DD-02FF,U+0304,U+0308,U+0329,U+1D00-1DBF,U+1E00-1E9F,U+1EF2-1EFF,U+2020,U+20A0-20AB,U+20AD-20C0,U+2113,U+2C60-2C7F,U+A720-A7FF}
@font-face{font-family:'Barlow';font-style:normal;font-weight:600;font-display:swap;src:url(FONTSbarlow-latin-600-normal.woff2) format('woff2');unicode-range:U+0000-00FF,U+0131,U+0152-0153,U+02BB-02BC,U+02C6,U+02DA,U+02DC,U+0304,U+0308,U+0329,U+2000-206F,U+20AC,U+2122,U+2191,U+2193,U+2212,U+2215,U+FEFF,U+FFFD}
@font-face{font-family:'Barlow Semi Condensed';font-style:normal;font-weight:600;font-display:swap;src:url(FONTSbarlow-semi-condensed-latin-ext-600-normal.woff2) format('woff2');unicode-range:U+0100-02BA,U+02BD-02C5,U+02C7-02CC,U+02CE-02D7,U+02DD-02FF,U+0304,U+0308,U+0329,U+1D00-1DBF,U+1E00-1E9F,U+1EF2-1EFF,U+2020,U+20A0-20AB,U+20AD-20C0,U+2113,U+2C60-2C7F,U+A720-A7FF}
@font-face{font-family:'Barlow Semi Condensed';font-style:normal;font-weight:600;font-display:swap;src:url(FONTSbarlow-semi-condensed-latin-600-normal.woff2) format('woff2');unicode-range:U+0000-00FF,U+0131,U+0152-0153,U+02BB-02BC,U+02C6,U+02DA,U+02DC,U+0304,U+0308,U+0329,U+2000-206F,U+20AC,U+2122,U+2191,U+2193,U+2212,U+2215,U+FEFF,U+FFFD}
@font-face{font-family:'Barlow Semi Condensed';font-style:normal;font-weight:700;font-display:swap;src:url(FONTSbarlow-semi-condensed-latin-ext-700-normal.woff2) format('woff2');unicode-range:U+0100-02BA,U+02BD-02C5,U+02C7-02CC,U+02CE-02D7,U+02DD-02FF,U+0304,U+0308,U+0329,U+1D00-1DBF,U+1E00-1E9F,U+1EF2-1EFF,U+2020,U+20A0-20AB,U+20AD-20C0,U+2113,U+2C60-2C7F,U+A720-A7FF}
@font-face{font-family:'Barlow Semi Condensed';font-style:normal;font-weight:700;font-display:swap;src:url(FONTSbarlow-semi-condensed-latin-700-normal.woff2) format('woff2');unicode-range:U+0000-00FF,U+0131,U+0152-0153,U+02BB-02BC,U+02C6,U+02DA,U+02DC,U+0304,U+0308,U+0329,U+2000-206F,U+20AC,U+2122,U+2191,U+2193,U+2212,U+2215,U+FEFF,U+FFFD}"""
GUIDE_CSS = """:root{color-scheme:light dark;--bg:light-dark(#fff,#13120d);--card:light-dark(#f6f5f1,#1f1d16);--ink:light-dark(#161513,#f5f1e4);--dim:light-dark(#5b574d,#b8b09c);--line:light-dark(#e3e0d7,#37332a)}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:17px/1.6 Barlow,"Helvetica Neue",Arial,sans-serif}a{color:inherit}
h1,h2,.br b{font-family:"Barlow Semi Condensed",Barlow,Arial,sans-serif;line-height:1.1}.w{max-width:1000px;margin:0 auto;padding:0 20px}
header{border-bottom:1px solid var(--line)}header .w{display:flex;align-items:center;justify-content:space-between;gap:12px;min-height:64px}.br{display:flex;align-items:center;gap:10px;text-decoration:none}.br svg{width:38px;height:38px}.br b{font-size:22px}
.cta{white-space:nowrap;display:inline-flex;align-items:center;justify-content:center;min-height:46px;padding:0 18px;border-radius:10px;background:#ffd500;color:#161513;font-weight:700;text-decoration:none}.alt{background:transparent;border:1.5px solid var(--line);color:var(--ink)}
.hero{position:relative;margin:24px 0 0;border-radius:18px;overflow:hidden;aspect-ratio:16/8;background:var(--card)}.hero img{width:100%;height:100%;object-fit:cover;display:block}.cr{position:absolute;right:10px;bottom:10px;display:flex;align-items:center;min-width:24px;height:24px;background:#0008;color:#fff;font-size:12px;border-radius:12px;text-decoration:none}.cr i{font:italic 700 12px/24px Georgia,serif;width:24px;text-align:center}.cr span{display:none;padding-right:9px}.cr:hover,.cr:focus-visible{background:#000c}.cr:hover span,.cr:focus-visible span{display:inline;text-decoration:underline}.loc{margin:18px 0 0;padding:12px 16px;border-radius:12px;background:#ffd500;color:#161513;font-weight:600}.loc a{color:inherit;margin-left:4px}
h1{font-size:clamp(34px,6vw,56px);margin:24px 0 6px}.sub{color:var(--dim);margin:0 0 18px}.grid{display:grid;grid-template-columns:1.4fr 1fr;gap:28px;align-items:start}@media(max-width:760px){.grid{grid-template-columns:1fr}.grid aside{order:-1}.br b{font-size:19px}}
.box{background:var(--card);border-radius:16px;padding:20px}.big{font:700 44px/1 "Barlow Semi Condensed",Arial,sans-serif}.was{color:var(--dim);text-decoration:line-through;margin-left:6px}.tag{display:inline-block;font-size:13px;font-weight:700;padding:3px 8px;border-radius:6px;background:#fff3c2;color:#6b5200;margin:8px 6px 0 0}.off{background:#c8102e;color:#fff}
.btns{display:grid;gap:8px;margin-top:16px}.lst{list-style:none;padding:0;margin:10px 0 0;display:grid;gap:8px}.lst a{display:flex;justify-content:space-between;gap:10px;padding:12px 14px;border:1px solid var(--line);border-radius:12px;text-decoration:none}.lst span{color:var(--dim);font-size:15px}
h2{font-size:28px;margin:34px 0 10px}.chips{display:flex;flex-wrap:wrap;gap:8px}.chips span{border:1px solid var(--line);border-radius:99px;padding:5px 12px;font-size:15px}.src{font-size:13px;color:var(--dim)}
.sim{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:12px}.sim a{padding:14px;border:1px solid var(--line);border-radius:12px;text-decoration:none}.sim b{display:block}
details{border-bottom:1px solid var(--line);padding:12px 0}summary{font-weight:600;cursor:pointer}footer{margin-top:50px;border-top:1px solid var(--line);padding:24px 0 40px;font-size:14px;color:var(--dim)}footer a{margin-right:14px;display:inline-block}
.idx{columns:3 220px;gap:24px}.idx a{display:flex;justify-content:space-between;gap:8px;padding:5px 0;text-decoration:none;break-inside:avoid;border-bottom:1px solid var(--line)}.hk{font:700 21px/1.25 'Barlow Semi Condensed',sans-serif;margin:4px 0 8px}.dt{width:100%;border-collapse:collapse;margin:8px 0 18px;font-size:15px}.dt th,.dt td{text-align:left;padding:8px 6px;border-bottom:1px solid var(--line)}.dt th{color:var(--dim);font-weight:600}.dt td:last-child,.dt th:last-child{text-align:right}h3{font-size:17px;margin:18px 0 4px}"""
LOGO = ('<svg viewBox="0 0 64 64" aria-hidden="true"><rect width="64" height="64" rx="12" fill="#ffd500"/><path fill="#161513" d="M18 13H59a3 3 0 0 1 3 3V48a3 3 0 0 1-3 3H18L2 38V26Z"/>'
        '<circle cx="11.5" cy="32" r="3.4" fill="#ffd500"/><path fill="#ffd500" fill-rule="evenodd" d="M19 22H28V42H23.2V27H19ZM36 22H41.5a4 4 0 0 1 4 4V38a4 4 0 0 1-4 4H36a4 4 0 0 1-4-4V26a4 4 0 0 1 4-4ZM37 26.6V37.4H40.5V26.6ZM48 22H57V42H52.2V27H48Z"/></svg>')
# the same privacy rule as the app: the partner script loads after an OK, or outside Europe unless the visitor said no
TPJS = ("<script>(function(){try{var c=JSON.parse(localStorage.getItem('et-consent')||'null'),z=Intl.DateTimeFormat().resolvedOptions().timeZone||'',"
        "eu=!z||/^(Europe\\/|UTC|GMT|Etc\\/)/.test(z)||/^Atlantic\\/(Canary|Madeira|Azores|Reykjavik|Faroe)$/.test(z)||/^Asia\\/(Nicosia|Famagusta)$/.test(z);"
        "if(c==='all'||(!eu&&c!=='nec'&&!navigator.globalPrivacyControl)){var s=document.createElement('script');s.async=1;s.setAttribute('data-cmp-ab','2');"
        "s.src='https://tp-em.com/NjI3Mjkw.js?t=627290';document.head.appendChild(s)}}catch(e){}})()</script>")
LIKEP = {"beach": "the beaches", "night": "the nightlife", "nature": "the views", "adventure": "the hikes", "food": "the food", "fashion": "the shopping",
         "history": "the old streets", "arts": "the live music and art", "sports": "the game days", "chill": "the slow days"}
NEG = re.compile(r"povert|slum|shanty|unemploy|crime|criminal|murder|violen|danger|unsafe|pollut|homeless|corrupt|\bwars?\b|earthquake|disaster|drug|cartel|gang|terror|robber|theft|kidnap|prostitut|squalid|filth|dirty|ugly|boring|depress|declin|decay|neglect|avoid|scam|beggar|riot|protest|massacre|genocide|conquista|slaver|coloni[sz]|refugee|famine|epidemic|disease|stuffy|dusty|drab|bland|gritty|seedy|run-down|sketchy|shabby|grim\b|unwise|caution|careful|beware|warn|harass|pickpocket", re.I)
DRY = re.compile(r"population|inhabitants|million (?:people|residents)|residents|\((?:19|20)\d\d\)|metropolitan|metro area|census|county seat|square (?:km|kilomet|mile)|economic hub|transportation|seaway|agricultur|industr", re.I)
DATED = re.compile(r"\b(january|february|march|april|may|june|july|august|september|october|november|december|festival|fest|fiesta|parade|carnival|carnaval|strut|holiday|christmas|easter|new year'?s?)\b|\bday$", re.I)
FUN = re.compile(r"beach|nightlife|\bbars?\b|\bclubs?\b|party|food|cuisine|festival|music|\bart|vibrant|lively|famous|known for|best|beautiful|stunning|popular|\bfun\b|young|student|cheap|budget|surf|hik|island|lake|mountain|views?\b|market|shopping|culture|charm|relax|warm|sun|theme park|museum|canal|river|park", re.I)


def upbeat(text, n=3):
    """The guide intro, upbeat: the opening sentence plus the liveliest others, without gloomy lines (poverty, crime, wars) or dry ones (population, census)."""
    t = re.sub(r"\b(St|Dr|Mt|Ave|e\.g|i\.e|approx|ca|vs|U\.S|Jr|Ft)\.|(?<=\d)\.(?=\d)|\b[A-Z]\.(?=\s?[A-Z]\.|,)", lambda m: m.group(0).replace(".", "\u2024"), text or "")
    a = [x.strip().replace("\u2024", ".") for x in re.findall(r"[^.!?]+(?:[.!?]+[\"')]?(?=\s|$)|$)", t)]
    ok = [(i, x) for i, x in enumerate(a) if 25 < len(x) < 300 and re.match(r"[A-Z0-9\"'(]", x) and not NEG.search(x) and not DRY.search(x)]
    best = sorted(ok, key=lambda z: -(len(FUN.findall(z[1])) + (2 if z[0] == 0 else 0)))[:n]
    return " ".join(x for _, x in sorted(best))


def hook(g):
    """'Come for the beaches, stay for the nightlife.' Museums and history show up in every guide, so they count for less here."""
    w = {"arts": .5, "history": .6}
    p = [LIKEP[k] for k, v in sorted(((k, g.get(k, 0) * w.get(k, 1)) for k in LIKEP), key=lambda z: -z[1]) if v >= 1.5][:3]
    return "" if not p else f"Come for {p[0]}." if len(p) == 1 else f"Come for {p[0]}, stay for {' and '.join(p[1:])}."


NICE = {"beach": "Beaches", "night": "Nightlife", "nature": "Nature", "adventure": "Outdoor adventure", "food": "Food", "fashion": "Shopping",
        "history": "History and culture", "arts": "Arts and music", "sports": "Sports", "chill": "Chill and wellness"}


# overland legs for multi-city trips: (city, country, city, country, mode, hours by the usual fastest bus, train or ferry)
LEGS = [
 ("Barcelona","Spain","Nice","France","train",7.5),("Barcelona","Spain","Valencia","Spain","train",3),("Barcelona","Spain","Madrid","Spain","train",2.5),
 ("Barcelona","Spain","Marseille","France","train",4.5),("Madrid","Spain","Valencia","Spain","train",2),("Madrid","Spain","Seville","Spain","train",2.5),
 ("Madrid","Spain","Granada","Spain","train",3.5),("Madrid","Spain","Málaga","Spain","train",2.5),("Seville","Spain","Granada","Spain","bus",3),
 ("Seville","Spain","Málaga","Spain","train",2),("Granada","Spain","Málaga","Spain","bus",1.5),("Seville","Spain","Lisbon","Portugal","bus",7),
 ("Lisbon","Portugal","Porto","Portugal","train",3),("Lisbon","Portugal","Faro","Portugal","bus",3),("Madrid","Spain","Lisbon","Portugal","bus",8),
 ("Paris","France","Brussels","Belgium","train",1.5),("Paris","France","London","United Kingdom","train",2.5),("Paris","France","Amsterdam","Netherlands","train",3.5),
 ("Paris","France","Lyon","France","train",2),("Paris","France","Bordeaux","France","train",2),("Paris","France","Strasbourg","France","train",2),
 ("Lyon","France","Nice","France","train",5),("Lyon","France","Geneva","Switzerland","train",2),("Lyon","France","Marseille","France","train",2),
 ("Nice","France","Marseille","France","train",2.5),("Nice","France","Milan","Italy","train",5),("Brussels","Belgium","Amsterdam","Netherlands","train",2),
 ("Brussels","Belgium","London","United Kingdom","train",2),("Amsterdam","Netherlands","Berlin","Germany","train",6),("Amsterdam","Netherlands","Cologne","Germany","train",3),
 ("Cologne","Germany","Frankfurt","Germany","train",1),("Frankfurt","Germany","Munich","Germany","train",3.5),("Berlin","Germany","Prague","Czechia","train",4.5),
 ("Berlin","Germany","Hamburg","Germany","train",2),("Hamburg","Germany","Copenhagen","Denmark","train",5),("Copenhagen","Denmark","Stockholm","Sweden","train",5),
 ("Stockholm","Sweden","Oslo","Norway","train",6),("Oslo","Norway","Bergen","Norway","train",7),("Munich","Germany","Prague","Czechia","bus",4.5),
 ("Munich","Germany","Salzburg","Austria","train",1.5),("Munich","Germany","Vienna","Austria","train",4),("Munich","Germany","Zurich","Switzerland","train",3.5),
 ("Zurich","Switzerland","Milan","Italy","train",3.5),("Zurich","Switzerland","Geneva","Switzerland","train",3),("Prague","Czechia","Vienna","Austria","train",4),
 ("Prague","Czechia","Kraków","Poland","bus",7),("Vienna","Austria","Budapest","Hungary","train",2.5),("Vienna","Austria","Salzburg","Austria","train",2.5),
 ("Vienna","Austria","Bratislava","Slovakia","train",1),("Budapest","Hungary","Bratislava","Slovakia","train",2.5),("Budapest","Hungary","Zagreb","Croatia","bus",5),
 ("Budapest","Hungary","Kraków","Poland","bus",7),("Kraków","Poland","Warsaw","Poland","train",2.5),("Warsaw","Poland","Berlin","Germany","train",5.5),
 ("Zagreb","Croatia","Ljubljana","Slovenia","train",2.5),("Ljubljana","Slovenia","Venice","Italy","bus",3.5),("Zagreb","Croatia","Split","Croatia","bus",5),
 ("Split","Croatia","Dubrovnik","Croatia","bus",4.5),("Dubrovnik","Croatia","Kotor","Montenegro","bus",2.5),("Milan","Italy","Venice","Italy","train",2.5),
 ("Venice","Italy","Florence","Italy","train",2),("Florence","Italy","Rome","Italy","train",1.5),("Rome","Italy","Naples","Italy","train",1.5),
 ("Milan","Italy","Florence","Italy","train",2),("Milan","Italy","Rome","Italy","train",3),("Bologna","Italy","Venice","Italy","train",1.5),
 ("Bologna","Italy","Milan","Italy","train",1),("Bologna","Italy","Florence","Italy","train",1),("London","United Kingdom","Edinburgh","United Kingdom","train",4.5),
 ("London","United Kingdom","Manchester","United Kingdom","train",2),("Edinburgh","United Kingdom","Glasgow","United Kingdom","train",1),
 ("Manchester","United Kingdom","Edinburgh","United Kingdom","train",3.5),("Dublin","Ireland","Belfast","United Kingdom","bus",2),
 ("Athens","Greece","Thessaloniki","Greece","train",4.5),
 ("New York","United States","Boston","United States","bus",4),("New York","United States","Philadelphia","United States","train",1.5),
 ("New York","United States","Washington, D.C.","United States","train",3.5),("Philadelphia","United States","Washington, D.C.","United States","train",2),
 ("Boston","United States","Montreal","Canada","bus",7),("Montreal","Canada","Quebec City","Canada","train",3),("Montreal","Canada","Ottawa","Canada","train",2),
 ("Los Angeles","United States","San Diego","United States","train",3),("Los Angeles","United States","Las Vegas","United States","bus",5),
 ("Vancouver","Canada","Seattle","United States","bus",4),("Seattle","United States","Portland","United States","train",3.5),("Vancouver","Canada","Victoria","Canada","ferry",3.5),
 ("Miami","United States","Orlando","United States","bus",4),("Orlando","United States","Tampa","United States","bus",1.5),("Miami","United States","Key West","United States","bus",4.5),
 ("Cancún","Mexico","Tulum","Mexico","bus",2),("Cancún","Mexico","Playa del Carmen","Mexico","bus",1),("Playa del Carmen","Mexico","Tulum","Mexico","bus",1),
 ("Mexico City","Mexico","Oaxaca","Mexico","bus",6.5),("Mexico City","Mexico","Puebla","Mexico","bus",2),("Mexico City","Mexico","Guadalajara","Mexico","bus",7),
 ("Cartagena","Colombia","Santa Marta","Colombia","bus",4.5),("Buenos Aires","Argentina","Montevideo","Uruguay","ferry",2.5),
 ("Rio de Janeiro","Brazil","São Paulo","Brazil","bus",6),("Santiago","Chile","Valparaíso","Chile","bus",1.5),
 ("Tokyo","Japan","Osaka","Japan","train",2.5),("Tokyo","Japan","Kyoto","Japan","train",2.5),("Osaka","Japan","Kyoto","Japan","train",0.5),
 ("Osaka","Japan","Hiroshima","Japan","train",1.5),("Seoul","South Korea","Busan","South Korea","train",2.5),("Taipei","Taiwan","Kaohsiung","Taiwan","train",1.5),
 ("Hong Kong","Hong Kong","Macau","Macau","ferry",1),("Bangkok","Thailand","Pattaya","Thailand","bus",2),("Bangkok","Thailand","Siem Reap","Cambodia","bus",8),
 ("Kuala Lumpur","Malaysia","Singapore","Singapore","bus",5),("Kuala Lumpur","Malaysia","Penang","Malaysia","bus",5),
 ("Ho Chi Minh City","Vietnam","Phnom Penh","Cambodia","bus",6.5),("Dubai","United Arab Emirates","Abu Dhabi","United Arab Emirates","bus",2),
 ("Sydney","Australia","Canberra","Australia","bus",3.5)]


def multi():
    """multi.json: multi-city trips from the home city (fly into the first city, bus, train or ferry between the others, fly home from the last), priced each night with one-way fares from the helper worker."""
    d, today = load(OUT), dt.date.today()
    cfg = load(ROOT / "config.json")
    api = (cfg.get("site", {}).get("api") or "").rstrip("/")
    if not api.startswith("https://"):
        return print("Multi-city trips skipped: no helper address in config.json")
    cur, home = d.get("currency", "CAD"), "YTO"  # the home city's code (origin_used is a record of searched areas, not a code)
    ap = json.loads(re.search(r"const AP=(\{.*?\});", (ROOT / "index.html").read_text("utf-8")).group(1))
    pl = {}
    for c in (load(ROOT / "places.json").get("c", []) if (ROOT / "places.json").exists() else []):
        pl.setdefault(norm(c[1]) + norm(c[2]), c)
    trips = {norm(t["place"] + t["country"]): t for t in d.get("trips", [])}
    short = {norm(t["place"].split(",")[0]) + norm(t["country"]): k for k, t in trips.items()}
    alias = {"quebeccitycanada": "quebeccanada", "czechia": "czechrepublic"}
    def city(name, country):  # -> (key, display name, airport city code or "")
        k = norm(name + country)
        k = k if k in trips else short.get(k, k)
        t = trips.get(k)
        code = (t or {}).get("code3") or (ap.get(k) or "").split(":")[0]
        if not code:
            p = pl.get(norm(name) + norm(country)) or pl.get(alias.get(k, "")) or pl.get(norm(name) + alias.get(norm(country), ""))
            code = p[0] if p else ""
        return k, (t or {}).get("place", name), country, code
    graph = {}
    for a, ac, b, bc, mode, hours in LEGS:
        A, B = city(a, ac), city(b, bc)
        graph.setdefault(A, []).append((B, mode, hours))
        graph.setdefault(B, []).append((A, mode, hours))
    calls = [0]
    def fares(**q):  # one-way fares on one route: [(date, price, row)]
        calls[0] += 1
        u = f"{api}/prices?" + urllib.parse.urlencode({"cur": cur.lower(), "ow": 1, **q})
        try:
            with urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "trip-finder/1.0"}), timeout=90) as r:
                rows = json.load(r).get("t", [])
        except (OSError, ValueError) as x:
            print("Multi-city fares skipped:", x)
            return []
        time.sleep(1)  # gentle on the fare data: about 170 checks a night
        return [(x["dep"], x["p"], x) for x in rows if x.get("p") and str(x.get("dep", "")) > (today + dt.timedelta(3)).isoformat()]
    paths = []
    def walk(path, hours):
        if 2 <= len(path) <= 4 and path[0][3] and path[-1][3]:
            paths.append((list(path), hours))
        if len(path) == 4:
            return
        for nxt, mode, h in graph.get(path[-1], []):
            if nxt not in path and hours + h <= 16:
                walk(path + [nxt], hours + h)
    for start in graph:
        walk([start], 0)
    ends = sorted({p[-1] for p, _ in paths}, key=lambda c: c[1])
    if not paths:
        return print("Multi-city trips skipped: no routes")
    outbound = {}
    for c in sorted({p[0] for p, _ in paths}, key=lambda c: c[1]):
        outbound[c] = fares(**{"from": home, "to": c[3]})
    back = {}
    for c in ends:
        back[c] = fares(**{"from": c[3], "to": home})
    import math
    hp = next((c for c in pl.values() if c[0] == home), None)
    def near(c):  # flying to a city a short train ride from home makes no sense (Toronto to Ottawa)
        p = next((x for x in pl.values() if x[0] == c[3]), None)
        if not (hp and p and p[4] is not None and hp[4] is not None):
            return False
        a1, a2, dl = math.radians(hp[4]), math.radians(p[4]), math.radians(p[5] - hp[5])
        return 6371 * math.acos(min(1, math.sin(a1) * math.sin(a2) + math.cos(a1) * math.cos(a2) * math.cos(dl))) < 450
    found = []
    for path, hours in paths:
        if path[0][3] == home or path[-1][3] == home or near(path[0]) or near(path[-1]):
            continue
        nights = [3] * len(path) if len(path) < 4 else [3, 2, 2, 3]
        n = sum(nights)
        best = None
        for o in outbound.get(path[0], []):
            for r in back.get(path[-1], []):
                gap = (dt.date.fromisoformat(r[0][:10]) - dt.date.fromisoformat(o[0][:10])).days
                if n - 1 <= gap <= n + 3 and (not best or o[1] + r[1] < best[0]):
                    best = (o[1] + r[1], o, r, gap)
        if not best:
            continue
        total, o, r, gap = best
        legs, cities = [], []
        for i, c in enumerate(path):
            cities.append({"k": c[0], "name": c[1], "country": c[2], "code": c[3], "nights": nights[i] + (gap - n if i == len(path) - 1 else 0)})
            if i < len(path) - 1:
                nxt = path[i + 1]
                mode, h = next((m, hh) for x, m, hh in graph[c] if x == nxt)
                legs.append({"type": "ground", "from": c[1], "to": nxt[1], "mode": mode, "hours": h})
        fly = lambda f, a, b: {"type": "fly", "from": a, "to": b, "date": f[0][:10], "price": f[1], "stops": f[2].get("stops"), "air": f[2].get("air") or "", "url": f[2].get("url") or ""}
        found.append({"id": "-".join(norm(c[1]) for c in path), "cities": cities, "legs": [fly(o, d.get("home", "Toronto"), path[0][1])] + legs + [fly(r, path[-1][1], d.get("home", "Toronto"))],
                      "total": total, "dep": o[0][:10], "ret": r[0][:10], "nights": gap, "hours": hours, "region": (trips.get(path[0][0]) or {}).get("region") or (pl.get(norm(path[0][1]) + norm(path[0][2])) or ["", "", "", ""])[3] or ""})
    found.sort(key=lambda t: (t["total"], -len(t["cities"])))
    pick, used, first = [], {}, {}
    per = {2: 0, 3: 0, 4: 0}
    for t in found:  # variety: each city in at most 4 trips, each first city at most 2
        ks = [c["k"] for c in t["cities"]]
        if per[len(ks)] >= 20 or first.get(ks[0], 0) >= 2 or any(used.get(k, 0) >= 4 for k in ks) or any(sorted(ks) == sorted(c["k"] for c in p["cities"]) for p in pick):
            continue
        pick.append(t)
        per[len(ks)] += 1
        first[ks[0]] = first.get(ks[0], 0) + 1
        for k in ks:
            used[k] = used.get(k, 0) + 1
        if len(pick) >= 60:
            break
    (ROOT / "multi.json").write_text(json.dumps({"updated": today.isoformat(), "currency": cur, "home": d.get("home", "Toronto"), "trips": pick, "city_fares": city_fares(api, cur)}, ensure_ascii=False, separators=(",", ":")), "utf-8")
    print(f"Multi-city: {len(pick)} trips from {len(found)} that fit, {len(paths)} routes, {calls[0]} price checks")


def guides():
    """guides/: one page per destination (with today's price, dates, stay, things to do and photos), an index and sitemap.xml, so search engines can find the site."""
    import html, shutil
    e = html.escape
    d, today = live(), dt.date.today()
    cfg = load(ROOT / "config.json")
    site = cfg.get("site", {}); marker = str(site.get("tp_marker") or cfg.get("tp_marker") or "")
    url = (site.get("url") or "https://electivetravels.com/").rstrip("/") + "/"
    photos = load(PHOTOS) if PHOTOS.exists() else d.get("photos", {})
    block = [str(b) for b in cfg.get("photo_block", []) if str(b).strip()]
    rate = ((d.get("fx") or fx(d.get("currency", "CAD")) or {}).get("rates") or {}).get("USD") if d.get("currency") != "USD" else 1
    cur, k = ("USD", rate) if rate else (d.get("currency", "CAD"), 1)
    money = lambda v: {"USD": "$", "CAD": "CA$"}.get(cur, cur + " ") + f"{round(v * k):,}"
    day = lambda s: dt.date.fromisoformat(s).strftime("%a, %b %-d")
    home, origin = d.get("home", "Toronto"), "YTO"
    ap = json.loads(re.search(r"const AP=(\{.*?\});", (ROOT / "index.html").read_text("utf-8")).group(1))
    tg, stays, pit = d.get("tags", {}), d.get("stays", {}), pitches()
    cn = namer(known_names(d))
    one = {}
    for t in sorted((t for t in d.get("trips", []) if t["dep"] > today.isoformat()), key=lambda t: (t.get("checked", ""), -t["price"])):
        t = {**t, "place": cn(t["place"], t["country"])}
        one[norm(t["place"] + t["country"])] = t  # one page per place, the most recently checked fare
    med = region_medians(one.values())
    trips = [t for t in one.values() if not outlier(t, med)]
    logged = {}  # what each place cost on each day we checked it, for the price history on its page
    if LOG.exists():
        with LOG.open(encoding="utf-8", newline="") as f:
            for r in csv.DictReader(f):
                logged.setdefault(norm(cn(r["place"], r["country"]) + r["country"]), []).append(r)
    pl = {c[0]: c for c in load(ROOT / "places.json").get("c", [])} if (ROOT / "places.json").exists() else {}
    def km(a, b):
        import math
        (y1, x1), (y2, x2) = [(math.radians(p[4]), math.radians(p[5])) for p in (a, b)]
        return round(6371 * 2 * math.asin(math.sqrt(math.sin((y2 - y1) / 2) ** 2 + math.cos(y1) * math.cos(y2) * math.sin((x2 - x1) / 2) ** 2)))
    slug = lambda x: re.sub(r"^-|-$", "", re.sub(r"[^a-z0-9]+", "-", unicodedata.normalize("NFKD", x).encode("ascii", "ignore").decode().lower().replace("&", " and ")))
    out = ROOT / "guides"
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir()
    head = lambda title, desc, canon, img="", hide=False, frm="", k="": (
        '<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        + ('<meta name="robots" content="noindex,follow">' if hide else '')
        + f'<title>{e(title)}</title><meta name="description" content="{e(desc)}"><link rel="canonical" href="{e(canon)}">'
        f'<meta property="og:title" content="{e(title)}"><meta property="og:description" content="{e(desc)}"><meta property="og:url" content="{e(canon)}"><meta property="og:type" content="website">'
        + f'<meta property="og:image" content="{e(img or url + "og.png")}"><meta name="twitter:card" content="summary_large_image">'
        + f'<link rel="icon" href="{e(url)}favicon.svg">'
        f'<style>{FONT_CSS.replace("FONTS", url + "fonts/")}{GUIDE_CSS}</style>{TPJS}</head><body><header><div class="w"><a class="br" href="{e(url)}">{LOGO}<b>Elective Travels</b></a>'
        f'<a class="cta alt" href="{e(url)}guides/">All places</a></div></header><main class="w" data-from="{e(frm)}" data-k="{e(k)}">')
    tzc = {}  # time zone -> nearest departure city, the same table the app uses to pick a visitor's home city
    m_tz = re.search(r"const TZC=(\{.*?\});", (ROOT / "index.html").read_text("utf-8"))
    if m_tz:
        tzc = dict(re.findall(r"'([^']+)':'([A-Z]{3})'", m_tz.group(1)))
    plc = {c[0]: c for c in load(ROOT / "places.json").get("c", [])} if (ROOT / "places.json").exists() else {}
    names = {c: (plc.get(c) or [c, ""])[1] for c in set(tzc.values()) if (plc.get(c) or [c, ""])[1]}
    gsub = {c: slug(n) + "/" for c, n in GUIDE_FROM}
    locjs = ("<script>(()=>{const m=document.querySelector('main[data-from]');if(!m||!m.dataset.from)return;let z='';try{z=Intl.DateTimeFormat().resolvedOptions().timeZone}catch(e){}"
             f"const T={json.dumps({z: c for z, c in tzc.items() if c in names})},N={json.dumps(names, ensure_ascii=False)},G={json.dumps(gsub)},B={json.dumps(url)};"
             "const c=T[z];if(!c||c===m.dataset.from)return;const k=m.dataset.k,h=k?B+'?from='+c+'#/trip/'+k:G[c]?B+'guides/'+G[c]:B+'?from='+c;"
             "const p=document.createElement('p'),a=document.createElement('a');p.className='loc';p.append('Flying from '+N[c]+'? ');a.href=h;a.textContent=(k?'See this trip':'See cheap trips')+' from '+N[c];p.append(a);m.prepend(p)})()</script>")
    foot = (f'</main><footer><div class="w"><p>Prices are return fares for 1 adult, found automatically and not guaranteed: always check the final price on the booking site. '
            'Some links earn us a commission at no extra cost to you.</p>'
            f'<p><a href="{e(url)}">Elective Travels</a><a href="{e(url)}#/about">About</a><a href="{e(url)}#/privacy">Privacy</a><a href="{e(url)}#/cookies">Cookies</a>'
            f'<a href="{e(url)}#/terms">Terms</a><a href="{e(url)}#/disclosure">Affiliate disclosure</a><a href="{e(url)}#/contact">Contact</a><a href="{e(url)}#/credits">Sources and credits</a></p></div></footer>' + locjs + '</body></html>')
    def daily(rows):
        by = {}
        for r in rows:
            by[r["checked"]] = min(by.get(r["checked"], 1e9), float(r["price"]))
        return by

    def cheap_month(rows):
        by = {}
        for r in rows:
            if r["depart"] > today.isoformat():
                m = r["depart"][:7]
                by[m] = min(by.get(m, 1e9), float(r["price"]))
        if len(by) < 2:
            return ""
        m = min(by, key=by.get)
        return (f"Of the dates we have tracked, leaving in {dt.date.fromisoformat(m + '-01').strftime('%B %Y')} has been cheapest, from {money(by[m])} return. "
                "Fares change every day, so check the dates above.")

    def hist_html(rows, t):
        """What this trip has cost each day we checked it, and the cheapest other dates seen lately: numbers only this page has."""
        by = daily(rows)
        if len(by) < 3:
            return ""
        v = sorted(by.values())
        lo, hi, mid = v[0], v[-1], statistics.median(v)
        first = min(by)
        now = by.get(max(by))
        alt, got = [], set()
        for r in sorted((r for r in rows if r["depart"] > today.isoformat() and r["checked"] >= (today - dt.timedelta(14)).isoformat()), key=lambda r: float(r["price"])):
            k2 = (r["depart"], r["return"])
            if k2 in got or k2 == (t["dep"], t["ret"]) or float(r["price"]) < t["price"]:  # a cheaper fare seen days ago may be gone
                continue
            got.add(k2)
            alt.append(r)
            if len(alt) == 5:
                break
        badge = t.get("usual") and t["price"] <= t["usual"] * .85  # the page already says "% below usual"
        note = ("That is the lowest we have seen." if t["price"] <= lo else "" if badge and t["price"] >= mid * .95 else
                f"That is {round((1 - t['price'] / mid) * 100)}% below the typical fare we have seen." if t["price"] < mid * .95 else
                "That is about the typical fare we have seen." if t["price"] <= mid * 1.05 else
                "That is above the typical fare we have seen, so it may be worth waiting.")
        rowsh = "".join(f"<tr><td>{day(r['depart'])} to {day(r['return'])}</td><td>{(dt.date.fromisoformat(r['return']) - dt.date.fromisoformat(r['depart'])).days} nights</td><td>{money(float(r['price']))}</td></tr>" for r in alt)
        return (f'<h2>What this trip has cost</h2><p>We have checked fares from {e(home)} to {e(t["place"])} on {len(by)} days since {dt.date.fromisoformat(first).strftime("%B %-d")}. '
                f'The cheapest return fare on each day ranged from {money(lo)} to {money(hi)}, and was usually about {money(mid)}. The fare above is {money(t["price"])}. {note}</p>'
                + (f'<h3>More dates we found lately</h3><table class="dt"><tr><th>Dates</th><th>Stay</th><th>Return fare</th></tr>{rowsh}</table>' if alt else ""))

    def build(trips, home, origin, sub, home_country):
        """One guide page per trip in trips, written to guides/<sub>. Returns [(path, trip)]."""
        regions, done = {}, []
        for t in trips:
            regions.setdefault(t.get("region") or "Other", []).append(t)
        if sub:
            (out / sub).mkdir(parents=True, exist_ok=True)
        for t in sorted(trips, key=lambda t: t["price"]):
            kk = norm(t["place"] + t["country"])
            g, st = tg.get(kk) or {}, stays.get(kk) or {}
            pics = [p for p in ((photos.get(kk) or {}).get("p") or []) if "/flagged/" not in p[0] and not any(b in p[0] for b in block)]
            code = t.get("code3") or (ap.get(kk) or "").split(":")[0]
            off = round((1 - t["price"] / t["usual"]) * 100) if t.get("usual") else 0
            nights = (dt.date.fromisoformat(t["ret"]) - dt.date.fromisoformat(t["dep"])).days
            ddmm = lambda s: s[8:10] + s[5:7]
            fly = t["url"] if re.match(r"https://(www\.)?(kiwi|aviasales)\.com/", t.get("url") or "") else (
                f"https://www.aviasales.com/search/{origin}{ddmm(t['dep'])}{code}{ddmm(t['ret'])}1?currency={cur.lower()}" + (f"&marker={marker}" if marker else "") if code else
                "https://www.aviasales.com/" + (f"?marker={marker}" if marker else ""))
            stay_url = (f"https://www.booking.com/searchresults.html?ss={urllib.parse.quote(st['name'] + ', ' + t['place'])}&checkin={t['dep']}&checkout={t['ret']}&group_adults=1&no_rooms=1&group_children=0&selected_currency={cur}"
                        if st.get("name") else f"https://www.booking.com/searchresults.html?ss={urllib.parse.quote(t['place'] + ', ' + t['country'])}&checkin={t['dep']}&checkout={t['ret']}&group_adults=1&no_rooms=1&group_children=0&selected_currency={cur}")
            app = f"{url}#/trip/{kk}/YTO" if not sub else f"{url}?from={origin}#/trip/{kk}"
            img = (pics[0][0] + "&w=1600&h=800&fit=crop&auto=format&q=70") if pics else ""
            lk = [x for x, v in sorted(((x, g.get(x, 0)) for x in NICE), key=lambda z: -z[1]) if v >= 1.5][:4]
            likes, hk, intro = [NICE[x] for x in lk], hook(g), pit.get(kk) or upbeat(g.get("intro"))
            fun = sorted((z for z in g.get("sights") or [] if not DATED.search(z[1])), key=lambda z: {"do": 0, "drink": 1, "see": 2}.get(z[0], 3))  # no festivals or holidays: they only happen on set dates
            rich = bool(intro and g.get("v")) and (len(fun) >= 3 or bool(pics))  # pages with little of their own are kept out of search until they have more
            o, dst = pl.get(origin) or pl.get("YYZ" if origin == "YTO" else ""), pl.get(code)
            dist = km(o, dst) if o and dst and len(o) > 5 and len(dst) > 5 else 0
            hist = "" if sub else hist_html(logged.get(kk) or [], t)
            rich = rich or (len(daily(logged.get(kk) or [])) >= 7 and "<table" in hist)  # or a week of its own price history
            when = cheap_month(logged.get(kk) or []) if not sub else ""
            sim = sorted((x for x in regions.get(t.get("region") or "Other", []) if x is not t), key=lambda x: abs(x["price"] - t["price"]))[:6]
            local = t["country"] == home_country
            hk = "" if kk in pit else hk
            title = f"Cheap flights from {home} to {t['place'] if t['place'] == t['country'] else t['place'] + ', ' + t['country']}: {money(t['price'])} return | Elective Travels"
            desc = (f"Return trips from {home} to {t['place']} from {money(t['price'])}, {day(t['dep'])} to {day(t['ret'])}"
                    + (", nonstop" if t.get("stops") == 0 else "") + ". Where to stay, what to do and the cheapest dates, updated every day.")
            how = ", ".join(x for x in [t.get("airline") or "", "nonstop" if t.get("stops") == 0 else f"{t['stops']} stop{'s' if t['stops'] > 1 else ''}" if t.get("stops") else "",
                                        f"{t['minutes'] // 60}h {t['minutes'] % 60:02d}m each way" if t.get("minutes") else ""] if x)
            faq = [(f"How much is a flight from {home} to {t['place']}?", f"The cheapest return fare we found is {money(t['price'])}, leaving {day(t['dep'])} and coming back {day(t['ret'])} ({nights} nights)."
                    + (f" That is {off}% below the usual price of about {money(t['usual'])}." if off >= 15 else f" A typical fare on this route is about {money(t['usual'])}." if t.get("usual") else "")),
                   (f"Is there a nonstop flight from {home} to {t['place']}?", "Yes, the fare above is nonstop." if t.get("stops") == 0 else
                    f"The cheapest fare we found has {t['stops']} stop{'s' if t['stops'] > 1 else ''}. Nonstop flights may cost more or may not run." if t.get("stops") else "Check the booking site for the route and stops."),
                   *([(f"When is the cheapest time to fly from {home} to {t['place']}?", when)] if when else []),
                   *([(f"How far is {t['place']} from {home}?", f"About {dist:,} km as the crow flies" + (f", around {t['minutes'] // 60}h {t['minutes'] % 60:02d}m in the air each way on the fare above." if t.get("minutes") else "."))] if dist else []),
                   (f"Where can I stay in {t['place']} on a budget?", f"{st['name']} is about {money(st['night'])} a night" + (f", rated {st['rating']} of 5" if st.get("rating") else "") + "." if st.get("name") else
                    f"Compare hostels and hotels for your dates on Booking.com.")]
            ld = {"@context": "https://schema.org", "@type": "FAQPage", "mainEntity": [{"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": a}} for q, a in faq]}
            was = f'<span class="was">{money(t["usual"])}</span>' if off >= 15 else ""
            simh = "".join(f'<a href="{norm(x["place"] + x["country"])}.html"><b>{e(x["place"])}</b>{e(x["country"])}, from {money(x["price"])}</a>' for x in sim)
            ldj = json.dumps(ld).replace("</", "<\\/")
            credit = ""
            if pics:
                p = pics[0]
                at = "@" + p[3] if len(p) > 3 and re.fullmatch(r"[\w-]+", p[3] or "") else ""
                credit = f'<a class="cr" href="https://unsplash.com/{at}?utm_source=elective_travels&utm_medium=referral" target="_blank" rel="noopener" aria-label="Photo: {e(p[1] or "Unsplash")} on Unsplash" title="Photo: {e(p[1] or "Unsplash")} / Unsplash"><i aria-hidden="true">i</i><span>Photo: {e(p[1] or "Unsplash")} / Unsplash</span></a>'
            body = (head(title, desc, f"{url}guides/{sub}{kk}.html", img, not rich, origin, kk)
                    + (f'<figure class="hero"><img src="{e(img)}" alt="{e((pics[0][5] if len(pics[0]) > 5 and pics[0][5] else t["place"]))}" width="1600" height="800">{credit}</figure>' if img else "")
                    + f'<h1>Cheap trips to {e(t["place"])}</h1><p class="sub">{e(t["country"])} · return from {e(home)} · prices checked {dt.date.fromisoformat(t.get("checked") or today.isoformat()).strftime("%B %-d, %Y")}</p>'
                    + '<div class="grid"><div>'
                    + (f'<h2>Why {e(t["place"])}? Because this.</h2>' + (f'<p class="hk">{e(hk)}</p>' if hk else '') + f'<p>{e(intro)}</p>' if intro and g.get("v") else "")  # its source is listed on the site's Sources and credits page, not here
                    + (f'<h2>Best for</h2><div class="chips">{"".join(f"<span>{e(x)}</span>" for x in likes)}</div>' if likes else "")
                    + (f'<h2>Things to do in {e(t["place"])}</h2><ul>{"".join(f"<li>{e(n)}</li>" for _, n in fun)}</ul>' if fun else "")
                    + hist
                    + f'<h2>Questions</h2>{"".join(f"<details><summary>{e(q)}</summary><p>{e(a)}</p></details>" for q, a in faq)}'
                    + '</div><aside class="box">'
                    + f'<div><span class="big">{money(t["price"])}</span>{was} return</div>'
                    + (f'<span class="tag off">{off}% below usual</span>' if off >= 15 else "") + ('<span class="tag">Lowest we have seen ' + ("since December 17" if today < dt.date(2027, 2, 15) else "in 60 days") + '</span>' if t.get("low60") else "")
                    + f'<p>{day(t["dep"])} to {day(t["ret"])}, {nights} nights<br><span class="src">{e(how)}</span></p>'
                    + f'<div class="btns"><a class="cta" href="{e(app)}">See dates and book</a><a class="cta alt" href="{e(fly)}" target="_blank" rel="noopener sponsored">Book the flight</a></div>'
                    + '<ul class="lst">'
                    + f'<li><a href="{e(stay_url)}" target="_blank" rel="noopener sponsored"><b>Place to stay</b><span>{e(st["name"]) + ", " + money(st["night"]) + " a night" if st.get("name") else "Hostels and hotels"}</span></a></li>'
                    + (f'<li><a href="https://www.klook.com/en-US/search/result/?query={urllib.parse.quote(t["place"])}" target="_blank" rel="noopener sponsored"><b>Things to do</b><span>Tours and tickets</span></a></li>' if "Asia" in (t.get("region") or "") else
                   f'<li><a href="https://www.tiqets.com/en/search?q={urllib.parse.quote(t["place"])}" target="_blank" rel="noopener sponsored"><b>Things to do</b><span>Tours and tickets</span></a></li>')
                    + ('' if local else '<li><a href="https://kiwitaxi.com/" target="_blank" rel="noopener sponsored"><b>Airport pickup</b><span>Booked ahead</span></a></li>')
                + ('' if local else f'<li><a href="https://yesim.app/country/{slug(t["country"])}/" target="_blank" rel="noopener sponsored"><b>eSIM for data</b><span>Online when you land</span></a></li>')
                    + ('' if local else '<li><a href="https://safetywing.com/nomad-insurance" target="_blank" rel="noopener sponsored"><b>Travel insurance</b><span>For your dates</span></a></li>')
                    + f'<li><a href="https://radicalstorage.com/luggage-storage/{slug(t["place"])}" target="_blank" rel="noopener sponsored"><b>Store your bags</b><span>Before check-in</span></a></li>'
                    + '</ul></aside></div>'
                    + (f'<h2>Similar trips</h2><div class="sim">{simh}</div>' if sim else "")
                    + f'<script type="application/ld+json">{ldj}</script>' + foot)
            (out / sub / f"{kk}.html").write_text(body, "utf-8")
            done.append((sub + kk, t, rich))
        return done

    by_region = {}
    for t in trips:
        by_region.setdefault(t.get("region") or "Other", []).append(t)
    done = build(trips, home, origin, "", d.get("home_country"))
    more = []  # guides from other departure cities, priced by the helper worker (Travelpayouts), for places that already have photos and a guide
    api, pl = (site.get("api") or "").rstrip("/"), {}
    if (ROOT / "places.json").exists():
        pl = {c[0]: c for c in load(ROOT / "places.json").get("c", [])}
    known = {norm(t["place"] + t["country"]): t for t in trips}
    for code, city in (GUIDE_FROM if api.startswith("https://") and pl else []):
        try:
            with urllib.request.urlopen(urllib.request.Request(f"{api}/prices?from={code}&cur={d.get('currency', 'CAD').lower()}", headers={"User-Agent": "trip-finder/1.0"}), timeout=90) as r:
                rows = json.load(r).get("t", [])
        except (OSError, ValueError) as x:
            print(f"Guides from {city} skipped: {x}")
            continue
        own, seen = [], set()
        for x in sorted(rows, key=lambda x: x.get("p") or 1e9):
            c = pl.get(x.get("to"))
            if not c or x.get("to") == code or not x.get("p") or str(x.get("dep", "")) <= today.isoformat():
                continue
            kk = norm(c[1] + c[2])
            base = known.get(kk)
            if not base or kk in seen:
                continue
            seen.add(kk)
            own.append({"place": base["place"], "country": base["country"], "region": base.get("region"), "dep": x["dep"], "ret": x["ret"], "price": x["p"],
                        "stops": x.get("stops"), "minutes": x.get("min"), "airline": x.get("air") or "", "url": x.get("url") or "", "code3": x.get("to"),
                        "checked": today.isoformat()})
        if len(own) < 20:
            print(f"Guides from {city} skipped: only {len(own)} matching trips")
            continue
        hc = (pl.get(code) or [code, city, ""])[2]
        sub = slug(city) + "/"
        got = build(own, city, code, sub, hc)
        regs = {}
        for t in own:
            regs.setdefault(t.get("region") or "Other", []).append(t)
        idx = "".join(f'<h2>{e(r)}</h2><div class="idx">' + "".join(f'<a href="{norm(t["place"] + t["country"])}.html"><span>{e(t["place"]) if t["place"] == t["country"] else e(t["place"]) + ", " + e(t["country"])}</span><b>{money(t["price"])}</b></a>'
                                                          for t in sorted(a, key=lambda t: t["place"])) + "</div>" for r, a in sorted(regs.items()))
        (out / sub / "index.html").write_text(head(f"Cheap trips from {city}: every destination | Elective Travels", f"Return trips from {city} to {len(got)} places, with today's lowest fares, where to stay and what to do.",
                                                   f"{url}guides/{sub}", frm=code) + f'<h1>Cheap trips from {e(city)}</h1><p class="sub">Return fares from {e(city)} for 1 adult, in {cur}, checked {today.strftime("%B %-d, %Y")}. '
                                              f'<a href="{e(url)}?from={code}">See every trip from {e(city)} in the app</a>.</p>' + idx + foot, "utf-8")
        more.append((city, sub, len(got)))
        done += got
        print(f"Guides from {city}: {len(got)} pages")
    rows = "".join(f'<h2>{e(r)}</h2><div class="idx">' + "".join(f'<a href="{norm(t["place"] + t["country"])}.html"><span>{e(t["place"]) if t["place"] == t["country"] else e(t["place"]) + ", " + e(t["country"])}</span><b>{money(t["price"])}</b></a>'
                                                       for t in sorted(a, key=lambda t: t["place"])) + "</div>" for r, a in sorted(by_region.items()))
    places_n = len({norm(t["place"] + t["country"]) for _, t, _ in done})  # each destination once, however many cities fly there
    (out / "index.html").write_text(head("Cheap trips from your city to every destination | Elective Travels", f"The cheapest return trips to {places_n} places from your city, with today's lowest fares, where to stay and what to do. Checked every day.",
                                         f"{url}guides/", frm=origin) + f'<h1>Every destination</h1><p class="sub">Return fares from {e(home)} for 1 adult, in {cur}, checked {today.strftime("%B %-d, %Y")}.</p>'
                                         + (f'<h2>Leaving from another city</h2><div class="sim">' + "".join(f'<a href="{sub}"><b>From {e(c)}</b>{n} places</a>' for c, sub, n in more) + '</div>' if more else "") + rows + foot, "utf-8")
    sm = [f"<url><loc>{e(url)}</loc><lastmod>{today}</lastmod></url>", f"<url><loc>{e(url)}guides/</loc><lastmod>{today}</lastmod></url>"]
    sm += [f"<url><loc>{e(url)}guides/{kk}.html</loc><lastmod>{t.get('checked') or today}</lastmod></url>" for kk, t, rich in done if rich]
    sm += [f"<url><loc>{e(url)}guides/{sub}</loc><lastmod>{today}</lastmod></url>" for _, sub, _ in more]
    (ROOT / "robots.txt").write_text(f"User-agent: *\nAllow: /\n\nSitemap: {url}sitemap.xml\n", "utf-8")
    print(f"Guides in search: {sum(1 for x in done if x[2])} of {len(done)} (the rest have too little of their own yet)")
    (ROOT / "sitemap.xml").write_text('<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + "".join(sm) + "</urlset>\n", "utf-8")
    (ROOT / "now.json").write_text(json.dumps({"cur": d.get("currency", "CAD"), "updated": d.get("updated"),  # today's price per trip, for the price-drop alerts
                                               "p": {norm(t["place"] + t["country"]): t["price"] for t in trips}}, separators=(",", ":")), "utf-8")
    (ROOT / "favicon.svg").write_text(LOGO.replace(' aria-hidden="true"', ' xmlns="http://www.w3.org/2000/svg"'), "utf-8")
    (ROOT / "_site").mkdir(exist_ok=True)  # the folder that gets published: these two are not in the workflow's copy list
    (ROOT / "_site" / "404.html").write_text(NOT_FOUND, "utf-8")
    if (ROOT / "og.png").exists():
        shutil.copy(ROOT / "og.png", ROOT / "_site" / "og.png")
    print(f"Guides: {len(done)} pages in all, from {1 + len(more)} cities, and sitemap.xml")


def card():
    """card.png (1080 x 1350) and caption.txt for the day's best trip, to post on Instagram, TikTok or Shorts."""
    from PIL import Image, ImageDraw, ImageFont, ImageOps
    try:
        newsletter()
    except Exception as e:  # the email page is a bonus; never stop the social card for it
        print("Weekly email not made:", e)
    d, today = live(), dt.date.today().isoformat()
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
    usd = ((d.get("fx") or {}).get("rates") or {}).get("USD") if d.get("currency") != "USD" else 1
    money = lambda v: f"${round(v * usd):,}" if usd else f"CA${round(v):,}"  # the site shows US dollars first, so the card does too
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
        w = dr.textlength(f"{off(t)}% BELOW USUAL", font=f) + 40
        pill(W - 60 - w, 56, f"{off(t)}% BELOW USUAL", f, (200, 16, 46), white)
    place, size = t["place"].split(",")[0], 150
    while dr.textlength(place, font=bold(size)) > W - 120 and size > 70:
        size -= 6
    md = lambda s: dt.date.fromisoformat(s).strftime("%b ") + str(int(s[8:]))
    nights = (dt.date.fromisoformat(t["ret"]) - dt.date.fromisoformat(t["dep"])).days
    sub = f"{md(t['dep'])} to {md(t['ret'])}, {nights} nights" + (f"  ·  usually {money(t['usual'])}" if off(t) >= 15 else "")
    y_sub = H - 168
    y_price = y_sub - 124
    y_place = y_price - size - 18
    dr.text((60, y_sub), sub, font=text(40), fill=(236, 232, 220))
    dr.text((60, y_price), f"{money(t['price'])} return", font=bold(100), fill=gold)
    dr.text((60, y_place), place, font=bold(size), fill=white)
    dr.text((60, y_place - 58), f"{home} to".upper(), font=bold(44), fill=(230, 226, 214))
    pill(60, y_place - 150, abbr(t["place"]), bold(40), gold, ink)
    dr.text((60, H - 82), "electivetravels.com", font=bold(38), fill=white)
    if credit:
        f = text(26)
        dr.text((W - 60 - dr.textlength(f"Photo: {credit} / Unsplash", font=f), H - 74), f"Photo: {credit} / Unsplash", font=f, fill=(200, 196, 186))
    img.save(ROOT / "card.png")
    deal = f" That's {off(t)}% below the usual {money(t['usual'])}." if off(t) >= 15 else ""
    cap = (f"{home} to {place}, {money(t['price'])} {"USD" if usd else ""} return ({md(t['dep'])} to {md(t['ret'])}, {nights} nights).{deal}\n\n"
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
    {"--photos": photos, "--card": card, "--newsletter": newsletter, "--guides": guides, "--multi": multi, "--serve": serve, "--tags": tags, "--places": places}.get(next((x for x in sys.argv[1:] if x.startswith("--") and x != "--force"), ""), refresh)()
