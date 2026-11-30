"""
BRISK Walk-In Clinic Module
---------------------------
In Saskatoon: uses a fixed list of walk-in clinics, because the live map search
was returning imaging and specialist offices.

Outside Saskatoon: uses a short checked list plus the map search, with
imaging, specialist, dental and similar places filtered out. These results are
marked "Call before you go" because walk-in service is not confirmed.

The list and hours come from public listing sites checked on 29 Nov 2026
(erstat.ca and sk.skipthewaitingroom.com). They are NOT yet confirmed by
phone. When you confirm a clinic's hours, edit its "hours" entry below.

Hours format: day number -> (open, close) in 24-hour "HH:MM".
Days: 0=Mon 1=Tue 2=Wed 3=Thu 4=Fri 5=Sat 6=Sun
A day left out means "hours unknown". Use None for a confirmed closed day.

GEOAPIFY_API_KEY is used for the rural map search and to turn Saskatoon
addresses into map positions. Without it the fixed lists still show.
"""

import math
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Optional

import httpx

GEOCODE_URL = "https://api.geoapify.com/v1/geocode/search"
PLACES_URL = "https://api.geoapify.com/v2/places"

RURAL_RADIUS_KM = 100
UNVERIFIED = "Call before you go"

# Names containing these are not general medical clinics.
NOT_WALKIN = (
    "imaging", "radiolog", "ultrasound", "x-ray", "cardiolog", "specialist",
    "dental", "dentist", "dentur", "orthodont", "vision", "optomet", "optical",
    "eye", "hearing", "physio", "chiro", "massage", "podiatr", "veterinar",
    "animal", "pharmacy", "drug", "laborator", "counsel", "psycholog",
    "cosmetic", "laser", "dermatolog", "fertility", "surgical",
)

# Rural clinics found in public listings. "position" is the town centre, so the
# distance is approximate. Add more towns here as you confirm them.
RURAL_CLINICS = [
    {"id": "nipawin-medi-clinic", "name": "Nipawin Medi-Clinic",
     "address": "790 6th St E, Nipawin, SK S0E 1E0",
     "phone": "(306) 862-4626", "position": (53.36, -104.01)},
]

# Saskatchewan stays on UTC-6 all year.
SASKATCHEWAN = timezone(timedelta(hours=-6))

SASKATOON_CENTRE = (52.13, -106.66)
SERVICE_RADIUS_KM = 30
MAX_RESULTS = 5


def _week(weekdays=None, weekend=None) -> dict:
    hours = {}
    if weekdays:
        hours.update({day: weekdays for day in range(5)})
    if weekend:
        hours.update({day: weekend for day in (5, 6)})
    return hours


CLINICS = [
    {"id": "mediclinic-8th", "name": "MediClinic",
     "address": "#101, 3333 8th St E, Saskatoon, SK S7H 4K1",
     "phone": "(306) 955-1530",
     "hours": _week(("09:00", "21:00"), ("09:00", "17:00"))},
    {"id": "lenore", "name": "Lenore Medical Clinic",
     "address": "#4, 123 Lenore Dr, Saskatoon, SK S7L 5J7",
     "phone": "(306) 242-6700",
     "hours": _week(("10:00", "21:00"), ("11:00", "19:00"))},
    {"id": "avalon-8th", "name": "Avalon Medical Clinic",
     "address": "#1, 601 8th St E, Saskatoon, SK S7H 0R1",
     "phone": "(306) 974-3939",
     "hours": _week(("10:00", "19:00"))},
    {"id": "lakeside", "name": "Lakeside Medical Clinic",
     "address": "215 Joseph Okemasis Dr, Saskatoon, SK S7N 3A8",
     "phone": "(306) 374-6884",
     "hours": {0: ("08:00", "22:00"), 5: ("09:00", "21:00")}},
    {"id": "lifebridge", "name": "LifeBridge Health Centre",
     "address": "#36, 118 Cope Cres, Saskatoon, SK S7T 0X3",
     "phone": "(306) 955-5433",
     "hours": {0: ("10:00", "21:00"), 5: ("11:00", "16:00")}},
    {"id": "westend", "name": "Westend Walk-In and Medical Clinic",
     "address": "411 Confederation Dr, Saskatoon, SK S7L 5C3",
     "phone": "(306) 382-6333", "hours": {}},
    {"id": "westgate", "name": "Westgate Medical and Minor Emergency Clinic",
     "address": "2410 22nd St W, Saskatoon, SK S7M 5S6",
     "phone": "(306) 384-7800", "hours": {}},
    {"id": "20th-and-q", "name": "20th and Q Family Walk-In Medical Clinic",
     "address": "1631 20th St W, Saskatoon, SK S7M 0Z7",
     "phone": "(306) 384-9888", "hours": {}},
    {"id": "blairmore", "name": "Blairmore Medical Clinic",
     "address": "225 Betts Ave, Saskatoon, SK S7M 1L2",
     "phone": "(306) 652-6400", "hours": {}},
    {"id": "preston-crossing", "name": "Preston Crossing Family Medicine and Walk-In Clinic",
     "address": "1706 Preston Ave N, Saskatoon, SK S7N 6Y1",
     "phone": "(306) 912-1696", "hours": {}},
]

# Positions are looked up once and kept while the server is running.
_positions: dict = {}


def _distance_km(lat1, lng1, lat2, lng2):
    R = 6371
    d_lat = math.radians(lat2 - lat1)
    d_lng = math.radians(lng2 - lng1)
    a = (
        math.sin(d_lat / 2) ** 2
        + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(d_lng / 2) ** 2
    )
    return R * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def _geocode(address: str, api_key: str) -> Optional[tuple]:
    try:
        res = httpx.get(
            GEOCODE_URL,
            params={"text": address, "filter": "countrycode:ca", "limit": 1, "apiKey": api_key},
            timeout=5.0,
        )
        res.raise_for_status()
        props = res.json()["features"][0]["properties"]
        position = (props["lat"], props["lon"])
        # Ignore an answer that lands outside the Saskatoon area.
        if _distance_km(*SASKATOON_CENTRE, *position) > SERVICE_RADIUS_KM:
            return None
        return position
    except Exception as e:
        print(f"[walkin_clinics] geocode failed: {type(e).__name__}")
        return None


def _load_positions() -> None:
    api_key = os.environ.get("GEOAPIFY_API_KEY")
    missing = [c for c in CLINICS if c["id"] not in _positions]
    if not api_key or not missing:
        return
    with ThreadPoolExecutor(max_workers=5) as pool:
        found = pool.map(lambda c: _geocode(c["address"], api_key), missing)
        for clinic, position in zip(missing, found):
            if position:
                _positions[clinic["id"]] = position


def _clock(value: str) -> str:
    return datetime.strptime(value, "%H:%M").strftime("%I:%M %p").lstrip("0")


def _open_status(hours: dict, now: datetime) -> tuple:
    """Returns (rank, label). Lower rank is listed first."""
    day = now.weekday()
    if day not in hours:
        return 1, "Call to confirm hours"
    if hours[day] is None:
        return 2, "Closed today"
    opens, closes = hours[day]
    current = now.strftime("%H:%M")
    if current < opens:
        return 2, f"Closed now, opens {_clock(opens)}"
    if current >= closes:
        return 2, "Closed for today"
    return 0, f"Open now until {_clock(closes)}"


def _extract_phone(properties: dict) -> Optional[str]:
    for key in ("contact_phone", "phone"):
        if properties.get(key):
            return properties[key]
    raw = (properties.get("datasource") or {}).get("raw") or {}
    for key in ("phone", "contact:phone"):
        if raw.get(key):
            return raw[key]
    contact = properties.get("contact") or {}
    return contact.get("phone")


def _map_search(lat: float, lng: float) -> list:
    api_key = os.environ.get("GEOAPIFY_API_KEY")
    if not api_key:
        raise RuntimeError("GEOAPIFY_API_KEY not set")
    res = httpx.get(
        PLACES_URL,
        params={
            "categories": "healthcare.clinic_or_praxis",
            "filter": f"circle:{lng},{lat},{RURAL_RADIUS_KM * 1000}",
            "bias": f"proximity:{lng},{lat}",
            "limit": 40,
            "apiKey": api_key,
        },
        timeout=10.0,
    )
    res.raise_for_status()
    found = []
    for feature in res.json().get("features", []):
        props = feature.get("properties", {})
        name = props.get("name")
        if not name or props.get("lat") is None or props.get("lon") is None:
            continue
        if any(word in name.lower() for word in NOT_WALKIN):
            continue
        found.append({
            "id": props.get("place_id"),
            "name": name,
            "address": props.get("formatted") or "",
            "phone": _extract_phone(props),
            "position": (props["lat"], props["lon"]),
        })
    return found


def _rural_results(lat: float, lng: float) -> dict:
    places = [
        c for c in RURAL_CLINICS
        if _distance_km(lat, lng, *c["position"]) <= RURAL_RADIUS_KM
    ]
    try:
        known = {c["name"].lower().replace("-", "").replace(" ", "") for c in places}
        places += [
            c for c in _map_search(lat, lng)
            if c["name"].lower().replace("-", "").replace(" ", "") not in known
        ]
    except Exception as e:
        # The error text can contain the API key, so only log its type.
        print(f"[walkin_clinics] map search failed: {type(e).__name__}")
        if not places:
            return {"status": "error", "reason": "Clinic search unavailable"}

    clinics = [{
        "id": c["id"],
        "name": c["name"],
        "address": f"{UNVERIFIED} | {c['address']}",
        "phone": c["phone"],
        "distance": round(_distance_km(lat, lng, *c["position"]), 1),
        "open_status": UNVERIFIED,
    } for c in places]
    if not clinics:
        return {"status": "no_results"}
    clinics.sort(key=lambda c: c["distance"])
    return {"status": "success", "clinics": clinics[:MAX_RESULTS]}


def find_nearby_walkin_clinics(lat: float, lng: float, now: Optional[datetime] = None) -> dict:
    """
    Returns {"status": "success", "clinics": [...]}, or a "no_results" or
    "error" status. In Saskatoon, open clinics come first, then unknown hours,
    then closed. Elsewhere, nearest first.
    """
    try:
        if _distance_km(lat, lng, *SASKATOON_CENTRE) > SERVICE_RADIUS_KM:
            return _rural_results(lat, lng)

        now = now or datetime.now(SASKATCHEWAN)
        _load_positions()

        results = []
        for clinic in CLINICS:
            rank, label = _open_status(clinic["hours"], now)
            position = _positions.get(clinic["id"])
            distance = round(_distance_km(lat, lng, *position), 1) if position else None
            results.append((
                rank,
                distance if distance is not None else float("inf"),
                {
                    "id": clinic["id"],
                    "name": clinic["name"],
                    "address": f"{label} | {clinic['address']}",
                    "phone": clinic["phone"],
                    "distance": distance,
                    "open_status": label,
                },
            ))

        results.sort(key=lambda r: (r[0], r[1]))
        return {"status": "success", "clinics": [r[2] for r in results[:MAX_RESULTS]]}

    except Exception as e:
        print(f"[walkin_clinics] find_nearby_walkin_clinics failed: {e}")
        return {"status": "error", "reason": "Clinic list unavailable"}