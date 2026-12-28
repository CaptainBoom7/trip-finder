#!/usr/bin/env python3
"""Refresh prices.json from Google Flights and Google Hotels through SerpApi. Standard library only.

  SERPAPI_KEY=... python3 update.py     refresh once
  UNSPLASH_KEY=... python3 update.py --photos add Unsplash photos for places that have none, or old ones
  python3 update.py --card                    make card.png and caption.txt: today's best trip, ready to post
  python3 update.py --serve             refresh if older than 20 hours, then open the site on this computer

The keys are read from SERPAPI_KEY and UNSPLASH_KEY, or from ~/.trip-finder-key and ~/.trip-finder-unsplash, never from this folder.
"""
import csv, re, datetime as dt, json, os, pathlib, statistics, sys, time, unicodedata, urllib.error, urllib.parse, urllib.request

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


def stay(place, country, a, b, c, k, inclusive=False):
    """Cheapest stay, or all-inclusive resort per person with two sharing, rated 3.5+ with at least 20 reviews. Totals under a quarter of the median are treated as listing errors."""
    d = get("search.json", k, engine="google_hotels", q=f"{place}, {country}", check_in_date=a, check_out_date=b,
            adults=2 if inclusive else 1, currency=c["currency"], gl=c["gl"], hl="en", sort_by=3, rating=7, **({"amenities": 52} if inclusive else {}))
    rows = []
    for x in d.get("properties", []):
        t = x.get("total_rate") or {}
        v = t.get("extracted_after_taxes_fees") or t.get("extracted_lowest")
        if v and (x.get("reviews") or 0) >= 20 and (x.get("overall_rating") or 0) >= 3.5:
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
           "stays": stays, "packs": packs, "sellers": sellers, "photos": old.get("photos", {}), "notes": notes}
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
                "brunswick richmond berlin dublin toledo valencia cordoba stjohns saintjohn portland".split())  # places in Canada/US that share a famous name
SCENE = re.compile(r"beach|night|skyline|cityscape|aerial|drone|sunset|sunrise|dusk|panoram|view|coast|bay\b|harbou?r|marina|old town|street|plaza|square|island|"
                   r"mountain|lake|waterfall|cliff|ocean|sea\b|lagoon|resort|pool|neon|lights|bridge|downtown|tower|castle|palace|temple|ruins|market", re.I)
PEOPLE = re.compile(r"\b(woman|women|man|men|girl|boy|couple|portrait|selfie|model|posing|bride|groom|child|kid|baby|person|people)\b", re.I)
NIGHT = re.compile(r"night|club|\bbars?\b|\bpubs?\b|party|neon|concert|festival|\bdj\b|disco|crowd|lights", re.I)


def unsplash(q, k):
    req = urllib.request.Request(f"{UX}/search/photos?" + urllib.parse.urlencode({"query": q, "orientation": "landscape", "per_page": 30, "content_filter": "high"}),
                                 headers={"Authorization": f"Client-ID {k}", "Accept-Version": "v1", "User-Agent": "trip-finder/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=40) as r:
            return json.load(r).get("results", [])
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Unsplash said {e.code}" + (" (check the UNSPLASH_KEY secret)" if e.code in (401, 403) else " (hourly limit)" if e.code == 429 else ""))


def photos():
    """Professional, free-to-use photos from Unsplash for each place: scenery first, a nightlife shot for party cities."""
    f = pathlib.Path.home() / ".trip-finder-unsplash"
    k = os.environ.get("UNSPLASH_KEY", "").strip() or (f.read_text().strip() if f.exists() else "")
    if not k:
        sys.exit("No Unsplash key. Add the UNSPLASH_KEY secret on GitHub, or save the key in ~/.trip-finder-unsplash.")
    c, d, today = load(ROOT / "config.json"), load(OUT), dt.date.today()
    have, old = d.get("photos", {}), (today - dt.timedelta(c.get("photos_refresh_days", 90))).isoformat()
    off = lambda t: 1 - t["price"] / t["usual"] if t.get("usual") else 0
    places = [(t["place"], t["country"], "") for t in sorted(d["trips"], key=lambda t: (-(off(t) >= .15), t["price"]))]
    places += [(t["place"], t["country"], t.get("where", "")) for t in d.get("ground", {}).get("trips", [])]
    places += [(x["place"], x["country"], "") for x in d.get("sellers", []) + list(d.get("packs", {}).values())]
    todo, seen = [], set()
    for p, co, where in places:
        kk = norm(p + co)
        if kk not in seen and (kk not in have or have[kk]["checked"] < old):
            seen.add(kk)
            todo.append((p, co, where))
    calls, limit, done = 0, c.get("photo_searches_per_run", 150), 0
    for p, co, where in todo:
        name = p.split(",")[0].strip()
        want, home = norm(name), co in ("Canada", "United States")
        if calls >= limit:
            break
        hint = norm(where or co) if home and want in SAME_NAME else ""
        text = lambda x: " ".join([x.get("description") or "", x.get("alt_description") or "", x.get("slug") or "",
                                   *[t.get("title", "") for t in x.get("tags") or []]])
        fits = lambda x: want in norm(text(x)) and (not hint or hint in norm(text(x))) and 1.3 <= x["width"] / max(x["height"], 1) <= 2.4 \
            and str((x.get("urls") or {}).get("raw", "")).startswith("https://images.unsplash.com/photo-")
        try:
            calls += 1
            got = [x for x in unsplash(f"{name} {where or co}", k) if fits(x)]
            got.sort(key=lambda x: (2 if SCENE.search(text(x)) else 0) - (3 if PEOPLE.search(text(x)) else 0), reverse=True)
            pick = [x for x in got if not PEOPLE.search(text(x)) or SCENE.search(text(x))][:4]
            if want in PARTY and calls < limit:
                calls += 1
                ids = {x["id"] for x in pick}
                night = [x for x in unsplash(f"{name} nightlife", k) if fits(x) and NIGHT.search(text(x)) and x["id"] not in ids]
                pick[1:1] = night[:1]
                pick = pick[:5]
        except RuntimeError as e:
            print(f"Photos stopped after {done} places: {e}")
            break
        except (urllib.error.URLError, TimeoutError, ValueError) as e:
            print(f"Photos for {p}: {e}")
            continue
        have[norm(p + co)] = {"checked": today.isoformat(), "p": [[x["urls"]["raw"], ((x.get("user") or {}).get("name") or "")[:40], x.get("color") or "",
                                                           (x.get("user") or {}).get("username") or ""] for x in pick]}
        done += 1
    d["photos"] = have
    tmp = OUT.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), "utf-8")
    tmp.replace(OUT)
    print(f"Photos: {done} places checked with {calls} searches, {sum(1 for v in have.values() if v['p'])} of {len(have)} places have photos.")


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


def card():
    """card.png (1080 x 1350) and caption.txt for the day's best trip, to post on Instagram, TikTok or Shorts."""
    from PIL import Image, ImageDraw, ImageFont, ImageOps
    d, today = load(OUT), dt.date.today().isoformat()
    photos, home = d.get("photos", {}), d.get("home", "Toronto")
    off = lambda t: round((1 - t["price"] / t["usual"]) * 100) if t.get("usual") else 0
    pic = lambda t: (photos.get(norm(t["place"] + t["country"])) or {}).get("p") or []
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
    photos() if "--photos" in sys.argv else card() if "--card" in sys.argv else serve() if "--serve" in sys.argv else refresh()
