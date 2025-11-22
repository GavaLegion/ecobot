# -*- coding: utf-8 -*-
"""
EcoPulse Telegram bot — simplified version:
- AI functionality removed
- /do works only with the slash command (/do)
- /calendar and "submit proof" (photo submission) removed
- Tasks are multilingual (pl/en/ru). When user changes language, task titles/descriptions
  are shown in the selected language.
- Default language is Polish ("pl") for new users.
- Minimal admin panel kept: broadcast, send reminders now, stats.
- DB migration: if old tasks table exists with legacy columns, it's migrated to multilingual schema.
"""
import os
import sqlite3
import random
import html
import asyncio
from datetime import datetime, timedelta
from aiogram import Bot, Dispatcher, types, executor
from aiogram.types import (
    ParseMode, InlineKeyboardMarkup, InlineKeyboardButton,
    ReplyKeyboardMarkup, KeyboardButton
)
from dotenv import load_dotenv

load_dotenv()

# ----- Config (env) -----
BOT_TOKEN = os.getenv("BOT_TOKEN")
ADMIN_ID = os.getenv("ADMIN_ID")
if ADMIN_ID:
    try:
        ADMIN_ID = int(ADMIN_ID)
    except Exception:
        ADMIN_ID = None

DB_PATH = os.getenv("DB_PATH", "ecopulse.db")
MEDIA_DIR = os.getenv("MEDIA_DIR", "proofs")  # kept but not used for submissions
os.makedirs(MEDIA_DIR, exist_ok=True)

REMINDER_HOUR = int(os.getenv("REMINDER_HOUR", "9"))
REMINDER_MIN = int(os.getenv("REMINDER_MIN", "0"))

if not BOT_TOKEN:
    raise RuntimeError("Set BOT_TOKEN in .env")

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher(bot)

# safe escape helper
def escape_html(s):
    return html.escape("" if s is None else str(s), quote=True)

# --- Translations / UI texts ---
TRANSLATIONS = {
    "greeting": {
        "pl": "👋 Cześć! Jestem EcoPulse Bot — pomogę Ci wykonywać małe zadania ekologiczne i zdobywać punkty.",
        "en": "👋 Hi! I'm EcoPulse Bot — I help you do small eco-tasks and collect points.",
        "ru": "👋 Привет! Я EcoPulse Bot — помогу выполнять эко-задания и собирать очки."
    },
    "menu_tasks": {"pl": "📚 Zadania", "en": "📚 Tasks", "ru": "📚 Задания"},
    "menu_profile": {"pl": "🏆 Profil", "en": "🏆 Profile", "ru": "🏆 Профиль"},
    "menu_today": {"pl": "/today", "en": "/today", "ru": "/today"},
    "ask_instruction": {
        "pl": "Aby rozpocząć zadanie: <code>/do &lt;id&gt;</code>. Po wykonaniu — użyj /tasks, aby zobaczyć swoje postępy.",
        "en": "To start a task: <code>/do &lt;id&gt;</code>. After completion — use /tasks to see your progress.",
        "ru": "Чтобы начать задание: <code>/do &lt;id&gt;</code>. После выполнения — используйте /tasks, чтобы увидеть прогресс."
    },
    "no_tasks": {"pl": "Brak zadań.", "en": "No tasks available.", "ru": "Заданий пока нет."},
    "today_header": {
        "pl": "📅 Zadania na dziś — dzień {day}:",
        "en": "📅 Tasks for today — day {day}:",
        "ru": "📅 Задания на сегодня — день {day}:"
    },
    "task_line": {
        "pl": "<b>{id}. {title}</b> — {pts} pkt.\n<i>{desc}</i>",
        "en": "<b>{id}. {title}</b> — {pts} pts.\n<i>{desc}</i>",
        "ru": "<b>{id}. {title}</b> — {pts} очк.\n<i>{desc}</i>"
    },
    "start_ack": {
        "pl": "✅ Rozpocząłeś zadanie {id}: {title}. Powodzenia!",
        "en": "✅ You started task {id}: {title}. Good luck!",
        "ru": "✅ Вы начали задание {id}: {title}. Удачи!"
    },
    "task_not_found": {"pl": "Nie znaleziono zadania.", "en": "Task not found.", "ru": "Задание не найдено."},
    "lang_set": {"pl": "Ustawiono język: {lang}", "en": "Language set: {lang}", "ru": "Язык установлен: {lang}"},
    "reminder_title": {"pl": "🔔 Dzienne przypomnienie — zadania na dziś", "en": "🔔 Daily reminder — today's tasks", "ru": "🔔 Ежедневное напоминание — задания на сегодня"},
    "reminder_footer": {"pl": "\nPowodzenia! 🌱", "en": "\nGood luck! 🌱", "ru": "\nУдачи! 🌱"},
    "admin_panel": {"pl": "🔧 Panel administratora", "en": "🔧 Admin panel", "ru": "🔧 Меню админа"}
}
LANG_NAMES = {"pl": "Polski", "en": "English", "ru": "Русский"}

def t(key: str, locale: str = "pl", **kwargs):
    lang = locale if locale in ("pl","en","ru") else "pl"
    txt = TRANSLATIONS.get(key, {}).get(lang, "")
    if kwargs:
        try:
            return txt.format(**kwargs)
        except Exception:
            return txt
    return txt

# --- Database and migrations ---
def init_db():
    """
    Create DB with multilingual tasks schema. If an old tasks table exists,
    migrate its content (best-effort) into new multilingual schema (copy old text to all languages).
    """
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()

    # users table (lang default 'pl')
    cur.execute("""
        CREATE TABLE IF NOT EXISTS users (
            tg_id INTEGER PRIMARY KEY,
            username TEXT,
            fullname TEXT,
            points INTEGER DEFAULT 0,
            profile TEXT DEFAULT '',
            lang TEXT DEFAULT 'pl'
        );
    """)

    # If tasks table exists but is legacy (title, description), read and later migrate.
    cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='tasks'")
    exists = cur.fetchone()

    if not exists:
        # create new multilingual tasks table
        cur.execute("""
            CREATE TABLE tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title_pl TEXT, description_pl TEXT,
                title_en TEXT, description_en TEXT,
                title_ru TEXT, description_ru TEXT,
                points INTEGER
            );
        """)
        conn.commit()
        seed_tasks_multilingual(cur)
        conn.commit()
    else:
        # tasks table exists. Check columns.
        cur.execute("PRAGMA table_info(tasks)")
        cols = [r[1] for r in cur.fetchall()]
        # If multilingual columns already present -> nothing to do
        needed = {"title_pl","description_pl","title_en","description_en","title_ru","description_ru"}
        if needed.issubset(set(cols)):
            # already multilingual
            pass
        else:
            # Legacy table -> migrate to new schema
            # Read legacy rows if 'title' or 'description' exist
            legacy_cols = set(cols)
            if "title" in legacy_cols or "description" in legacy_cols:
                # create new table tasks_new
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS tasks_new (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        title_pl TEXT, description_pl TEXT,
                        title_en TEXT, description_en TEXT,
                        title_ru TEXT, description_ru TEXT,
                        points INTEGER
                    );
                """)
                conn.commit()
                # copy rows
                cur.execute("SELECT id, title, description, points FROM tasks")
                rows = cur.fetchall()
                for r in rows:
                    _, title, description, points = r
                    cur.execute("""
                        INSERT INTO tasks_new (title_pl,description_pl,title_en,description_en,title_ru,description_ru,points)
                        VALUES (?,?,?,?,?,?,?)
                    """, (title, description, title, description, title, description, points))
                conn.commit()
                # drop old table and rename
                cur.execute("ALTER TABLE tasks RENAME TO tasks_legacy_backup")
                cur.execute("ALTER TABLE tasks_new RENAME TO tasks")
                conn.commit()
            else:
                # unknown schema: replace with multilingual and seed defaults (safe)
                cur.execute("DROP TABLE IF EXISTS tasks")
                cur.execute("""
                    CREATE TABLE tasks (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        title_pl TEXT, description_pl TEXT,
                        title_en TEXT, description_en TEXT,
                        title_ru TEXT, description_ru TEXT,
                        points INTEGER
                    );
                """)
                conn.commit()
                seed_tasks_multilingual(cur)
                conn.commit()

    conn.close()

def seed_tasks_multilingual(cur):
    # Seed a modest set of tasks with translations (pl/en/ru). You can expand later.
    tasks = [
        # (title_pl, desc_pl, title_en, desc_en, title_ru, desc_ru, points)
        ("Zrezygnuj z plastikowej butelki na 1 dzień",
         "Pij z bidonu wielokrotnego użytku przez cały dzień.",
         "Skip a plastic bottle for 1 day",
         "Use a reusable bottle throughout the day instead of single-use plastic.",
         "Откажитесь от пластиковой бутылки на 1 день",
         "Пейте из многоразовой бутылки весь день вместо одноразовой пластиковой.",
         10),
        ("Segregacja odpadów",
         "Zrób zdjęcie poprawnie posegregowanego pojemnika.",
         "Waste sorting",
         "Take a photo of a correctly sorted waste bin.",
         "Сортировка отходов",
         "Сделайте фото правильно отсортированного контейнера для отходов.",
         15),
        ("Spacer zamiast autobusu",
         "Idź 30 minut spacerem zamiast jechać.",
         "Walk instead of bus",
         "Walk for 30 minutes instead of taking the bus.",
         "Прогулка вместо автобуса",
         "Пройдитесь 30 минут пешком вместо поездки на автобусе.",
         8),
        ("Wyłącz światło w pustym pokoju",
         "Wyłącz światło w nieużywanym pomieszczeniu przez 24h.",
         "Turn off lights in empty room",
         "Turn off the light in an unused room for 24 hours.",
         "Выключите свет в пустой комнате",
         "Выключите свет в неиспользуемой комнате на 24 часа.",
         3),
        ("Mniej mięsa",
         "Zjedz jedno roślinne danie dziś.",
         "Eat less meat",
         "Have one plant-based meal today.",
         "Меньше мяса",
         "Съешьте одно растительное блюдо сегодня.",
         5),
        ("Oszczędź wodę",
         "Weź prysznic krótszy niż 5 minut.",
         "Save water",
         "Take a shower shorter than 5 minutes.",
         "Экономия воды",
         "Примите душ короче 5 минут.",
         6)
    ]
    cur.executemany("""
        INSERT INTO tasks (title_pl,description_pl,title_en,description_en,title_ru,description_ru,points)
        VALUES (?,?,?,?,?,?,?)
    """, tasks)

def ensure_db_schema():
    # ensure users.lang exists
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    try:
        cur.execute("PRAGMA table_info(users)")
        cols = [r[1] for r in cur.fetchall()]
        if "lang" not in cols:
            try:
                cur.execute("ALTER TABLE users ADD COLUMN lang TEXT DEFAULT 'pl'")
                conn.commit()
            except Exception:
                pass
    except Exception as e:
        print("ensure_db_schema error:", e)
    finally:
        conn.close()

# --- Data helpers (language-aware) ---
def ensure_user_in_db(user: types.User, lang_default: str = "pl"):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    try:
        cur.execute("INSERT OR IGNORE INTO users (tg_id, username, fullname, lang) VALUES (?,?,?,?)",
                    (user.id, user.username or "", f"{user.first_name} {user.last_name or ''}".strip(), lang_default))
        conn.commit()
    finally:
        conn.close()

def set_user_lang(tg_id: int, lang: str):
    if lang not in ("pl","en","ru"):
        lang = "pl"
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    try:
        cur.execute("UPDATE users SET lang=? WHERE tg_id=?", (lang, tg_id))
        conn.commit()
    finally:
        conn.close()

def get_user_lang(tg_id: int) -> str:
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    try:
        cur.execute("SELECT lang FROM users WHERE tg_id=?", (tg_id,))
        row = cur.fetchone()
        return row[0] if row and row[0] in ("pl","en","ru") else "pl"
    finally:
        conn.close()

def get_all_users():
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT tg_id, lang FROM users")
    rows = cur.fetchall()
    conn.close()
    return rows

def get_all_tasks_for_lang(lang: str, order_by_id=True):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    col_title = f"title_{lang}"
    col_desc = f"description_{lang}"
    order = "ORDER BY id" if order_by_id else ""
    try:
        cur.execute(f"SELECT id, {col_title}, {col_desc}, points FROM tasks {order}")
        rows = cur.fetchall()
    except Exception:
        # fallback to pl if column missing
        cur.execute("SELECT id, title_pl, description_pl, points FROM tasks ORDER BY id")
        rows = cur.fetchall()
    finally:
        conn.close()
    return rows

def get_task_for_lang(task_id: int, lang: str):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    col_title = f"title_{lang}"
    col_desc = f"description_{lang}"
    try:
        cur.execute(f"SELECT id, {col_title}, {col_desc}, points FROM tasks WHERE id=?", (task_id,))
        row = cur.fetchone()
        if not row:
            # fallback
            cur.execute("SELECT id, title_pl, description_pl, points FROM tasks WHERE id=?", (task_id,))
            row = cur.fetchone()
    except Exception:
        cur.execute("SELECT id, title_pl, description_pl, points FROM tasks WHERE id=?", (task_id,))
        row = cur.fetchone()
    finally:
        conn.close()
    return row

def add_user_task(user_id, task_id):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS user_tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            task_id INTEGER,
            started_at TEXT,
            status TEXT DEFAULT 'started'
        );
    """)
    cur.execute("INSERT INTO user_tasks (user_id, task_id, started_at, status) VALUES (?,?,?,?)",
                (user_id, task_id, datetime.utcnow().isoformat(), "started"))
    conn.commit()
    utid = cur.lastrowid
    conn.close()
    return utid

def add_points(user_id, pts):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("UPDATE users SET points = points + ? WHERE tg_id = ?", (pts, user_id))
    conn.commit()
    conn.close()

# --- UI helpers ---
def user_keyboard(lang: str = "pl"):
    kb = ReplyKeyboardMarkup(resize_keyboard=True)
    kb.add(KeyboardButton(t("menu_tasks", lang)), KeyboardButton(t("menu_profile", lang)))
    kb.add(KeyboardButton(t("menu_today", lang)))
    kb.add(KeyboardButton("🌐 Language"))
    return kb

def admin_panel_kb(lang: str = "pl"):
    kb = InlineKeyboardMarkup(row_width=2)
    kb.add(
        InlineKeyboardButton("📣 Broadcast", callback_data="admin_broadcast"),
        InlineKeyboardButton("⏰ Send reminders now", callback_data="admin_send_now")
    )
    kb.add(
        InlineKeyboardButton("📊 Stats", callback_data="admin_stats")
    )
    return kb

# --- Handlers ---
@dp.message_handler(commands=["start", "help"])
async def cmd_start(message: types.Message):
    # default language 'pl' for new users
    ensure_user_in_db(message.from_user, lang_default="pl")
    lang = get_user_lang(message.from_user.id)
    await message.answer(t("greeting", lang), reply_markup=user_keyboard(lang), parse_mode=ParseMode.HTML)

@dp.message_handler(lambda m: m.text and m.text.strip() == "🌐 Language")
async def language_menu(message: types.Message):
    ensure_user_in_db(message.from_user)
    lang = get_user_lang(message.from_user.id)
    kb = InlineKeyboardMarkup(row_width=3)
    kb.add(
        InlineKeyboardButton("Polski 🇵🇱", callback_data="setlang:pl"),
        InlineKeyboardButton("English 🇬🇧", callback_data="setlang:en"),
        InlineKeyboardButton("Русский 🇷🇺", callback_data="setlang:ru")
    )
    await message.answer("Choose language / Wybierz język / Выберите язык:", reply_markup=kb)

@dp.callback_query_handler(lambda c: c.data and c.data.startswith("setlang:"))
async def cb_setlang(call: types.CallbackQuery):
    lang = call.data.split(":", 1)[1]
    set_user_lang(call.from_user.id, lang)
    await call.answer()
    await bot.send_message(call.from_user.id, t("lang_set", lang, lang=LANG_NAMES.get(lang, lang)), reply_markup=user_keyboard(lang))

@dp.message_handler(lambda m: m.text and (m.text.strip() == t("menu_tasks", get_user_lang(m.from_user.id)) or m.text.strip() == "/tasks"))
async def cmd_tasks(message: types.Message):
    ensure_user_in_db(message.from_user)
    lang = get_user_lang(message.from_user.id)
    rows = get_all_tasks_for_lang(lang)
    if not rows:
        await message.answer(t("no_tasks", lang), reply_markup=user_keyboard(lang))
        return
    lines = ["📚 " + ("Tasks:" if lang == "en" else "Zadania:" if lang == "pl" else "Задания:")]
    for r in rows:
        lines.append(f"{r[0]}. {escape_html(r[1])} — {r[3]}")
    await message.answer("\n".join(lines), reply_markup=user_keyboard(lang))

@dp.message_handler(lambda m: m.text and m.text.strip() == t("menu_profile", get_user_lang(m.from_user.id)))
async def profile(message: types.Message):
    ensure_user_in_db(message.from_user)
    lang = get_user_lang(message.from_user.id)
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT fullname, username, points FROM users WHERE tg_id=?", (message.from_user.id,))
    r = cur.fetchone()
    conn.close()
    if not r:
        await message.answer("User not found.", reply_markup=user_keyboard(lang))
        return
    fullname, username, points = r
    await message.answer(f"👤 <b>{escape_html(fullname)}</b> @{escape_html(username or '')}\n🏅 <b>{points}</b>", parse_mode=ParseMode.HTML, reply_markup=user_keyboard(lang))

@dp.message_handler(commands=["today"])
async def show_today_tasks(message: types.Message):
    ensure_user_in_db(message.from_user)
    lang = get_user_lang(message.from_user.id)
    day = datetime.utcnow().day
    tasks = get_tasks_for_day(day, count=6, lang=lang)
    if not tasks:
        await message.answer(t("no_tasks", lang), reply_markup=user_keyboard(lang))
        return
    lines = [t("today_header", lang, day=day)]
    for tsk in tasks:
        tid, title, desc, pts = tsk
        lines.append(t("task_line", lang, id=tid, title=escape_html(title), desc=escape_html(desc), pts=pts))
    lines.append(t("ask_instruction", lang))
    await message.answer("\n\n".join(lines), parse_mode=ParseMode.HTML, reply_markup=user_keyboard(lang))

def get_tasks_for_day(day_of_month: int, count: int = 6, lang: str = "pl"):
    # wrapper to keep name compatibility
    return get_tasks_for_day_impl(day_of_month, count, lang)

def get_tasks_for_day_impl(day_of_month: int, count: int = 6, lang: str = "pl"):
    if day_of_month < 1:
        day_of_month = 1
    all_tasks = get_all_tasks_for_lang(lang)
    if not all_tasks:
        return []
    tasks_list = list(all_tasks)
    rnd = random.Random(day_of_month)
    rnd.shuffle(tasks_list)
    selected = tasks_list[:min(count, len(tasks_list))]
    return selected

@dp.message_handler(commands=["do"])
async def cmd_do(message: types.Message):
    """
    /do <id> - starts a task and records it in user_tasks.
    Only accepts slash command form.
    """
    ensure_user_in_db(message.from_user)
    lang = get_user_lang(message.from_user.id)
    args = message.get_args().strip()
    task_id = None
    if args.isdigit():
        task_id = int(args)
    else:
        # try to find number in args (robust)
        import re
        found = re.search(r"(\d+)", args)
        if found:
            task_id = int(found.group(1))
    if not task_id:
        await message.answer(t("ask_instruction", lang), parse_mode=ParseMode.HTML, reply_markup=user_keyboard(lang))
        return
    row = get_task_for_lang(task_id, lang)
    if not row:
        await message.answer(t("task_not_found", lang), reply_markup=user_keyboard(lang))
        return
    tid, title, desc, pts = row
    add_user_task(message.from_user.id, tid)
    await message.answer(t("start_ack", lang, id=tid, title=escape_html(title)), parse_mode=ParseMode.HTML, reply_markup=user_keyboard(lang))

# Remove /calendar and photo submission handlers (they are intentionally omitted)

@dp.message_handler(commands=["admin"])
async def cmd_admin(message: types.Message):
    if not ADMIN_ID or message.from_user.id != ADMIN_ID:
        await message.answer("Access denied.")
        return
    lang = get_user_lang(message.from_user.id)
    await message.answer(t("admin_panel", lang), reply_markup=admin_panel_kb(lang))

@dp.callback_query_handler(lambda c: c.data and c.data.startswith("admin_"))
async def admin_actions(call: types.CallbackQuery):
    if not ADMIN_ID or call.from_user.id != ADMIN_ID:
        await call.answer("Access denied.", show_alert=True)
        return
    action = call.data.split("_", 1)[1]
    lang = get_user_lang(call.from_user.id)
    await call.answer()
    if action == "broadcast":
        await bot.send_message(call.from_user.id, "Send /broadcast <message> to broadcast to all users.")
        return
    elif action == "send_now":
        await bot.send_message(call.from_user.id, "Sending reminders now...")
        await send_reminders_once()
        await bot.send_message(call.from_user.id, "Done.")
        return
    elif action == "stats":
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM users")
        total = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM user_tasks")
        ut = cur.fetchone()[0] if cur.fetchone() else 0
        conn.close()
        await bot.send_message(call.from_user.id, f"Users: {total}\nUser tasks records: {ut}")
        return
    else:
        await bot.send_message(call.from_user.id, "Unknown admin action.")
        return

@dp.message_handler(commands=["broadcast"])
async def cmd_broadcast(message: types.Message):
    if not ADMIN_ID or message.from_user.id != ADMIN_ID:
        await message.answer("Access denied.")
        return
    text = message.get_args().strip()
    if not text:
        await message.answer("Usage: /broadcast <message>")
        return
    rows = get_all_users()
    sent = 0
    for uid, _ in rows:
        try:
            await bot.send_message(uid, f"📢 {text}")
            sent += 1
        except Exception:
            continue
    await message.answer(f"Sent to {sent} users.")

# Reminders
async def send_reminders_once():
    today = datetime.utcnow().day
    users = get_all_users()
    for uid, lang in users:
        try:
            tasks = get_tasks_for_day_impl(today, count=4, lang=lang)
            if not tasks:
                await bot.send_message(uid, t("no_tasks", lang), reply_markup=user_keyboard(lang))
                continue
            lines = [t("reminder_title", lang)]
            for tsk in tasks:
                tid, title, desc, pts = tsk
                lines.append(t("task_line", lang, id=tid, title=escape_html(title), desc=escape_html(desc), pts=pts))
            lines.append(t("reminder_footer", lang))
            await bot.send_message(uid, "\n\n".join(lines), parse_mode=ParseMode.HTML, reply_markup=user_keyboard(lang))
        except Exception as e:
            print("Reminder send error to", uid, e)
            continue

async def schedule_daily_reminders():
    while True:
        now = datetime.utcnow()
        target = datetime(year=now.year, month=now.month, day=now.day, hour=REMINDER_HOUR, minute=REMINDER_MIN)
        if target <= now:
            target += timedelta(days=1)
        wait = (target - now).total_seconds()
        print(f"Reminders: sleeping {int(wait)}s until next send at {target.isoformat()}Z")
        await asyncio.sleep(wait)
        print("Reminders: sending reminders now...")
        try:
            await send_reminders_once()
        except Exception as e:
            print("Error sending daily reminders:", e)

# Generic catch-all for non-command text: show helpful message
@dp.message_handler(content_types=types.ContentTypes.TEXT)
async def generic_text(message: types.Message):
    # simple helpful reply: instruct user to use slash commands
    lang = get_user_lang(message.from_user.id)
    await message.answer(t("ask_instruction", lang), reply_markup=user_keyboard(lang))

# Startup and migrations
async def on_startup(dp):
    try:
        init_db()
        ensure_db_schema()
    except Exception as e:
        print("DB init/migration error:", e)
    try:
        await bot.delete_webhook(drop_pending_updates=True)
        print("Webhook removed (drop_pending_updates=True)")
    except Exception as e:
        print("Could not delete webhook in on_startup:", e)
    try:
        loop = asyncio.get_event_loop()
        loop.create_task(schedule_daily_reminders())
        print("Reminder scheduler started")
    except Exception as e:
        print("Failed to start background tasks:", e)

if __name__ == "__main__":
    try:
        loop = asyncio.get_event_loop()
        loop.run_until_complete(bot.delete_webhook(drop_pending_updates=True))
        print("delete_webhook done (sync)")
    except Exception as e:
        print("delete_webhook failed (sync):", e)

    print("Bot starting...")
    executor.start_polling(dp, skip_updates=True, on_startup=on_startup)