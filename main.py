import asyncio
import hashlib
import json
import logging
import os
import re
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import Command, CommandStart
from io import BytesIO

from aiogram.types import (BufferedInputFile, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup,
                           KeyboardButton, Message, ReplyKeyboardMarkup)
from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application
from aiohttp import web

from html import escape

import branches as br
from message import build, build_monthly, build_weekly, money, short
from rates import fetch_all

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
log = logging.getLogger("bot")

TOKEN = os.environ["BOT_TOKEN"]
BASE_URL = os.getenv("RENDER_EXTERNAL_URL", "").rstrip("/")  # Render o'zi beradi
PORT = int(os.getenv("PORT", "10000"))
CHANNEL_ID = os.getenv("CHANNEL_ID", "")                     # ixtiyoriy
WEEKLY_DAY = int(os.getenv("WEEKLY_DAY") or 6)  # 0=dushanba ... 6=yakshanba
WEEKLY_TIME = os.getenv("WEEKLY_TIME") or "09:00"
MONTHLY_TIME = os.getenv("MONTHLY_TIME") or "09:30"  # har oyning 1-kuni
POST_TIMES = [t.strip() for t in os.getenv("POST_TIMES", "08:00,13:00,18:00").split(",")]
FOOTER = os.getenv("FOOTER", "")
OWNER_ID = int(os.getenv("OWNER_ID") or 0)
CHANNEL_URL = os.getenv("CHANNEL_URL") or (
    f"https://t.me/{CHANNEL_ID[1:]}" if CHANNEL_ID.startswith("@") else "")
TZ = ZoneInfo("Asia/Tashkent")
REFRESH_SECONDS = 300

dp = Dispatcher()
history = {"date": None, "best": None, "prev": None}  # kechagi/bugungi eng yaxshi kurs
days: dict[str, dict] = {}  # kunlik arxiv: sana -> {"b": xarid, "s": sotuv, "c": MB kursi}
app_bot = {}
cache = {"data": None, "at": 0.0, "updated": None, "best": None, "previous": None}
lock = asyncio.Lock()

KEYBOARD = InlineKeyboardMarkup(inline_keyboard=[[
    InlineKeyboardButton(text="🔄 Yangilash", callback_data="refresh")]])


async def update_cache(force=False):
    changed = False
    async with lock:
        if not force and cache["data"] and time.monotonic() - cache["at"] < 60:
            return  # boshqa so'rov hozirgina yangiladi
        data = await fetch_all()
        if not data["banks"]:
            return
        old = cache["data"]
        if old:  # bitta manba vaqtincha ishlamasa, oldingisi qoladi
            for key in ("cbu", "gold", "rub"):
                data[key] = data.get(key) or old.get(key)
        banks = data["banks"].values()
        best_now = (max(r[0] for r in banks), min(r[1] for r in banks))
        now = datetime.now(TZ)
        today = now.strftime("%Y-%m-%d")
        if history["date"] != today:  # yangi kun: kechagi oxirgi kurs solishtirish uchun qoladi
            if history["best"]:
                history["prev"] = history["best"]
            history["date"], changed = today, True
        if history["best"] != list(best_now):
            history["best"], changed = list(best_now), True
        days[today] = {"b": best_now[0], "s": best_now[1], "c": data.get("cbu")}
        for old_day in sorted(days)[:-100]:  # oxirgi 100 kun yetadi
            del days[old_day]
        cache["previous"] = tuple(history["prev"]) if history["prev"] else None
        cache.update(data=data, best=best_now, at=time.monotonic(), updated=now)
    if changed and app_bot.get("bot"):
        await save_subscribers(app_bot["bot"])


async def refresher():
    """Kurslar fonda yangilanadi, foydalanuvchi kutib o'tirmaydi."""
    while True:
        try:
            await update_cache()
        except Exception:
            log.exception("Kurslar yangilanmadi")
        await asyncio.sleep(REFRESH_SECONDS)


async def get_data():
    if not cache["data"]:  # faqat server endi yongan paytda kutiladi
        await update_cache()
    return cache["data"]


async def get_message():
    """Dollar posti. Rubl bu yerga kirmaydi, shuning uchun kanalga ham chiqmaydi."""
    data = await get_data()
    if not data:
        return None
    # Sayt ishlamay qolsa oxirgi ma'lumot o'z vaqti bilan ko'rsatiladi
    return build(data, cache["updated"], cache["previous"], FOOTER)


ERROR = "⚠️ Hozir kurslarni olib bo'lmadi. Birozdan keyin qayta urinib ko'ring."

# ---------- Shaxsiy chat tugmalari ----------
# tugma -> (rubl/usd, so'mga o'giriladimi, so'rov matni)
MODES = {
    "💵 Dollar → So'm": ("usd", True, "💵 Necha dollar? Raqam yozing, masalan: <b>100</b> yoki <b>1 ming</b>"),
    "💰 So'm → Dollar": ("usd", False, "💰 Necha so'm? Raqam yozing, masalan: <b>400000</b> yoki <b>400 ming</b>"),
    "🇷🇺 Rubl → So'm": ("rub", True, "🇷🇺 Necha rubl? Raqam yozing, masalan: <b>5000</b> yoki <b>5 ming</b>"),
    "💰 So'm → Rubl": ("rub", False, "💰 Necha so'm? Raqam yozing, masalan: <b>400000</b> yoki <b>400 ming</b>"),
}
BTN_NOTIFY, BTN_CHANNEL = "🔔 Xabarnoma", "📢 Kanal"
BTN_WEEK, BTN_MONTH = "📊 Haftalik", "📅 Oylik"
labels = [*MODES, BTN_WEEK, BTN_MONTH, BTN_NOTIFY, BTN_CHANNEL]
MENU = ReplyKeyboardMarkup(
    keyboard=[[KeyboardButton(text=a), KeyboardButton(text=b)]
              for a, b in zip(labels[::2], labels[1::2])],
    resize_keyboard=True)
user_mode: dict[int, str] = {}
PRIVATE = F.chat.type == "private"


def amount_text(x):
    return money(round(x, 2))


def bank_list(names):
    more = f" va yana {len(names) - 3} ta" if len(names) > 3 else ""
    return ", ".join(names[:3]) + more


def convert(data, mode, amount):
    currency, to_som, _ = MODES[mode]
    rates = data["banks"] if currency == "usd" else data.get("rub") or {}
    idx = 0 if to_som else 1  # so'mga: bank oladi, valyutaga: bank sotadi
    prices = {name: r[idx] for name, r in rates.items() if r[idx]}
    if not prices:
        return ERROR, None

    # So'm olayotganda qimmat kurs yaxshi, valyuta olayotganda arzon kurs yaxshi
    good = max(prices.values()) if to_som else min(prices.values())
    bad = min(prices.values()) if to_som else max(prices.values())

    unit, icon = ("dollar", "💵") if currency == "usd" else ("rubl", "🇷🇺")
    src, dst = (unit, "so'm") if to_som else ("so'm", unit)
    result = lambda p: amount * p if to_som else amount / p
    names = lambda p: bank_list([short(n) for n, v in prices.items() if v == p])

    lines = [
        f"{icon if to_som else '💰'} <b>{amount_text(amount)} {src} = "
        f"{amount_text(result(good))} {dst}</b>",
        "",
        f"🏦 <b>Eng yaxshi: {names(good)}</b>",
        f"{'📈' if to_som else '📉'} 1 {unit} = {money(good)} so'm",
        f"➜ <b>{amount_text(result(good))} {dst}</b>",
        "",
        f"⚠️ <b>Eng past: {names(bad)}</b>",
        f"{'📉' if to_som else '📈'} 1 {unit} = {money(bad)} so'm",
        f"➜ {amount_text(result(bad))} {dst}",
        "",
        f"💡 Farq: <b>{amount_text(abs(result(good) - result(bad)))} {dst}</b>",
        f"<i>Bank {unit}ingizni shu kurs bo'yicha sotib oladi.</i>" if to_som
        else f"<i>Bank sizga {unit}ni shu kurs bo'yicha sotadi.</i>",
        "",
    ]
    if CHANNEL_ID.startswith("@"):
        lines.append(f"📢 Kunlik kurslar va quyma oltin narxlarini {CHANNEL_ID} "
                     "kanalimizdan bilib olasiz.")
    minutes = int((time.monotonic() - cache["at"]) // 60)
    age = f"{minutes} daqiqa oldin" if minutes else "hozirgina"
    lines.append(f"🕒 Kurslar {age} olingan")
    best_bank = next(n for n, v in prices.items() if v == good)
    return "\n".join(lines), best_bank


def parse_amount(text):
    """'400000', '400 ming', '1,5 mln', '1 199 000' -> son."""
    t = text.lower().replace(" ", "").replace("\xa0", "")
    m = re.fullmatch(r"([\d.,]+)(ming|k|mln|million|mlrd)?", t)
    if not m:
        return None
    num, word = m.groups()
    if re.fullmatch(r"\d{1,3}([.,]\d{3}){2,}", num):
        num = re.sub(r"[.,]", "", num)  # 1,199,000 ko'rinishi
    try:
        value = float(num.replace(",", "."))
    except ValueError:
        return None
    value *= {None: 1, "ming": 1e3, "k": 1e3, "mln": 1e6, "million": 1e6, "mlrd": 1e9}[word]
    return value if 0 < value <= 1e12 else None


# ---------- Obunachilar (egasining chatidagi qadalgan xabarda saqlanadi) ----------
MARK = "OBUNACHILAR\n"
subscribers: set[int] = set()
store = {"msg_id": None, "loaded": False, "f": None, "d": None, "ok": {"f": True, "d": True}}
doc_lock = asyncio.Lock()


async def load_subscribers(bot: Bot):
    """Obunachilar va kechagi kurs egasining chatidagi qadalgan xabardan o'qiladi."""
    if not OWNER_ID:
        return
    try:
        pinned = (await bot.get_chat(OWNER_ID)).pinned_message
        text = getattr(pinned, "text", None)
        if text and text.startswith(MARK):
            data = json.loads(text[len(MARK):])
            if isinstance(data, list):  # eski format
                data = {"s": data}
            subscribers.update(data.get("s", []))
            saved = data.get("h") or {}
            if saved.get("date") and not history["date"]:
                history.update({k: saved.get(k) for k in history})
            store["f"], store["d"] = data.get("f"), data.get("d")
            store["msg_id"] = pinned.message_id
        store["loaded"] = True
    except Exception:
        log.exception("Obunachilar yuklanmadi")


async def save_subscribers(bot: Bot) -> bool:
    """Holatni qadalgan xabarga yozadi. Muvaffaqiyatli bo'lsa True."""
    if not OWNER_ID:
        return False
    if not store["loaded"]:
        await load_subscribers(bot)
        if not store["loaded"]:
            return False  # eski ro'yxat ustidan yozib yubormaslik uchun
    text = MARK + json.dumps({"s": sorted(subscribers), "h": history, "f": store["f"], "d": store["d"]},
                             separators=(",", ":"))
    if len(text) > 4000:
        log.error("Obunachilar ro'yxati to'ldi, baza kerak")
        return False
    try:
        if store["msg_id"]:
            await bot.edit_message_text(text, chat_id=OWNER_ID,
                                        message_id=store["msg_id"], parse_mode=None)
            return True
    except TelegramBadRequest as e:
        if "not modified" in str(e):
            return True
    try:
        msg = await bot.send_message(OWNER_ID, text, parse_mode=None,
                                     disable_notification=True)
        store["msg_id"] = msg.message_id
        await bot.pin_chat_message(OWNER_ID, msg.message_id, disable_notification=True)
        return True
    except Exception:
        log.exception("Obunachilar saqlanmadi")
        return False


async def load_doc(bot: Bot, key: str):
    """Zaxira faylini (egasining chatida) o'qiydi. Fayl yo'q bo'lsa None."""
    f = store[key]
    if not f:
        return None
    try:
        buf = BytesIO()
        await bot.download(f["id"], destination=buf)
        return json.loads(buf.getvalue().decode())
    except Exception:
        store["ok"][key] = False  # bo'sh ro'yxat bilan zaxira ustidan yozib yubormaslik uchun
        log.exception("Zaxira fayli o'qilmadi: %s", key)
        return None


async def save_doc(bot: Bot, key: str, payload, filename: str, caption: str):
    """Ma'lumotni fayl qilib egasining chatiga yuboradi, file_id ni qadalgan xabarga yozadi."""
    async with doc_lock:
        if not store["ok"][key]:
            raise RuntimeError("zaxira fayli o'qilmagan, yozish xavfli (Logs'ni ko'ring)")
        data = json.dumps(payload, ensure_ascii=False, indent=1).encode()
        msg = await bot.send_document(
            OWNER_ID, BufferedInputFile(data, filename=filename),
            caption=f"{caption} Bu xabarni o'chirmang.", disable_notification=True)
        old, store[key] = store[key], {"id": msg.document.file_id, "m": msg.message_id}
        if not await save_subscribers(bot):
            store[key] = old
            try:
                await bot.delete_message(OWNER_ID, msg.message_id)
            except Exception:
                pass
            raise RuntimeError("holat saqlanmadi (OWNER_ID to'g'rimi?)")
        if old:
            try:
                await bot.delete_message(OWNER_ID, old["m"])
            except Exception:
                pass


async def load_branches(bot: Bot):
    items = await load_doc(bot, "f")
    if items is not None:
        br.EXTRA[:] = [e for e in items if br.valid_extra(e)]
        log.info("Qo'shilgan filiallar tiklandi: %d ta", len(br.EXTRA))


async def save_branches(bot: Bot):
    await save_doc(bot, "f", br.EXTRA, "filiallar_zaxira.json", "Filiallar zaxirasi.")


async def load_days(bot: Bot):
    saved = await load_doc(bot, "d")
    if isinstance(saved, dict):
        for day, rec in saved.items():
            if day not in days and isinstance(rec, dict) and "b" in rec and "s" in rec:
                days[day] = rec
        log.info("Kunlik arxiv tiklandi: %d kun", len(days))


async def save_days(bot: Bot):
    if OWNER_ID:
        await save_doc(bot, "d", days, "kunlik_arxiv.json", "Kunlik kurslar arxivi.")


# ---------- Handlerlar ----------
@dp.message(CommandStart(), PRIVATE)
async def start(message: Message):
    user_mode.pop(message.chat.id, None)
    await message.answer("Assalomu alaykum! Kerakli tugmani tanlang.", reply_markup=MENU)
    await kurs(message)


@dp.message(Command("kurs"))
async def kurs(message: Message):
    text = await get_message()
    await message.answer(text or ERROR, reply_markup=KEYBOARD)


def weekly_text():
    """Oxirgi 7 kun ichidagi yozuvlardan hisobot. Ma'lumot yetmasa None."""
    today = datetime.now(TZ).date()
    window = [(d, days[d]) for d in sorted(days)
              if 0 <= (today - datetime.strptime(d, "%Y-%m-%d").date()).days <= 6]
    if len(window) < 2:
        return None
    return build_weekly(window, FOOTER)


def monthly_text(calendar_prev=False):
    """calendar_prev=True: o'tgan kalendar oy (kanal uchun); aks holda oxirgi 30 kun (bot uchun)."""
    today = datetime.now(TZ).date()
    if calendar_prev:
        first_this = today.replace(day=1)
        prefix = (first_this - timedelta(days=1)).strftime("%Y-%m")
        window = [(d, days[d]) for d in sorted(days) if d.startswith(prefix)]
    else:
        window = [(d, days[d]) for d in sorted(days)
                  if 0 <= (today - datetime.strptime(d, "%Y-%m-%d").date()).days <= 29]
    if len(window) < 2:
        return None
    return build_monthly(window, FOOTER)


NO_DATA = "Hozircha ma'lumot yetarli emas, bot kunlik kurslarni yig'ib bormoqda. Ertaroq qayta urinib ko'ring."


@dp.message(F.text == BTN_WEEK, PRIVATE)
async def week_btn(message: Message):
    await message.answer(weekly_text() or NO_DATA)


@dp.message(F.text == BTN_MONTH, PRIVATE)
async def month_btn(message: Message):
    await message.answer(monthly_text() or NO_DATA)


@dp.message(Command("hafta"), F.from_user.id == OWNER_ID)
async def weekly_preview(message: Message):
    """Faqat egasi: haftalik hisobotni o'ziga ko'rsatadi (kanalga ketmaydi)."""
    text = weekly_text()
    await message.answer(text or "Hozircha kamida 2 kunlik ma'lumot yo'q. Ertaga qayta urinib ko'ring.")


@dp.message(Command("oy_post"), F.from_user.id == OWNER_ID)
async def monthly_post(message: Message, bot: Bot):
    """Faqat egasi: o'tgan oy hisobotini kanalga hoziroq yuboradi (yoki ma'lumot kam bo'lsa oxirgi 30 kunni)."""
    text = monthly_text(True) or monthly_text()
    if not (text and CHANNEL_ID):
        await message.answer("Ma'lumot yetarli emas yoki CHANNEL_ID yozilmagan.")
        return
    try:
        await bot.send_message(CHANNEL_ID, text)
        await message.answer("✅ Oylik hisobot kanalga yuborildi")
    except Exception as e:
        await message.answer(f"❌ Yuborilmadi: {e}", parse_mode=None)


@dp.message(Command("hafta_post"), F.from_user.id == OWNER_ID)
async def weekly_post(message: Message, bot: Bot):
    """Faqat egasi: haftalik hisobotni kanalga hoziroq yuboradi."""
    text = weekly_text()
    if not (text and CHANNEL_ID):
        await message.answer("Ma'lumot yetarli emas yoki CHANNEL_ID yozilmagan.")
        return
    try:
        await bot.send_message(CHANNEL_ID, text)
        await message.answer("✅ Haftalik hisobot kanalga yuborildi")
    except Exception as e:
        await message.answer(f"❌ Yuborilmadi: {e}", parse_mode=None)


@dp.message(Command("post"), F.from_user.id == OWNER_ID)
async def post_now(message: Message, bot: Bot):
    """Faqat egasi: kanalga hoziroq yuborib sinash."""
    if not CHANNEL_ID:
        await message.answer("CHANNEL_ID yozilmagan.")
        return
    text = await get_message()
    if not text:
        await message.answer(ERROR)
        return
    try:
        await bot.send_message(CHANNEL_ID, text)
    except Exception as e:
        await message.answer(f"❌ Kanalga yuborilmadi: {e}", parse_mode=None)
        return
    await message.answer("✅ Kanalga yuborildi")


# ---------- Filial qo'shish (faqat egasi) ----------
ADMIN = F.from_user.id == OWNER_ID
adding: dict[int, dict] = {}
COORD = re.compile(r"^\s*(-?\d{1,2}(?:\.\d+)?)\s*[,;\s]\s*(-?\d{1,3}(?:\.\d+)?)\s*$")


def grid(labels, prefix, cols=2):
    rows, row = [], []
    for i, label in enumerate(labels):
        row.append(InlineKeyboardButton(text=label, callback_data=f"{prefix}{i}"))
        if len(row) == cols:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    return InlineKeyboardMarkup(inline_keyboard=rows)


def step_is(step):
    return lambda m: (adding.get(m.chat.id) or {}).get("step") == step


@dp.message(Command("filial_qosh"), ADMIN, PRIVATE)
async def add_start(message: Message):
    adding[message.chat.id] = {"step": "bank"}
    await message.answer("🏦 Qaysi bankning filialini qo'shamiz? (bekor qilish: /bekor)",
                         reply_markup=grid(br.BANK_LIST, "ab:", 2))


@dp.message(Command("bekor"), ADMIN, PRIVATE)
async def add_cancel(message: Message):
    adding.pop(message.chat.id, None)
    await message.answer("Bekor qilindi.")


@dp.callback_query(F.data.startswith("ab:"), ADMIN)
async def add_bank(call: CallbackQuery):
    state = adding.get(call.from_user.id)
    if state is None:
        await call.answer("Avval /filial_qosh yozing", show_alert=True)
        return
    state.update(step="region", b=int(call.data[3:]))
    await call.answer()
    await call.message.answer(f"🏦 <b>{escape(br.BANK_LIST[state['b']])}</b>. Viloyatni tanlang:",
                              reply_markup=grid(br.REGIONS, "ar:", 2))


@dp.callback_query(F.data.startswith("ar:"), ADMIN)
async def add_region(call: CallbackQuery):
    state = adding.get(call.from_user.id)
    if state is None or "b" not in state:
        await call.answer("Avval /filial_qosh yozing", show_alert=True)
        return
    state.update(step="text", r=int(call.data[3:]))
    await call.answer()
    await call.message.answer(
        "✍️ Filial nomi va manzilini <b>bitta xabarda</b> yozing:\n"
        "<code>Chilonzor filiali | Bunyodkor ko'chasi 1</code>\n"
        "Nom shart emas, faqat manzilni yozsangiz ham bo'ladi.")


@dp.message(F.text, ADMIN, PRIVATE, step_is("text"), lambda m: m.text not in labels)
async def add_text(message: Message):
    name, sep, address = message.text.partition("|")
    if not sep:
        name, address = "Filial", name
    name, address = name.strip() or "Filial", address.strip()
    if not address:
        await message.answer("Manzil bo'sh bo'lmasin. Qayta yozing.")
        return
    adding[message.chat.id].update(step="loc", name=name, address=address)
    await message.answer("📍 Endi <b>lokatsiyani</b> yuboring: 📎 → Lokatsiya (joyni xaritadan tanlang).\n"
                         "Yoki koordinatani yozing: <code>41.2753, 69.2038</code>\n"
                         "Lokatsiya yo'q bo'lsa <b>yo'q</b> deb yozing, manzil bo'yicha xarita havolasi ishlaydi.")


async def add_finish(message: Message, bot: Bot, lat: float, lon: float):
    state = adding[message.chat.id]
    entry = {"bank": br.BANK_LIST[state["b"]], "region": br.REGIONS[state["r"]],
             "name": state["name"], "address": state["address"], "lat": lat, "lon": lon}
    br.EXTRA.append(entry)
    try:
        await save_branches(bot)
    except Exception as e:
        br.EXTRA.remove(entry)
        await message.answer(f"❌ Saqlab bo'lmadi: {e}", parse_mode=None)
        return
    adding.pop(message.chat.id, None)
    count = len(br.get(state["b"], state["r"]))
    await message.answer(
        f"✅ Qo'shildi: <b>{escape(entry['bank'])}</b>, {escape(entry['region'])}\n"
        f"🏢 {escape(entry['name'])}\n📍 {escape(entry['address'])}\n\n"
        f"Shu viloyatda bu bankning filiallari: <b>{count}</b> ta.\n"
        "Yana qo'shish: /filial_qosh  |  O'chirish: /filial_ochir")


@dp.message(F.location, ADMIN, PRIVATE, step_is("loc"))
async def add_location(message: Message, bot: Bot):
    await add_finish(message, bot, message.location.latitude, message.location.longitude)


@dp.message(F.text, ADMIN, PRIVATE, step_is("loc"), lambda m: m.text not in labels)
async def add_coords(message: Message, bot: Bot):
    if message.text.strip().lower() in ("yo'q", "yoq", "-", "o'tkazish"):
        await add_finish(message, bot, None, None)  # manzil bo'yicha Google Maps havolasi ishlaydi
        return
    m = COORD.match(message.text)
    lat, lon = (float(m.group(1)), float(m.group(2))) if m else (None, None)
    if lat is None or not (37 <= lat <= 46 and 55 <= lon <= 74):
        await message.answer("Lokatsiya tugmasi orqali yuboring yoki koordinatani shunday yozing: "
                             "<code>41.2753, 69.2038</code> (O'zbekiston hududida bo'lsin) "
                             "yoki <b>yo'q</b> deb yozing.")
        return
    await add_finish(message, bot, lat, lon)


@dp.message(Command("filial_ochir"), ADMIN, PRIVATE)
async def del_list(message: Message):
    if not br.EXTRA:
        await message.answer("Bot orqali qo'shilgan filial yo'q.")
        return
    rows = [[InlineKeyboardButton(
        text=f"🗑 {e['bank']} · {e['region']} · {e['name']}"[:60], callback_data=f"fd:{i}")]
        for i, e in enumerate(br.EXTRA)]
    await message.answer("Qaysi filialni o'chiramiz?",
                         reply_markup=InlineKeyboardMarkup(inline_keyboard=rows[:90]))


@dp.callback_query(F.data.startswith("fd:"), ADMIN)
async def del_one(call: CallbackQuery, bot: Bot):
    i = int(call.data[3:])
    if i >= len(br.EXTRA):
        await call.answer("Ro'yxat o'zgargan, /filial_ochir ni qayta yozing", show_alert=True)
        return
    entry = br.EXTRA.pop(i)
    try:
        await save_branches(bot)
    except Exception as e:
        br.EXTRA.insert(i, entry)
        await call.answer(f"Saqlab bo'lmadi: {e}", show_alert=True)
        return
    await call.answer("O'chirildi")
    await call.message.answer(f"🗑 O'chirildi: {escape(entry['bank'])} · {escape(entry['region'])} · "
                              f"{escape(entry['name'])}")


@dp.message(F.text.in_(MODES), PRIVATE)
async def choose_mode(message: Message):
    user_mode[message.chat.id] = message.text
    await message.answer(MODES[message.text][2])


@dp.message(F.text == BTN_NOTIFY, PRIVATE)
async def toggle_notify(message: Message, bot: Bot):
    if not store["loaded"]:
        await load_subscribers(bot)
    uid = message.chat.id
    if uid in subscribers:
        subscribers.discard(uid)
        text = "🔕 Xabarnoma o'chirildi."
    else:
        subscribers.add(uid)
        text = f"🔔 Xabarnoma yoqildi. Kurs har kuni {', '.join(POST_TIMES)} da keladi."
    await save_subscribers(bot)
    await message.answer(text)


@dp.message(F.text == BTN_CHANNEL, PRIVATE)
async def channel(message: Message):
    if not CHANNEL_URL:
        await message.answer("Kanal hali ulanmagan.")
        return
    await message.answer("Bizning kanal:", reply_markup=InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="📢 Kanalga o'tish", url=CHANNEL_URL)]]))


@dp.message(F.text, PRIVATE)
async def amount_input(message: Message):
    mode = user_mode.get(message.chat.id)
    amount = parse_amount(message.text)
    if not mode:
        await message.answer("Avval pastdagi tugmalardan birini tanlang.", reply_markup=MENU)
    elif amount is None:
        await message.answer("Raqam yozing, masalan: 100 yoki 400 ming")
    else:
        data = await get_data()
        if not data:
            await message.answer(ERROR)
            return
        text, bank = convert(data, mode, amount)
        markup = None
        if bank in br.BANK_LIST:
            markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
                text=f"📍 {bank} filiallari", callback_data=f"br:{br.BANK_LIST.index(bank)}")]])
        await message.answer(text, reply_markup=markup)


# ---------- Filiallar ----------
def region_menu(b):
    rows, row = [], []
    for i, name in enumerate(br.REGIONS):
        row.append(InlineKeyboardButton(
            text=f"{name} ({len(br.get(b, i))})", callback_data=f"rg:{b}:{i}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    return InlineKeyboardMarkup(inline_keyboard=rows)


def card(b, r, i):
    items = br.get(b, r)
    bank, region = br.BANK_LIST[b], br.REGIONS[r]
    back = [InlineKeyboardButton(text="🗺 Boshqa viloyat", callback_data=f"br:{b}")]
    if not items:
        return (f"😕 {escape(region)}da <b>{escape(bank)}</b> filiali hali kiritilmagan.",
                InlineKeyboardMarkup(inline_keyboard=[back]))
    i %= len(items)
    item = items[i]
    lines = [f"🏦 <b>{escape(bank)}</b> — {escape(region)} ({i + 1}/{len(items)})",
             f"🏢 {escape(item['name'])}",
             f"📍 {escape(item['address'])}"]
    if item["phone"]:
        lines.append(f"📞 {escape(str(item['phone']))}")
    if item["hours"]:
        lines.append(f"🕘 {escape(str(item['hours']))}")
    rows = [[InlineKeyboardButton(text="✅ To'g'ri keldi", callback_data=f"ok:{b}:{r}:{i}"),
             InlineKeyboardButton(text="➡️ Keyingisi", callback_data=f"bn:{b}:{r}:{i + 1}")]]
    if len(items) > 1:
        rows.append([InlineKeyboardButton(text="⬅️ Oldingisi", callback_data=f"bn:{b}:{r}:{i - 1}")])
    rows.append(back)
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


async def edit(call, text, markup):
    try:
        await call.message.edit_text(text, reply_markup=markup)
    except TelegramBadRequest as e:
        if "not modified" not in str(e):
            raise


@dp.callback_query(F.data.startswith("br:"))
async def pick_region(call: CallbackQuery):
    b = int(call.data.split(":")[1])
    await call.answer()
    await call.message.answer(
        f"📍 <b>{escape(br.BANK_LIST[b])}</b> filiali kerak. Qaysi viloyatdansiz?\n"
        "<i>Qavs ichida filiallar soni.</i>",
        reply_markup=region_menu(b))


@dp.callback_query(F.data.startswith(("rg:", "bn:")))
async def show_branch(call: CallbackQuery):
    kind, *nums = call.data.split(":")
    b, r, i = (int(nums[0]), int(nums[1]), int(nums[2]) if kind == "bn" else 0)
    await call.answer()
    text, markup = card(b, r, i)
    await edit(call, text, markup)


@dp.callback_query(F.data.startswith("ok:"))
async def confirm_branch(call: CallbackQuery, bot: Bot):
    _, b, r, i = call.data.split(":")
    b, r, i = int(b), int(r), int(i)
    items = br.get(b, r)
    if not items:
        await call.answer("Filial topilmadi", show_alert=True)
        return
    item = items[i % len(items)]
    await call.answer()
    if item["lat"] is None:  # koordinata yo'q: manzil bo'yicha xarita havolasi
        await call.message.answer(
            f"📍 <b>{escape(br.BANK_LIST[b])} — {escape(item['name'])}</b>\n{escape(item['address'])}",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
                text="🗺 Xaritada ochish", url=br.map_url(br.BANK_LIST[b], item))]]))
        return
    await bot.send_venue(
        call.message.chat.id, item["lat"], item["lon"],
        title=f"{br.BANK_LIST[b]} — {item['name']}"[:100], address=item["address"][:200])


@dp.callback_query(F.data == "refresh")
async def refresh(call: CallbackQuery):
    await call.answer("Yangilanmoqda...")
    text = await get_message()
    if not text:
        return
    try:
        await call.message.edit_text(text, reply_markup=KEYBOARD)
    except TelegramBadRequest as e:
        if "not modified" not in str(e):
            raise


async def broadcast(bot: Bot, text: str):
    if CHANNEL_ID:
        try:
            await bot.send_message(CHANNEL_ID, text)
            log.info("Kanalga yuborildi")
        except Exception:
            log.exception("Kanalga yuborilmadi")
    gone = []
    for uid in list(subscribers):
        try:
            await bot.send_message(uid, text)
        except TelegramForbiddenError:
            gone.append(uid)  # botni bloklagan
        except Exception:
            log.exception("Obunachiga yuborilmadi")
        await asyncio.sleep(0.05)
    if gone:
        subscribers.difference_update(gone)
        await save_subscribers(bot)


async def autopost(bot: Bot):
    """Belgilangan vaqtlarda kanalga va obunachilarga yuboradi, haftada bir marta hisobot beradi."""
    sent = weekly_sent = monthly_sent = None
    while True:
        now = datetime.now(TZ)
        hhmm = now.strftime("%H:%M")
        slot = now.strftime("%d %H:%M")
        if hhmm in POST_TIMES and slot != sent:
            sent = slot
            try:
                await update_cache(force=True)  # keshdan emas, hozir bankdan yangisini olamiz
                text = await get_message()
                if text:
                    await broadcast(bot, text)
                else:
                    log.error("Kurs olinmadi, post chiqmadi: %s", slot)
            except Exception:
                log.exception("Post yuborilmadi")
            try:
                await save_days(bot)  # kunlik arxiv har postdan keyin saqlanadi
            except Exception:
                log.exception("Kunlik arxiv saqlanmadi")
        if (CHANNEL_ID and now.weekday() == WEEKLY_DAY and hhmm == WEEKLY_TIME
                and weekly_sent != now.date()):
            weekly_sent = now.date()
            text = weekly_text()
            if text:
                try:
                    await bot.send_message(CHANNEL_ID, text)
                    log.info("Haftalik hisobot yuborildi")
                except Exception:
                    log.exception("Haftalik hisobot yuborilmadi")
            else:
                log.warning("Haftalik hisobot uchun ma'lumot yetarli emas")
        if (CHANNEL_ID and now.day == 1 and hhmm == MONTHLY_TIME and monthly_sent != now.date()):
            monthly_sent = now.date()
            text = monthly_text(True)
            if text:
                try:
                    await bot.send_message(CHANNEL_ID, text)
                    log.info("Oylik hisobot yuborildi")
                except Exception:
                    log.exception("Oylik hisobot yuborilmadi")
        await asyncio.sleep(20)


async def health(_):
    return web.Response(text="ok")


def main():
    bot = Bot(TOKEN, default=DefaultBotProperties(parse_mode="HTML"))
    tasks = []
    app_bot["bot"] = bot

    async def on_startup():
        if BASE_URL:
            secret = hashlib.sha256(TOKEN.encode()).hexdigest()
            await bot.set_webhook(f"{BASE_URL}/webhook", secret_token=secret,
                                  allowed_updates=["message", "callback_query"])
        await load_subscribers(bot)
        await load_branches(bot)
        await load_days(bot)
        tasks.append(asyncio.create_task(refresher()))
        tasks.append(asyncio.create_task(autopost(bot)))

    dp.startup.register(on_startup)

    if not BASE_URL:  # kompyuterda sinash uchun
        async def polling():
            await bot.delete_webhook()
            await dp.start_polling(bot)
        asyncio.run(polling())
        return

    app = web.Application()
    app.router.add_get("/", health)  # UptimeRobot shu manzilni ping qiladi
    SimpleRequestHandler(
        dispatcher=dp, bot=bot,
        secret_token=hashlib.sha256(TOKEN.encode()).hexdigest(),
    ).register(app, path="/webhook")
    setup_application(app, dp, bot=bot)
    web.run_app(app, host="0.0.0.0", port=PORT)


if __name__ == "__main__":
    main()
