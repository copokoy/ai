"""
Bot Telegram edit foto dengan AI + prompt yang sudah disiapkan.
Alur: user kirim foto -> foto diedit AI pakai prompt.txt -> hasil dikirim balik.

Jalankan:  python bot.py
"""

import io
import logging
import os
from pathlib import Path

from dotenv import load_dotenv
from pyrogram import Client, filters
from pyrogram.types import Message

from ai_editor import AIEditError, FalEditor

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
log = logging.getLogger("bot")

# ===================== KONFIGURASI =====================
API_ID = int(os.environ["API_ID"])
API_HASH = os.environ["API_HASH"]
BOT_TOKEN = os.environ["BOT_TOKEN"]
FAL_KEY = os.environ["FAL_KEY"]
AI_MODEL = os.getenv("AI_MODEL", "google/nano-banana-3/edit")
RESOLUTION = os.getenv("RESOLUTION") or None  # kosong = 1K (paling murah)

BASE_DIR = Path(__file__).parent
PROMPT = (BASE_DIR / "prompt.txt").read_text(encoding="utf-8").strip()
# =======================================================

app = Client("photo_edit_bot", api_id=API_ID, api_hash=API_HASH, bot_token=BOT_TOKEN, workdir=str(BASE_DIR))
editor = FalEditor(api_key=FAL_KEY, model=AI_MODEL, resolution=RESOLUTION)

busy_users: set[int] = set()  # anti-spam: satu user hanya satu foto dalam satu waktu


@app.on_message(filters.private & filters.command("start"))
async def start(_, message: Message):
    await message.reply("👋 Halo! Kirimkan foto kamu, nanti saya edit otomatis pakai AI.")


@app.on_message(filters.private & filters.photo)
async def handle_photo(_, message: Message):
    user_id = message.from_user.id
    if user_id in busy_users:
        await message.reply("⏳ Foto kamu sebelumnya masih diproses, tunggu sebentar ya.")
        return

    busy_users.add(user_id)
    status = await message.reply("⏳ Sedang mengedit foto kamu dengan AI...")
    try:
        # 1. Download foto dari Telegram (langsung ke memori)
        photo = await message.download(in_memory=True)

        # 2. Edit dengan AI + prompt
        result = await editor.edit(photo.getvalue(), PROMPT)

        # 3. Kirim hasilnya sebagai foto biasa, tanpa caption
        out = io.BytesIO(result)
        out.name = "hasil.jpg"
        await message.reply_photo(out)
        await status.delete()
        log.info("Berhasil edit foto untuk user %s", user_id)

    except AIEditError as e:
        log.warning("AI gagal untuk user %s: %s", user_id, e)
        await status.edit_text(f"❌ Maaf, foto gagal diedit.\nAlasan: {str(e)[:300]}")
    except Exception:
        log.exception("Error tak terduga untuk user %s", user_id)
        await status.edit_text("❌ Terjadi kesalahan. Coba lagi beberapa saat lagi.")
    finally:
        busy_users.discard(user_id)


if __name__ == "__main__":
    log.info("Bot berjalan dengan model %s", AI_MODEL)
    app.run()
