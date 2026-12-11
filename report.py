"""Builds the offline report: one self-contained HTML page per language.

Everything the pages show is computed from the files under data/ plus the Bolt numbers in
data/bolt.json. Each page embeds the per-day numbers as JSON and recalculates the tables in the
browser when the viewer picks another period, so it needs no server.
"""

from __future__ import annotations

import csv
import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

WARSAW = ZoneInfo("Europe/Warsaw")
ORDER_MIN_MINUTES = 5
ORDER_MIN_KM = 0.3
# Cars that leave the map for washing, charging or moving by staff. Taken off every day's count
# in proportion to how much of that day the data covers.
SERVICE_PER_DAY = 30
# Collection has run without gaps under the current counting rule since this moment. Orders of
# both companies before it stay in data/ but are left out of the comparison.
COMPARE_FROM = datetime(2026, 11, 26, 10, 15, tzinfo=WARSAW)
# Traficar-only cities are tracked from the day collection starts there. Each lives in data/<folder>/.
# The zone id is the one fioletowe.live uses for the city's map.
TROJMIASTO_DIR = "trojmiasto"
TROJMIASTO_FROM = datetime(2026, 12, 1, 0, 0, tzinfo=WARSAW)
EXTRA_CITIES = (
    # id, name, folder, zone id, tracked from
    ("trojmiasto", "Trójmiasto", TROJMIASTO_DIR, 5, TROJMIASTO_FROM),
    ("krakow", "Kraków", "krakow", 1, datetime(2026, 12, 3, 0, 0, tzinfo=WARSAW)),
    ("poznan", "Poznań", "poznan", 4, datetime(2026, 12, 3, 0, 0, tzinfo=WARSAW)),
    ("wroclaw", "Wrocław", "wroclaw", 3, datetime(2026, 12, 3, 0, 0, tzinfo=WARSAW)),
)
HEX_RADIUS_M = 250
CITY_ORIGINS = {
    "warszawa": (52.2297, 21.0122),
    "trojmiasto": (54.3520, 18.6466),
    "krakow": (50.0647, 19.9450),
    "poznan": (52.4064, 16.9252),
    "wroclaw": (51.1079, 17.0385),
}
TEMPLATE = Path(__file__).with_name("report_template.html")
LANGUAGES = {"pl": "index.html", "en": "en/index.html"}


def is_order(trip: dict) -> bool:
    """A car that stayed off the map for at least 5 minutes, wherever it came back."""
    try:
        return float(trip["minutes"]) >= ORDER_MIN_MINUTES
    except (KeyError, TypeError, ValueError):
        return False


def pending_orders(root: Path, now: datetime, count_from: datetime) -> list[dict]:
    """Cars still off the map for at least 5 minutes. They count on the day they left."""
    path = root / "state.json"
    if not path.exists():
        return []
    missing = json.loads(path.read_text("utf-8")).get("missing") or {}
    models: dict[str, str] = {}
    cars_path = root / "cars.json"
    if cars_path.exists():
        models = {cid: c.get("model") for cid, c in json.loads(cars_path.read_text("utf-8")).items()}
    out = []
    for car_id, entry in missing.items():
        since = _parse(entry["since"])
        if since < count_from or now - since < timedelta(minutes=ORDER_MIN_MINUTES):
            continue
        out.append({
            "since": since,
            "day": since.astimezone(WARSAW).date().isoformat(),
            "model": models.get(car_id) or "Nieznany",
        })
    return out


def take_off_service(by_model: dict[str, int], service: int) -> dict[str, int]:
    """Removes service disappearances from the models in proportion to their share."""
    total = sum(by_model.values())
    service = min(service, total)
    if service <= 0 or total <= 0:
        return dict(by_model)
    shares = {m: n * service / total for m, n in by_model.items()}
    cut = {m: int(v) for m, v in shares.items()}
    for m in sorted(shares, key=lambda k: shares[k] - cut[k], reverse=True)[: service - sum(cut.values())]:
        cut[m] += 1
    left = {m: n - cut[m] for m, n in by_model.items()}
    return {m: n for m, n in sorted(left.items(), key=lambda kv: -kv[1]) if n > 0}


_cache: dict[tuple[str, int, int], list[dict]] = {}


def _parse(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def _rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    stat = path.stat()
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    if key not in _cache:
        with path.open(newline="", encoding="utf-8") as handle:
            _cache[key] = list(csv.DictReader(handle))
    return _cache[key]


def _day_files(root: Path, folder: str) -> set[str]:
    return {p.stem for p in (root / folder).glob("*.csv")}


def _cube_round(q: float, r: float) -> tuple[int, int]:
    s = -q - r
    rq, rr, rs = round(q), round(r), round(s)
    dq, dr, ds = abs(rq - q), abs(rr - r), abs(rs - s)
    if dq > dr and dq > ds:
        rq = -rr - rs
    elif dr > ds:
        rr = -rq - rs
    return rq, rr


def _to_hex(lat: float, lng: float, origin: tuple[float, float]) -> tuple[int, int]:
    """Flat-top hexagon of HEX_RADIUS_M, indexed in axial coordinates from a fixed city origin."""
    lat0, lng0 = origin
    x = (lng - lng0) * 111_320 * math.cos(math.radians(lat0))
    y = (lat - lat0) * 110_540
    q = (2 / 3 * x) / HEX_RADIUS_M
    r = (-1 / 3 * x + math.sqrt(3) / 3 * y) / HEX_RADIUS_M
    return _cube_round(q, r)


def _hex_center(q: int, r: int, origin: tuple[float, float]) -> tuple[float, float]:
    lat0, lng0 = origin
    x = HEX_RADIUS_M * 1.5 * q
    y = HEX_RADIUS_M * math.sqrt(3) * (r + q / 2)
    return lat0 + y / 110_540, lng0 + x / (111_320 * math.cos(math.radians(lat0)))


def heat_cells(root: Path, count_from: datetime, origin: tuple[float, float]) -> list[list]:
    """Pickups (trip start) and dropoffs (trip end) per hexagon and per day: [lat, lng, {day: [pickups, dropoffs]}]."""
    cells: dict[tuple[int, int], dict[str, list[int]]] = {}
    for path in sorted((root / "trips").glob("*.csv")):
        for trip in _rows(path):
            if not is_order(trip) or _parse(trip["start_at"]) < count_from:
                continue
            for lat_key, lng_key, slot in (("start_lat", "start_lng", 0), ("end_lat", "end_lng", 1)):
                lat, lng = trip.get(lat_key), trip.get(lng_key)
                if not lat or not lng:
                    continue
                counts = cells.setdefault(_to_hex(float(lat), float(lng), origin), {})
                counts.setdefault(path.stem, [0, 0])[slot] += 1
    out = []
    for (q, r), per_day in sorted(cells.items()):
        lat, lng = _hex_center(q, r, origin)
        out.append([round(lat, 6), round(lng, 6), dict(sorted(per_day.items()))])
    return out


def build_data(root: Path, bolt: dict, now: datetime, compare_from: datetime | None = None,
               origin: tuple[float, float] = CITY_ORIGINS["warszawa"]) -> dict:
    compare_from = compare_from or COMPARE_FROM
    today = now.astimezone(WARSAW).date().isoformat()
    pending = pending_orders(root, now, compare_from)
    days = sorted(_day_files(root, "reads") | _day_files(root, "trips") | {p["day"] for p in pending})

    first_read: datetime | None = None
    for day in days:
        reads = _rows(root / "reads" / f"{day}.csv")
        if reads:
            first_read = min(_parse(r["taken_at"]) for r in reads)
            break

    start_day = None
    count_from = compare_from
    if first_read is not None:
        local = first_read.astimezone(WARSAW)
        midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
        if local - midnight > timedelta(minutes=10):
            midnight += timedelta(days=1)
        count_from = max(midnight, compare_from)
        start_day = count_from.astimezone(WARSAW).date().isoformat()

    out_days = []
    last_read: datetime | None = None
    for day in days:
        reads = [
            r for r in _rows(root / "reads" / f"{day}.csv")
            if r.get("ok") == "1" and _parse(r["taken_at"]) >= count_from
        ]
        if reads:
            last_read = _parse(reads[-1]["taken_at"])
        trips = [
            t for t in _rows(root / "trips" / f"{day}.csv")
            if is_order(t) and _parse(t["start_at"]) >= count_from
        ]
        by_model: dict[str, int] = {}
        for trip in trips:
            by_model[trip["model"]] = by_model.get(trip["model"], 0) + 1
        for order in (p for p in pending if p["day"] == day and p["since"] >= count_from):
            by_model[order["model"]] = by_model.get(order["model"], 0) + 1

        start = datetime.fromisoformat(day).replace(tzinfo=WARSAW)
        end = (datetime.fromisoformat(day) + timedelta(days=1)).replace(tzinfo=WARSAW)
        window_start = max(start.astimezone(timezone.utc), first_read or start, count_from)
        window_end = min(end.astimezone(timezone.utc), now)
        expected = max(1.0, (window_end - window_start).total_seconds() / 60)
        by_model = take_off_service(by_model, round(SERVICE_PER_DAY * min(1.0, expected / 1440)))
        out_days.append(
            {
                "day": day,
                "reads": len(reads),
                "coverage": round(min(100.0, 100 * len(reads) / expected), 1),
                "free": round(sum(int(r["available"]) for r in reads) / len(reads), 2) if reads else None,
                "orders": sum(by_model.values()),
                "by_model": dict(sorted(by_model.items(), key=lambda kv: -kv[1])),
            }
        )

    cars_path = root / "cars.json"
    cars = []
    if cars_path.exists():
        registry = json.loads(cars_path.read_text("utf-8"))
        cars = [
            {"model": c["model"], "kind": c["kind"], "electric": bool(c["electric"]), "first": c["first"], "last": c["last"]}
            for c in registry.values()
        ]

    return {
        "generated_at": now.astimezone(timezone.utc).isoformat(timespec="seconds"),
        "today": today,
        "start": start_day,
        "count_from": count_from.astimezone(timezone.utc).isoformat(timespec="seconds"),
        "traficar_until": last_read.astimezone(timezone.utc).isoformat(timespec="seconds") if last_read else None,
        "days": out_days,
        "cars": cars,
        "bolt_orders": bolt.get("orders") or {},
        "bolt_orders_fetched_at": bolt.get("orders_fetched_at"),
        "bolt_latest_order": bolt.get("latest_order"),
        "bolt_fleet": bolt.get("fleet") or {},
        "errors": bolt.get("errors") or {},
        "heat": heat_cells(root, count_from, origin),
        "heat_radius_m": HEX_RADIUS_M,
    }


def build_site(root: Path, bolt: dict, now: datetime) -> dict:
    """Warsaw alone as before, plus every other city that already has a data folder."""
    warsaw = build_data(root, bolt, now, origin=CITY_ORIGINS["warszawa"])
    cities = {"warszawa": warsaw}
    for city_id, _name, folder, _zone, tracked_from in EXTRA_CITIES:
        if (root / folder).is_dir():
            data = build_data(root / folder, {}, now, tracked_from, CITY_ORIGINS[city_id])
            data["bolt_active"] = False
            cities[city_id] = data
    if len(cities) == 1:
        return warsaw
    return {"default": "warszawa", "cities": cities}


def render(data: dict, lang: str = "pl") -> str:
    payload = json.dumps(dict(data, lang=lang), ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    return TEMPLATE.read_text("utf-8").replace("__DATA__", payload)


def write_report(root: Path, out: Path, bolt: dict, now: datetime, password: str | None = None) -> None:
    """Writes both language pages; with a password they are encrypted behind a login page."""
    data = build_site(root, bolt, now)
    for lang, relative in LANGUAGES.items():
        path = out.parent / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        page = render(data, lang)
        if password:
            from protect import encrypt_page

            page = encrypt_page(page, password, lang)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(page, "utf-8")
        tmp.replace(path)
