import asyncio
import logging
import os

import aiosqlite
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ChatMemberStatus, ParseMode
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramRetryAfter,
)
from aiogram.filters import Command, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup, default_state
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

# ====================== SOZLAMALAR ======================
BOT_TOKEN = os.getenv("BOT_TOKEN")
if not BOT_TOKEN:
    raise SystemExit("BOT_TOKEN o'zgaruvchisi topilmadi!")

# Admin ID lari, vergul bilan: ADMINS=123456789,987654321
ADMINS = [int(x) for x in os.getenv("ADMINS", "").replace(" ", "").split(",") if x]

# Railway Volume ulangan bo'lsa shu papkada saqlanadi (/data)
DB_PATH = os.path.join(os.getenv("DATA_DIR", "."), "kino.db")
# ========================================================

logging.basicConfig(level=logging.INFO)
router = Router()


# ---------------------- BAZA ----------------------
async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.executescript(
            """
            CREATE TABLE IF NOT EXISTS users(
                user_id INTEGER PRIMARY KEY,
                joined TEXT DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS movies(
                code TEXT PRIMARY KEY,
                file_id TEXT NOT NULL,
                ftype TEXT NOT NULL,
                title TEXT NOT NULL,
                views INTEGER DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS channels(
                chat_id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                link TEXT NOT NULL
            );
            """
        )
        await db.commit()


async def fetch_all(sql, params=()):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(sql, params)
        return await cur.fetchall()


async def fetch_one(sql, params=()):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(sql, params)
        return await cur.fetchone()


async def execute(sql, params=()):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(sql, params)
        await db.commit()


# ---------------------- MAJBURIY OBUNA ----------------------
async def not_joined(bot: Bot, user_id: int):
    """Foydalanuvchi a'zo bo'lmagan kanallar ro'yxatini qaytaradi."""
    result = []
    for chat_id, title, link in await fetch_all(
        "SELECT chat_id, title, link FROM channels"
    ):
        try:
            member = await bot.get_chat_member(chat_id, user_id)
            if member.status in (ChatMemberStatus.LEFT, ChatMemberStatus.KICKED):
                result.append((title, link))
        except (TelegramBadRequest, TelegramForbiddenError):
            # Bot kanalda admin emas yoki kanal topilmadi - o'tkazib yuboramiz
            logging.warning("Kanal tekshirilmadi: %s", chat_id)
    return result


def sub_keyboard(channels):
    rows = [[InlineKeyboardButton(text=f"➕ {t}", url=l)] for t, l in channels]
    rows.append([InlineKeyboardButton(text="✅ Tekshirish", callback_data="check_sub")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def ensure_subscribed(message: Message, bot: Bot) -> bool:
    if message.from_user.id in ADMINS:
        return True
    channels = await not_joined(bot, message.from_user.id)
    if channels:
        await message.answer(
            "❗️ Botdan foydalanish uchun quyidagi kanallarga a'zo bo'ling, "
            "so'ng «Tekshirish» tugmasini bosing:",
            reply_markup=sub_keyboard(channels),
        )
        return False
    return True


@router.callback_query(F.data == "check_sub")
async def check_sub_cb(call: CallbackQuery, bot: Bot):
    channels = await not_joined(bot, call.from_user.id)
    if channels:
        await call.answer("❌ Hali hamma kanallarga a'zo bo'lmadingiz!", show_alert=True)
        return
    await call.message.delete()
    await call.message.answer(
        "✅ Rahmat! Endi kino kodini yuboring (masalan: <b>123</b>)."
    )


# ---------------------- FOYDALANUVCHI ----------------------
@router.message(CommandStart())
async def start(message: Message, bot: Bot):
    await execute(
        "INSERT OR IGNORE INTO users(user_id) VALUES(?)", (message.from_user.id,)
    )
    if not await ensure_subscribed(message, bot):
        return
    await message.answer(
        "🎬 <b>Kino botga xush kelibsiz!</b>\n\n"
        "Kino kodini yuboring va kinoni oling."
    )


@router.message(StateFilter(default_state), F.text.regexp(r"^\d+$"))
async def get_movie(message: Message, bot: Bot):
    await execute(
        "INSERT OR IGNORE INTO users(user_id) VALUES(?)", (message.from_user.id,)
    )
    if not await ensure_subscribed(message, bot):
        return

    code = message.text.strip()
    movie = await fetch_one(
        "SELECT file_id, ftype, title FROM movies WHERE code=?", (code,)
    )
    if not movie:
        await message.answer("😕 Bunday kodli kino topilmadi.")
        return

    file_id, ftype, title = movie
    me = await bot.get_me()
    caption = f"🎬 <b>{title}</b>\n\n🔢 Kod: <code>{code}</code>\n\n🤖 @{me.username}"
    if ftype == "video":
        await message.answer_video(file_id, caption=caption)
    else:
        await message.answer_document(file_id, caption=caption)
    await execute("UPDATE movies SET views = views + 1 WHERE code=?", (code,))


# ---------------------- ADMIN PANEL ----------------------
class AddMovie(StatesGroup):
    code = State()
    video = State()
    title = State()


class DelMovie(StatesGroup):
    code = State()


class AddChannel(StatesGroup):
    data = State()


class DelChannel(StatesGroup):
    chat_id = State()


class Broadcast(StatesGroup):
    msg = State()


def admin_kb():
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🎬 Kino qo'shish", callback_data="adm:add_movie"),
                InlineKeyboardButton(text="🗑 Kino o'chirish", callback_data="adm:del_movie"),
            ],
            [
                InlineKeyboardButton(text="➕ Kanal qo'shish", callback_data="adm:add_ch"),
                InlineKeyboardButton(text="➖ Kanal o'chirish", callback_data="adm:del_ch"),
            ],
            [
                InlineKeyboardButton(text="📢 Reklama yuborish", callback_data="adm:broadcast"),
                InlineKeyboardButton(text="📊 Statistika", callback_data="adm:stats"),
            ],
        ]
    )


is_admin = F.from_user.id.in_(ADMINS)


@router.message(Command("admin"), is_admin)
async def admin_panel(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("👨‍💻 <b>Admin panel</b>", reply_markup=admin_kb())


@router.message(Command("cancel"), is_admin)
async def cancel(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Bekor qilindi.", reply_markup=admin_kb())


# ---- Statistika
@router.callback_query(F.data == "adm:stats", is_admin)
async def stats(call: CallbackQuery):
    users = (await fetch_one("SELECT COUNT(*) FROM users"))[0]
    movies = (await fetch_one("SELECT COUNT(*) FROM movies"))[0]
    channels = (await fetch_one("SELECT COUNT(*) FROM channels"))[0]
    views = (await fetch_one("SELECT COALESCE(SUM(views),0) FROM movies"))[0]
    await call.message.answer(
        f"📊 <b>Statistika</b>\n\n"
        f"👥 Foydalanuvchilar: <b>{users}</b>\n"
        f"🎬 Kinolar: <b>{movies}</b>\n"
        f"👁 Jami ko'rishlar: <b>{views}</b>\n"
        f"📡 Majburiy kanallar: <b>{channels}</b>"
    )
    await call.answer()


# ---- Kino qo'shish
@router.callback_query(F.data == "adm:add_movie", is_admin)
async def add_movie_start(call: CallbackQuery, state: FSMContext):
    await state.set_state(AddMovie.code)
    await call.message.answer("Kino uchun <b>kod</b> yuboring (faqat raqam). Bekor qilish: /cancel")
    await call.answer()


@router.message(AddMovie.code, is_admin, F.text.regexp(r"^\d+$"))
async def add_movie_code(message: Message, state: FSMContext):
    if await fetch_one("SELECT 1 FROM movies WHERE code=?", (message.text,)):
        await message.answer("⚠️ Bu kod band. Boshqa kod yuboring.")
        return
    await state.update_data(code=message.text)
    await state.set_state(AddMovie.video)
    await message.answer("Endi kinoni (video yoki fayl) yuboring.")


@router.message(AddMovie.video, is_admin, F.video | F.document)
async def add_movie_video(message: Message, state: FSMContext):
    if message.video:
        await state.update_data(file_id=message.video.file_id, ftype="video")
    else:
        await state.update_data(file_id=message.document.file_id, ftype="document")
    await state.set_state(AddMovie.title)
    await message.answer("Kino <b>nomini</b> yozing.")


@router.message(AddMovie.title, is_admin, F.text)
async def add_movie_title(message: Message, state: FSMContext):
    data = await state.get_data()
    await execute(
        "INSERT INTO movies(code, file_id, ftype, title) VALUES(?,?,?,?)",
        (data["code"], data["file_id"], data["ftype"], message.text),
    )
    await state.clear()
    await message.answer(
        f"✅ Kino qo'shildi!\n🎬 {message.text}\n🔢 Kod: <code>{data['code']}</code>",
        reply_markup=admin_kb(),
    )


# ---- Kino o'chirish
@router.callback_query(F.data == "adm:del_movie", is_admin)
async def del_movie_start(call: CallbackQuery, state: FSMContext):
    await state.set_state(DelMovie.code)
    await call.message.answer("O'chiriladigan kino <b>kodini</b> yuboring:")
    await call.answer()


@router.message(DelMovie.code, is_admin, F.text)
async def del_movie_code(message: Message, state: FSMContext):
    exists = await fetch_one("SELECT 1 FROM movies WHERE code=?", (message.text,))
    if not exists:
        await message.answer("Bunday kod topilmadi.")
    else:
        await execute("DELETE FROM movies WHERE code=?", (message.text,))
        await message.answer("🗑 Kino o'chirildi.", reply_markup=admin_kb())
    await state.clear()


# ---- Kanal qo'shish
@router.callback_query(F.data == "adm:add_ch", is_admin)
async def add_ch_start(call: CallbackQuery, state: FSMContext):
    await state.set_state(AddChannel.data)
    await call.message.answer(
        "Avval botni kanalga <b>admin</b> qiling.\n\n"
        "<b>Ochiq kanal:</b> <code>@kanal_username</code>\n"
        "<b>Yopiq kanal:</b> <code>-1001234567890 https://t.me/+InviteLink</code>\n\n"
        "Bekor qilish: /cancel"
    )
    await call.answer()


@router.message(AddChannel.data, is_admin, F.text)
async def add_ch_data(message: Message, state: FSMContext, bot: Bot):
    parts = message.text.split()
    try:
        if parts[0].startswith("@"):
            chat = await bot.get_chat(parts[0])
            link = f"https://t.me/{parts[0][1:]}"
        else:
            chat = await bot.get_chat(int(parts[0]))
            link = parts[1]
    except Exception as e:
        await message.answer(f"❌ Xatolik: {e}\nBot kanalda admin ekanini tekshiring.")
        return

    await execute(
        "INSERT OR REPLACE INTO channels(chat_id, title, link) VALUES(?,?,?)",
        (str(chat.id), chat.title, link),
    )
    await state.clear()
    await message.answer(f"✅ Kanal qo'shildi: {chat.title}", reply_markup=admin_kb())


# ---- Kanal o'chirish
@router.callback_query(F.data == "adm:del_ch", is_admin)
async def del_ch_start(call: CallbackQuery, state: FSMContext):
    rows = await fetch_all("SELECT chat_id, title FROM channels")
    if not rows:
        await call.message.answer("Kanallar yo'q.")
        await call.answer()
        return
    text = "\n".join(f"• {t} — <code>{c}</code>" for c, t in rows)
    await state.set_state(DelChannel.chat_id)
    await call.message.answer(f"O'chirish uchun kanal ID sini yuboring:\n\n{text}")
    await call.answer()


@router.message(DelChannel.chat_id, is_admin, F.text)
async def del_ch_id(message: Message, state: FSMContext):
    await execute("DELETE FROM channels WHERE chat_id=?", (message.text.strip(),))
    await state.clear()
    await message.answer("🗑 Kanal o'chirildi.", reply_markup=admin_kb())


# ---- Reklama yuborish
@router.callback_query(F.data == "adm:broadcast", is_admin)
async def broadcast_start(call: CallbackQuery, state: FSMContext):
    await state.set_state(Broadcast.msg)
    await call.message.answer(
        "📢 Reklama xabarini yuboring (matn, rasm, video — istalgan turda).\n"
        "Bekor qilish: /cancel"
    )
    await call.answer()


@router.message(Broadcast.msg, is_admin)
async def broadcast_send(message: Message, state: FSMContext, bot: Bot):
    await state.clear()
    users = await fetch_all("SELECT user_id FROM users")
    status = await message.answer(f"⏳ Yuborilmoqda... (0/{len(users)})")
    ok = fail = 0

    for i, (uid,) in enumerate(users, 1):
        try:
            await bot.copy_message(uid, message.chat.id, message.message_id)
            ok += 1
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after)
            try:
                await bot.copy_message(uid, message.chat.id, message.message_id)
                ok += 1
            except Exception:
                fail += 1
        except (TelegramForbiddenError, TelegramBadRequest):
            fail += 1  # foydalanuvchi botni bloklagan
        await asyncio.sleep(0.05)  # Telegram limitidan oshmaslik uchun

        if i % 50 == 0:
            try:
                await status.edit_text(f"⏳ Yuborilmoqda... ({i}/{len(users)})")
            except TelegramBadRequest:
                pass

    await status.edit_text(
        f"✅ Reklama yuborildi!\n\n📨 Yetkazildi: <b>{ok}</b>\n🚫 Yetkazilmadi: <b>{fail}</b>"
    )


# ---------------------- ISHGA TUSHIRISH ----------------------
async def main():
    await init_db()
    bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(router)
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
