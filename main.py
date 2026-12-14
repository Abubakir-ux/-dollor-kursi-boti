import asyncio
import hashlib
import logging
import os
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application
from aiohttp import web

from message import build
from rates import fetch_all

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
log = logging.getLogger("bot")

TOKEN = os.environ["BOT_TOKEN"]
BASE_URL = os.getenv("RENDER_EXTERNAL_URL", "").rstrip("/")  # Render o'zi beradi
PORT = int(os.getenv("PORT", "10000"))
CHANNEL_ID = os.getenv("CHANNEL_ID", "")                     # ixtiyoriy
POST_TIMES = [t.strip() for t in os.getenv("POST_TIMES", "09:00,13:00,17:00").split(",")]
FOOTER = os.getenv("FOOTER", "")
TZ = ZoneInfo("Asia/Tashkent")
CACHE_SECONDS = 600

dp = Dispatcher()
cache = {"data": None, "at": 0.0, "updated": None, "best": None, "previous": None}
lock = asyncio.Lock()

KEYBOARD = InlineKeyboardMarkup(inline_keyboard=[[
    InlineKeyboardButton(text="🔄 Yangilash", callback_data="refresh")]])


async def get_message():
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
    if not cache["data"]:
        return None
    # Sayt ishlamay qolsa oxirgi ma'lumot o'z vaqti bilan ko'rsatiladi
    return build(cache["data"], cache["updated"], cache["previous"], FOOTER)


ERROR = "⚠️ Hozir kurslarni olib bo'lmadi. Birozdan keyin qayta urinib ko'ring."


@dp.message(CommandStart())
@dp.message(Command("kurs"))
async def kurs(message: Message):
    text = await get_message()
    await message.answer(text or ERROR, reply_markup=KEYBOARD)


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


async def autopost(bot: Bot):
    """CHANNEL_ID berilsa, belgilangan vaqtlarda kanalga yuboradi."""
    sent = None
    while True:
        now = datetime.now(TZ)
        slot = now.strftime("%d %H:%M")
        if now.strftime("%H:%M") in POST_TIMES and slot != sent:
            sent = slot
            try:
                text = await get_message()
                if text:
                    await bot.send_message(CHANNEL_ID, text)
            except Exception:
                log.exception("Kanalga yuborilmadi")
        await asyncio.sleep(20)


async def health(_):
    return web.Response(text="ok")


def main():
    bot = Bot(TOKEN, default=DefaultBotProperties(parse_mode="HTML"))
    tasks = []

    async def on_startup():
        if BASE_URL:
            secret = hashlib.sha256(TOKEN.encode()).hexdigest()
            await bot.set_webhook(f"{BASE_URL}/webhook", secret_token=secret)
        if CHANNEL_ID:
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
