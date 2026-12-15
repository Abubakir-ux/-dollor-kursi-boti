import asyncio
import hashlib
import json
import logging
import os
import re
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import Command, CommandStart
from aiogram.types import (CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup,
                           KeyboardButton, Message, ReplyKeyboardMarkup)
from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application
from aiohttp import web

from html import escape

import branches as br
from message import build, money
from rates import fetch_all

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
log = logging.getLogger("bot")

TOKEN = os.environ["BOT_TOKEN"]
BASE_URL = os.getenv("RENDER_EXTERNAL_URL", "").rstrip("/")  # Render o'zi beradi
PORT = int(os.getenv("PORT", "10000"))
CHANNEL_ID = os.getenv("CHANNEL_ID", "")                     # ixtiyoriy
POST_TIMES = [t.strip() for t in os.getenv("POST_TIMES", "09:00,13:00,18:00").split(",")]
FOOTER = os.getenv("FOOTER", "")
OWNER_ID = int(os.getenv("OWNER_ID") or 0)
CHANNEL_URL = os.getenv("CHANNEL_URL") or (
    f"https://t.me/{CHANNEL_ID[1:]}" if CHANNEL_ID.startswith("@") else "")
TZ = ZoneInfo("Asia/Tashkent")
REFRESH_SECONDS = 300

dp = Dispatcher()
cache = {"data": None, "at": 0.0, "updated": None, "best": None, "previous": None}
lock = asyncio.Lock()

KEYBOARD = InlineKeyboardMarkup(inline_keyboard=[[
    InlineKeyboardButton(text="🔄 Yangilash", callback_data="refresh")]])


async def update_cache():
    async with lock:
        if cache["data"] and time.monotonic() - cache["at"] < 60:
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
        if cache["best"] and best_now != cache["best"]:
            cache["previous"] = cache["best"]
        cache.update(data=data, best=best_now, at=time.monotonic(),
                     updated=datetime.now(TZ))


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
labels = [*MODES, BTN_NOTIFY, BTN_CHANNEL]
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
    names = lambda p: bank_list([n for n, v in prices.items() if v == p])

    lines = [
        f"{icon if to_som else '💰'} <b>{amount_text(amount)} {src} = "
        f"{amount_text(result(good))} {dst}</b>",
        "",
        f"🏦 <b>Eng yaxshi: {names(good)}</b>",
        f"{'📈' if to_som else '📉'} 1 {unit} = {money(good)} so'm → "
        f"<b>{amount_text(result(good))} {dst}</b>",
        "",
        f"⚠️ <b>Eng past: {names(bad)}</b>",
        f"{'📉' if to_som else '📈'} 1 {unit} = {money(bad)} so'm → "
        f"{amount_text(result(bad))} {dst}",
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
store = {"msg_id": None, "loaded": False}


async def load_subscribers(bot: Bot):
    if not OWNER_ID:
        return
    try:
        pinned = (await bot.get_chat(OWNER_ID)).pinned_message
        text = getattr(pinned, "text", None)
        if text and text.startswith(MARK):
            subscribers.update(json.loads(text[len(MARK):]))
            store["msg_id"] = pinned.message_id
        store["loaded"] = True
    except Exception:
        log.exception("Obunachilar yuklanmadi")


async def save_subscribers(bot: Bot):
    if not OWNER_ID:
        return
    if not store["loaded"]:
        await load_subscribers(bot)
        if not store["loaded"]:
            return  # eski ro'yxat ustidan yozib yubormaslik uchun
    text = MARK + json.dumps(sorted(subscribers), separators=(",", ":"))
    if len(text) > 4000:
        log.error("Obunachilar ro'yxati to'ldi, baza kerak")
        return
    try:
        if store["msg_id"]:
            await bot.edit_message_text(text, chat_id=OWNER_ID,
                                        message_id=store["msg_id"], parse_mode=None)
            return
    except TelegramBadRequest as e:
        if "not modified" in str(e):
            return
    try:
        msg = await bot.send_message(OWNER_ID, text, parse_mode=None,
                                     disable_notification=True)
        store["msg_id"] = msg.message_id
        await bot.pin_chat_message(OWNER_ID, msg.message_id, disable_notification=True)
    except Exception:
        log.exception("Obunachilar saqlanmadi")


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
    for i, (name, _) in enumerate(br.REGIONS):
        row.append(InlineKeyboardButton(text=name, callback_data=f"rg:{b}:{i}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def card(b, r, i):
    items = await br.fetch_branches(b, r)
    bank, region = br.BANK_LIST[b], br.REGIONS[r][0]
    back = [InlineKeyboardButton(text="🗺 Boshqa viloyat", callback_data=f"br:{b}")]
    if items is None:
        return (f"⚠️ Filiallar bazasiga hozir ulanib bo'lmadi. Birozdan keyin qayta urinib ko'ring.",
                InlineKeyboardMarkup(inline_keyboard=[back]))
    if not items:
        return (f"😕 {escape(region)}da <b>{escape(bank)}</b> filiali xaritada topilmadi.",
                InlineKeyboardMarkup(inline_keyboard=[back]))
    i %= len(items)
    item = items[i]
    address = await br.address_of(item)
    lines = [f"🏦 <b>{escape(bank)}</b> — {escape(region)} ({i + 1}/{len(items)})",
             f"🏢 {escape(item['name'])}",
             f"📍 {escape(address) if address else 'Manzil kiritilmagan, xaritada ko`rishingiz mumkin'}"]
    if item["phone"]:
        lines.append(f"📞 {escape(item['phone'])}")
    if item["hours"]:
        lines.append(f"🕘 {escape(item['hours'])}")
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
        f"📍 <b>{escape(br.BANK_LIST[b])}</b> filiali kerak. Qaysi viloyatdansiz?",
        reply_markup=region_menu(b))


@dp.callback_query(F.data.startswith(("rg:", "bn:")))
async def show_branch(call: CallbackQuery):
    kind, *nums = call.data.split(":")
    b, r, i = (int(nums[0]), int(nums[1]), int(nums[2]) if kind == "bn" else 0)
    await call.answer()
    if kind == "rg":
        await edit(call, "⏳ Filiallar qidirilmoqda...", None)
    text, markup = await card(b, r, i)
    await edit(call, text, markup)


@dp.callback_query(F.data.startswith("ok:"))
async def confirm_branch(call: CallbackQuery, bot: Bot):
    _, b, r, i = call.data.split(":")
    b, r, i = int(b), int(r), int(i)
    items = await br.fetch_branches(b, r)
    if not items:
        await call.answer("Filial topilmadi", show_alert=True)
        return
    item = items[i % len(items)]
    await call.answer()
    await bot.send_venue(
        call.message.chat.id, item["lat"], item["lon"],
        title=f"{br.BANK_LIST[b]} — {item['name']}"[:100],
        address=(await br.address_of(item) or br.REGIONS[r][0])[:200])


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
    """Belgilangan vaqtlarda kanalga va obunachilarga yuboradi."""
    sent = None
    while True:
        now = datetime.now(TZ)
        slot = now.strftime("%d %H:%M")
        if now.strftime("%H:%M") in POST_TIMES and slot != sent:
            sent = slot
            try:
                text = await get_message()
                if text:
                    await broadcast(bot, text)
                else:
                    log.error("Kurs olinmadi, post chiqmadi: %s", slot)
            except Exception:
                log.exception("Post yuborilmadi")
        await asyncio.sleep(20)


async def health(_):
    return web.Response(text="ok")


def main():
    bot = Bot(TOKEN, default=DefaultBotProperties(parse_mode="HTML"))
    tasks = []

    async def on_startup():
        if BASE_URL:
            secret = hashlib.sha256(TOKEN.encode()).hexdigest()
            await bot.set_webhook(f"{BASE_URL}/webhook", secret_token=secret,
                                  allowed_updates=["message", "callback_query"])
        await load_subscribers(bot)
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
