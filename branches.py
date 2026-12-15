"""Bank filiallari: OpenStreetMap (Overpass) dan, manzil yo'q bo'lsa Nominatim dan."""
import asyncio
import logging
import time

import aiohttp

from rates import BANKS

log = logging.getLogger("branches")

REGIONS = [
    ("Toshkent shahri", "UZ-TK"), ("Toshkent viloyati", "UZ-TO"), ("Andijon", "UZ-AN"),
    ("Buxoro", "UZ-BU"), ("Farg'ona", "UZ-FA"), ("Jizzax", "UZ-JI"),
    ("Namangan", "UZ-NG"), ("Navoiy", "UZ-NW"), ("Qashqadaryo", "UZ-QA"),
    ("Qoraqalpog'iston", "UZ-QR"), ("Samarqand", "UZ-SA"), ("Sirdaryo", "UZ-SI"),
    ("Surxondaryo", "UZ-SU"), ("Xorazm", "UZ-XO"),
]
BANK_LIST = list(BANKS)  # callback'larda bank raqami shu ro'yxatdan olinadi

PATTERNS = {
    "Asakabank": "Asaka|Асака", "Poytaxt bank": "Poytaxt|Пойтахт", "Anorbank": "Anor|Анор",
    "BRB": "BRB|Biznesni rivojlantirish|Бизнесни ривожлантириш",
    "Milliy bank": "Milliy bank|NBU|Миллий банк|Национальный банк|National Bank",
    "Kapitalbank": "Kapital|Капитал", "Apexbank": "Apex|Апекс", "Hayot Bank": "Hayot|Ҳаёт|Хаёт",
    "Agrobank": "Agro|Агро", "Garant bank": "Garant|Гарант",
    "O'zsanoatqurilishbank": "Sanoat ?qurilish|SQB|Саноат ?қурилиш|Узпромстрой",
    "Hamkorbank": "Hamkor|Ҳамкор|Хамкор", "Turon bank": "Turon|Турон", "Infinbank": "Infin|Инфин",
    "Orient Finans Bank": "Orient Finans|Ориент Финанс", "Ziraat Bank": "Ziraat|Зираат",
    "Xalq banki": "Xalq|Халқ|Halk|Народный", "KDB Bank": "KDB", "Universal bank": "Universal|Универсал",
    "Openbank": "Openbank|Open bank|Опенбанк", "Tenge Bank": "Tenge|Тенге",
    "Ipak Yo'li bank": "Ipak Y|Ипак Й", "Octobank": "Octo|Окто",
    "MKBank": "Mikrokredit|MKBank|Микрокредит", "Aloqabank": "Aloqa|Алоқа",
    "Ipoteka bank": "Ipoteka|Ипотека", "Asia Alliance Bank": "Asia Alliance|Азия Альянс",
    "Trastbank": "Trast|Траст", "Davr bank": "Davr|Давр", "Saderat Bank": "Saderat|Садерат",
    "Madad Invest Bank": "Madad|Мадад",
}

ENDPOINTS = ["https://overpass-api.de/api/interpreter",
             "https://overpass.kumi.systems/api/interpreter"]
HEADERS = {"User-Agent": "dollar-kursi-bot/1.0 (Telegram bot, Uzbekistan)"}
TTL = 24 * 3600
_cache: dict = {}
_lock = asyncio.Lock()
_geo_lock = asyncio.Lock()


def query(bank, code):
    pat = PATTERNS.get(bank, bank).replace('"', "")
    return (f'[out:json][timeout:40];area["ISO3166-2"="{code}"]->.a;'
            f'nwr["amenity"="bank"][~"^(name|brand|operator)"~"{pat}",i](area.a);'
            "out center tags;")


def address_from_tags(tags):
    if tags.get("addr:full"):
        return tags["addr:full"]
    parts = [tags.get("addr:city") or tags.get("addr:district") or tags.get("addr:place"),
             tags.get("addr:street"), tags.get("addr:housenumber")]
    return ", ".join(p for p in parts if p) or None


def parse(data):
    seen, result = set(), []
    for el in data.get("elements", []):
        lat = el.get("lat") or (el.get("center") or {}).get("lat")
        lon = el.get("lon") or (el.get("center") or {}).get("lon")
        if lat is None or lon is None:
            continue
        key = (round(lat, 4), round(lon, 4))
        if key in seen:
            continue
        seen.add(key)
        tags = el.get("tags", {})
        result.append({
            "name": tags.get("name:uz") or tags.get("name") or tags.get("brand") or "Filial",
            "lat": lat, "lon": lon, "address": address_from_tags(tags),
            "phone": tags.get("phone") or tags.get("contact:phone"),
            "hours": tags.get("opening_hours"),
        })
    return sorted(result, key=lambda b: (b["lat"], b["lon"]))  # tartib har safar bir xil


async def fetch_branches(bank_idx, region_idx):
    bank, (_, code) = BANK_LIST[bank_idx], REGIONS[region_idx]
    key = (bank_idx, region_idx)
    async with _lock:
        hit = _cache.get(key)
        if hit and time.monotonic() - hit[0] < TTL:
            return hit[1]
        timeout = aiohttp.ClientTimeout(total=45)
        async with aiohttp.ClientSession(headers=HEADERS, timeout=timeout) as s:
            for url in ENDPOINTS:
                try:
                    async with s.post(url, data={"data": query(bank, code)}) as r:
                        r.raise_for_status()
                        branches = parse(await r.json(content_type=None))
                    _cache[key] = (time.monotonic(), branches)
                    return branches
                except Exception as e:
                    log.warning("Overpass %s: %r", url, e)
    return None  # manba ishlamadi


async def address_of(branch):
    """OSM'da manzil yozilmagan bo'lsa, koordinatadan topiladi (bir marta)."""
    if branch["address"] is not None:
        return branch["address"]
    branch["address"] = ""
    try:
        timeout = aiohttp.ClientTimeout(total=10)
        async with _geo_lock, aiohttp.ClientSession(headers=HEADERS, timeout=timeout) as s:
            params = {"format": "jsonv2", "lat": branch["lat"], "lon": branch["lon"],
                      "accept-language": "uz,ru", "zoom": 18}
            async with s.get("https://nominatim.openstreetmap.org/reverse", params=params) as r:
                r.raise_for_status()
                branch["address"] = (await r.json()).get("display_name", "")
            await asyncio.sleep(1)  # Nominatim: sekundiga 1 ta so'rov
    except Exception as e:
        log.warning("Nominatim: %r", e)
    return branch["address"]
