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
                        "lat": float(item["lat"]), "lon": float(item["lon"]),
                        "phone": item.get("telefon"), "hours": item.get("vaqt"),
                    }
                except Exception:
                    log.warning("filiallar.json: yozuv noto'g'ri, o'tkazildi: %r", item)
                    continue
                result.setdefault((BANK_LIST.index(bank), REGIONS.index(region)), []).append(entry)
    log.info("Filiallar yuklandi: %d ta", sum(len(v) for v in result.values()))
    return result


DATA = load()


def get(bank_idx, region_idx):
    return DATA.get((bank_idx, region_idx), [])
