"""Bank filiallari: filiallar.json faylidan o'qiladi (qo'lda to'ldiriladi)."""
import json
import logging
import os

from rates import BANKS

log = logging.getLogger("branches")

REGIONS = [
    "Toshkent shahri", "Toshkent viloyati", "Andijon", "Buxoro", "Farg'ona", "Jizzax",
    "Namangan", "Navoiy", "Qashqadaryo", "Qoraqalpog'iston", "Samarqand", "Sirdaryo",
    "Surxondaryo", "Xorazm",
]
BANK_LIST = list(BANKS)  # callback'larda bank raqami shu ro'yxatdan olinadi
FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "filiallar.json")


def load():
    """{(bank_raqami, viloyat_raqami): [filial, ...]}. Xato yozuv o'tkazib yuboriladi."""
    try:
        with open(FILE, encoding="utf-8") as f:
            raw = json.load(f)
    except FileNotFoundError:
        return {}
    except Exception as e:
        log.error("filiallar.json o'qilmadi: %s", e)
        return {}
    result = {}
    for bank, regions in raw.items():
        if bank not in BANK_LIST:
            log.warning("filiallar.json: noma'lum bank %r (to'g'ri nomlar: %s)", bank, BANK_LIST)
            continue
        for region, items in regions.items():
            if region not in REGIONS:
                log.warning("filiallar.json: noma'lum viloyat %r", region)
                continue
            for item in items:
                try:
                    entry = {
                        "name": str(item.get("nom") or "Filial"),
                        "address": str(item["manzil"]),
                        "lat": float(item["lat"]) if item.get("lat") is not None else None,
                        "lon": float(item["lon"]) if item.get("lon") is not None else None,
                        "phone": item.get("telefon"), "hours": item.get("vaqt"),
                    }
                except Exception:
                    log.warning("filiallar.json: yozuv noto'g'ri, o'tkazildi: %r", item)
                    continue
                result.setdefault((BANK_LIST.index(bank), REGIONS.index(region)), []).append(entry)
    log.info("Filiallar yuklandi: %d ta", sum(len(v) for v in result.values()))
    return result


DATA = load()
EXTRA: list[dict] = []  # bot orqali qo'shilganlar (egasi qo'shadi, Telegram'da saqlanadi)


def valid_extra(e):
    try:
        return (e["bank"] in BANK_LIST and e["region"] in REGIONS and e["name"] and e["address"]
                and (e.get("lat") is None or (-90 <= float(e["lat"]) <= 90
                                              and -180 <= float(e["lon"]) <= 180)))
    except Exception:
        return False


def get(bank_idx, region_idx):
    items = list(DATA.get((bank_idx, region_idx), []))
    bank, region = BANK_LIST[bank_idx], REGIONS[region_idx]
    for e in EXTRA:
        if e["bank"] == bank and e["region"] == region:
            items.append({"name": e["name"], "address": e["address"],
                          "lat": float(e["lat"]) if e.get("lat") is not None else None,
                          "lon": float(e["lon"]) if e.get("lon") is not None else None,
                          "phone": e.get("phone"), "hours": e.get("hours")})
    return items


def map_url(bank, item):
    """Koordinata bo'lmasa, manzil bo'yicha Google Maps qidiruvi ochiladi."""
    from urllib.parse import quote
    return "https://www.google.com/maps/search/?api=1&query=" + quote(f"{bank}, {item['address']}")
