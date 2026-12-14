import asyncio
import hashlib
import json
import logging
import os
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
CACHE_SECONDS = 600

dp = Dispatcher()
cache = {"data": None, "at": 0.0, "updated": None, "best": None, "previous": None}
lock = asyncio.Lock()

KEYBOARD = InlineKeyboardMarkup(inline_keyboard=[[
    InlineKeyboardButton(text="🔄 Yangilash", callback_data="refresh")]])


async def get_data():
    """10 daqiqalik kesh: saytlarga har bir foydalanuvchi uchun so'rov ketmaydi."""
    async with lock:
        if time.monotonic() - cache["at"] > CACHE_SECONDS or not cache["data"]:
            data = await fetch_all()
            if data["banks"]:
                banks = data["banks"].values()
                best = (max(r[0] for r in banks), min(r[1] for r in banks))
                if cache["best"] and best != cache["best"]:
                    cache["previous"] = cache["best"]
                cache.update(data=data, best=best, at=time.monotonic(),
                             updated=datetime.now(TZ))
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
    "💵 Dollar → So'm": ("usd", True, "Necha dollar? Raqam yozing:"),
    "💰 So'm → Dollar": ("usd", False, "Necha so'm? Raqam yozing:"),
    "🇷🇺 Rubl → So'm": ("rub", True, "Necha rubl? Raqam yozing:"),
    "💰 So'm → Rubl": ("rub", False, "Necha so'm? Raqam yozing:"),
}
BTN_NOTIFY, BTN_CHANNEL = "🔔 Xabarnoma", "📢 Kanal"
labels = [*MODES, BTN_NOTIFY, BTN_CHANNEL]
MENU = ReplyKeyboardMarkup(
    keyboard=[[KeyboardButton(text=a), KeyboardButton(text=b)]
              for a, b in zip(labels[::2], labels[1::2])],
    resize_keyboard=True)
user_mode: dict[int, str] = {}
PRIVATE = F.chat.type == "private"


def best(rates, to_som):
    """Eng yuqori narx: so'mga o'girishda bank olish, aks holda bank sotish narxi."""
    idx = 0 if to_som else 1
    prices = {name: r[idx] for name, r in rates.items() if r[idx]}
    if not prices:
        return None
    top = max(prices.values())
    return top, [n for n, p in prices.items() if p == top], prices


def convert(data, mode, amount):
    currency, to_som, _ = MODES[mode]
    rates = data["banks"] if currency == "usd" else data.get("rub")
    found = best(rates, to_som) if rates else None
    if not found:
        return ERROR
    price, banks, prices = found
    unit = "$" if currency == "usd" else "₽"
    if to_som:
        text = (f"{money(amount)} {unit} = <b>{money(round(amount * price, 2))} so'm</b>\n"
                f"Kurs (eng yuqori, bank oladi): {money(price)} so'm")
    else:
        text = (f"{money(amount)} so'm = <b>{money(round(amount / price, 2))} {unit}</b>\n"
                f"Kurs (eng yuqori, bank sotadi): {money(price)} so'm")
    text += f"\n🏦 {', '.join(banks)}"
    if not to_som:
        low = min(prices.values())
        if low < price:
            names = ", ".join(n for n, p in prices.items() if p == low)
            text += (f"\n\n💡 Eng arzon sotadigan: {names} ({money(low)} so'm), "
                     f"u yerda {money(round(amount / low, 2))} {unit} bo'ladi")
    return text + f"\n🕒 {cache['updated']:%d.%m.%Y %H:%M}"


def parse_amount(text):
    try:
        value = float(text.replace(" ", "").replace(",", "."))
    except ValueError:
        return None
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
        await message.answer("Faqat raqam yozing, masalan: 100")
    else:
        data = await get_data()
        await message.answer(convert(data, mode, amount) if data else ERROR)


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
