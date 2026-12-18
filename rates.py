"""Bank kurslari, Markaziy bank kursi va oltin narxlarini olish."""
import asyncio
import logging
import re

import aiohttp
from bs4 import BeautifulSoup

log = logging.getLogger("rates")

SPOT = "https://www.spot.uz/oz/currency/usd/"
GOLDENPAGES = "https://www.goldenpages.uz/uz/kurs-obmena-dollara-v-uzbekistane/"
BANKUZ = "https://bank.uz/uz/currency"
GOLDENPAGES_RUB = "https://www.goldenpages.uz/en/kurs-obmena-rublya-v-uzbekistane/"
CBU_USD = "https://cbu.uz/uz/arkhiv-kursov-valyut/json/USD/"
CBU_GOLD = "https://cbu.uz/uz/banknotes-coins/gold-bars/prices/"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/126.0 Safari/537.36",
    "Accept-Language": "uz,ru;q=0.8,en;q=0.5",
}

# Chiroyli nom -> saytlarda uchraydigan yozilishlar (soddalashtirilgan ko'rinishda)
BANKS = {
    "Asakabank": ["asakabank", "asaka"],
    "Poytaxt bank": ["poytaxtbank"],
    "Anorbank": ["anorbank", "anor"],
    "BRB": ["brb", "biznesnirivojlantirishbanki"],
    "Milliy bank": ["ozbekistonmilliybanki", "milliybank", "nbu", "nationalbankofuzbekistan"],
    "Kapitalbank": ["kapitalbank"],
    "Apexbank": ["apexbank", "apex"],
    "Hayot Bank": ["hayotbank"],
    "Agrobank": ["agrobank"],
    "Garant bank": ["garantbank"],
    "O'zsanoatqurilishbank": ["ozsanoatqurilishbank", "sanoatqurilishbank", "sqb", "uzpromstroybank"],
    "Hamkorbank": ["hamkorbank"],
    "Turon bank": ["turonbank"],
    "Infinbank": ["infinbank"],
    "Orient Finans Bank": ["orientfinansbank"],
    "Ziraat Bank": ["ziraatbank", "ziraatbankuzbekistan"],
    "Xalq banki": ["xalqbanki", "xalqbank", "thepeoplesbank"],
    "KDB Bank": ["kdbbankuzbekiston", "kdbbankuzbekistan", "kdbbank"],
    "Universal bank": ["universalbank"],
    "Openbank": ["openbank"],
    "Tenge Bank": ["tengebank"],
    "Ipak Yo'li bank": ["ipakyolibank", "ipakyulibank"],
    "Octobank": ["octobank"],
    "MKBank": ["mkbank", "mikrokreditbank", "microcreditbank"],
    "Aloqabank": ["aloqabank"],
    "Ipoteka bank": ["ipotekabank"],
    "Asia Alliance Bank": ["asiaalliancebank"],
    "Trastbank": ["trastbank"],
    "Davr bank": ["davrbank"],
    "Saderat Bank": ["saderatbank"],
    "Madad Invest Bank": ["madadinvestbank"],
}
ALIASES = {alias: name for name, aliases in BANKS.items() for alias in aliases}

USD_MIN, USD_MAX = 9_000, 20_000


CYR = dict(zip("абвгдежзийклмнопрстуфхцчшщыэюяқғҳўё",
               ["a", "b", "v", "g", "d", "e", "j", "z", "i", "y", "k", "l", "m", "n", "o", "p", "r", "s",
                "t", "u", "f", "x", "ts", "ch", "sh", "sh", "i", "e", "yu", "ya", "q", "g", "h", "o", "yo"]))


def bank_name(text):
    text = re.sub(r"\(.*?\)", "", text)  # "(former ...)" qismini olib tashlash
    text = "".join(CYR.get(c, c) for c in text.lower())  # kirill -> lotin
    key = re.sub(r"[^a-z0-9]", "", text.lower())
    return ALIASES.get(key)


def number(text):
    """'12 070 so'm' -> 12070.0 ; raqam bo'lmasa None."""
    t = re.sub(r"(so['‘’ʻ`]?m|сум|uzs)", "", text, flags=re.I)
    t = re.sub(r"\s", "", t).replace(",", ".")
    if not re.fullmatch(r"\d+(\.\d+)?", t):
        return None
    return float(t)


def tokens(html):
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    return list(soup.stripped_strings)


def usd(text):
    n = number(text)
    return n if n is not None and USD_MIN <= n <= USD_MAX else None


def parse_goldenpages(html):
    """Qator tartibi: bank nomi, sotib olish, sotish."""
    t = tokens(html)
    result = {}
    for i, word in enumerate(t):
        name = bank_name(word)
        if not name:
            continue
        nums = []
        for nxt in t[i + 1:i + 5]:
            if bank_name(nxt):
                break
            n = usd(nxt)
            if n:
                nums.append(n)
            if len(nums) == 2:
                break
        if len(nums) == 2 and nums[0] <= nums[1]:
            result[name] = (nums[0], nums[1])
    return result


def parse_spot(html):
    """spot.uz (OnMap.uz): bank nomi, so'ng ikki raqam. Ustun tartibi o'zgarishi mumkin,
    shuning uchun kichigi = xarid, kattasi = sotuv."""
    t = tokens(html)
    result = {}
    for i, word in enumerate(t):
        name = bank_name(word)
        if not name or name in result:
            continue
        nums = []
        for nxt in t[i + 1:i + 5]:
            if bank_name(nxt):
                break
            n = usd(nxt)
            if n:
                nums.append(n)
            if len(nums) == 2:
                break
        if len(nums) == 2 and nums[0] != nums[1]:
            result[name] = (min(nums), max(nums))
    return result


def parse_bankuz(html):
    """Ikkita alohida ro'yxat: avval 'Sotib olish', keyin 'Sotish'."""
    buy, sell, mode, name = {}, {}, None, None
    for word in tokens(html):
        low = word.strip().lower()
        if low in ("sotib olish", "покупка"):
            if sell:
                break  # keyingi valyuta boshlandi
            mode = buy
        elif low in ("sotish", "продажа"):
            mode = sell if buy else None
        elif mode is not None:
            if bank_name(word):
                name = bank_name(word)
            elif name and usd(word):
                mode.setdefault(name, usd(word))
                name = None
    return {b: (buy[b], sell[b]) for b in buy if b in sell and buy[b] <= sell[b]}


def parse_rub(html):
    """{bank: (sotib olish yoki None, sotish)}. 1 rubl uchun so'm."""
    t = tokens(html)
    result = {}
    for i, word in enumerate(t):
        name = bank_name(word)
        if not name:
            continue
        cells = []
        for nxt in t[i + 1:i + 3]:
            n = number(nxt)
            if nxt.strip() in ("-", "–", "—"):
                cells.append(None)
            elif n is not None and 20 <= n <= 400:
                cells.append(n)
            else:
                break
        if len(cells) == 2 and cells[1] is not None and (cells[0] or 0) <= cells[1]:
            result[name] = (cells[0], cells[1])
    return result


async def fetch_rub(session):
    try:
        return parse_rub(await get_text(session, GOLDENPAGES_RUB))
    except Exception as e:
        log.warning("rubl kursi olinmadi: %r", e)
        return {}


def parse_gold(html):
    """{gramm: sotuv narxi}. Har qatorning birinchi narxi - sotish narxi."""
    text = " ".join(tokens(html))
    gold = {}
    pattern = r"(?<!\d)(5|10|20|50|100)\s*gramm\D{0,20}?(\d[\d\s]{5,14}\d)\s*so"
    for grams, price in re.findall(pattern, text, flags=re.I):
        gold.setdefault(int(grams), int(re.sub(r"\s", "", price)))
    return gold


async def get_text(session, url):
    async with session.get(url) as r:
        r.raise_for_status()
        return await r.text()


async def fetch_banks(session):
    """Manbalarni navbat bilan sinaydi, eng ko'p bank berganini oladi."""
    best, source = {}, None
    for url, parser, label in (
        (SPOT, parse_spot, "spot.uz"),
        (GOLDENPAGES, parse_goldenpages, "goldenpages.uz"),
        (BANKUZ, parse_bankuz, "bank.uz"),
    ):
        try:
            data = parser(await get_text(session, url))
        except Exception as e:
            log.warning("%s ishlamadi: %r", label, e)
            continue
        log.info("%s: %d ta bank", label, len(data))
        if len(data) > len(best):
            best, source = data, label
        if len(best) >= 15:
            break
    return best, source


async def fetch_cbu(session):
    try:
        async with session.get(CBU_USD) as r:
            r.raise_for_status()
            data = await r.json(content_type=None)
        return float(data[0]["Rate"])
    except Exception as e:
        log.warning("cbu kursi olinmadi: %r", e)


async def fetch_gold(session):
    try:
        return parse_gold(await get_text(session, CBU_GOLD))
    except Exception as e:
        log.warning("oltin narxi olinmadi: %r", e)
        return {}


async def fetch_all():
    timeout = aiohttp.ClientTimeout(total=25)
    async with aiohttp.ClientSession(headers=HEADERS, timeout=timeout) as s:
        (banks, source), cbu, gold, rub = await asyncio.gather(
            fetch_banks(s), fetch_cbu(s), fetch_gold(s), fetch_rub(s))
    return {"banks": banks, "source": source, "cbu": cbu, "gold": gold, "rub": rub}
