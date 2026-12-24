"""
Personal Money, Loan & File Manager Telegram Bot
Libraries: python-telegram-bot (v21+/v22+ async) & sqlite3 (built-in)
Author: Custom Personal Assistant Bot

Setup:
  1. pip install -r requirements.txt
  2. Replace BOT_TOKEN and ADMIN_ID below with your real values.
  3. python bot.py
"""

from __future__ import annotations

import html
import logging
import os
import re
import secrets
import sqlite3
import string
import tempfile
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Iterator, Optional

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    Update,
)
from telegram.constants import ParseMode
from telegram.error import BadRequest, TelegramError
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    filters,
)

# ==============================================================================
# CONFIGURATION (Safe for GitHub + Render Environment Variables!)
# Set BOT_TOKEN in Render -> Environment Variables (never commit real tokens to GitHub).
# For local PC testing, you can also replace "YOUR_TOKEN" directly below.
# ==============================================================================
BOT_TOKEN = os.getenv("BOT_TOKEN", "YOUR_TOKEN").strip()
ADMIN_ID = int(os.getenv("ADMIN_ID", "123456789").strip() or "123456789")
ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "xyzort").strip().lstrip("@")
DB_PATH = os.getenv("DB_PATH", "personal_bot.db").strip() or "personal_bot.db"

# Currency symbol used in displays
CURRENCY = "৳"

# Pagination size
PAGE_SIZE = 6

# Default categories
INCOME_CATEGORIES = [
    "বেতন",
    "ব্যবসা",
    "ফ্রিল্যান্সিং",
    "উপহার",
    "অন্যান্য আয়",
]

EXPENSE_CATEGORIES = [
    "খাবার",
    "যাতায়াত",
    "বাসা ভাড়া",
    "বিল ও ইন্টারনেট",
    "কেনাকাটা",
    "চিকিৎসা",
    "শিক্ষা",
    "অন্যান্য ব্যয়",
]

# Reply keyboard button labels
BTN_MONEY = "💰 মানি ম্যানেজমেন্ট"
BTN_LOANS = "🤝 দেনা-পাওনা"
BTN_RECAP = "📊 মান্থলি রিক্যাপ"
BTN_FILES = "📁 ফাইল ও ফোল্ডার"
BTN_ADMIN = "🛡 অ্যাডমিন প্যানেল"
BTN_CANCEL = "❌ বাতিল"

MAIN_MENU_TEXTS = {BTN_MONEY, BTN_LOANS, BTN_RECAP, BTN_FILES, BTN_ADMIN}

# ==============================================================================
# LOGGING
# ==============================================================================
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger(__name__)

# ==============================================================================
# CONVERSATION STATES
# ==============================================================================
(
    # Access Key verification
    STATE_ACCESS_KEY_INPUT,
    # Add Transaction
    STATE_TX_AMOUNT,
    STATE_TX_CATEGORY,
    STATE_TX_DATE,
    STATE_TX_NOTE,
    # Edit Transaction
    STATE_TX_EDIT_VALUE,
    # Add Loan
    STATE_LOAN_PERSON,
    STATE_LOAN_AMOUNT,
    STATE_LOAN_DATE,
    STATE_LOAN_NOTE,
    # Edit Loan
    STATE_LOAN_EDIT_VALUE,
    # Folder & File
    STATE_FOLDER_CREATE,
    STATE_FOLDER_RENAME,
    STATE_FILE_UPLOAD,
    STATE_FILE_EDIT_CAPTION,
    # Admin set custom key
    STATE_ADMIN_SET_KEY,
) = range(16)

# ==============================================================================
# UTILITIES
# ==============================================================================
BENGALI_DIGIT_MAP = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")

MONTH_NAMES_BN = {
    1: "জানুয়ারি",
    2: "ফেব্রুয়ারি",
    3: "মার্চ",
    4: "এপ্রিল",
    5: "মে",
    6: "জুন",
    7: "জুলাই",
    8: "আগস্ট",
    9: "সেপ্টেম্বর",
    10: "অক্টোবর",
    11: "নভেম্বর",
    12: "ডিসেম্বর",
}


def normalize_digits(text: str) -> str:
    """Convert Bengali digits to ASCII digits and strip commas/spaces."""
    return text.translate(BENGALI_DIGIT_MAP).strip()


def esc(value: Any) -> str:
    """Escape any dynamic text safely for Telegram HTML parse mode."""
    return html.escape(str(value if value is not None else ""))


def fmt_money(amount: float) -> str:
    """Format number cleanly with currency symbol."""
    if abs(amount - round(amount)) < 1e-9:
        return f"{CURRENCY}{int(round(amount)):,}"
    return f"{CURRENCY}{amount:,.2f}"


def parse_amount(raw: str) -> Optional[float]:
    """Parse a strictly positive finite float from user input."""
    cleaned = normalize_digits(raw).replace(",", "").replace("৳", "").replace("tk", "").replace("TK", "").strip()
    try:
        value = float(cleaned)
    except ValueError:
        return None
    if value <= 0 or value > 1e12 or value != value:  # reject <=0, huge, NaN
        return None
    return round(value, 2)


def parse_date(raw: str) -> Optional[str]:
    """Parse YYYY-MM-DD date or shortcuts (today, yesterday, আজ, গতকাল)."""
    cleaned = normalize_digits(raw).lower().strip()
    if cleaned in {"today", "আজ", "aj", "ajke"}:
        return datetime.now().strftime("%Y-%m-%d")
    if cleaned in {"yesterday", "গতকাল", "gotokal"}:
        return (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
    # Support DD/MM/YYYY or DD-MM-YYYY or YYYY/MM/DD
    cleaned = cleaned.replace("/", "-")
    for fmt in ("%Y-%m-%d", "%d-%m-%Y"):
        try:
            dt = datetime.strptime(cleaned, fmt)
            return dt.strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def current_year_month() -> str:
    return datetime.now().strftime("%Y-%m")


def shift_year_month(ym: str, delta_months: int) -> str:
    year, month = map(int, ym.split("-"))
    total = year * 12 + (month - 1) + delta_months
    new_year = total // 12
    new_month = (total % 12) + 1
    return f"{new_year:04d}-{new_month:02d}"


def format_month_label(ym: str) -> str:
    try:
        year, month = map(int, ym.split("-"))
        return f"{MONTH_NAMES_BN.get(month, str(month))} {year}"
    except Exception:
        return ym


def generate_access_key(length: int = 10) -> str:
    """Generate a cryptographically strong, readable Access Key."""
    alphabet = string.ascii_uppercase + string.digits
    raw = "".join(secrets.choice(alphabet) for _ in range(length))
    return f"{raw[:5]}-{raw[5:]}"


def now_iso() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def short_text(text: str, max_len: int = 26) -> str:
    text = (text or "").replace("\n", " ").strip()
    if len(text) <= max_len:
        return text
    return text[: max_len - 1] + "…"


# ==============================================================================
# DATABASE LAYER (SQLite3 with WAL, Foreign Keys & Parameterized Queries)
# ==============================================================================
@contextmanager
def get_db() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(DB_PATH, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA journal_mode = WAL;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    """Create tables and seed initial Access Key if not present."""
    with get_db() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                full_name TEXT NOT NULL DEFAULT '',
                username TEXT NOT NULL DEFAULT '',
                access_granted INTEGER NOT NULL DEFAULT 0,
                key_version INTEGER NOT NULL DEFAULT 0,
                is_blocked INTEGER NOT NULL DEFAULT 0,
                granted_at TEXT,
                last_active TEXT
            );

            CREATE TABLE IF NOT EXISTS transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                tx_type TEXT NOT NULL CHECK(tx_type IN ('income', 'expense')),
                amount REAL NOT NULL CHECK(amount > 0),
                category TEXT NOT NULL,
                tx_date TEXT NOT NULL,
                note TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_tx_user_date
                ON transactions(user_id, tx_date);

            CREATE TABLE IF NOT EXISTS loans (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                loan_type TEXT NOT NULL CHECK(loan_type IN ('given', 'taken')),
                person_name TEXT NOT NULL,
                amount REAL NOT NULL CHECK(amount > 0),
                loan_date TEXT NOT NULL,
                note TEXT NOT NULL DEFAULT '',
                is_settled INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_loans_user_type
                ON loans(user_id, loan_type, is_settled);

            CREATE TABLE IF NOT EXISTS folders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(user_id, name)
            );

            CREATE TABLE IF NOT EXISTS files (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                folder_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                file_type TEXT NOT NULL,
                file_id TEXT NOT NULL DEFAULT '',
                file_unique_id TEXT NOT NULL DEFAULT '',
                file_name TEXT NOT NULL DEFAULT '',
                caption TEXT NOT NULL DEFAULT '',
                text_content TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                FOREIGN KEY (folder_id) REFERENCES folders(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_files_folder
                ON files(folder_id, user_id);
            """
        )

        # Ensure Access Key settings exist
        row = conn.execute("SELECT value FROM settings WHERE key = 'access_key'").fetchone()
        if not row:
            initial_key = generate_access_key()
            conn.execute(
                "INSERT INTO settings (key, value) VALUES ('access_key', ?)",
                (initial_key,),
            )
            conn.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES ('key_version', '1')"
            )
            conn.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES ('key_updated_at', ?)",
                (now_iso(),),
            )
            logger.info("Initial Access Key generated: %s", initial_key)

        # Ensure key_version exists
        kv = conn.execute("SELECT value FROM settings WHERE key = 'key_version'").fetchone()
        if not kv:
            conn.execute("INSERT INTO settings (key, value) VALUES ('key_version', '1')")


def get_access_key_info() -> dict[str, Any]:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT key, value FROM settings WHERE key IN ('access_key', 'key_version', 'key_updated_at')"
        ).fetchall()
    data = {r["key"]: r["value"] for r in rows}
    return {
        "access_key": data.get("access_key", ""),
        "key_version": int(data.get("key_version", "1")),
        "key_updated_at": data.get("key_updated_at", ""),
    }


def get_effective_admin_id() -> Optional[int]:
    """Return configured numeric ADMIN_ID, or the bound numeric ID for ADMIN_USERNAME."""
    if ADMIN_ID and ADMIN_ID != 123456789:
        return ADMIN_ID
    with get_db() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = 'bound_admin_id'").fetchone()
    if row and row["value"].isdigit():
        return int(row["value"])
    return None


def rotate_access_key(new_key: str) -> dict[str, Any]:
    """Set a new Access Key, bump key_version, and revoke all non-admin sessions."""
    new_key = new_key.strip()
    updated_at = now_iso()
    eff_admin = get_effective_admin_id() or -1
    with get_db() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = 'key_version'").fetchone()
        new_version = int(row["value"]) + 1 if row else 2
        conn.execute(
            "INSERT OR REPLACE INTO settings (key, value) VALUES ('access_key', ?)",
            (new_key,),
        )
        conn.execute(
            "INSERT OR REPLACE INTO settings (key, value) VALUES ('key_version', ?)",
            (str(new_version),),
        )
        conn.execute(
            "INSERT OR REPLACE INTO settings (key, value) VALUES ('key_updated_at', ?)",
            (updated_at,),
        )
        # Immediately revoke previous non-admin access so everyone must re-enter the new key
        conn.execute(
            "UPDATE users SET access_granted = 0 WHERE user_id != ?",
            (eff_admin,),
        )
    return {
        "access_key": new_key,
        "key_version": new_version,
        "key_updated_at": updated_at,
    }


def _matches_configured_admin_username(username: str) -> bool:
    target = ADMIN_USERNAME.strip().lstrip("@").lower()
    return bool(target) and username.strip().lstrip("@").lower() == target


def upsert_user_profile(user) -> None:
    if not user:
        return
    full_name = f"{user.first_name or ''} {user.last_name or ''}".strip() or "Unknown"
    username = user.username or ""
    ts = now_iso()
    key_version = get_access_key_info()["key_version"]

    # Bind numeric user_id the first time @ADMIN_USERNAME starts the bot (when ADMIN_ID is still placeholder)
    eff_admin = get_effective_admin_id()
    is_newly_bound = False
    if eff_admin is None and _matches_configured_admin_username(username):
        eff_admin = user.id
        is_newly_bound = True

    user_is_admin = eff_admin is not None and user.id == eff_admin

    with get_db() as conn:
        if is_newly_bound:
            conn.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES ('bound_admin_id', ?)",
                (str(user.id),),
            )
            logger.info("Bound Admin username @%s to numeric User ID %s", ADMIN_USERNAME.lstrip("@"), user.id)

        existing = conn.execute(
            "SELECT user_id FROM users WHERE user_id = ?", (user.id,)
        ).fetchone()
        if existing:
            if user_is_admin:
                conn.execute(
                    "UPDATE users SET full_name = ?, username = ?, access_granted = 1, key_version = ?, is_blocked = 0, last_active = ? WHERE user_id = ?",
                    (full_name, username, key_version, ts, user.id),
                )
            else:
                conn.execute(
                    "UPDATE users SET full_name = ?, username = ?, last_active = ? WHERE user_id = ?",
                    (full_name, username, ts, user.id),
                )
        else:
            conn.execute(
                """
                INSERT INTO users (user_id, full_name, username, access_granted, key_version, is_blocked, last_active)
                VALUES (?, ?, ?, ?, ?, 0, ?)
                """,
                (
                    user.id,
                    full_name,
                    username,
                    1 if user_is_admin else 0,
                    key_version if user_is_admin else 0,
                    ts,
                ),
            )


def is_admin(user_id: int) -> bool:
    eff_admin = get_effective_admin_id()
    return eff_admin is not None and user_id == eff_admin


def check_user_access(user_id: int) -> tuple[bool, str]:
    """
    Return (allowed, reason).
    reason is one of: 'ok', 'blocked', 'need_key', 'expired'
    """
    if is_admin(user_id):
        return True, "ok"

    key_info = get_access_key_info()
    with get_db() as conn:
        row = conn.execute(
            "SELECT access_granted, key_version, is_blocked FROM users WHERE user_id = ?",
            (user_id,),
        ).fetchone()

    if not row:
        return False, "need_key"
    if row["is_blocked"] == 1:
        return False, "blocked"
    if row["access_granted"] != 1:
        return False, "expired" if row["key_version"] > 0 else "need_key"
    if row["key_version"] != key_info["key_version"]:
        return False, "expired"
    return True, "ok"


def verify_and_grant_access(user, entered_key: str) -> tuple[bool, str]:
    """Verify submitted key with constant-time comparison and grant access."""
    upsert_user_profile(user)
    if is_admin(user.id):
        return True, "ok"

    with get_db() as conn:
        row = conn.execute(
            "SELECT is_blocked FROM users WHERE user_id = ?", (user.id,)
        ).fetchone()
    if row and row["is_blocked"] == 1:
        return False, "blocked"

    key_info = get_access_key_info()
    expected = key_info["access_key"]
    if not expected or not secrets.compare_digest(entered_key.strip(), expected):
        return False, "invalid"

    ts = now_iso()
    with get_db() as conn:
        conn.execute(
            """
            UPDATE users
            SET access_granted = 1, key_version = ?, granted_at = ?, last_active = ?
            WHERE user_id = ?
            """,
            (key_info["key_version"], ts, ts, user.id),
        )
    return True, "ok"


def create_db_backup_file() -> str:
    """Create a consistent SQLite backup file using the native backup API."""
    fd, tmp_path = tempfile.mkstemp(prefix="bot_backup_", suffix=".db")
    os.close(fd)
    src = sqlite3.connect(DB_PATH, timeout=30.0)
    dst = sqlite3.connect(tmp_path)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return tmp_path


# ==============================================================================
# UI KEYBOARDS & SAFE MESSAGE HELPERS
# ==============================================================================
def get_main_reply_keyboard(user_id: int) -> ReplyKeyboardMarkup:
    rows = [
        [KeyboardButton(BTN_MONEY), KeyboardButton(BTN_LOANS)],
        [KeyboardButton(BTN_RECAP), KeyboardButton(BTN_FILES)],
    ]
    if is_admin(user_id):
        rows.append([KeyboardButton(BTN_ADMIN)])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)


def get_cancel_reply_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup([[KeyboardButton(BTN_CANCEL)]], resize_keyboard=True)


def inline_cancel_row(text: str = "❌ বাতিল") -> list[InlineKeyboardButton]:
    return [InlineKeyboardButton(text, callback_data="conv:cancel")]


async def safe_edit(
    query,
    text: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
    parse_mode: str = ParseMode.HTML,
) -> None:
    """Edit message text safely, ignoring 'Message is not modified' errors."""
    try:
        await query.edit_message_text(
            text=text,
            reply_markup=reply_markup,
            parse_mode=parse_mode,
        )
    except BadRequest as exc:
        if "message is not modified" in str(exc).lower():
            return
        # If the original message was media (e.g. a file preview), send a fresh text message
        if "no text in the message to edit" in str(exc).lower() or "message can't be edited" in str(exc).lower():
            if query.message:
                await query.message.reply_text(
                    text=text,
                    reply_markup=reply_markup,
                    parse_mode=parse_mode,
                )
            return
        logger.warning("safe_edit BadRequest: %s", exc)
    except TelegramError as exc:
        logger.warning("safe_edit TelegramError: %s", exc)


async def send_or_edit(
    update: Update,
    text: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
    parse_mode: str = ParseMode.HTML,
) -> None:
    if update.callback_query:
        await safe_edit(update.callback_query, text, reply_markup, parse_mode)
    elif update.message:
        await update.message.reply_text(
            text=text, reply_markup=reply_markup, parse_mode=parse_mode
        )


async def deny_access_message(update: Update, reason: str) -> None:
    if reason == "blocked":
        text = "🚫 <b>আপনাকে এই বট থেকে ব্লক করা হয়েছে।</b>\nবিস্তারিত জানতে অ্যাডমিনের সাথে যোগাযোগ করুন।"
    elif reason == "expired":
        text = (
            "🔒 <b>আপনার আগের Access Key মেয়াদোত্তীর্ণ (Expired) হয়ে গেছে।</b>\n\n"
            "অ্যাডমিন নতুন Access Key সেট করায় আপনার আগের অ্যাক্সেস বাতিল করা হয়েছে।\n"
            "পুনরায় প্রবেশ করতে নিচে নতুন <b>Access Key</b> লিখুন অথবা /start দিন।"
        )
    else:
        text = (
            "🔐 <b>এই বটটি সুরক্ষিত।</b>\n\n"
            "প্রবেশ করতে অনুগ্রহ করে বৈধ <b>Access Key</b> লিখুন।\n"
            "Access Key না থাকলে অ্যাডমিনের সাথে যোগাযোগ করুন।"
        )

    if update.callback_query:
        try:
            await update.callback_query.answer("অ্যাক্সেস নেই! নতুন Access Key প্রয়োজন।", show_alert=True)
        except TelegramError:
            pass
        await safe_edit(update.callback_query, text)
    elif update.message:
        await update.message.reply_text(
            text,
            parse_mode=ParseMode.HTML,
            reply_markup=get_cancel_reply_keyboard(),
        )


async def ensure_authorized(update: Update) -> bool:
    """Middleware check used across all protected handlers."""
    user = update.effective_user
    if not user:
        return False
    upsert_user_profile(user)
    allowed, reason = check_user_access(user.id)
    if not allowed:
        await deny_access_message(update, reason)
        return False
    return True


def clear_flow_data(context: ContextTypes.DEFAULT_TYPE) -> None:
    for key in [
        "tx_flow",
        "tx_edit",
        "loan_flow",
        "loan_edit",
        "folder_flow",
        "file_flow",
        "file_edit",
    ]:
        context.user_data.pop(key, None)


# ==============================================================================
# START, ACCESS KEY FLOW & GLOBAL CANCEL
# ==============================================================================
def main_menu_inline_keyboard(user_id: int) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton("💰 মানি ম্যানেজমেন্ট", callback_data="menu:money"),
            InlineKeyboardButton("🤝 দেনা-পাওনা", callback_data="menu:loans"),
        ],
        [
            InlineKeyboardButton("📊 মান্থলি রিক্যাপ", callback_data=f"recap:show:{current_year_month()}"),
            InlineKeyboardButton("📁 ফাইল ও ফোল্ডার", callback_data="folders:list:0"),
        ],
    ]
    if is_admin(user_id):
        rows.append([InlineKeyboardButton("🛡 অ্যাডমিন প্যানেল", callback_data="admin:home")])
    return InlineKeyboardMarkup(rows)


async def show_main_menu(update: Update, context: ContextTypes.DEFAULT_TYPE, greeting: bool = False) -> int:
    user = update.effective_user
    if not user:
        return ConversationHandler.END

    role_line = "👑 আপনি <b>অ্যাডমিন</b> হিসেবে লগইন আছেন।" if is_admin(user.id) else "✅ আপনার অ্যাক্সেস সক্রিয় রয়েছে।"
    header = f"স্বাগতম, <b>{esc(user.first_name)}</b>!\n" if greeting else "🏠 <b>প্রধান মেনু</b>\n"
    text = (
        f"{header}"
        f"{role_line}\n\n"
        "নিচের যেকোনো বাটনে ক্লিক করে কাজ শুরু করুন:"
    )

    if update.message:
        await update.message.reply_text(
            text,
            parse_mode=ParseMode.HTML,
            reply_markup=get_main_reply_keyboard(user.id),
        )
    elif update.callback_query:
        await safe_edit(update.callback_query, text, main_menu_inline_keyboard(user.id))
    return ConversationHandler.END


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    clear_flow_data(context)
    user = update.effective_user
    if not user or not update.message:
        return ConversationHandler.END

    upsert_user_profile(user)
    allowed, reason = check_user_access(user.id)
    if allowed:
        await show_main_menu(update, context, greeting=True)
        return ConversationHandler.END

    await deny_access_message(update, reason)
    if reason == "blocked":
        return ConversationHandler.END
    return STATE_ACCESS_KEY_INPUT


async def handle_access_key_submission(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not update.message or not update.effective_user:
        return ConversationHandler.END

    user = update.effective_user
    entered = (update.message.text or "").strip()
    if entered == BTN_CANCEL:
        await update.message.reply_text("বাতিল করা হয়েছে। আবার চেষ্টা করতে /start দিন।")
        return ConversationHandler.END

    ok, status = verify_and_grant_access(user, entered)
    if ok:
        await update.message.reply_text(
            "✅ <b>Access Key সঠিক!</b> আপনাকে স্বাগতম।",
            parse_mode=ParseMode.HTML,
            reply_markup=get_main_reply_keyboard(user.id),
        )
        await show_main_menu(update, context, greeting=False)
        return ConversationHandler.END

    if status == "blocked":
        await update.message.reply_text(
            "🚫 আপনি এই বট থেকে ব্লক অবস্থায় আছেন।",
            parse_mode=ParseMode.HTML,
        )
        return ConversationHandler.END

    await update.message.reply_text(
        "❌ <b>ভুল Access Key!</b> দয়া করে সঠিক কি (Key) লিখুন অথবা /start দিয়ে আবার চেষ্টা করুন।",
        parse_mode=ParseMode.HTML,
        reply_markup=get_cancel_reply_keyboard(),
    )
    return STATE_ACCESS_KEY_INPUT


async def cancel_action(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Global fallback cancel for both text button and inline button."""
    clear_flow_data(context)
    user = update.effective_user
    if update.callback_query:
        try:
            await update.callback_query.answer("বাতিল করা হয়েছে।")
        except TelegramError:
            pass
        if user and check_user_access(user.id)[0]:
            await safe_edit(
                update.callback_query,
                "❌ অপারেশনটি বাতিল করা হয়েছে।",
                main_menu_inline_keyboard(user.id),
            )
        else:
            await safe_edit(update.callback_query, "❌ অপারেশনটি বাতিল করা হয়েছে।")
    elif update.message:
        if user and check_user_access(user.id)[0]:
            await update.message.reply_text(
                "❌ অপারেশনটি বাতিল করা হয়েছে।",
                reply_markup=get_main_reply_keyboard(user.id),
            )
        else:
            await update.message.reply_text("❌ অপারেশনটি বাতিল করা হয়েছে। আবার ঢুকতে /start দিন।")
    return ConversationHandler.END


async def cancel_standalone_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await cancel_action(update, context)


async def menu_home_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query:
        return
    await query.answer()
    if not await ensure_authorized(update):
        return
    await show_main_menu(update, context, greeting=False)


# ==============================================================================
# 1. MONEY MANAGEMENT (INCOME / EXPENSE)
# ==============================================================================
def money_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("➕ আয় যোগ করুন", callback_data="tx:add:income"),
                InlineKeyboardButton("➖ ব্যয় যোগ করুন", callback_data="tx:add:expense"),
            ],
            [
                InlineKeyboardButton("📋 সব লেনদেন", callback_data="tx:list:all:0"),
                InlineKeyboardButton("🟢 শুধু আয়", callback_data="tx:list:income:0"),
            ],
            [
                InlineKeyboardButton("🔴 শুধু ব্যয়", callback_data="tx:list:expense:0"),
                InlineKeyboardButton("📊 মান্থলি রিক্যাপ", callback_data=f"recap:show:{current_year_month()}"),
            ],
            [InlineKeyboardButton("🏠 প্রধান মেনু", callback_data="menu:home")],
        ]
    )


async def money_menu_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.callback_query:
        await update.callback_query.answer()
    if not await ensure_authorized(update):
        return

    user_id = update.effective_user.id
    ym = current_year_month()
    with get_db() as conn:
        totals = conn.execute(
            """
            SELECT
                COALESCE(SUM(CASE WHEN tx_type = 'income' THEN amount ELSE 0 END), 0) AS total_inc,
                COALESCE(SUM(CASE WHEN tx_type = 'expense' THEN amount ELSE 0 END), 0) AS total_exp,
                COALESCE(SUM(CASE WHEN tx_type = 'income' AND strftime('%Y-%m', tx_date) = ? THEN amount ELSE 0 END), 0) AS m_inc,
                COALESCE(SUM(CASE WHEN tx_type = 'expense' AND strftime('%Y-%m', tx_date) = ? THEN amount ELSE 0 END), 0) AS m_exp
            FROM transactions WHERE user_id = ?
            """,
            (ym, ym, user_id),
        ).fetchone()

    net_all = totals["total_inc"] - totals["total_exp"]
    net_m = totals["m_inc"] - totals["m_exp"]
    text = (
        "💰 <b>মানি ম্যানেজমেন্ট</b>\n\n"
        f"📅 <b>{esc(format_month_label(ym))}</b>\n"
        f"  • আয়: <b>{fmt_money(totals['m_inc'])}</b>\n"
        f"  • ব্যয়: <b>{fmt_money(totals['m_exp'])}</b>\n"
        f"  • চলতি মাসের ব্যালেন্স: <b>{fmt_money(net_m)}</b>\n\n"
        f"🏦 <b>সর্বমোট বর্তমান ব্যালেন্স: {fmt_money(net_all)}</b>\n"
        "নিচের বাটন থেকে কাজ নির্বাচন করুন:"
    )
    await send_or_edit(update, text, money_menu_keyboard())


async def tx_add_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if not query:
        return ConversationHandler.END
    await query.answer()
    if not await ensure_authorized(update):
        return ConversationHandler.END

    tx_type = query.data.split(":")[2]
    if tx_type not in ("income", "expense"):
        return ConversationHandler.END

    context.user_data["tx_flow"] = {"tx_type": tx_type}
    label = "আয় (Income)" if tx_type == "income" else "ব্যয় (Expense)"
    await query.message.reply_text(
        f"💰 নতুন <b>{label}</b> যোগ করুন\n\n"
        "ধাপ ১/৪: টাকার পরিমাণ লিখুন (যেমন: <code>500</code> বা <code>1250.50</code>):",
        parse_mode=ParseMode.HTML,
        reply_markup=get_cancel_reply_keyboard(),
    )
    return STATE_TX_AMOUNT


async def tx_amount_received(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await ensure_authorized(update):
        return ConversationHandler.END
    amount = parse_amount(update.message.text or "")
    if amount is None:
        await update.message.reply_text(
            "⚠️ সঠিক ধনাত্মক টাকার পরিমাণ লিখুন (যেমন: <code>500</code>):",
            parse_mode=ParseMode.HTML,
            reply_markup=get_cancel_reply_keyboard(),
        )
        return STATE_TX_AMOUNT

    flow = context.user_data.setdefault("tx_flow", {})
    flow["amount"] = amount
    cats = INCOME_CATEGORIES if flow.get("tx_type") == "income" else EXPENSE_CATEGORIES
    buttons = []
    for i in range(0, len(cats), 2):
        row = [InlineKeyboardButton(c, callback_data=f"txcat:{c}") for c in cats[i : i + 2]]
        buttons.append(row)
    buttons.append(inline_cancel_row())

    await update.message.reply_text(
        f"পরিমাণ: <b>{fmt_money(amount)}</b>\n\n"
        "ধাপ ২/৪: ক্যাটাগরি নির্বাচন করুন অথবা নিচে নিজের মতো টাইপ করে পাঠান:",
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(buttons),
    )
    return STATE_TX_CATEGORY


async def tx_category_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if not query:
        return ConversationHandler.END
    await query.answer()
    if not await ensure_authorized(update):
        return ConversationHandler.END
    category = query.data.split(":", 1)[1]
    context.user_data.setdefault("tx_flow", {})["category"] = category
    return await prompt_tx_date(update)


async def tx_category_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await ensure_authorized(update):
        return ConversationHandler.END
    category = (update.message.text or "").strip()
    if not category or len(category) > 60:
        await update.message.reply_text("⚠️ ১-৬০ অক্ষরের মধ্যে ক্যাটাগরির নাম লিখুন:")
        return STATE_TX_CATEGORY
    context.user_data.setdefault("tx_flow", {})["category"] = category
    return await prompt_tx_date(update)


async def prompt_tx_date(update: Update) -> int:
    today = datetime.now().strftime("%Y-%m-%d")
    yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(f"আজ ({today})", callback_data=f"txdate:{today}"),
                InlineKeyboardButton(f"গতকাল ({yesterday})", callback_data=f"txdate:{yesterday}"),
            ],
            inline_cancel_row(),
        ]
    )
    text = (
        "ধাপ ৩/৪: তারিখ নির্বাচন করুন অথবা <code>YYYY-MM-DD</code> ফরম্যাটে লিখুন "
        "(যেমন: <code>2025-05-15</code>):"
    )
    if update.callback_query:
        await safe_edit(update.callback_query, text, kb)
    else:
        await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
    return STATE_TX_DATE


async def tx_date_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if not query:
        return ConversationHandler.END
    await query.answer()
    if not await ensure_authorized(update):
        return ConversationHandler.END
    tx_date = query.data.split(":", 1)[1]
    context.user_data.setdefault("tx_flow", {})["tx_date"] = tx_date
    return await prompt_tx_note(update)


async def tx_date_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await ensure_authorized(update):
        return ConversationHandler.END
    parsed = parse_date(update.message.text or "")
    if not parsed:
        await update.message.reply_text(
            "⚠️ সঠিক তারিখ লিখুন (যেমন: <code>2025-05-15</code> বা <code>আজ</code> বা <code>গতকাল</code>):",
            parse_mode=ParseMode.HTML,
        )
        return STATE_TX_DATE
    context.user_data.setdefault("tx_flow", {})["tx_date"] = parsed
    return await prompt_tx_note(update)


async def prompt_tx_note(update: Update) -> int:
    kb = InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("⏭ নোট ছাড়াই সেভ করুন", callback_data="txnote:skip")],
            inline_cancel_row(),
        ]
    )
    text = "ধাপ ৪/৪: একটি ছোট নোট/বিবরণ লিখুন (ঐচ্ছিক):"
    if update.callback_query:
        await safe_edit(update.callback_query, text, kb)
    else:
        await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
    return STATE_TX_NOTE


async def save_transaction(update: Update, context: ContextTypes.DEFAULT_TYPE, note: str) -> int:
    user = update.effective_user
    flow = context.user_data.pop("tx_flow", None)
    if not user or not flow:
        await send_or_edit(update, "⚠️ সেশন শেষ হয়ে গেছে। আবার চেষ্টা করুন।", money_menu_keyboard())
        return ConversationHandler.END

    with get_db() as conn:
        cur = conn.execute(
            """
            INSERT INTO transactions (user_id, tx_type, amount, category, tx_date, note, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                user.id,
                flow["tx_type"],
                flow["amount"],
                flow["category"],
                flow["tx_date"],
                note.strip(),
                now_iso(),
            ),
        )
        tx_id = cur.lastrowid

    icon = "🟢 আয়" if flow["tx_type"] == "income" else "🔴 ব্যয়"
    summary = (
        f"✅ <b>লেনদেন সফলভাবে সেভ হয়েছে!</b>\n\n"
        f"ধরন: {icon}\n"
        f"পরিমাণ: <b>{fmt_money(flow['amount'])}</b>\n"
        f"ক্যাটাগরি: <b>{esc(flow['category'])}</b>\n"
        f"তারিখ: <b>{esc(flow['tx_date'])}</b>\n"
        f"নোট: {esc(note) if note.strip() else '—'}"
    )
    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("👁 বিস্তারিত/এডিট", callback_data=f"tx:view:{tx_id}"),
                InlineKeyboardButton("➕ আরও যোগ করুন", callback_data=f"tx:add:{flow['tx_type']}"),
            ],
            [InlineKeyboardButton("💰 মানি মেনু", callback_data="menu:money")],
        ]
    )
    if update.callback_query:
        await safe_edit(update.callback_query, summary, kb)
        await update.callback_query.message.reply_text(
            "প্রধান মেনু চালু আছে:",
            reply_markup=get_main_reply_keyboard(user.id),
        )
    elif update.message:
        await update.message.reply_text(
            summary,
            parse_mode=ParseMode.HTML,
            reply_markup=get_main_reply_keyboard(user.id),
        )
        await update.message.reply_text(
            "পরবর্তী কাজ নির্বাচন করুন:",
            reply_markup=kb,
        )
    return ConversationHandler.END


async def tx_note_skip(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if not query:
        return ConversationHandler.END
    await query.answer()
    if not await ensure_authorized(update):
        return ConversationHandler.END
    return await save_transaction(update, context, "")


async def tx_note_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await ensure_authorized(update):
        return ConversationHandler.END
    return await save_transaction(update, context, (update.message.text or "")[:300])


async def tx_list_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query:
        return
    await query.answer()
    if not await ensure_authorized(update):
        return

    parts = query.data.split(":")
    tx_filter = parts[2] if len(parts) > 2 else "all"
    page = max(0, int(parts[3])) if len(parts) > 3 else 0
    user_id = update.effective_user.id

    where = "user_id = ?"
    params: list[Any] = [user_id]
    if tx_filter in ("income", "expense"):
        where += " AND tx_type = ?"
        params.append(tx_filter)

    with get_db() as conn:
        total = conn.execute(f"SELECT COUNT(*) AS cnt FROM transactions WHERE {where}", params).fetchone()["cnt"]
        rows = conn.execute(
            f"""
            SELECT id, tx_type, amount, category, tx_date, note
            FROM transactions WHERE {where}
            ORDER BY tx_date DESC, id DESC
            LIMIT ? OFFSET ?
            """,
            (*params, PAGE_SIZE, page * PAGE_SIZE),
        ).fetchall()

    title_map = {"all": "সব লেনদেন", "income": "আয়ের তালিকা", "expense": "ব্যয়ের তালিকা"}
    if not rows:
        await safe_edit(
            query,
            f"📋 <b>{title_map.get(tx_filter, 'লেনদেন')}</b>\n\nএখনো কোনো এন্ট্রি পাওয়া যায়নি।",
            InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton("➕ আয় যোগ করুন", callback_data="tx:add:income"),
                        InlineKeyboardButton("➖ ব্যয় যোগ করুন", callback_data="tx:add:expense"),
                    ],
                    [InlineKeyboardButton("⬅️ ফিরে যান", callback_data="menu:money")],
                ]
            ),
        )
        return

    lines = [f"📋 <b>{title_map.get(tx_filter, 'লেনদেন')}</b> (মোট: {total}টি)\n"]
    buttons = []
    for r in rows:
        badge = "🟢" if r["tx_type"] == "income" else "🔴"
        lines.append(
            f"{badge} <b>{fmt_money(r['amount'])}</b> — {esc(r['category'])} ({esc(r['tx_date'])})"
        )
        btn_label = f"{badge} {fmt_money(r['amount'])} · {short_text(r['category'], 14)} · {r['tx_date'][5:]}"
        buttons.append([InlineKeyboardButton(btn_label, callback_data=f"tx:view:{r['id']}")])

    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton("◀️ আগের", callback_data=f"tx:list:{tx_filter}:{page - 1}"))
    if (page + 1) * PAGE_SIZE < total:
        nav.append(InlineKeyboardButton("পরের ▶️", callback_data=f"tx:list:{tx_filter}:{page + 1}"))
    if nav:
        buttons.append(nav)

    buttons.append(
        [
            InlineKeyboardButton("সব", callback_data="tx:list:all:0"),
            InlineKeyboardButton("আয়", callback_data="tx:list:income:0"),
            InlineKeyboardButton("ব্যয়", callback_data="tx:list:expense:0"),
        ]
    )
    buttons.append([InlineKeyboardButton("⬅️ মানি মেনু", callback_data="menu:money")])

    lines.append("\nযেকোনো এন্ট্রি এডিট বা ডিলিট করতে নিচের বাটনে ক্লিক করুন:")
    await safe_edit(query, "\n".join(lines), InlineKeyboardMarkup(buttons))


async def tx_view_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query:
        return
    await query.answer()
    if not await ensure_authorized(update):
        return

    tx_id = int(query.data.split(":")[2])
    user_id = update.effective_user.id
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM transactions WHERE id = ? AND user_id = ?", (tx_id, user_id)
        ).fetchone()
    if not row:
        await safe_edit(
            query,
            "⚠️ এই লেনদেনটি আর পাওয়া যায়নি।",
            InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ তালিকায় ফিরুন", callback_data="tx:list:all:0")]]),
        )
        return

    badge = "🟢 আয় (Income)" if row["tx_type"] == "income" else "🔴 ব্যয় (Expense)"
    text = (
        f"🧾 <b>লেনদেনের বিস্তারিত (#{row['id']})</b>\n\n"
        f"ধরন: {badge}\n"
        f"পরিমাণ: <b>{fmt_money(row['amount'])}</b>\n"
        f"ক্যাটাগরি: <b>{esc(row['category'])}</b>\n"
        f"তারিখ: <b>{esc(row['tx_date'])}</b>\n"
        f"নোট: {esc(row['note']) if row['note'] else '—'}\n"
        f"তৈরি হয়েছে: <i>{esc(row['created_at'])}</i>"
    )
    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("✏️ পরিমাণ", callback_data=f"tx:edit:{tx_id}:amount"),
                InlineKeyboardButton("✏️ ক্যাটাগরি", callback_data=f"tx:edit:{tx_id}:category"),
            ],
            [
                InlineKeyboardButton("✏️ তারিখ", callback_data=f"tx:edit:{tx_id}:date"),
                InlineKeyboardButton("✏️ নোট", callback_data=f"tx:edit:{tx_id}:note"),
            ],
            [
                InlineKeyboardButton("🗑 ডিলিট করুন", callback_data=f"tx:delask:{tx_id}"),
                InlineKeyboardButton("⬅️ তালিকা", callback_data="tx:list:all:0"),
            ],
        ]
    )
    await safe_edit(query, text, kb)


async def tx_delete_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query:
        return
    await query.answer()
    if not await ensure_authorized(update):
        return

    action = query.data.split(":")[1]
    tx_id = int(query.data.split(":")[2])
    user_id = update.effective_user.id

    if action == "delask":
        kb = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("✅ হ্যাঁ, ডিলিট করুন", callback_data=f"tx:delok:{tx_id}"),
                    InlineKeyboardButton("❌ না, রাখুন", callback_data=f"tx:view:{tx_id}"),
                ]
            ]
        )
        await safe_edit(query, f"🗑 আপনি কি নিশ্চিত যে লেনদেন <b>#{tx_id}</b> স্থায়ীভাবে ডিলিট করবেন?", kb)
    elif action == "delok":
        with get_db() as conn:
            conn.execute("DELETE FROM transactions WHERE id = ? AND user_id = ?", (tx_id, user_id))
        await safe_edit(
            query,
            "✅ লেনদেনটি ডিলিট করা হয়েছে।",
            InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ তালিকায় ফিরুন", callback_data="tx:list:all:0")]]),
        )


async def tx_edit_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if not query:
        return ConversationHandler.END
    await query.answer()
    if not await ensure_authorized(update):
        return ConversationHandler.END

    _, _, tx_id_str, field = query.data.split(":")
    tx_id = int(tx_id_str)
    prompts = {
        "amount": "নতুন টাকার পরিমাণ লিখুন (যেমন: <code>750</code>):",
        "category": "নতুন ক্যাটাগরির নাম লিখুন:",
        "date": "নতুন তারিখ লিখুন (<code>YYYY-MM-DD</code> বা <code>আজ</code>):",
        "note": "নতুন নোট লিখুন (ফাঁকা রাখতে চাইলে <code>-</code> লিখুন):",
    }
    if field not in prompts:
        return ConversationHandler.END

    context.user_data["tx_edit"] = {"tx_id": tx_id, "field": field}
    await query.message.reply_text(
        f"✏️ লেনদেন <b>#{tx_id}</b> এডিট\n{prompts[field]}",
        parse_mode=ParseMode.HTML,
        reply_markup=get_cancel_reply_keyboard(),
    )
    return STATE_TX_EDIT_VALUE


async def tx_edit_receive(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await ensure_authorized(update):
        return ConversationHandler.END
    edit = context.user_data.get("tx_edit")
    if not edit:
        return ConversationHandler.END

    raw = (update.message.text or "").strip()
    tx_id = edit["tx_id"]
    field = edit["field"]
    user_id = update.effective_user.id

    col_map = {
        "amount": "amount",
        "category": "category",
        "date": "tx_date",
        "note": "note",
    }
    value: Any = raw
    if field == "amount":
        parsed = parse_amount(raw)
        if parsed is None:
            await update.message.reply_text("⚠️ সঠিক ধনাত্মক সংখ্যা লিখুন:")
            return STATE_TX_EDIT_VALUE
        value = parsed
    elif field == "date":
        parsed_d = parse_date(raw)
        if not parsed_d:
            await update.message.reply_text("⚠️ সঠিক তারিখ লিখুন (YYYY-MM-DD):")
            return STATE_TX_EDIT_VALUE
        value = parsed_d
    elif field == "category":
        if not raw or len(raw) > 60:
            await update.message.reply_text("⚠️ ১-৬০ অক্ষরের মধ্যে ক্যাটাগরি লিখুন:")
            return STATE_TX_EDIT_VALUE
    elif field == "note":
        value = "" if raw == "-" else raw[:300]

    column = col_map[field]
    with get_db() as conn:
        conn.execute(
            f"UPDATE transactions SET {column} = ? WHERE id = ? AND user_id = ?",
            (value, tx_id, user_id),
        )

    context.user_data.pop("tx_edit", None)
    await update.message.reply_text(
        "✅ লেনদেনটি সফলভাবে আপডেট হয়েছে!",
        reply_markup=get_main_reply_keyboard(user_id),
    )
    await update.message.reply_text(
        "বিস্তারিত দেখতে ক্লিক করুন:",
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("👁 আপডেটেড এন্ট্রি দেখুন", callback_data=f"tx:view:{tx_id}")]]
        ),
    )
    return ConversationHandler.END


# ==============================================================================
# 2. LOAN MANAGEMENT (GIVEN / TAKEN & PERSON SUMMARY)
# ==============================================================================
def loan_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("📤 ধার দিলাম (পাওনা)", callback_data="loan:add:given"),
                InlineKeyboardButton("📥 ধার নিলাম (দেনা)", callback_data="loan:add:taken"),
            ],
            [
                InlineKeyboardButton("👥 ব্যক্তিভিত্তিক হিসাব", callback_data="loan:summary"),
                InlineKeyboardButton("📋 সব রেকর্ড", callback_data="loan:list:all:0"),
            ],
            [
                InlineKeyboardButton("🟢 পাওনা তালিকা", callback_data="loan:list:given:0"),
                InlineKeyboardButton("🔴 দেনা তালিকা", callback_data="loan:list:taken:0"),
            ],
            [InlineKeyboardButton("🏠 প্রধান মেনু", callback_data="menu:home")],
        ]
    )


async def loan_menu_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.callback_query:
        await update.callback_query.answer()
    if not await ensure_authorized(update):
        return

    user_id = update.effective_user.id
    with get_db() as conn:
        totals = conn.execute(
            """
            SELECT
                COALESCE(SUM(CASE WHEN loan_type = 'given' AND is_settled = 0 THEN amount ELSE 0 END), 0) AS open_given,
                COALESCE(SUM(CASE WHEN loan_type = 'taken' AND is_settled = 0 THEN amount ELSE 0 END), 0) AS open_taken
            FROM loans WHERE user_id = ?
            """,
            (user_id,),
        ).fetchone()

    net = totals["open_given"] - totals["open_taken"]
    net_label = "আপনার নিট পাওনা" if net >= 0 else "আপনার নিট দেনা"
    text = (
        "🤝 <b>দেনা-পাওনা (Loan Management)</b>\n\n"
        f"📤 মোট পাওনা (বাকি): <b>{fmt_money(totals['open_given'])}</b>\n"
        f"📥 মোট দেনা (বাকি): <b>{fmt_money(totals['open_taken'])}</b>\n"
        f"⚖️ {net_label}: <b>{fmt_money(abs(net))}</b>\n\n"
        "নিচের বাটন থেকে কাজ নির্বাচন করুন:"
    )
    await send_or_edit(update, text, loan_menu_keyboard())


async def loan_add_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if not query:
        return ConversationHandler.END
    await query.answer()
    if not await ensure_authorized(update):
        return ConversationHandler.END

    loan_type = query.data.split(":")[2]
    if loan_type not in ("given", "taken"):
        return ConversationHandler.END

    context.user_data["loan_flow"] = {"loan_type": loan_type}
    label = "ধার দিলাম (পাওনা / Given)" if loan_type == "given" else "ধার নিলাম (দেনা / Taken)"
    await query.message.reply_text(
        f"🤝 নতুন <b>{label}</b> রেকর্ড\n\n"
        "ধাপ ১/৪: ব্যক্তির নাম লিখুন:",
        parse_mode=ParseMode.HTML,
        reply_markup=get_cancel_reply_keyboard(),
    )
    return STATE_LOAN_PERSON


async def loan_person_received(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await ensure_authorized(update):
        return ConversationHandler.END
    person = (update.message.text or "").strip()
    if not person or len(person) > 80:
        await update.message.reply_text("⚠️ ১-৮০ অক্ষরের মধ্যে ব্যক্তির নাম লিখুন:")
        return STATE_LOAN_PERSON
    context.user_data.setdefault("loan_flow", {})["person_name"] = person
    await update.message.reply_text(
        f"ব্যক্তি: <b>{esc(person)}</b>\n\n"
        "ধাপ ২/৪: টাকার পরিমাণ লিখুন:",
        parse_mode=ParseMode.HTML,
        reply_markup=get_cancel_reply_keyboard(),
    )
    return STATE_LOAN_AMOUNT


async def loan_amount_received(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await ensure_authorized(update):
        return ConversationHandler.END
    amount = parse_amount(update.message.text or "")
    if amount is None:
        await update.message.reply_text("⚠️ সঠিক ধনাত্মক টাকার পরিমাণ লিখুন:")
        return STATE_LOAN_AMOUNT
    context.user_data.setdefault("loan_flow", {})["amount"] = amount

    today = datetime.now().strftime("%Y-%m-%d")
    yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(f"আজ ({today})", callback_data=f"loandate:{today}"),
                InlineKeyboardButton(f"গতকাল ({yesterday})", callback_data=f"loandate:{yesterday}"),
            ],
            inline_cancel_row(),
        ]
    )
    await update.message.reply_text(
        f"পরিমাণ: <b>{fmt_money(amount)}</b>\n\n"
        "ধাপ ৩/৪: তারিখ নির্বাচন করুন অথবা <code>YYYY-MM-DD</code> লিখুন:",
        parse_mode=ParseMode.HTML,
        reply_markup=kb,
    )
    return STATE_LOAN_DATE


async def loan_date_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if not query:
        return ConversationHandler.END
    await query.answer()
    if not await ensure_authorized(update):
        return ConversationHandler.END
    context.user_data.setdefault("loan_flow", {})["loan_date"] = query.data.split(":", 1)[1]
    return await prompt_loan_note(update)


async def loan_date_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await ensure_authorized(update):
        return ConversationHandler.END
    parsed = parse_date(update.message.text or "")
    if not parsed:
        await update.message.reply_text("⚠️ সঠিক তারিখ লিখুন (যেমন: <code>2025-05-15</code>):", parse_mode=ParseMode.HTML)
        return STATE_LOAN_DATE
    context.user_data.setdefault("loan_flow", {})["loan_date"] = parsed
    return await prompt_loan_note(update)


async def prompt_loan_note(update: Update) -> int:
    kb = InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("⏭ নোট ছাড়াই সেভ করুন", callback_data="loannote:skip")],
            inline_cancel_row(),
        ]
    )
    text = "ধাপ ৪/৪: একটি নোট লিখুন (ঐচ্ছিক):"
    if update.callback_query:
        await safe_edit(update.callback_query, text, kb)
    else:
        await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
    return STATE_LOAN_NOTE


async def save_loan(update: Update, context: ContextTypes.DEFAULT_TYPE, note: str) -> int:
    user = update.effective_user
    flow = context.user_data.pop("loan_flow", None)
    if not user or not flow:
        await send_or_edit(update, "⚠️ সেশন শেষ হয়ে গেছে।", loan_menu_keyboard())
        return ConversationHandler.END

    with get_db() as conn:
        cur = conn.execute(
            """
            INSERT INTO loans (user_id, loan_type, person_name, amount, loan_date, note, is_settled, created_at)
            VALUES (?, ?, ?, ?, ?, ?, 0, ?)
            """,
            (
                user.id,
                flow["loan_type"],
                flow["person_name"],
                flow["amount"],
                flow["loan_date"],
                note.strip(),
                now_iso(),
            ),
        )
        loan_id = cur.lastrowid

    icon = "📤 পাওনা (Given)" if flow["loan_type"] == "given" else "📥 দেনা (Taken)"
    summary = (
        f"✅ <b>রেকর্ড সফলভাবে সেভ হয়েছে!</b>\n\n"
        f"ধরন: {icon}\n"
        f"ব্যক্তি: <b>{esc(flow['person_name'])}</b>\n"
        f"পরিমাণ: <b>{fmt_money(flow['amount'])}</b>\n"
        f"তারিখ: <b>{esc(flow['loan_date'])}</b>\n"
        f"নোট: {esc(note) if note.strip() else '—'}"
    )
    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("👁 বিস্তারিত/এডিট", callback_data=f"loan:view:{loan_id}"),
                InlineKeyboardButton("👥 ব্যক্তিভিত্তিক হিসাব", callback_data="loan:summary"),
            ],
            [InlineKeyboardButton("🤝 দেনা-পাওনা মেনু", callback_data="menu:loans")],
        ]
    )
    if update.callback_query:
        await safe_edit(update.callback_query, summary, kb)
        await update.callback_query.message.reply_text("প্রধান মেনু:", reply_markup=get_main_reply_keyboard(user.id))
    elif update.message:
        await update.message.reply_text(summary, parse_mode=ParseMode.HTML, reply_markup=get_main_reply_keyboard(user.id))
        await update.message.reply_text("পরবর্তী কাজ:", reply_markup=kb)
    return ConversationHandler.END


async def loan_note_skip(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if not query:
        return ConversationHandler.END
    await query.answer()
    if not await ensure_authorized(update):
        return ConversationHandler.END
    return await save_loan(update, context, "")


async def loan_note_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await ensure_authorized(update):
        return ConversationHandler.END
    return await save_loan(update, context, (update.message.text or "")[:300])


async def loan_summary_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query:
        return
    await query.answer()
    if not await ensure_authorized(update):
        return

    user_id = update.effective_user.id
    with get_db() as conn:
        given_rows = conn.execute(
            """
            SELECT MIN(TRIM(person_name)) AS person_name, SUM(amount) AS total
            FROM loans
            WHERE user_id = ? AND loan_type = 'given' AND is_settled = 0
            GROUP BY LOWER(TRIM(person_name))
            ORDER BY total DESC
            """,
            (user_id,),
        ).fetchall()
        taken_rows = conn.execute(
            """
            SELECT MIN(TRIM(person_name)) AS person_name, SUM(amount) AS total
            FROM loans
            WHERE user_id = ? AND loan_type = 'taken' AND is_settled = 0
            GROUP BY LOWER(TRIM(person_name))
            ORDER BY total DESC
            """,
            (user_id,),
        ).fetchall()

    total_given = sum(r["total"] for r in given_rows)
    total_taken = sum(r["total"] for r in taken_rows)

    lines = ["👥 <b>ব্যক্তিভিত্তিক দেনা-পাওনার সারসংক্ষেপ</b>\n"]
    lines.append(f"📤 <b>যাদের কাছে টাকা পাবো (পাওনা) — মোট {fmt_money(total_given)}:</b>")
    if given_rows:
        for r in given_rows:
            lines.append(f"  • {esc(r['person_name'])}: <b>{fmt_money(r['total'])}</b>")
    else:
        lines.append("  • কোনো বাকি পাওনা নেই")

    lines.append(f"\n📥 <b>যারা আমার কাছে টাকা পাবে (দেনা) — মোট {fmt_money(total_taken)}:</b>")
    if taken_rows:
        for r in taken_rows:
            lines.append(f"  • {esc(r['person_name'])}: <b>{fmt_money(r['total'])}</b>")
    else:
        lines.append("  • কোনো বাকি দেনা নেই")

    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("🟢 পাওনা তালিকা", callback_data="loan:list:given:0"),
                InlineKeyboardButton("🔴 দেনা তালিকা", callback_data="loan:list:taken:0"),
            ],
            [InlineKeyboardButton("⬅️ দেনা-পাওনা মেনু", callback_data="menu:loans")],
        ]
    )
    await safe_edit(query, "\n".join(lines), kb)


async def loan_list_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query:
        return
    await query.answer()
    if not await ensure_authorized(update):
        return

    parts = query.data.split(":")
    l_filter = parts[2] if len(parts) > 2 else "all"
    page = max(0, int(parts[3])) if len(parts) > 3 else 0
    user_id = update.effective_user.id

    where = "user_id = ?"
    params: list[Any] = [user_id]
    if l_filter in ("given", "taken"):
        where += " AND loan_type = ?"
        params.append(l_filter)

    with get_db() as conn:
        total = conn.execute(f"SELECT COUNT(*) AS cnt FROM loans WHERE {where}", params).fetchone()["cnt"]
        rows = conn.execute(
            f"""
            SELECT * FROM loans WHERE {where}
            ORDER BY is_settled ASC, loan_date DESC, id DESC
            LIMIT ? OFFSET ?
            """,
            (*params, PAGE_SIZE, page * PAGE_SIZE),
        ).fetchall()

    titles = {"all": "সব দেনা-পাওনা", "given": "পাওনা তালিকা (Given)", "taken": "দেনা তালিকা (Taken)"}
    if not rows:
        await safe_edit(
            query,
            f"📋 <b>{titles.get(l_filter, 'রেকর্ড')}</b>\n\nকোনো রেকর্ড পাওয়া যায়নি।",
            InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ ফিরে যান", callback_data="menu:loans")]]),
        )
        return

    lines = [f"📋 <b>{titles.get(l_filter, 'রেকর্ড')}</b> (মোট: {total}টি)\n"]
    buttons = []
    for r in rows:
        t_icon = "📤" if r["loan_type"] == "given" else "📥"
        s_tag = " ✅(পরিশোধিত)" if r["is_settled"] else ""
        lines.append(f"{t_icon} <b>{esc(r['person_name'])}</b> — {fmt_money(r['amount'])}{s_tag}")
        btn = f"{t_icon} {short_text(r['person_name'], 13)} · {fmt_money(r['amount'])}{' ✓' if r['is_settled'] else ''}"
        buttons.append([InlineKeyboardButton(btn, callback_data=f"loan:view:{r['id']}")])

    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton("◀️ আগের", callback_data=f"loan:list:{l_filter}:{page - 1}"))
    if (page + 1) * PAGE_SIZE < total:
        nav.append(InlineKeyboardButton("পরের ▶️", callback_data=f"loan:list:{l_filter}:{page + 1}"))
    if nav:
        buttons.append(nav)

    buttons.append(
        [
            InlineKeyboardButton("সব", callback_data="loan:list:all:0"),
            InlineKeyboardButton("পাওনা", callback_data="loan:list:given:0"),
            InlineKeyboardButton("দেনা", callback_data="loan:list:taken:0"),
        ]
    )
    buttons.append([InlineKeyboardButton("⬅️ দেনা-পাওনা মেনু", callback_data="menu:loans")])
    await safe_edit(query, "\n".join(lines), InlineKeyboardMarkup(buttons))


async def render_loan_view(query, user_id: int, loan_id: int) -> None:
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM loans WHERE id = ? AND user_id = ?", (loan_id, user_id)
        ).fetchone()
    if not row:
        await safe_edit(
            query,
            "⚠️ রেকর্ডটি পাওয়া যায়নি।",
            InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ তালিকা", callback_data="loan:list:all:0")]]),
        )
        return

    t_label = "📤 পাওনা (ধার দেওয়া)" if row["loan_type"] == "given" else "📥 দেনা (ধার নেওয়া)"
    s_label = "✅ পরিশোধিত (Settled)" if row["is_settled"] else "⏳ বাকি আছে (Open)"
    toggle_btn = "↩️ বাকি হিসেবে দেখান" if row["is_settled"] else "✅ পরিশোধিত করুন"

    text = (
        f"🤝 <b>দেনা-পাওনার বিস্তারিত (#{row['id']})</b>\n\n"
        f"ধরন: {t_label}\n"
        f"ব্যক্তি: <b>{esc(row['person_name'])}</b>\n"
        f"পরিমাণ: <b>{fmt_money(row['amount'])}</b>\n"
        f"তারিখ: <b>{esc(row['loan_date'])}</b>\n"
        f"অবস্থা: <b>{s_label}</b>\n"
        f"নোট: {esc(row['note']) if row['note'] else '—'}"
    )
    kb = InlineKeyboardMarkup(
        [
            [InlineKeyboardButton(toggle_btn, callback_data=f"loan:toggle:{loan_id}")],
            [
                InlineKeyboardButton("✏️ নাম", callback_data=f"loan:edit:{loan_id}:person"),
                InlineKeyboardButton("✏️ পরিমাণ", callback_data=f"loan:edit:{loan_id}:amount"),
            ],
            [
                InlineKeyboardButton("✏️ তারিখ", callback_data=f"loan:edit:{loan_id}:date"),
                InlineKeyboardButton("✏️ নোট", callback_data=f"loan:edit:{loan_id}:note"),
            ],
            [
                InlineKeyboardButton("🗑 ডিলিট করুন", callback_data=f"loan:delask:{loan_id}"),
                InlineKeyboardButton("⬅️ তালিকা", callback_data="loan:list:all:0"),
            ],
        ]
    )
    await safe_edit(query, text, kb)


async def loan_view_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query:
        return
    await query.answer()
    if not await ensure_authorized(update):
        return

    loan_id = int(query.data.split(":")[2])
    await render_loan_view(query, update.effective_user.id, loan_id)


async def loan_toggle_settled(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query:
        return
    await query.answer("স্ট্যাটাস পরিবর্তন হয়েছে।")
    if not await ensure_authorized(update):
        return
    loan_id = int(query.data.split(":")[2])
    user_id = update.effective_user.id
    with get_db() as conn:
        conn.execute(
            "UPDATE loans SET is_settled = CASE WHEN is_settled = 1 THEN 0 ELSE 1 END WHERE id = ? AND user_id = ?",
            (loan_id, user_id),
        )
    await render_loan_view(query, user_id, loan_id)


async def loan_delete_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query:
        return
    await query.answer()
    if not await ensure_authorized(update):
        return
    action = query.data.split(":")[1]
    loan_id = int(query.data.split(":")[2])
    user_id = update.effective_user.id

    if action == "delask":
        await safe_edit(
            query,
            f"🗑 আপনি কি নিশ্চিত যে রেকর্ড <b>#{loan_id}</b> ডিলিট করবেন?",
            InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton("✅ হ্যাঁ, ডিলিট", callback_data=f"loan:delok:{loan_id}"),
                        InlineKeyboardButton("❌ না, রাখুন", callback_data=f"loan:view:{loan_id}"),
                    ]
                ]
            ),
        )
    elif action == "delok":
        with get_db() as conn:
            conn.execute("DELETE FROM loans WHERE id = ? AND user_id = ?", (loan_id, user_id))
        await safe_edit(
            query,
            "✅ রেকর্ডটি ডিলিট করা হয়েছে।",
            InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ তালিকায় ফিরুন", callback_data="loan:list:all:0")]]),
        )


async def loan_edit_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if not query:
        return ConversationHandler.END
    await query.answer()
    if not await ensure_authorized(update):
        return ConversationHandler.END
    _, _, loan_id_str, field = query.data.split(":")
    prompts = {
        "person": "ব্যক্তির নতুন নাম লিখুন:",
        "amount": "নতুন টাকার পরিমাণ লিখুন:",
        "date": "নতুন তারিখ লিখুন (<code>YYYY-MM-DD</code> বা <code>আজ</code>):",
        "note": "নতুন নোট লিখুন (মুছে ফেলতে <code>-</code> লিখুন):",
    }
    if field not in prompts:
        return ConversationHandler.END
    context.user_data["loan_edit"] = {"loan_id": int(loan_id_str), "field": field}
    await query.message.reply_text(
        f"✏️ রেকর্ড <b>#{loan_id_str}</b> এডিট\n{prompts[field]}",
        parse_mode=ParseMode.HTML,
        reply_markup=get_cancel_reply_keyboard(),
    )
    return STATE_LOAN_EDIT_VALUE


async def loan_edit_receive(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await ensure_authorized(update):
        return ConversationHandler.END
    edit = context.user_data.get("loan_edit")
    if not edit:
        return ConversationHandler.END

    raw = (update.message.text or "").strip()
    loan_id = edit["loan_id"]
    field = edit["field"]
    user_id = update.effective_user.id

    col_map = {"person": "person_name", "amount": "amount", "date": "loan_date", "note": "note"}
    value: Any = raw
    if field == "amount":
        parsed = parse_amount(raw)
        if parsed is None:
            await update.message.reply_text("⚠️ সঠিক ধনাত্মক সংখ্যা লিখুন:")
            return STATE_LOAN_EDIT_VALUE
        value = parsed
    elif field == "date":
        parsed_d = parse_date(raw)
        if not parsed_d:
            await update.message.reply_text("⚠️ সঠিক তারিখ লিখুন (YYYY-MM-DD):")
            return STATE_LOAN_EDIT_VALUE
        value = parsed_d
    elif field == "person":
        if not raw or len(raw) > 80:
            await update.message.reply_text("⚠️ ১-৮০ অক্ষরের মধ্যে নাম লিখুন:")
            return STATE_LOAN_EDIT_VALUE
    elif field == "note":
        value = "" if raw == "-" else raw[:300]

    with get_db() as conn:
        conn.execute(
            f"UPDATE loans SET {col_map[field]} = ? WHERE id = ? AND user_id = ?",
            (value, loan_id, user_id),
        )
    context.user_data.pop("loan_edit", None)
    await update.message.reply_text(
        "✅ রেকর্ডটি সফলভাবে আপডেট হয়েছে!",
        reply_markup=get_main_reply_keyboard(user_id),
    )
    await update.message.reply_text(
        "বিস্তারিত দেখতে ক্লিক করুন:",
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("👁 আপডেটেড রেকর্ড দেখুন", callback_data=f"loan:view:{loan_id}")]]
        ),
    )
    return ConversationHandler.END


# ==============================================================================
# 3. MONTHLY RECAP
# ==============================================================================
async def monthly_recap_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.callback_query:
        await update.callback_query.answer()
        parts = update.callback_query.data.split(":")
        ym = parts[2] if len(parts) > 2 else current_year_month()
    else:
        ym = current_year_month()

    if not re.match(r"^\d{4}-\d{2}$", ym):
        ym = current_year_month()

    if not await ensure_authorized(update):
        return

    user_id = update.effective_user.id
    with get_db() as conn:
        month_row = conn.execute(
            """
            SELECT
                COALESCE(SUM(CASE WHEN tx_type = 'income' THEN amount ELSE 0 END), 0) AS inc,
                COALESCE(SUM(CASE WHEN tx_type = 'expense' THEN amount ELSE 0 END), 0) AS exp,
                COUNT(*) AS cnt
            FROM transactions
            WHERE user_id = ? AND strftime('%Y-%m', tx_date) = ?
            """,
            (user_id, ym),
        ).fetchone()

        overall_row = conn.execute(
            """
            SELECT
                COALESCE(SUM(CASE WHEN tx_type = 'income' THEN amount ELSE 0 END), 0) AS inc,
                COALESCE(SUM(CASE WHEN tx_type = 'expense' THEN amount ELSE 0 END), 0) AS exp
            FROM transactions WHERE user_id = ?
            """,
            (user_id,),
        ).fetchone()

        top_cats = conn.execute(
            """
            SELECT category, SUM(amount) AS total
            FROM transactions
            WHERE user_id = ? AND tx_type = 'expense' AND strftime('%Y-%m', tx_date) = ?
            GROUP BY category
            ORDER BY total DESC
            LIMIT 4
            """,
            (user_id, ym),
        ).fetchall()

        loan_row = conn.execute(
            """
            SELECT
                COALESCE(SUM(CASE WHEN loan_type = 'given' AND is_settled = 0 THEN amount ELSE 0 END), 0) AS open_given,
                COALESCE(SUM(CASE WHEN loan_type = 'taken' AND is_settled = 0 THEN amount ELSE 0 END), 0) AS open_taken
            FROM loans WHERE user_id = ?
            """,
            (user_id,),
        ).fetchone()

    m_inc = month_row["inc"]
    m_exp = month_row["exp"]
    m_bal = m_inc - m_exp
    overall_bal = overall_row["inc"] - overall_row["exp"]
    prev_ym = shift_year_month(ym, -1)
    next_ym = shift_year_month(ym, 1)

    lines = [
        f"📊 <b>মান্থলি রিক্যাপ — {esc(format_month_label(ym))}</b>",
        "━━━━━━━━━━━━━━━━━━",
        f"🟢 মোট আয়: <b>{fmt_money(m_inc)}</b>",
        f"🔴 মোট ব্যয়: <b>{fmt_money(m_exp)}</b>",
        f"💼 চলতি মাসের সঞ্চয়/ঘাটতি: <b>{fmt_money(m_bal)}</b>",
        f"🧾 লেনদেনের সংখ্যা: <b>{month_row['cnt']}টি</b>",
        "",
        f"🏦 <b>সর্বমোট বর্তমান ব্যালেন্স: {fmt_money(overall_bal)}</b>",
        "",
        "🤝 <b>দেনা-পাওনার বর্তমান অবস্থা:</b>",
        f"  • মোট পাওনা (পাবো): <b>{fmt_money(loan_row['open_given'])}</b>",
        f"  • মোট দেনা (দিবো): <b>{fmt_money(loan_row['open_taken'])}</b>",
        f"  • নিট অবস্থান: <b>{fmt_money(loan_row['open_given'] - loan_row['open_taken'])}</b>",
    ]

    if top_cats:
        lines.append("\n🔥 <b>এই মাসের সর্বোচ্চ ব্যয়ের খাতসমূহ:</b>")
        for c in top_cats:
            lines.append(f"  • {esc(c['category'])}: <b>{fmt_money(c['total'])}</b>")

    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(f"◀️ {format_month_label(prev_ym)}", callback_data=f"recap:show:{prev_ym}"),
                InlineKeyboardButton(f"{format_month_label(next_ym)} ▶️", callback_data=f"recap:show:{next_ym}"),
            ],
            [
                InlineKeyboardButton("📅 চলতি মাস", callback_data=f"recap:show:{current_year_month()}"),
                InlineKeyboardButton("🏠 প্রধান মেনু", callback_data="menu:home"),
            ],
        ]
    )
    await send_or_edit(update, "\n".join(lines), kb)


# ==============================================================================
# 4. FILE & FOLDER MANAGER (Saves Telegram file_id — Zero Disk Bloat)
# ==============================================================================
FILE_TYPE_ICONS = {
    "photo": "🖼",
    "document": "📄",
    "pdf": "📕",
    "video": "🎬",
    "audio": "🎵",
    "voice": "🎙",
    "text": "📝",
}


async def folders_list_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    page = 0
    if update.callback_query:
        await update.callback_query.answer()
        parts = update.callback_query.data.split(":")
        if len(parts) > 2:
            page = max(0, int(parts[2]))

    if not await ensure_authorized(update):
        return

    user_id = update.effective_user.id
    with get_db() as conn:
        total = conn.execute(
            "SELECT COUNT(*) AS cnt FROM folders WHERE user_id = ?", (user_id,)
        ).fetchone()["cnt"]
        rows = conn.execute(
            """
            SELECT f.id, f.name, COUNT(fl.id) AS file_count
            FROM folders f
            LEFT JOIN files fl ON fl.folder_id = f.id
            WHERE f.user_id = ?
            GROUP BY f.id
            ORDER BY f.name COLLATE NOCASE ASC
            LIMIT ? OFFSET ?
            """,
            (user_id, PAGE_SIZE, page * PAGE_SIZE),
        ).fetchall()

    buttons = [[InlineKeyboardButton("➕ নতুন ফোল্ডার তৈরি করুন", callback_data="folder:create")]]
    if not rows:
        text = "📁 <b>ফাইল ও ফোল্ডার ম্যানেজার</b>\n\nএখনো কোনো ফোল্ডার তৈরি করা হয়নি। নিচের বাটনে ক্লিক করে প্রথম ফোল্ডার তৈরি করুন!"
    else:
        text = f"📁 <b>আপনার ফোল্ডারসমূহ</b> (মোট: {total}টি)\n\nযেকোনো ফোল্ডারে ক্লিক করে ফাইল দেখুন বা নতুন ফাইল সেভ করুন:"
        for r in rows:
            buttons.append(
                [
                    InlineKeyboardButton(
                        f"📁 {short_text(r['name'], 22)} ({r['file_count']}টি ফাইল)",
                        callback_data=f"folder:open:{r['id']}:0",
                    )
                ]
            )

    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton("◀️ আগের", callback_data=f"folders:list:{page - 1}"))
    if (page + 1) * PAGE_SIZE < total:
        nav.append(InlineKeyboardButton("পরের ▶️", callback_data=f"folders:list:{page + 1}"))
    if nav:
        buttons.append(nav)
    buttons.append([InlineKeyboardButton("🏠 প্রধান মেনু", callback_data="menu:home")])

    await send_or_edit(update, text, InlineKeyboardMarkup(buttons))


async def folder_create_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if not query:
        return ConversationHandler.END
    await query.answer()
    if not await ensure_authorized(update):
        return ConversationHandler.END
    await query.message.reply_text(
        "📁 নতুন ফোল্ডারের নাম লিখুন (যেমন: <code>NID ও কাগজপত্র</code>, <code>অফিস PDF</code>):",
        parse_mode=ParseMode.HTML,
        reply_markup=get_cancel_reply_keyboard(),
    )
    return STATE_FOLDER_CREATE


async def folder_create_receive(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await ensure_authorized(update):
        return ConversationHandler.END
    name = (update.message.text or "").strip()
    if not name or len(name) > 60:
        await update.message.reply_text("⚠️ ১-৬০ অক্ষরের মধ্যে ফোল্ডারের নাম লিখুন:")
        return STATE_FOLDER_CREATE

    user_id = update.effective_user.id
    try:
        with get_db() as conn:
            cur = conn.execute(
                "INSERT INTO folders (user_id, name, created_at) VALUES (?, ?, ?)",
                (user_id, name, now_iso()),
            )
            folder_id = cur.lastrowid
    except sqlite3.IntegrityError:
        await update.message.reply_text(
            "⚠️ এই নামে একটি ফোল্ডার আগেই আছে! অনুগ্রহ করে অন্য একটি নাম লিখুন:"
        )
        return STATE_FOLDER_CREATE

    await update.message.reply_text(
        f"✅ ফোল্ডার <b>{esc(name)}</b> তৈরি হয়েছে!",
        parse_mode=ParseMode.HTML,
        reply_markup=get_main_reply_keyboard(user_id),
    )
    await update.message.reply_text(
        "এখনই ফাইল আপলোড করতে পারেন:",
        reply_markup=InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("📤 ফাইল আপলোড করুন", callback_data=f"file:upload:{folder_id}")],
                [InlineKeyboardButton("📁 ফোল্ডার ওপেন করুন", callback_data=f"folder:open:{folder_id}:0")],
            ]
        ),
    )
    return ConversationHandler.END


async def render_folder_open(query, user_id: int, folder_id: int, page: int = 0) -> None:
    with get_db() as conn:
        folder = conn.execute(
            "SELECT * FROM folders WHERE id = ? AND user_id = ?", (folder_id, user_id)
        ).fetchone()
        if not folder:
            await safe_edit(
                query,
                "⚠️ ফোল্ডারটি পাওয়া যায়নি।",
                InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ ফোল্ডার তালিকা", callback_data="folders:list:0")]]),
            )
            return

        total = conn.execute(
            "SELECT COUNT(*) AS cnt FROM files WHERE folder_id = ? AND user_id = ?",
            (folder_id, user_id),
        ).fetchone()["cnt"]
        files = conn.execute(
            """
            SELECT * FROM files
            WHERE folder_id = ? AND user_id = ?
            ORDER BY id DESC
            LIMIT ? OFFSET ?
            """,
            (folder_id, user_id, PAGE_SIZE, page * PAGE_SIZE),
        ).fetchall()

    buttons = [
        [InlineKeyboardButton("📤 ফাইল/ছবি/নোট সেভ করুন", callback_data=f"file:upload:{folder_id}")],
    ]
    lines = [f"📁 <b>{esc(folder['name'])}</b> (মোট ফাইল: {total}টি)\n"]
    if not files:
        lines.append("এই ফোল্ডারে এখনো কোনো ফাইল সেভ করা হয়নি।")
    else:
        for f in files:
            icon = FILE_TYPE_ICONS.get(f["file_type"], "📎")
            display = f["caption"] or f["file_name"] or (f["text_content"][:30] if f["text_content"] else f["file_type"])
            buttons.append(
                [InlineKeyboardButton(f"{icon} {short_text(display, 28)}", callback_data=f"file:view:{f['id']}")]
            )

    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton("◀️ আগের", callback_data=f"folder:open:{folder_id}:{page - 1}"))
    if (page + 1) * PAGE_SIZE < total:
        nav.append(InlineKeyboardButton("পরের ▶️", callback_data=f"folder:open:{folder_id}:{page + 1}"))
    if nav:
        buttons.append(nav)

    buttons.append(
        [
            InlineKeyboardButton("✏️ নাম পরিবর্তন", callback_data=f"folder:rename:{folder_id}"),
            InlineKeyboardButton("🗑 ফোল্ডার ডিলিট", callback_data=f"folder:delask:{folder_id}"),
        ]
    )
    buttons.append([InlineKeyboardButton("⬅️ সব ফোল্ডার", callback_data="folders:list:0")])
    await safe_edit(query, "\n".join(lines), InlineKeyboardMarkup(buttons))


async def folder_open_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query:
        return
    await query.answer()
    if not await ensure_authorized(update):
        return

    parts = query.data.split(":")
    folder_id = int(parts[2])
    page = max(0, int(parts[3])) if len(parts) > 3 else 0
    await render_folder_open(query, update.effective_user.id, folder_id, page)


async def folder_rename_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if not query:
        return ConversationHandler.END
    await query.answer()
    if not await ensure_authorized(update):
        return ConversationHandler.END
    folder_id = int(query.data.split(":")[2])
    context.user_data["folder_flow"] = {"folder_id": folder_id}
    await query.message.reply_text(
        "✏️ ফোল্ডারের নতুন নাম লিখুন:",
        reply_markup=get_cancel_reply_keyboard(),
    )
    return STATE_FOLDER_RENAME


async def folder_rename_receive(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await ensure_authorized(update):
        return ConversationHandler.END
    flow = context.user_data.get("folder_flow")
    if not flow:
        return ConversationHandler.END
    new_name = (update.message.text or "").strip()
    if not new_name or len(new_name) > 60:
        await update.message.reply_text("⚠️ ১-৬০ অক্ষরের মধ্যে নতুন নাম লিখুন:")
        return STATE_FOLDER_RENAME

    folder_id = flow["folder_id"]
    user_id = update.effective_user.id
    try:
        with get_db() as conn:
            conn.execute(
                "UPDATE folders SET name = ? WHERE id = ? AND user_id = ?",
                (new_name, folder_id, user_id),
            )
    except sqlite3.IntegrityError:
        await update.message.reply_text("⚠️ এই নামে আগেই অন্য একটি ফোল্ডার আছে। ভিন্ন নাম লিখুন:")
        return STATE_FOLDER_RENAME

    context.user_data.pop("folder_flow", None)
    await update.message.reply_text(
        f"✅ ফোল্ডারের নাম পরিবর্তন হয়ে <b>{esc(new_name)}</b> হয়েছে!",
        parse_mode=ParseMode.HTML,
        reply_markup=get_main_reply_keyboard(user_id),
    )
    await update.message.reply_text(
        "ফোল্ডার খুলতে ক্লিক করুন:",
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("📁 ফোল্ডার ওপেন", callback_data=f"folder:open:{folder_id}:0")]]
        ),
    )
    return ConversationHandler.END


async def folder_delete_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query:
        return
    await query.answer()
    if not await ensure_authorized(update):
        return
    action = query.data.split(":")[1]
    folder_id = int(query.data.split(":")[2])
    user_id = update.effective_user.id

    if action == "delask":
        await safe_edit(
            query,
            "🗑 <b>সতর্কতা!</b>\nএই ফোল্ডারটি ডিলিট করলে এর ভেতরের সব ফাইলের রেকর্ডও মুছে যাবে।\nআপনি কি নিশ্চিত?",
            InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton("✅ হ্যাঁ, ডিলিট করুন", callback_data=f"folder:delok:{folder_id}"),
                        InlineKeyboardButton("❌ বাতিল", callback_data=f"folder:open:{folder_id}:0"),
                    ]
                ]
            ),
        )
    elif action == "delok":
        with get_db() as conn:
            conn.execute("DELETE FROM folders WHERE id = ? AND user_id = ?", (folder_id, user_id))
        await safe_edit(
            query,
            "✅ ফোল্ডার ও এর ভেতরের সব ফাইলের রেকর্ড ডিলিট করা হয়েছে।",
            InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ সব ফোল্ডার", callback_data="folders:list:0")]]),
        )


async def file_upload_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if not query:
        return ConversationHandler.END
    await query.answer()
    if not await ensure_authorized(update):
        return ConversationHandler.END
    folder_id = int(query.data.split(":")[2])
    user_id = update.effective_user.id
    with get_db() as conn:
        folder = conn.execute(
            "SELECT name FROM folders WHERE id = ? AND user_id = ?", (folder_id, user_id)
        ).fetchone()
    if not folder:
        await safe_edit(query, "⚠️ ফোল্ডারটি পাওয়া যায়নি।")
        return ConversationHandler.END

    context.user_data["file_flow"] = {"folder_id": folder_id}
    await query.message.reply_text(
        f"📤 ফোল্ডার: <b>{esc(folder['name'])}</b>\n\n"
        "যেকোনো <b>ছবি, PDF, ডকুমেন্ট, ভিডিও, অডিও, ভয়েস বা টেক্সট নোট</b> পাঠান।\n"
        "(একাধিক ফাইল একসাথে পাঠাতে পারবেন — শেষ হলে নিচের <b>❌ বাতিল</b> বাটনে চাপুন)",
        parse_mode=ParseMode.HTML,
        reply_markup=get_cancel_reply_keyboard(),
    )
    return STATE_FILE_UPLOAD


async def file_upload_receive(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await ensure_authorized(update):
        return ConversationHandler.END
    msg = update.message
    if not msg:
        return STATE_FILE_UPLOAD

    # Stop upload if user pressed Cancel or warn if main menu text was tapped
    if msg.text and msg.text.strip() == BTN_CANCEL:
        return await cancel_action(update, context)
    if msg.text and msg.text.strip() in MAIN_MENU_TEXTS:
        await msg.reply_text("⚠️ ফাইল আপলোড চালু আছে। মেনুতে যেতে প্রথমে নিচের <b>❌ বাতিল</b> বা <b>✅ আপলোড শেষ</b> বাটনে চাপুন।", parse_mode=ParseMode.HTML)
        return STATE_FILE_UPLOAD

    flow = context.user_data.get("file_flow")
    if not flow:
        return ConversationHandler.END
    folder_id = flow["folder_id"]
    user_id = update.effective_user.id

    file_type = ""
    file_id = ""
    file_unique_id = ""
    file_name = ""
    caption = (msg.caption or "").strip()[:500]
    text_content = ""

    if msg.photo:
        best = msg.photo[-1]
        file_type = "photo"
        file_id = best.file_id
        file_unique_id = best.file_unique_id
        file_name = f"photo_{datetime.now().strftime('%Y%m%d_%H%M%S')}.jpg"
    elif msg.document:
        doc = msg.document
        fname = doc.file_name or "document"
        file_type = "pdf" if fname.lower().endswith(".pdf") else "document"
        file_id = doc.file_id
        file_unique_id = doc.file_unique_id
        file_name = fname
    elif msg.video:
        vid = msg.video
        file_type = "video"
        file_id = vid.file_id
        file_unique_id = vid.file_unique_id
        file_name = vid.file_name or f"video_{datetime.now().strftime('%Y%m%d_%H%M%S')}.mp4"
    elif msg.audio:
        aud = msg.audio
        file_type = "audio"
        file_id = aud.file_id
        file_unique_id = aud.file_unique_id
        file_name = aud.file_name or aud.title or "audio.mp3"
    elif msg.voice:
        v = msg.voice
        file_type = "voice"
        file_id = v.file_id
        file_unique_id = v.file_unique_id
        file_name = f"voice_{datetime.now().strftime('%Y%m%d_%H%M%S')}.ogg"
    elif msg.text:
        file_type = "text"
        text_content = msg.text.strip()[:3500]
        file_name = short_text(text_content, 40)
        caption = short_text(text_content, 60)
    else:
        await msg.reply_text("⚠️ অনুগ্রহ করে ছবি, PDF, ডকুমেন্ট, ভিডিও, অডিও, ভয়েস বা টেক্সট পাঠান।")
        return STATE_FILE_UPLOAD

    with get_db() as conn:
        cur = conn.execute(
            """
            INSERT INTO files (folder_id, user_id, file_type, file_id, file_unique_id, file_name, caption, text_content, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                folder_id,
                user_id,
                file_type,
                file_id,
                file_unique_id,
                file_name,
                caption,
                text_content,
                now_iso(),
            ),
        )
        db_file_id = cur.lastrowid

    icon = FILE_TYPE_ICONS.get(file_type, "📎")
    await msg.reply_text(
        f"✅ {icon} <b>সেভ হয়েছে!</b> আরও ফাইল পাঠাতে পারেন অথবা নিচের বাটন ব্যবহার করুন:",
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("✏️ ক্যাপশন এডিট", callback_data=f"file:editcap:{db_file_id}"),
                    InlineKeyboardButton("📁 ফোল্ডারে ফিরুন", callback_data=f"folder:open:{folder_id}:0"),
                ],
                [InlineKeyboardButton("✅ আপলোড শেষ", callback_data=f"file:done:{folder_id}")],
            ]
        ),
    )
    return STATE_FILE_UPLOAD


async def file_upload_done(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if not query:
        return ConversationHandler.END
    await query.answer("আপলোড সম্পন্ন!")
    folder_id = int(query.data.split(":")[2])
    context.user_data.pop("file_flow", None)
    await query.message.reply_text(
        "✅ ফাইল আপলোড সম্পন্ন হয়েছে।",
        reply_markup=get_main_reply_keyboard(update.effective_user.id),
    )
    await render_folder_open(query, update.effective_user.id, folder_id, 0)
    return ConversationHandler.END


async def file_view_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query:
        return
    await query.answer()
    if not await ensure_authorized(update):
        return

    file_pk = int(query.data.split(":")[2])
    user_id = update.effective_user.id
    with get_db() as conn:
        f = conn.execute(
            """
            SELECT fl.*, fo.name AS folder_name
            FROM files fl
            JOIN folders fo ON fo.id = fl.folder_id
            WHERE fl.id = ? AND fl.user_id = ?
            """,
            (file_pk, user_id),
        ).fetchone()
    if not f:
        await safe_edit(query, "⚠️ ফাইলটি পাওয়া যায়নি।")
        return

    icon = FILE_TYPE_ICONS.get(f["file_type"], "📎")
    text = (
        f"{icon} <b>ফাইলের তথ্য (#{f['id']})</b>\n\n"
        f"ফোল্ডার: <b>{esc(f['folder_name'])}</b>\n"
        f"ধরন: <b>{esc(f['file_type'].upper())}</b>\n"
        f"ফাইলের নাম: <b>{esc(f['file_name'])}</b>\n"
        f"ক্যাপশন: {esc(f['caption']) if f['caption'] else '—'}\n"
        f"সেভ হয়েছে: <i>{esc(f['created_at'])}</i>"
    )
    if f["file_type"] == "text":
        text += f"\n\n📝 <b>নোটের লেখা:</b>\n{esc(f['text_content'])}"

    buttons = []
    if f["file_type"] != "text":
        buttons.append([InlineKeyboardButton("⬇️ ফাইল ভিউ / ডাউনলোড", callback_data=f"file:send:{f['id']}")])
    buttons.append(
        [
            InlineKeyboardButton("✏️ ক্যাপশন এডিট", callback_data=f"file:editcap:{f['id']}"),
            InlineKeyboardButton("🗑 ডিলিট করুন", callback_data=f"file:delask:{f['id']}"),
        ]
    )
    buttons.append([InlineKeyboardButton("⬅️ ফোল্ডারে ফিরুন", callback_data=f"folder:open:{f['folder_id']}:0")])
    await safe_edit(query, text, InlineKeyboardMarkup(buttons))


async def file_send_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query:
        return
    await query.answer("ফাইল পাঠানো হচ্ছে...")
    if not await ensure_authorized(update):
        return

    file_pk = int(query.data.split(":")[2])
    user_id = update.effective_user.id
    with get_db() as conn:
        f = conn.execute(
            "SELECT * FROM files WHERE id = ? AND user_id = ?", (file_pk, user_id)
        ).fetchone()
    if not f:
        await query.message.reply_text("⚠️ ফাইলটি পাওয়া যায়নি।")
        return

    cap = f["caption"] or None
    try:
        if f["file_type"] == "photo":
            await query.message.reply_photo(photo=f["file_id"], caption=cap)
        elif f["file_type"] in ("document", "pdf"):
            await query.message.reply_document(document=f["file_id"], caption=cap)
        elif f["file_type"] == "video":
            await query.message.reply_video(video=f["file_id"], caption=cap)
        elif f["file_type"] == "audio":
            await query.message.reply_audio(audio=f["file_id"], caption=cap)
        elif f["file_type"] == "voice":
            await query.message.reply_voice(voice=f["file_id"], caption=cap)
        elif f["file_type"] == "text":
            await query.message.reply_text(f["text_content"])
    except TelegramError as exc:
        logger.error("Failed to resend file %s: %s", file_pk, exc)
        await query.message.reply_text("⚠️ ফাইলটি পুনরায় পাঠাতে সমস্যা হয়েছে (হয়তো Telegram থেকে মুছে গেছে)।")


async def file_edit_caption_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if not query:
        return ConversationHandler.END
    await query.answer()
    if not await ensure_authorized(update):
        return ConversationHandler.END
    file_pk = int(query.data.split(":")[2])
    context.user_data.pop("file_flow", None)
    context.user_data["file_edit"] = {"file_pk": file_pk}
    await query.message.reply_text(
        "✏️ নতুন ক্যাপশন লিখুন (ক্যাপশন মুছে ফেলতে <code>-</code> লিখুন):",
        parse_mode=ParseMode.HTML,
        reply_markup=get_cancel_reply_keyboard(),
    )
    return STATE_FILE_EDIT_CAPTION


async def file_edit_caption_receive(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await ensure_authorized(update):
        return ConversationHandler.END
    edit = context.user_data.pop("file_edit", None)
    if not edit:
        return ConversationHandler.END

    raw = (update.message.text or "").strip()
    new_cap = "" if raw == "-" else raw[:500]
    file_pk = edit["file_pk"]
    user_id = update.effective_user.id

    with get_db() as conn:
        conn.execute(
            "UPDATE files SET caption = ? WHERE id = ? AND user_id = ?",
            (new_cap, file_pk, user_id),
        )
        row = conn.execute(
            "SELECT folder_id FROM files WHERE id = ? AND user_id = ?", (file_pk, user_id)
        ).fetchone()

    await update.message.reply_text(
        "✅ ফাইলের ক্যাপশন আপডেট হয়েছে!",
        reply_markup=get_main_reply_keyboard(user_id),
    )
    buttons = [[InlineKeyboardButton("👁 ফাইলটি দেখুন", callback_data=f"file:view:{file_pk}")]]
    if row:
        buttons.append([InlineKeyboardButton("📁 ফোল্ডারে ফিরুন", callback_data=f"folder:open:{row['folder_id']}:0")])
    await update.message.reply_text("পরবর্তী কাজ:", reply_markup=InlineKeyboardMarkup(buttons))
    return ConversationHandler.END


async def file_delete_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query:
        return
    await query.answer()
    if not await ensure_authorized(update):
        return
    action = query.data.split(":")[1]
    file_pk = int(query.data.split(":")[2])
    user_id = update.effective_user.id

    with get_db() as conn:
        row = conn.execute(
            "SELECT folder_id FROM files WHERE id = ? AND user_id = ?", (file_pk, user_id)
        ).fetchone()
    if not row:
        await safe_edit(query, "⚠️ ফাইলটি পাওয়া যায়নি।")
        return

    if action == "delask":
        await safe_edit(
            query,
            "🗑 আপনি কি নিশ্চিত যে এই ফাইলটি ডিলিট করবেন?",
            InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton("✅ হ্যাঁ, ডিলিট", callback_data=f"file:delok:{file_pk}"),
                        InlineKeyboardButton("❌ বাতিল", callback_data=f"file:view:{file_pk}"),
                    ]
                ]
            ),
        )
    elif action == "delok":
        with get_db() as conn:
            conn.execute("DELETE FROM files WHERE id = ? AND user_id = ?", (file_pk, user_id))
        await safe_edit(
            query,
            "✅ ফাইলটি ডিলিট করা হয়েছে।",
            InlineKeyboardMarkup(
                [[InlineKeyboardButton("⬅️ ফোল্ডারে ফিরুন", callback_data=f"folder:open:{row['folder_id']}:0")]]
            ),
        )


# ==============================================================================
# 5. ADMIN PANEL (Strictly ADMIN_ID Only)
# ==============================================================================
def admin_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("🔑 বর্তমান Access Key দেখুন", callback_data="admin:key_view")],
            [
                InlineKeyboardButton("🔄 র‍্যান্ডম Key জেনারেট", callback_data="admin:key_gen"),
                InlineKeyboardButton("✏️ কাস্টম Key সেট", callback_data="admin:key_custom"),
            ],
            [
                InlineKeyboardButton("👥 ইউজার তালিকা", callback_data="admin:users:0"),
                InlineKeyboardButton("📊 ডাটাবেস স্ট্যাটাস", callback_data="admin:stats"),
            ],
            [InlineKeyboardButton("💾 ডাটাবেস ব্যাকআপ ডাউনলোড (.db)", callback_data="admin:backup")],
            [InlineKeyboardButton("🏠 প্রধান মেনু", callback_data="menu:home")],
        ]
    )


async def ensure_admin(update: Update) -> bool:
    user = update.effective_user
    if not user or not is_admin(user.id):
        if update.callback_query:
            await update.callback_query.answer("🚫 শুধুমাত্র অ্যাডমিন এটি ব্যবহার করতে পারবেন!", show_alert=True)
        elif update.message:
            await update.message.reply_text("🚫 এই অপশনটি শুধুমাত্র অ্যাডমিনের জন্য সংরক্ষিত।")
        return False
    return True


async def admin_home_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.callback_query:
        await update.callback_query.answer()
    if not await ensure_admin(update):
        return

    key_info = get_access_key_info()
    eff_admin = get_effective_admin_id() or update.effective_user.id
    text = (
        "🛡 <b>অ্যাডমিন কন্ট্রোল প্যানেল</b>\n\n"
        f"অ্যাডমিন: <b>@{esc(ADMIN_USERNAME.lstrip('@'))}</b> (ID: <code>{eff_admin}</code>)\n"
        f"বর্তমান Key ভার্সন: <b>v{key_info['key_version']}</b>\n"
        f"সর্বশেষ আপডেট: <i>{esc(key_info['key_updated_at'])}</i>\n\n"
        "নিচের বাটন থেকে যেকোনো নিয়ন্ত্রণ নির্বাচন করুন:"
    )
    await send_or_edit(update, text, admin_menu_keyboard())


async def admin_key_view(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query:
        return
    await query.answer()
    if not await ensure_admin(update):
        return

    info = get_access_key_info()
    text = (
        "🔑 <b>বর্তমান Access Key</b>\n\n"
        f"Key: <code>{esc(info['access_key'])}</code>\n"
        f"ভার্সন: <b>v{info['key_version']}</b>\n"
        f"আপডেটের সময়: <i>{esc(info['key_updated_at'])}</i>\n\n"
        "<i>নতুন Key জেনারেট বা সেট করলে আগের Key স্বয়ংক্রিয়ভাবে Expire হয়ে যাবে এবং পুরনো সব ইউজারের অ্যাক্সেস বাতিল হয়ে যাবে।</i>"
    )
    await safe_edit(
        query,
        text,
        InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("🔄 নতুন র‍্যান্ডম Key", callback_data="admin:key_gen"),
                    InlineKeyboardButton("✏️ কাস্টম Key", callback_data="admin:key_custom"),
                ],
                [InlineKeyboardButton("⬅️ অ্যাডমিন প্যানেল", callback_data="admin:home")],
            ]
        ),
    )


async def admin_key_generate(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query:
        return
    await query.answer("নতুন Key তৈরি হয়েছে!")
    if not await ensure_admin(update):
        return

    new_key = generate_access_key()
    info = rotate_access_key(new_key)
    text = (
        "🔄 <b>নতুন Access Key জেনারেট হয়েছে!</b>\n\n"
        f"নতুন Key: <code>{esc(info['access_key'])}</code>\n"
        f"নতুন ভার্সন: <b>v{info['key_version']}</b>\n\n"
        "⚠️ আগের Key এক্সপায়ার হয়ে গেছে এবং পূর্বের সকল নন-অ্যাডমিন ইউজারের অ্যাক্সেস বাতিল করা হয়েছে।"
    )
    await safe_edit(
        query,
        text,
        InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ অ্যাডমিন প্যানেল", callback_data="admin:home")]]),
    )


async def admin_key_custom_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if not query:
        return ConversationHandler.END
    await query.answer()
    if not await ensure_admin(update):
        return ConversationHandler.END

    await query.message.reply_text(
        "✏️ নতুন কাস্টম <b>Access Key</b> লিখুন (কমপক্ষে ৪ অক্ষর, স্পেস ছাড়া ভালো):\n"
        "সেট করার সাথে সাথেই আগের Key এক্সপায়ার হয়ে যাবে।",
        parse_mode=ParseMode.HTML,
        reply_markup=get_cancel_reply_keyboard(),
    )
    return STATE_ADMIN_SET_KEY


async def admin_key_custom_receive(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await ensure_admin(update):
        return ConversationHandler.END
    new_key = (update.message.text or "").strip()
    if len(new_key) < 4 or len(new_key) > 64:
        await update.message.reply_text("⚠️ অনুগ্রহ করে ৪ থেকে ৬৪ অক্ষরের মধ্যে একটি Access Key লিখুন:")
        return STATE_ADMIN_SET_KEY

    info = rotate_access_key(new_key)
    await update.message.reply_text(
        "✅ <b>কাস্টম Access Key সেট হয়েছে!</b>\n\n"
        f"নতুন Key: <code>{esc(info['access_key'])}</code>\n"
        f"ভার্সন: <b>v{info['key_version']}</b>\n\n"
        "⚠️ আগের Key স্বয়ংক্রিয়ভাবে Expire হয়েছে এবং পূর্বের সব নন-অ্যাডমিন ইউজারের অ্যাক্সেস বাতিল করা হয়েছে।",
        parse_mode=ParseMode.HTML,
        reply_markup=get_main_reply_keyboard(update.effective_user.id),
    )
    return ConversationHandler.END


async def admin_users_list(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query:
        return
    await query.answer()
    if not await ensure_admin(update):
        return

    page = max(0, int(query.data.split(":")[2]))
    key_version = get_access_key_info()["key_version"]

    with get_db() as conn:
        total = conn.execute("SELECT COUNT(*) AS cnt FROM users").fetchone()["cnt"]
        rows = conn.execute(
            """
            SELECT * FROM users
            ORDER BY is_blocked ASC, access_granted DESC, last_active DESC
            LIMIT ? OFFSET ?
            """,
            (PAGE_SIZE, page * PAGE_SIZE),
        ).fetchall()

    lines = [f"👥 <b>ইউজার তালিকা</b> (মোট: {total} জন)\n"]
    buttons = []
    for u in rows:
        if is_admin(u["user_id"]):
            status = "👑 অ্যাডমিন"
        elif u["is_blocked"] == 1:
            status = "🚫 ব্লকড"
        elif u["access_granted"] == 1 and u["key_version"] == key_version:
            status = "✅ সক্রিয়"
        else:
            status = "⏳ এক্সপায়ার্ড/অপেক্ষমাণ"

        uname = f"@{u['username']}" if u["username"] else "no_username"
        lines.append(f"• <b>{esc(u['full_name'])}</b> ({esc(uname)}) — <code>{u['user_id']}</code> [{status}]")
        if not is_admin(u["user_id"]):
            buttons.append(
                [
                    InlineKeyboardButton(
                        f"{short_text(u['full_name'], 16)} · {status}",
                        callback_data=f"admin:uview:{u['user_id']}",
                    )
                ]
            )

    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton("◀️ আগের", callback_data=f"admin:users:{page - 1}"))
    if (page + 1) * PAGE_SIZE < total:
        nav.append(InlineKeyboardButton("পরের ▶️", callback_data=f"admin:users:{page + 1}"))
    if nav:
        buttons.append(nav)
    buttons.append([InlineKeyboardButton("⬅️ অ্যাডমিন প্যানেল", callback_data="admin:home")])
    await safe_edit(query, "\n".join(lines), InlineKeyboardMarkup(buttons))


async def admin_user_manage(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query:
        return
    await query.answer()
    if not await ensure_admin(update):
        return

    parts = query.data.split(":")
    action = parts[1]
    target_id = int(parts[2])
    if is_admin(target_id):
        await safe_edit(query, "👑 অ্যাডমিন অ্যাকাউন্ট পরিবর্তন করা যাবে না।", admin_menu_keyboard())
        return

    if action == "ublock":
        with get_db() as conn:
            conn.execute("UPDATE users SET is_blocked = 1, access_granted = 0 WHERE user_id = ?", (target_id,))
    elif action == "uunblock":
        with get_db() as conn:
            conn.execute("UPDATE users SET is_blocked = 0 WHERE user_id = ?", (target_id,))
    elif action == "urevoke":
        with get_db() as conn:
            conn.execute("UPDATE users SET access_granted = 0 WHERE user_id = ?", (target_id,))

    key_version = get_access_key_info()["key_version"]
    with get_db() as conn:
        u = conn.execute("SELECT * FROM users WHERE user_id = ?", (target_id,)).fetchone()
    if not u:
        await safe_edit(query, "⚠️ ইউজার পাওয়া যায়নি।")
        return

    if u["is_blocked"] == 1:
        status = "🚫 ব্লকড"
    elif u["access_granted"] == 1 and u["key_version"] == key_version:
        status = "✅ সক্রিয়"
    else:
        status = "⏳ এক্সপায়ার্ড/অ্যাক্সেস নেই"

    text = (
        f"👤 <b>ইউজার ম্যানেজমেন্ট</b>\n\n"
        f"নাম: <b>{esc(u['full_name'])}</b>\n"
        f"ইউজারনেম: @{esc(u['username']) if u['username'] else '—'}\n"
        f"User ID: <code>{u['user_id']}</code>\n"
        f"অবস্থা: <b>{status}</b>\n"
        f"সর্বশেষ অ্যাক্টিভ: <i>{esc(u['last_active'] or '—')}</i>"
    )
    buttons = []
    if u["is_blocked"] == 1:
        buttons.append([InlineKeyboardButton("✅ আনব্লক করুন", callback_data=f"admin:uunblock:{target_id}")])
    else:
        buttons.append([InlineKeyboardButton("🚫 ব্লক করুন", callback_data=f"admin:ublock:{target_id}")])
        if u["access_granted"] == 1 and u["key_version"] == key_version:
            buttons.append([InlineKeyboardButton("🔒 অ্যাক্সেস বাতিল (রিমুভ)", callback_data=f"admin:urevoke:{target_id}")])
    buttons.append([InlineKeyboardButton("⬅️ ইউজার তালিকা", callback_data="admin:users:0")])
    await safe_edit(query, text, InlineKeyboardMarkup(buttons))


async def admin_stats_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query:
        return
    await query.answer()
    if not await ensure_admin(update):
        return

    kv = get_access_key_info()["key_version"]
    with get_db() as conn:
        u_total = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        eff_admin = get_effective_admin_id() or -1
        u_active = conn.execute(
            "SELECT COUNT(*) FROM users WHERE user_id = ? OR (is_blocked = 0 AND access_granted = 1 AND key_version = ?)",
            (eff_admin, kv),
        ).fetchone()[0]
        u_blocked = conn.execute("SELECT COUNT(*) FROM users WHERE is_blocked = 1").fetchone()[0]
        tx_cnt = conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
        loan_cnt = conn.execute("SELECT COUNT(*) FROM loans").fetchone()[0]
        folder_cnt = conn.execute("SELECT COUNT(*) FROM folders").fetchone()[0]
        file_cnt = conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]

    db_size_kb = os.path.getsize(DB_PATH) / 1024 if os.path.exists(DB_PATH) else 0.0
    text = (
        "📊 <b>ডাটাবেস স্ট্যাটাস</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"👥 মোট ইউজার: <b>{u_total} জন</b> (সক্রিয়: {u_active}, ব্লকড: {u_blocked})\n"
        f"💰 মোট লেনদেন এন্ট্রি: <b>{tx_cnt}টি</b>\n"
        f"🤝 মোট দেনা-পাওনা রেকর্ড: <b>{loan_cnt}টি</b>\n"
        f"📁 মোট ফোল্ডার: <b>{folder_cnt}টি</b>\n"
        f"📎 মোট সেভকৃত ফাইল: <b>{file_cnt}টি</b>\n"
        f"💾 ডাটাবেস সাইজ: <b>{db_size_kb:.2f} KB</b>\n"
        f"🔑 বর্তমান Key ভার্সন: <b>v{kv}</b>"
    )
    await safe_edit(
        query,
        text,
        InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("💾 ডাটাবেস ব্যাকআপ ডাউনলোড", callback_data="admin:backup")],
                [InlineKeyboardButton("⬅️ অ্যাডমিন প্যানেল", callback_data="admin:home")],
            ]
        ),
    )


async def admin_backup_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query:
        return
    await query.answer("ব্যাকআপ তৈরি হচ্ছে...")
    if not await ensure_admin(update):
        return

    tmp_path = ""
    try:
        tmp_path = create_db_backup_file()
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        with open(tmp_path, "rb") as f:
            await query.message.reply_document(
                document=f,
                filename=f"personal_bot_backup_{stamp}.db",
                caption=f"💾 ডাটাবেস ব্যাকআপ\nসময়: {now_iso()}",
            )
    except Exception as exc:
        logger.error("Backup error: %s", exc)
        await query.message.reply_text("⚠️ ব্যাকআপ তৈরি করতে সমস্যা হয়েছে।")
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.remove(tmp_path)


# ==============================================================================
# FALLBACK TEXT HANDLER (For unauthorized users typing Access Key directly)
# ==============================================================================
async def unknown_text_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.effective_user:
        return
    user = update.effective_user
    upsert_user_profile(user)
    allowed, reason = check_user_access(user.id)
    if not allowed:
        if reason != "blocked":
            ok, status = verify_and_grant_access(user, (update.message.text or "").strip())
            if ok:
                await update.message.reply_text(
                    "✅ <b>Access Key সঠিক!</b> আপনাকে স্বাগতম।",
                    parse_mode=ParseMode.HTML,
                    reply_markup=get_main_reply_keyboard(user.id),
                )
                await show_main_menu(update, context, greeting=False)
                return
            if status == "invalid":
                await update.message.reply_text(
                    "❌ <b>ভুল Access Key!</b> দয়া করে সঠিক কি (Key) লিখুন।",
                    parse_mode=ParseMode.HTML,
                    reply_markup=get_cancel_reply_keyboard(),
                )
                return
        await deny_access_message(update, reason)
        return

    await update.message.reply_text(
        "অনুগ্রহ করে নিচের মেনু বাটনগুলো ব্যবহার করুন অথবা /start দিন।",
        reply_markup=get_main_reply_keyboard(user.id),
    )


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.exception("Unhandled exception while handling update:", exc_info=context.error)
    if isinstance(update, Update) and update.effective_message:
        try:
            await update.effective_message.reply_text(
                "⚠️ একটি অনাকাঙ্ক্ষিত ত্রুটি ঘটেছে। দয়া করে /start দিয়ে আবার চেষ্টা করুন।"
            )
        except TelegramError:
            pass


# ==============================================================================
# APPLICATION BUILDER & MAIN
# ==============================================================================
def build_application() -> Application:
    app = Application.builder().token(BOT_TOKEN).build()

    common_fallbacks = [
        CommandHandler("cancel", cancel_action),
        CommandHandler("start", start_command),
        MessageHandler(filters.Regex(f"^{re.escape(BTN_CANCEL)}$"), cancel_action),
        CallbackQueryHandler(cancel_action, pattern="^conv:cancel$"),
    ]

    # Conversation 1: Start & Access Key entry
    access_conv = ConversationHandler(
        entry_points=[CommandHandler("start", start_command)],
        states={
            STATE_ACCESS_KEY_INPUT: [
                MessageHandler(filters.TEXT & ~filters.COMMAND & ~filters.Regex(f"^{re.escape(BTN_CANCEL)}$"), handle_access_key_submission)
            ],
        },
        fallbacks=common_fallbacks,
        allow_reentry=True,
    )

    # Conversation 2: Add Income/Expense
    tx_add_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(tx_add_start, pattern="^tx:add:(income|expense)$")],
        states={
            STATE_TX_AMOUNT: [
                MessageHandler(filters.TEXT & ~filters.COMMAND & ~filters.Regex(f"^{re.escape(BTN_CANCEL)}$"), tx_amount_received)
            ],
            STATE_TX_CATEGORY: [
                CallbackQueryHandler(tx_category_callback, pattern="^txcat:"),
                MessageHandler(filters.TEXT & ~filters.COMMAND & ~filters.Regex(f"^{re.escape(BTN_CANCEL)}$"), tx_category_text),
            ],
            STATE_TX_DATE: [
                CallbackQueryHandler(tx_date_callback, pattern="^txdate:"),
                MessageHandler(filters.TEXT & ~filters.COMMAND & ~filters.Regex(f"^{re.escape(BTN_CANCEL)}$"), tx_date_text),
            ],
            STATE_TX_NOTE: [
                CallbackQueryHandler(tx_note_skip, pattern="^txnote:skip$"),
                MessageHandler(filters.TEXT & ~filters.COMMAND & ~filters.Regex(f"^{re.escape(BTN_CANCEL)}$"), tx_note_text),
            ],
        },
        fallbacks=common_fallbacks,
        allow_reentry=True,
    )

    # Conversation 3: Edit Transaction
    tx_edit_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(tx_edit_start, pattern="^tx:edit:\\d+:(amount|category|date|note)$")],
        states={
            STATE_TX_EDIT_VALUE: [
                MessageHandler(filters.TEXT & ~filters.COMMAND & ~filters.Regex(f"^{re.escape(BTN_CANCEL)}$"), tx_edit_receive)
            ],
        },
        fallbacks=common_fallbacks,
        allow_reentry=True,
    )

    # Conversation 4: Add Loan
    loan_add_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(loan_add_start, pattern="^loan:add:(given|taken)$")],
        states={
            STATE_LOAN_PERSON: [
                MessageHandler(filters.TEXT & ~filters.COMMAND & ~filters.Regex(f"^{re.escape(BTN_CANCEL)}$"), loan_person_received)
            ],
            STATE_LOAN_AMOUNT: [
                MessageHandler(filters.TEXT & ~filters.COMMAND & ~filters.Regex(f"^{re.escape(BTN_CANCEL)}$"), loan_amount_received)
            ],
            STATE_LOAN_DATE: [
                CallbackQueryHandler(loan_date_callback, pattern="^loandate:"),
                MessageHandler(filters.TEXT & ~filters.COMMAND & ~filters.Regex(f"^{re.escape(BTN_CANCEL)}$"), loan_date_text),
            ],
            STATE_LOAN_NOTE: [
                CallbackQueryHandler(loan_note_skip, pattern="^loannote:skip$"),
                MessageHandler(filters.TEXT & ~filters.COMMAND & ~filters.Regex(f"^{re.escape(BTN_CANCEL)}$"), loan_note_text),
            ],
        },
        fallbacks=common_fallbacks,
        allow_reentry=True,
    )

    # Conversation 5: Edit Loan
    loan_edit_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(loan_edit_start, pattern="^loan:edit:\\d+:(person|amount|date|note)$")],
        states={
            STATE_LOAN_EDIT_VALUE: [
                MessageHandler(filters.TEXT & ~filters.COMMAND & ~filters.Regex(f"^{re.escape(BTN_CANCEL)}$"), loan_edit_receive)
            ],
        },
        fallbacks=common_fallbacks,
        allow_reentry=True,
    )

    # Conversation 6: Folder Create
    folder_create_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(folder_create_start, pattern="^folder:create$")],
        states={
            STATE_FOLDER_CREATE: [
                MessageHandler(filters.TEXT & ~filters.COMMAND & ~filters.Regex(f"^{re.escape(BTN_CANCEL)}$"), folder_create_receive)
            ],
        },
        fallbacks=common_fallbacks,
        allow_reentry=True,
    )

    # Conversation 7: Folder Rename
    folder_rename_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(folder_rename_start, pattern="^folder:rename:\\d+$")],
        states={
            STATE_FOLDER_RENAME: [
                MessageHandler(filters.TEXT & ~filters.COMMAND & ~filters.Regex(f"^{re.escape(BTN_CANCEL)}$"), folder_rename_receive)
            ],
        },
        fallbacks=common_fallbacks,
        allow_reentry=True,
    )

    # Conversation 8: File Upload (multiple files allowed)
    file_upload_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(file_upload_start, pattern="^file:upload:\\d+$")],
        states={
            STATE_FILE_UPLOAD: [
                CallbackQueryHandler(file_upload_done, pattern="^file:done:\\d+$"),
                MessageHandler(
                    (
                        filters.PHOTO
                        | filters.Document.ALL
                        | filters.VIDEO
                        | filters.AUDIO
                        | filters.VOICE
                        | (filters.TEXT & ~filters.COMMAND)
                    )
                    & ~filters.Regex(f"^{re.escape(BTN_CANCEL)}$"),
                    file_upload_receive,
                ),
            ],
        },
        fallbacks=common_fallbacks,
        allow_reentry=True,
    )

    # Conversation 9: File Caption Edit
    file_edit_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(file_edit_caption_start, pattern="^file:editcap:\\d+$")],
        states={
            STATE_FILE_EDIT_CAPTION: [
                MessageHandler(filters.TEXT & ~filters.COMMAND & ~filters.Regex(f"^{re.escape(BTN_CANCEL)}$"), file_edit_caption_receive)
            ],
        },
        fallbacks=common_fallbacks,
        allow_reentry=True,
    )

    # Conversation 10: Admin Set Custom Key
    admin_key_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(admin_key_custom_start, pattern="^admin:key_custom$")],
        states={
            STATE_ADMIN_SET_KEY: [
                MessageHandler(filters.TEXT & ~filters.COMMAND & ~filters.Regex(f"^{re.escape(BTN_CANCEL)}$"), admin_key_custom_receive)
            ],
        },
        fallbacks=common_fallbacks,
        allow_reentry=True,
    )

    # Register Conversations FIRST so active state handlers catch text before fallback menu buttons
    for conv in (
        access_conv,
        tx_add_conv,
        tx_edit_conv,
        loan_add_conv,
        loan_edit_conv,
        folder_create_conv,
        folder_rename_conv,
        file_upload_conv,
        file_edit_conv,
        admin_key_conv,
    ):
        app.add_handler(conv)

    # Reply Keyboard Menu Handlers
    app.add_handler(MessageHandler(filters.Regex(f"^{re.escape(BTN_MONEY)}$"), money_menu_handler))
    app.add_handler(MessageHandler(filters.Regex(f"^{re.escape(BTN_LOANS)}$"), loan_menu_handler))
    app.add_handler(MessageHandler(filters.Regex(f"^{re.escape(BTN_RECAP)}$"), monthly_recap_handler))
    app.add_handler(MessageHandler(filters.Regex(f"^{re.escape(BTN_FILES)}$"), folders_list_handler))
    app.add_handler(MessageHandler(filters.Regex(f"^{re.escape(BTN_ADMIN)}$"), admin_home_handler))
    app.add_handler(MessageHandler(filters.Regex(f"^{re.escape(BTN_CANCEL)}$"), cancel_action))

    # Inline Menu Navigation Callbacks
    app.add_handler(CallbackQueryHandler(menu_home_callback, pattern="^menu:home$"))
    app.add_handler(CallbackQueryHandler(money_menu_handler, pattern="^menu:money$"))
    app.add_handler(CallbackQueryHandler(loan_menu_handler, pattern="^menu:loans$"))
    app.add_handler(CallbackQueryHandler(cancel_standalone_callback, pattern="^conv:cancel$"))

    # Money Callbacks
    app.add_handler(CallbackQueryHandler(tx_list_callback, pattern="^tx:list:"))
    app.add_handler(CallbackQueryHandler(tx_view_callback, pattern="^tx:view:\\d+$"))
    app.add_handler(CallbackQueryHandler(tx_delete_callback, pattern="^tx:(delask|delok):\\d+$"))

    # Loan Callbacks
    app.add_handler(CallbackQueryHandler(loan_summary_callback, pattern="^loan:summary$"))
    app.add_handler(CallbackQueryHandler(loan_list_callback, pattern="^loan:list:"))
    app.add_handler(CallbackQueryHandler(loan_view_callback, pattern="^loan:view:\\d+$"))
    app.add_handler(CallbackQueryHandler(loan_toggle_settled, pattern="^loan:toggle:\\d+$"))
    app.add_handler(CallbackQueryHandler(loan_delete_callback, pattern="^loan:(delask|delok):\\d+$"))

    # Monthly Recap Callback
    app.add_handler(CallbackQueryHandler(monthly_recap_handler, pattern="^recap:show:"))

    # Folder & File Callbacks
    app.add_handler(CallbackQueryHandler(folders_list_handler, pattern="^folders:list:\\d+$"))
    app.add_handler(CallbackQueryHandler(folder_open_callback, pattern="^folder:open:\\d+:\\d+$"))
    app.add_handler(CallbackQueryHandler(folder_delete_callback, pattern="^folder:(delask|delok):\\d+$"))
    app.add_handler(CallbackQueryHandler(file_view_callback, pattern="^file:view:\\d+$"))
    app.add_handler(CallbackQueryHandler(file_send_callback, pattern="^file:send:\\d+$"))
    app.add_handler(CallbackQueryHandler(file_delete_callback, pattern="^file:(delask|delok):\\d+$"))

    # Admin Callbacks
    app.add_handler(CallbackQueryHandler(admin_home_handler, pattern="^admin:home$"))
    app.add_handler(CallbackQueryHandler(admin_key_view, pattern="^admin:key_view$"))
    app.add_handler(CallbackQueryHandler(admin_key_generate, pattern="^admin:key_gen$"))
    app.add_handler(CallbackQueryHandler(admin_users_list, pattern="^admin:users:\\d+$"))
    app.add_handler(CallbackQueryHandler(admin_user_manage, pattern="^admin:(uview|ublock|uunblock|urevoke):\\d+$"))
    app.add_handler(CallbackQueryHandler(admin_stats_handler, pattern="^admin:stats$"))
    app.add_handler(CallbackQueryHandler(admin_backup_handler, pattern="^admin:backup$"))

    # Catch-all text handler (supports direct Access Key entry without /start)
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, unknown_text_handler))

    # Global Error Handler
    app.add_error_handler(error_handler)
    return app


class _HealthHandler(BaseHTTPRequestHandler):
    """Minimal HTTP health-check endpoint so Render Free Web Service stays happy."""

    def do_GET(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"OK - Personal Telegram Bot is running")

    def do_HEAD(self) -> None:
        self.send_response(200)
        self.end_headers()

    def log_message(self, format: str, *args: Any) -> None:
        return  # Keep logs clean


def start_health_server_if_needed() -> None:
    """Start a daemon HTTP server only when PORT env var is set (e.g., Render Web Service)."""
    port_raw = os.getenv("PORT", "").strip()
    if not port_raw:
        return
    try:
        port = int(port_raw)
    except ValueError:
        logger.warning("Invalid PORT value: %s", port_raw)
        return

    server = ThreadingHTTPServer(("0.0.0.0", port), _HealthHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    logger.info("Health-check HTTP server listening on port %s", port)


def main() -> None:
    if BOT_TOKEN == "YOUR_TOKEN" or not BOT_TOKEN.strip():
        raise SystemExit(
            "ERROR: Please set BOT_TOKEN in Render Environment Variables (or at the top of bot.py)."
        )

    db_dir = os.path.dirname(os.path.abspath(DB_PATH))
    if db_dir and not os.path.exists(db_dir):
        os.makedirs(db_dir, exist_ok=True)

    init_db()
    key_info = get_access_key_info()
    print("=" * 52)
    print("Personal Telegram Bot is starting...")
    print(f"Database       : {DB_PATH}")
    print(f"Admin Username : @{ADMIN_USERNAME.lstrip('@')}")
    print(f"Admin User ID  : {get_effective_admin_id() or 'Will auto-bind on first @' + ADMIN_USERNAME.lstrip('@') + ' /start'}")
    print(f"Access Key v{key_info['key_version']}  : {key_info['access_key']}")
    print("=" * 52)

    start_health_server_if_needed()
    app = build_application()
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
