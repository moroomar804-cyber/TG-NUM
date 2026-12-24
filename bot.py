import os
import sqlite3
import logging
from typing import Any, Dict, List, Optional, Tuple
import requests
import telebot
from telebot import types

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
NUMBERS_API_KEY = os.getenv("NUMBERS_API_KEY", "").strip()
DEFAULT_API_URL = "https://tgsharkapi.store/api"
RAW_API_URL = os.getenv("NUMBERS_API_URL", DEFAULT_API_URL).strip()
ADMIN_ID = int(os.getenv("ADMIN_ID", "0") or "0")
DB_PATH = os.getenv("DB_PATH", "tg_num.db")

if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN is missing. Set it via environment variable.")

bot = telebot.TeleBot(BOT_TOKEN, parse_mode="HTML")

# ---------------- SQLite Persistence ----------------
def init_db() -> None:
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            balance REAL NOT NULL DEFAULT 0.0,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            service_code TEXT NOT NULL,
            country_code TEXT NOT NULL,
            price REAL NOT NULL,
            external_id TEXT,
            phone TEXT,
            sms_code TEXT,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS topups (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            amount REAL NOT NULL,
            note TEXT,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.commit()
    conn.close()


def db_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def ensure_user(user_id: int, username: Optional[str] = None) -> None:
    with db_conn() as conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO users (user_id, username, balance)
            VALUES (?, ?, 0.0)
            """,
            (user_id, username or ""),
        )
        if username:
            conn.execute(
                "UPDATE users SET username = ? WHERE user_id = ?",
                (username, user_id),
            )
        conn.commit()


def get_balance(user_id: int) -> float:
    ensure_user(user_id)
    with db_conn() as conn:
        row = conn.execute(
            "SELECT balance FROM users WHERE user_id = ?", (user_id,)
        ).fetchone()
        return float(row["balance"]) if row else 0.0


def add_balance(user_id: int, delta: float) -> float:
    ensure_user(user_id)
    with db_conn() as conn:
        conn.execute(
            "UPDATE users SET balance = ROUND(balance + ?, 4) WHERE user_id = ?",
            (delta, user_id),
        )
        conn.commit()
    return get_balance(user_id)


def deduct_balance_atomic(user_id: int, amount: float) -> bool:
    ensure_user(user_id)
    with db_conn() as conn:
        cur = conn.execute(
            """
            UPDATE users
            SET balance = ROUND(balance - ?, 4)
            WHERE user_id = ? AND balance >= ?
            """,
            (amount, user_id, amount),
        )
        conn.commit()
        return cur.rowcount > 0


# ---------------- Provider API Client ----------------
def normalize_api_base(url: str) -> str:
    cleaned = (url or DEFAULT_API_URL).strip().rstrip("/")
    if cleaned.endswith("/docs"):
        cleaned = cleaned[:-5] + "/api"
    return cleaned


API_BASE = normalize_api_base(RAW_API_URL)


def call_provider(action: str, extra: Optional[Dict[str, Any]] = None) -> Tuple[bool, Any]:
    if not NUMBERS_API_KEY:
        return False, "NUMBERS_API_KEY غير مضبوط."

    params: Dict[str, Any] = {"api_key": NUMBERS_API_KEY, "action": action}
    if extra:
        params.update(extra)

    candidates = [
        f"{API_BASE}/v2",
        API_BASE,
        "https://tgsharkapi.store/api/v2",
    ]
    last_err = "تعذر الاتصال بالمزود."

    for endpoint in candidates:
        try:
            resp = requests.get(endpoint, params=params, timeout=15)
            if resp.status_code == 404:
                continue
            resp.raise_for_status()
            try:
                data = resp.json()
            except ValueError:
                data = resp.text.strip()
            return True, data
        except requests.RequestException as exc:
            last_err = str(exc)

    return False, last_err


# ---------------- UI Keyboards ----------------
def main_menu() -> types.ReplyKeyboardMarkup:
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True)
    kb.row("🛒 شراء رقم", "💰 رصيدي")
    kb.row("💳 طلب شحن", "📦 طلباتي")
    kb.row("ℹ️ حالة المزود")
    return kb


def is_admin(user_id: int) -> bool:
    return ADMIN_ID != 0 and user_id == ADMIN_ID


# ---------------- Bot Handlers ----------------
@bot.message_handler(commands=["start"])
def handle_start(message: types.Message) -> None:
    uid = message.from_user.id
    ensure_user(uid, message.from_user.username)
    bal = get_balance(uid)
    bot.send_message(
        message.chat.id,
        f"أهلاً بك في <b>TG NUM</b> 👋\n"
        f"رصيدك الحالي: <b>{bal:.2f}</b>\n"
        f"المزود النشط: <code>{API_BASE}</code>",
        reply_markup=main_menu(),
    )


@bot.message_handler(func=lambda m: m.text == "💰 رصيدي")
def handle_balance(message: types.Message) -> None:
    uid = message.from_user.id
    bal = get_balance(uid)
    bot.send_message(message.chat.id, f"💰 رصيدك المحفوظ في قاعدة البيانات: <b>{bal:.2f}</b>")


@bot.message_handler(func=lambda m: m.text == "ℹ️ حالة المزود")
def handle_provider_status(message: types.Message) -> None:
    ok, data = call_provider("getBalance")
    if ok:
        bot.send_message(
            message.chat.id,
            f"✅ الاتصال بالمزود ناجح:\n<pre>{str(data)[:1500]}</pre>",
        )
    else:
        bot.send_message(
            message.chat.id,
            f"⚠️ تعذر التحقق من المزود:\n<code>{data}</code>",
        )


@bot.message_handler(func=lambda m: m.text == "💳 طلب شحن")
def handle_topup_prompt(message: types.Message) -> None:
    msg = bot.send_message(
        message.chat.id,
        "أرسل مبلغ الشحن المطلوب (مثال: <code>50</code>) أو اكتب ملاحظة الدفع بعده:",
    )
    bot.register_next_step_handler(msg, save_topup_request)


def save_topup_request(message: types.Message) -> None:
    uid = message.from_user.id
    text = (message.text or "").strip()
    parts = text.split(maxsplit=1)
    try:
        amount = float(parts[0])
        if amount <= 0:
            raise ValueError()
    except Exception:
        bot.send_message(message.chat.id, "❌ اكتب رقماً صحيحاً أكبر من الصفر.")
        return

    note = parts[1] if len(parts) > 1 else ""
    with db_conn() as conn:
        cur = conn.execute(
            "INSERT INTO topups (user_id, amount, note, status) VALUES (?, ?, ?, 'pending')",
            (uid, amount, note),
        )
        topup_id = cur.lastrowid
        conn.commit()

    bot.send_message(
        message.chat.id,
        f"✅ تم تسجيل طلب الشحن رقم <b>#{topup_id}</b> بقيمة <b>{amount:.2f}</b> (بانتظار مراجعة الأدمن).",
    )
    if ADMIN_ID:
        try:
            bot.send_message(
                ADMIN_ID,
                f"📥 طلب شحن جديد <b>#{topup_id}</b>\n"
                f"المستخدم: <code>{uid}</code>\n"
                f"المبلغ: <b>{amount:.2f}</b>\n"
                f"ملاحظة: {note or '-'}\n"
                f"للموافقة: <code>/approve_topup {topup_id}</code>",
            )
        except Exception as exc:
            logging.warning("Failed notifying admin: %s", exc)


@bot.message_handler(commands=["approve_topup"])
def handle_approve_topup(message: types.Message) -> None:
    if not is_admin(message.from_user.id):
        return
    parts = (message.text or "").split()
    if len(parts) != 2 or not parts[1].isdigit():
        bot.send_message(message.chat.id, "الاستخدام: <code>/approve_topup ID</code>")
        return

    topup_id = int(parts[1])
    with db_conn() as conn:
        row = conn.execute(
            "SELECT * FROM topups WHERE id = ?", (topup_id,)
        ).fetchone()
        if not row:
            bot.send_message(message.chat.id, "❌ الطلب غير موجود.")
            return
        if row["status"] != "pending":
            bot.send_message(message.chat.id, f"ℹ️ حالة الطلب بالفعل: {row['status']}")
            return
        conn.execute(
            "UPDATE topups SET status = 'approved' WHERE id = ?", (topup_id,)
        )
        conn.commit()

    new_bal = add_balance(int(row["user_id"]), float(row["amount"]))
    bot.send_message(
        message.chat.id,
        f"✅ تمت الموافقة على الشحن #{topup_id}. رصيد المستخدم الآن: <b>{new_bal:.2f}</b>",
    )
    try:
        bot.send_message(
            int(row["user_id"]),
            f"🎉 تمت الموافقة على شحن رصيدك بقيمة <b>{float(row['amount']):.2f}</b>.\n"
            f"رصيدك الحالي: <b>{new_bal:.2f}</b>",
        )
    except Exception:
        pass


@bot.message_handler(func=lambda m: m.text == "🛒 شراء رقم")
def handle_buy_prompt(message: types.Message) -> None:
    msg = bot.send_message(
        message.chat.id,
        "أرسل بيانات الطلب بالصيغة:\n"
        "<code>كود_الدولة السعر</code>\n"
        "مثال: <code>eg 25</code>",
    )
    bot.register_next_step_handler(msg, process_buy_order)


def process_buy_order(message: types.Message) -> None:
    uid = message.from_user.id
    parts = (message.text or "").strip().split()
    if len(parts) != 2:
        bot.send_message(message.chat.id, "❌ الصيغة غير صحيحة. مثال: <code>eg 25</code>")
        return

    country_code = parts[0].lower()
    try:
        price = float(parts[1])
        if price <= 0:
            raise ValueError()
    except Exception:
        bot.send_message(message.chat.id, "❌ السعر يجب أن يكون رقماً موجباً.")
        return

    if not deduct_balance_atomic(uid, price):
        bot.send_message(
            message.chat.id,
            f"❌ رصيدك غير كافٍ. رصيدك الحالي: <b>{get_balance(uid):.2f}</b>",
        )
        return

    ok, data = call_provider("getNumber", {"country": country_code, "service": "tg"})
    phone = None
    ext_id = None
    status = "pending"

    if ok and isinstance(data, dict):
        phone = str(data.get("phone") or data.get("number") or "")
        ext_id = str(data.get("id") or data.get("activation_id") or "")
        if phone:
            status = "active"

    with db_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO orders (user_id, service_code, country_code, price, external_id, phone, status)
            VALUES (?, 'tg', ?, ?, ?, ?, ?)
            """,
            (uid, country_code, price, ext_id, phone, status),
        )
        order_id = cur.lastrowid
        conn.commit()

    if phone:
        bot.send_message(
            message.chat.id,
            f"✅ تم حجز الرقم للطلب <b>#{order_id}</b>\n"
            f"الرقم: <code>{phone}</code>\n"
            f"الرصيد المتبقي: <b>{get_balance(uid):.2f}</b>",
        )
    else:
        bot.send_message(
            message.chat.id,
            f"⏳ تم تسجيل الطلب <b>#{order_id}</b> وخصم <b>{price:.2f}</b>.\n"
            f"رد المزود: <code>{str(data)[:600]}</code>",
        )


@bot.message_handler(func=lambda m: m.text == "📦 طلباتي")
def handle_orders(message: types.Message) -> None:
    uid = message.from_user.id
    with db_conn() as conn:
        rows = conn.execute(
            """
            SELECT id, country_code, price, phone, status, created_at
            FROM orders WHERE user_id = ? ORDER BY id DESC LIMIT 10
            """,
            (uid,),
        ).fetchall()

    if not rows:
        bot.send_message(message.chat.id, "لا توجد طلبات مسجلة حتى الآن.")
        return

    lines = ["📦 <b>آخر 10 طلبات:</b>"]
    for r in rows:
        lines.append(
            f"• #{r['id']} | {r['country_code']} | {r['price']:.2f} | "
            f"{r['status']} | <code>{r['phone'] or '-'}</code>"
        )
    bot.send_message(message.chat.id, "\n".join(lines))


if __name__ == "__main__":
    init_db()
    logging.info("TG-NUM bot started. DB=%s API_BASE=%s", DB_PATH, API_BASE)
    bot.infinity_polling(skip_pending=True, timeout=30, long_polling_timeout=30)
