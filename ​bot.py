import os
import random
import re
import threading
import time
import uuid
import telebot
from telebot import types
import requests

# التوكن والـ API والمفتاح الجديد (مع دعم overrides من Environment Variables)
BOT_TOKEN = os.getenv(
    "BOT_TOKEN",
    "9080185977:AAFLc3mkp-U2jiNu4Sl1cYxN5jC98GY4NdE"
).strip()
API_URL = os.getenv(
    "NUMBERS_API_URL",
    "https://tg-store-bot-production.up.railway.app/api/v2"
).strip()
API_KEY = os.getenv(
    "NUMBERS_API_KEY",
    "sk_FhpUKbx8R9IImXwDHqhTk86us1eX9nYn1Bs3oBakmbk"
).strip()

BOT_NAME = "TG NUM"
ADMIN_ID = 9039181421

if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN غير مضبوط في Environment Variables")

if not API_KEY:
    raise RuntimeError("NUMBERS_API_KEY غير مضبوط في Environment Variables")

ACTIVATIONS_CHANNEL = os.getenv("ACTIVATIONS_CHANNEL", "").strip()

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
WELCOME_PHOTO = os.getenv("WELCOME_PHOTO", "").strip()
WELCOME_PHOTO_PATH = os.path.join(BASE_DIR, "welcome.jpg")

bot = telebot.TeleBot(BOT_TOKEN, parse_mode="HTML")

# قاعدة البيانات المؤقتة (مفاتيح المستخدمين كلها int)
users_db = {}
deposits = {}
pending_deposits = {}
admin_state = {}
awaiting_input = {}
orders_meta = {}
captcha_challenges = {}
captcha_last_sent = {}

FRUIT_CAPTCHA_ITEMS = [
    ("🍎", "تفاحة"),
    ("🍌", "موزة"),
    ("🍊", "برتقالة"),
    ("🍇", "عنب"),
    ("🍓", "فراولة"),
    ("🍉", "بطيخة"),
    ("🍍", "أناناس"),
    ("🥝", "كيوي"),
]

services_cache = {"data": None, "timestamp": 0}
CACHE_TTL = 600
_cache_lock = threading.Lock()

MAX_BUTTONS = 8
MIN_BASE_RATE = 0.05
MAX_BASE_RATE = 0.50
MIN_DEPOSIT = 0.05
REFERRAL_REWARD = 0.0  # تم إلغاء مكافأة الإحالة

CATEGORIES = [
    "🛒 حسابات تيليجرام جاهزة",
    "🔑 جلسات تيليجرام",
]

CATEGORY_PROFIT = {
    "🛒 حسابات تيليجرام جاهزة": 0.07,
    "🔑 جلسات تيليجرام": 0.07,
}

CATEGORY_KEYWORDS = {
    "🛒 حسابات تيليجرام جاهزة": [
        "telegram account", "telegram accounts",
        "account", "ready account", "حساب", "جاهز"
    ],
    "🔑 جلسات تيليجرام": [
        "session", "tdata", "string session",
        "جلسة", "جلسات", "otp", "code via api"
    ],
}

TELEGRAM_ONLY_KEYWORDS = [
    "telegram", "tdata", "session", "otp", "2fa",
    "تيليجرام", "تليجرام", "حساب", "جلسة", "جلسات"
]

PAYMENT_METHODS = {
    "binance": "🟠 Binance",
    "bybit": "🟡 Bybit",
    "cwallet": "💳 Cwallet",
    "faucetpay": "💰 FaucetPay",
    "usdt_bep20": "🟢 USDT BEP20",
    "usdt_trc20": "🔴 USDT TRC20",
    "usdt_ton": "💎 USDT TON / GRAM",
    "litecoin": "Ł Litecoin",
}

PAYMENT_DETAILS = {
    "binance": "Binance ID: 1152792072",
    "bybit": "Bybit UID: 592281473",
    "cwallet": "Cwallet ID: 166380039",
    "faucetpay": "FaucetPay: joahmed09099",
    "usdt_bep20": "0x9bd845dfc09625baf27b5cec9395d7d5d8c791ab",
    "usdt_trc20": "TNDfJSPdYxAhWLibJm1bkEgDAkozfh5pyG",
    "usdt_ton": "UQAKVU1GidE5-JXoAhovCbVO-Df_7MuobkIFTuxS_hXOibd7",
    "litecoin": "LgAGKf5uDuqhCtqKmEuVSZr2fVMC4TRQsz",
}


# ==============================
# دوال مساعدة
# ==============================

def get_user(user_id: int) -> dict:
    user_id = int(user_id)
    if user_id not in users_db:
        users_db[user_id] = {
            "balance": 0.0,
            "banned": False,
            "subscriptions": [],
            "captcha_verified": False,
            "referred_by": None,
            "referrals_count": 0,
        }
    else:
        users_db[user_id].setdefault("referred_by", None)
        users_db[user_id].setdefault("referrals_count", 0)
    return users_db[user_id]


def is_admin(user_id: int) -> bool:
    return int(user_id) == ADMIN_ID


def is_banned(user_id: int) -> bool:
    return get_user(user_id).get("banned", False)


def get_item_rate(item: dict):
    if not isinstance(item, dict):
        return None
    if "rate" in item and item["rate"] is not None:
        return item["rate"]
    if "price" in item and item["price"] is not None:
        return item["price"]
    return None


def parse_price(raw_val) -> float:
    return float(str(raw_val if raw_val is not None else "0").replace("$", "").strip())


def calc_price(base_price: float, category_text: str = "") -> float:
    base = float(base_price)
    profit = CATEGORY_PROFIT.get(category_text, 0.07)
    return round(base + profit, 2)


def _item_haystack(item: dict) -> str:
    name = str(item.get("name", "")).lower()
    category = str(item.get("category", "")).lower()
    service_type = str(item.get("type", "")).lower()
    return f"{name} {category} {service_type}"


def is_telegram_item(item: dict) -> bool:
    if not isinstance(item, dict):
        return False
    haystack = _item_haystack(item)
    return any(word.lower() in haystack for word in TELEGRAM_ONLY_KEYWORDS)


def matches_category(item: dict, category_text: str) -> bool:
    if not is_telegram_item(item):
        return False

    keywords = CATEGORY_KEYWORDS.get(category_text, [])
    if not keywords:
        return False

    haystack = _item_haystack(item)
    return any(word.lower() in haystack for word in keywords)


def format_short_name(name: str, max_len: int = 45) -> str:
    clean = " ".join(str(name or "رقم تيليجرام").split())
    if len(clean) <= max_len:
        return clean
    return clean[:max_len - 1].rstrip() + "…"


def slugify_method_key(label: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "_", label.lower()).strip("_")
    if cleaned:
        return cleaned[:24]
    return f"pay_{uuid.uuid4().hex[:6]}"


def call_api(action: str, params: dict = None):
    payload = {"key": API_KEY, "action": action}
    if params:
        payload.update(params)

    try:
        response = requests.post(API_URL, data=payload, timeout=15)
        response.raise_for_status()
        return response.json()
    except requests.Timeout:
        print(f"API Timeout: {action}", flush=True)
        return {"error": "انتهت مهلة الاتصال بالسيرفر"}
    except Exception as error:
        print(f"API Error ({action}): {error}", flush=True)
        return {"error": "تعذر الاتصال بالمزود"}


def get_cached_services(force_refresh: bool = False, allow_live_fetch: bool = True):
    now = time.time()

    with _cache_lock:
        has_cache = services_cache["data"] is not None
        fresh = has_cache and (now - services_cache["timestamp"] < CACHE_TTL)

        if not force_refresh and fresh:
            return services_cache["data"]

        if not allow_live_fetch:
            return services_cache["data"]

    data = call_api("services")
    print(f"[DEBUG] services type={type(data).__name__}, preview={str(data)[:250]}", flush=True)

    with _cache_lock:
        if isinstance(data, list):
            services_cache["data"] = data
            services_cache["timestamp"] = now
            return data

        if services_cache["data"] is not None:
            return services_cache["data"]

    return data


def _background_cache_loop():
    while True:
        try:
            get_cached_services(force_refresh=True, allow_live_fetch=True)
        except Exception as error:
            print(f"Cache error: {error}", flush=True)
        time.sleep(CACHE_TTL)


def get_all_telegram_services(include_free: bool = True):
    data = get_cached_services(allow_live_fetch=False)
    if not isinstance(data, list):
        return []

    unique = {}
    for idx, item in enumerate(data):
        if not isinstance(item, dict) or not is_telegram_item(item):
            continue
        service_id = item.get("service", item.get("id", idx))
        if service_id is None:
            continue
        if not include_free:
            try:
                price = parse_price(get_item_rate(item))
            except (ValueError, TypeError):
                continue
            if price <= 0:
                continue
        unique[str(service_id)] = item

    return list(unique.values())


def send_captcha(chat_id: int, user_id: int, force: bool = False):
    now = time.time()
    if not force and user_id in captcha_challenges and (now - captcha_last_sent.get(user_id, 0) < 15):
        return

    target_emoji, target_name = random.choice(FRUIT_CAPTCHA_ITEMS)
    distractors = [item for item in FRUIT_CAPTCHA_ITEMS if item[0] != target_emoji]
    choices = [target_emoji] + [item[0] for item in random.sample(distractors, 2)]
    random.shuffle(choices)

    captcha_challenges[user_id] = target_emoji
    captcha_last_sent[user_id] = now

    kb = types.InlineKeyboardMarkup(row_width=3)
    kb.add(*[
        types.InlineKeyboardButton(emoji, callback_data=f"cap|{emoji}")
        for emoji in choices
    ])

    bot.send_message(
        chat_id,
        "🤖 <b>تحقق الكابتشا</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"اختر: <b>{target_emoji} {target_name}</b> للمتابعة:",
        reply_markup=kb
    )


def guard_user(message) -> bool:
    user_id = message.from_user.id
    user = get_user(user_id)

    if user.get("banned"):
        bot.send_message(message.chat.id, "🚫 تم حظر حسابك من استخدام البوت.")
        return False

    if not is_admin(user_id) and not user.get("captcha_verified"):
        send_captcha(message.chat.id, user_id)
        return False

    return True


# ==============================
# القوائم والترحيب
# ==============================

def main_menu(user_id: int):
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    kb.add("🛒 حسابات تيليجرام جاهزة", "🔑 جلسات تيليجرام")
    kb.add("💰 شحن الرصيد", "🔗 رابط الإحالة")
    kb.add("👤 حسابي")

    if is_admin(user_id):
        kb.add("🛠 لوحة الإدارة")

    return kb


def admin_menu():
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    kb.add("📊 الإحصائيات", "⏳ طلبات الشحن")
    kb.add("💰 رصيد المزود", "🔄 تحديث كاش الخدمات")
    kb.add("➕ إضافة وسيلة دفع", "🗑 حذف وسيلة دفع")
    kb.add("➕ إضافة رصيد", "➖ خصم رصيد")
    kb.add("📣 رسالة للمستخدمين", "🔍 بيانات مستخدم")
    kb.add("🚫 حظر مستخدم", "✅ إلغاء حظر مستخدم")
    kb.add("🔙 القائمة الرئيسية")
    return kb


def send_welcome_message(chat_id: int, user_id: int):
    user = get_user(user_id)
    caption = (
        f"✨ <b>أهلاً بك في {BOT_NAME}</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "📱 متجر أرقام وحسابات تيليجرام\n"
        f"🆔 معرفك: <code>{user_id}</code>\n"
        f"💰 رصيدك: <b>${user['balance']:.2f}</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "اختر القسم المطلوب:"
    )

    if os.path.exists(WELCOME_PHOTO_PATH):
        try:
            with open(WELCOME_PHOTO_PATH, "rb") as photo:
                bot.send_photo(
                    chat_id,
                    photo,
                    caption=caption,
                    reply_markup=main_menu(user_id)
                )
            return
        except Exception as error:
            print(f"Welcome photo file error: {error}", flush=True)

    if WELCOME_PHOTO:
        try:
            bot.send_photo(
                chat_id,
                WELCOME_PHOTO,
                caption=caption,
                reply_markup=main_menu(user_id)
            )
            return
        except Exception as error:
            print(f"Welcome photo url error: {error}", flush=True)

    bot.send_message(
        chat_id,
        caption,
        reply_markup=main_menu(user_id)
    )


# ==============================
# البداية والكابتشا وحسابي والإحالة
# ==============================

@bot.message_handler(commands=["start"])
def start(message):
    user_id = message.from_user.id
    pending_deposits.pop(user_id, None)
    awaiting_input.pop(user_id, None)
    admin_state.pop(user_id, None)

    is_new = user_id not in users_db
    user = get_user(user_id)

    parts = (message.text or "").split(maxsplit=1)
    ref_arg = parts[1].strip() if len(parts) > 1 else ""

    if is_new and ref_arg.startswith("ref_"):
        raw_ref_id = ref_arg.replace("ref_", "", 1).strip()
        if raw_ref_id.isdigit():
            referrer_id = int(raw_ref_id)
            if referrer_id != user_id and not get_user(referrer_id).get("banned"):
                referrer = get_user(referrer_id)
                user["referred_by"] = referrer_id
                referrer["referrals_count"] = referrer.get("referrals_count", 0) + 1
                if REFERRAL_REWARD > 0:
                    referrer["balance"] = round(referrer["balance"] + REFERRAL_REWARD, 4)
                try:
                    bot.send_message(
                        referrer_id,
                        "🎁 <b>إحالة جديدة ناجحة!</b>\n"
                        "━━━━━━━━━━━━━━━━━━\n"
                        f"👤 العضو الجديد: <code>{user_id}</code>\n"
                        f"👥 إجمالي إحالاتك: <b>{referrer['referrals_count']}</b>"
                    )
                except Exception:
                    pass

    if is_new and not is_admin(user_id):
        try:
            bot.send_message(
                ADMIN_ID,
                f"🆕 مستخدم جديد\n"
                f"الاسم: {message.from_user.first_name}\n"
                f"ID: <code>{user_id}</code>\n"
                f"إجمالي المستخدمين: {len(users_db)}"
            )
        except Exception:
            pass

    if not guard_user(message):
        return

    send_welcome_message(message.chat.id, user_id)


@bot.callback_query_handler(func=lambda call: call.data.startswith("cap|"))
def handle_captcha(call):
    user_id = call.from_user.id
    if is_banned(user_id):
        bot.answer_callback_query(call.id, "حسابك محظور", show_alert=True)
        return

    expected = captcha_challenges.get(user_id)
    if expected is None:
        bot.answer_callback_query(call.id, "انتهت صلاحية الكابتشا، أرسل /start", show_alert=True)
        return

    chosen = call.data.split("|", 1)[1]
    if not chosen:
        bot.answer_callback_query(call.id, "اختيار غير صحيح", show_alert=True)
        return

    if chosen != expected:
        bot.answer_callback_query(call.id, "❌ اختيار خاطئ، حاول مرة أخرى", show_alert=True)
        try:
            bot.delete_message(call.message.chat.id, call.message.message_id)
        except Exception:
            pass
        send_captcha(call.message.chat.id, user_id, force=True)
        return

    captcha_challenges.pop(user_id, None)
    captcha_last_sent.pop(user_id, None)
    get_user(user_id)["captcha_verified"] = True
    bot.answer_callback_query(call.id, "✅ تم التحقق بنجاح")

    try:
        bot.delete_message(call.message.chat.id, call.message.message_id)
    except Exception:
        pass

    if not guard_user(call.message):
        return

    send_welcome_message(call.message.chat.id, user_id)


@bot.message_handler(func=lambda m: m.text == "🔗 رابط الإحالة")
def referral_link_handler(message):
    if not guard_user(message):
        return

    user_id = message.from_user.id
    user = get_user(user_id)
    bot_username = bot.get_me().username
    ref_link = f"https://t.me/{bot_username}?start=ref_{user_id}"

    bot.send_message(
        message.chat.id,
        f"🔗 <b>رابط الإحالة — {BOT_NAME}</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"👥 عدد إحالاتك: <b>{user.get('referrals_count', 0)}</b>\n\n"
        "شارك رابطك الخاص مع أصدقائك:\n"
        f"<code>{ref_link}</code>"
    )


@bot.message_handler(func=lambda m: m.text == "👤 حسابي")
def my_account(message):
    if not guard_user(message):
        return

    user_id = message.from_user.id
    user = get_user(user_id)

    bot.send_message(
        message.chat.id,
        "👤 <b>معلومات حسابك</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"🆔 الآيدي: <code>{user_id}</code>\n"
        f"💰 الرصيد: <b>${user['balance']:.2f}</b>\n"
        f"👥 الإحالات: <b>{user.get('referrals_count', 0)}</b>\n"
        f"⭐ الاشتراكات: {len(user.get('subscriptions', []))}"
    )


# ==============================
# عرض الأقسام وأرقام تيليجرام
# ==============================

def show_services_page(chat_id, message_id, cat_idx, page=0):
    if not 0 <= cat_idx < len(CATEGORIES):
        return

    category_text = CATEGORIES[cat_idx]
    data = get_cached_services(allow_live_fetch=False)

    if not isinstance(data, list):
        bot.edit_message_text(
            "⏳ جاري تحميل أرقام تيليجرام، حاول بعد ثوانٍ.",
            chat_id,
            message_id
        )
        return

    filtered = [
        item for item in data
        if isinstance(item, dict) and matches_category(item, category_text)
    ]

    unique = {}
    for item in filtered:
        service_id = item.get("service", item.get("id"))
        if service_id is None:
            continue
        try:
            price = parse_price(get_item_rate(item))
        except (ValueError, TypeError):
            continue
        if price < MIN_BASE_RATE or price > MAX_BASE_RATE:
            continue
        unique[str(service_id)] = item

    services = sorted(
        unique.values(),
        key=lambda x: parse_price(get_item_rate(x))
    )

    if not services:
        bot.edit_message_text(
            f"📭 لا توجد أرقام رخيصة متاحة حالياً في قسم:\n{category_text}",
            chat_id,
            message_id
        )
        return

    total = len(services)
    total_pages = (total + MAX_BUTTONS - 1) // MAX_BUTTONS

    if page < 0 or page >= total_pages:
        return

    start_idx = page * MAX_BUTTONS
    page_services = services[start_idx:start_idx + MAX_BUTTONS]

    kb = types.InlineKeyboardMarkup(row_width=1)

    for item in page_services:
        service_id = str(item.get("service", item.get("id")))
        callback = f"buy|{cat_idx}|{service_id}"
        if len(callback.encode("utf-8")) > 64:
            continue

        base_price = parse_price(get_item_rate(item))
        final_price = calc_price(base_price, category_text)
        name = format_short_name(item.get("name", "رقم تيليجرام"), 40)

        kb.add(
            types.InlineKeyboardButton(
                f"{name} — ${final_price:.2f}",
                callback_data=callback
            )
        )

    navigation = []
    if page > 0:
        navigation.append(
            types.InlineKeyboardButton(
                "⬅️ السابق",
                callback_data=f"svcpg|{cat_idx}|{page - 1}"
            )
        )
    if page + 1 < total_pages:
        navigation.append(
            types.InlineKeyboardButton(
                "التالي ➡️",
                callback_data=f"svcpg|{cat_idx}|{page + 1}"
            )
        )

    if navigation:
        kb.row(*navigation)

    bot.edit_message_text(
        f"📌 <b>{category_text}</b> (مرتبة من الأرخص)\n"
        f"📱 عدد العناصر: {total}\n"
        f"📄 الصفحة: {page + 1} من {total_pages}\n\n"
        "اختر الرقم أو الخدمة المطلوبة:",
        chat_id,
        message_id,
        reply_markup=kb
    )


@bot.message_handler(commands=["raw5"])
def raw_five_services(message):
    if not is_admin(message.from_user.id):
        return

    data = get_cached_services(allow_live_fetch=False)
    if not isinstance(data, list) or not data:
        bot.reply_to(message, "الكاش فارغ أو ليس قائمة.")
        return

    preview = []
    for item in data[:5]:
        preview.append(str(item)[:350])

    bot.send_message(message.chat.id, "\n\n".join(preview))


@bot.message_handler(commands=["dump_services"])
def dump_all_services(message):
    if not is_admin(message.from_user.id):
        return

    services = get_all_telegram_services(include_free=True)
    if not services:
        bot.reply_to(message, "لا توجد خدمات تيليجرام في الكاش.")
        return

    batch_size = 25
    for i in range(0, len(services), batch_size):
        batch = services[i:i + batch_size]
        lines = []
        for idx, item in enumerate(batch, start=i + 1):
            sid = item.get("service", item.get("id"))
            name = item.get("name", "")
            cat = item.get("category", "")
            rate = get_item_rate(item)
            lines.append(f"{idx}. [{sid}] {name} | {cat} | ${rate}")
        bot.send_message(message.chat.id, "\n".join(lines))
        time.sleep(0.4)


@bot.message_handler(func=lambda m: m.text in CATEGORIES)
def category_handler(message):
    if not guard_user(message):
        return

    cat_idx = CATEGORIES.index(message.text)
    wait = bot.send_message(message.chat.id, "⏳ جاري تحميل أرقام تيليجرام...")
    data = get_cached_services(allow_live_fetch=False)

    if not isinstance(data, list):
        threading.Thread(
            target=lambda: get_cached_services(force_refresh=True, allow_live_fetch=True),
            daemon=True
        ).start()

        bot.edit_message_text(
            "🔄 جاري تحديث الخدمات في الخلفية.\nاضغط على القسم مرة أخرى بعد ثوانٍ.",
            message.chat.id,
            wait.message_id
        )
        return

    show_services_page(message.chat.id, wait.message_id, cat_idx, 0)


@bot.callback_query_handler(func=lambda call: call.data.startswith("svcpg|"))
def services_pagination(call):
    parts = call.data.split("|")
    if len(parts) != 3:
        bot.answer_callback_query(call.id)
        return

    try:
        cat_idx = int(parts[1])
        page = int(parts[2])
    except ValueError:
        bot.answer_callback_query(call.id, "بيانات غير صحيحة", show_alert=True)
        return

    bot.answer_callback_query(call.id)
    show_services_page(call.message.chat.id, call.message.message_id, cat_idx, page)


# ==============================
# تنفيذ الطلبات واستخراج الرقم والكود
# ==============================

def _flatten_search_dicts(obj):
    found = []
    if isinstance(obj, dict):
        found.append(obj)
        for v in obj.values():
            found.extend(_flatten_search_dicts(v))
    elif isinstance(obj, list):
        for item in obj:
            found.extend(_flatten_search_dicts(item))
    return found


def _extract_order_details(api_data) -> dict:
    details = {
        "status": "",
        "phone": "",
        "code": "",
        "password": "",
    }
    if not isinstance(api_data, dict):
        return details

    dicts = _flatten_search_dicts(api_data)

    status_keys = ("status", "state")
    phone_keys = ("phone", "number", "tel", "mobile", "phone_number")
    code_keys = ("code", "otp", "sms", "login_code", "verification_code", "auth_code")
    pass_keys = ("password", "2fa", "two_fa", "pass")

    for d in dicts:
        for k in status_keys:
            if not details["status"] and d.get(k) not in (None, ""):
                details["status"] = str(d.get(k))
        for k in phone_keys:
            if not details["phone"] and d.get(k) not in (None, ""):
                details["phone"] = str(d.get(k))
        for k in code_keys:
            if not details["code"] and d.get(k) not in (None, ""):
                details["code"] = str(d.get(k))
        for k in pass_keys:
            if not details["password"] and d.get(k) not in (None, ""):
                details["password"] = str(d.get(k))

    return details


def _order_actions_keyboard(order_id):
    kb = types.InlineKeyboardMarkup(row_width=2)
    kb.add(
        types.InlineKeyboardButton(
            "📩 جلب الكود",
            callback_data=f"ord_code|{order_id}"
        ),
        types.InlineKeyboardButton(
            "📱 تحديث الرقم",
            callback_data=f"ord_num|{order_id}"
        )
    )
    return kb


def _format_order_message(order_id, service_name, price, balance, info: dict):
    status = info.get("status") or "تم الحجز"
    phone = info.get("phone") or "جاري التجهيز..."
    code = info.get("code") or "لم يصل بعد (سجّل بالرقم ثم اضغط جلب الكود)"
    password = info.get("password")

    lines = [
        "✅ <b>تم شراء رقم تيليجرام</b>",
        "━━━━━━━━━━━━━━━━━━",
        f"📱 الخدمة: <b>{service_name}</b>",
        f"🆔 رقم الطلب: <code>#{order_id}</code>",
        f"📊 الحالة: <b>{status}</b>",
        f"📞 الرقم: <code>{phone}</code>",
        f"🔐 الكود: <code>{code}</code>",
    ]
    if password:
        lines.append(f"🔑 كلمة المرور / 2FA: <code>{password}</code>")

    lines.extend([
        "━━━━━━━━━━━━━━━━━━",
        f"💵 السعر: <b>${price:.2f}</b>",
        f"💰 الرصيد المتبقي: <b>${balance:.2f}</b>",
        "",
        "1️⃣ أدخل الرقم في تيليجرام واطلب الكود.",
        "2️⃣ اضغط على <b>«📩 جلب الكود»</b> لاستلام الكود فوراً."
    ])
    return "\n".join(lines)


def _execute_order(
    chat_id,
    message_id,
    from_user,
    service_id,
    service_name,
    category_text,
    price,
    quantity=1
):
    user = get_user(from_user.id)

    if is_banned(from_user.id):
        return

    if user["balance"] < price:
        bot.send_message(
            chat_id,
            "❌ <b>رصيدك غير كافٍ</b>\n"
            f"المتاح: ${user['balance']:.2f}\n"
            f"المطلوب: ${price:.2f}"
        )
        return

    params = {
        "service": service_id,
        "quantity": quantity,
        "external_id": uuid.uuid4().hex[:16]
    }

    api_res = call_api("add", params)
    print(f"[DEBUG] add response: {api_res}", flush=True)

    if not isinstance(api_res, dict):
        bot.send_message(chat_id, "⚠️ لم يتم تنفيذ الطلب. لم يتم خصم رصيدك.")
        return

    if api_res.get("error") or not api_res.get("order"):
        error = api_res.get("error", "تعذر تنفيذ الطلب من المزود")
        bot.send_message(chat_id, f"⚠️ {error}\n💰 رصيدك لم يتغير.")
        return

    user["balance"] = round(user["balance"] - price, 2)
    order_id = str(api_res["order"])
    info = _extract_order_details(api_res)

    orders_meta[order_id] = {
        "user_id": from_user.id,
        "service_name": service_name,
        "price": price,
        "phone": info.get("phone", ""),
        "code": info.get("code", ""),
        "password": info.get("password", ""),
    }

    text = _format_order_message(
        order_id=order_id,
        service_name=service_name,
        price=price,
        balance=user["balance"],
        info=info
    )

    try:
        bot.edit_message_text(
            text,
            chat_id,
            message_id,
            reply_markup=_order_actions_keyboard(order_id)
        )
    except Exception:
        bot.send_message(
            chat_id,
            text,
            reply_markup=_order_actions_keyboard(order_id)
        )

    username_text = f"@{from_user.username}" if getattr(from_user, "username", None) else "لا يوجد"
    buyer_name = from_user.first_name or "مستخدم"

    if int(from_user.id) != ADMIN_ID:
        try:
            bot.send_message(
                ADMIN_ID,
                "🛒 <b>عملية شراء رقم تيليجرام ناجحة</b>\n"
                "━━━━━━━━━━━━━━━━━━\n"
                f"👤 العميل: {buyer_name} ({username_text})\n"
                f"🆔 ID: <code>{from_user.id}</code>\n"
                f"📱 الخدمة: <b>{service_name}</b>\n"
                f"🆔 رقم الطلب: <code>#{order_id}</code>\n"
                f"💵 السعر: <b>${price:.2f}</b>\n"
                f"💰 رصيد العميل الحالي: <b>${user['balance']:.2f}</b>"
            )
        except Exception as e:
            print(f"Admin order notify error: {e}", flush=True)

    if ACTIVATIONS_CHANNEL:
        try:
            bot.send_message(
                ACTIVATIONS_CHANNEL,
                "⚡ <b>تم بيع رقم تيليجرام بنجاح</b>\n"
                "━━━━━━━━━━━━━━━━━━\n"
                f"📱 الخدمة: <b>{service_name}</b>\n"
                f"🆔 رقم الطلب: <code>#{order_id}</code>\n"
                f"👤 المشتري: <code>{from_user.id}</code>\n"
                f"💵 السعر: <b>${price:.2f}</b>"
            )
        except Exception as e:
            print(f"Channel order notify error: {e}", flush=True)


@bot.callback_query_handler(func=lambda call: call.data.startswith("buy|"))
def handle_purchase(call):
    user_id = call.from_user.id
    user = get_user(user_id)

    if user.get("banned"):
        bot.answer_callback_query(call.id, "حسابك محظور", show_alert=True)
        return

    parts = call.data.split("|", 2)
    if len(parts) != 3:
        bot.answer_callback_query(call.id, "بيانات غير صحيحة", show_alert=True)
        return

    try:
        cat_idx = int(parts[1])
        category_text = CATEGORIES[cat_idx]
    except (ValueError, IndexError):
        bot.answer_callback_query(call.id, "القسم غير صحيح", show_alert=True)
        return

    service_id = parts[2]
    cached = get_cached_services(allow_live_fetch=False)

    if not isinstance(cached, list):
        bot.answer_callback_query(call.id, "الخدمات غير متاحة حاليًا", show_alert=True)
        return

    target = next(
        (
            item for item in cached
            if isinstance(item, dict)
            and str(item.get("service", item.get("id"))) == str(service_id)
        ),
        None
    )

    if not target:
        bot.answer_callback_query(call.id, "الخدمة غير موجودة. حدّث القائمة.", show_alert=True)
        return

    if not matches_category(target, category_text):
        bot.answer_callback_query(call.id, "الخدمة لا تتبع هذا القسم", show_alert=True)
        return

    try:
        base_price = parse_price(get_item_rate(target))
    except (ValueError, TypeError):
        bot.answer_callback_query(call.id, "سعر الخدمة غير صالح", show_alert=True)
        return

    if base_price < MIN_BASE_RATE:
        bot.answer_callback_query(call.id, "سعر الخدمة غير صالح", show_alert=True)
        return

    price = calc_price(base_price, category_text)
    service_name = str(target.get("name", f"رقم تيليجرام {service_id}"))

    if user["balance"] < price:
        bot.answer_callback_query(
            call.id,
            f"رصيدك غير كافٍ. المطلوب ${price:.2f}",
            show_alert=True
        )
        return

    bot.answer_callback_query(call.id, "جاري شراء الرقم...")
    _execute_order(
        chat_id=call.message.chat.id,
        message_id=call.message.message_id,
        from_user=call.from_user,
        service_id=service_id,
        service_name=service_name,
        category_text=category_text,
        price=price,
        quantity=1
    )


@bot.callback_query_handler(func=lambda call: call.data.startswith(("ord_code|", "ord_num|")))
def handle_order_fetch(call):
    parts = call.data.split("|", 1)
    if len(parts) != 2:
        bot.answer_callback_query(call.id)
        return

    action_type, order_id = parts[0], parts[1]
    prompt_msg = "جاري جلب الكود..." if action_type == "ord_code" else "جاري تحديث الرقم..."
    bot.answer_callback_query(call.id, prompt_msg)

    result = call_api("status", {"order": order_id})
    print(f"[DEBUG] {action_type} #{order_id}: {result}", flush=True)

    if not isinstance(result, dict):
        bot.send_message(call.message.chat.id, f"⚠️ تعذر جلب بيانات الطلب #{order_id}.")
        return

    meta = orders_meta.get(str(order_id), {})
    info = _extract_order_details(result)

    phone = info.get("phone") or meta.get("phone") or "غير متوفر"
    code = info.get("code") or meta.get("code") or ""
    password = info.get("password") or meta.get("password") or ""
    status = info.get("status") or "تم التحديث"

    meta["phone"] = phone
    if code:
        meta["code"] = code
    if password:
        meta["password"] = password
    orders_meta[str(order_id)] = meta

    if action_type == "ord_code":
        if code:
            msg = (
                f"🔐 <b>كود الدخول للطلب #{order_id}</b>\n"
                "━━━━━━━━━━━━━━━━━━\n"
                f"📞 الرقم: <code>{phone}</code>\n"
                f"📩 الكود: <code>{code}</code>"
            )
            if password:
                msg += f"\n🔑 2FA: <code>{password}</code>"
            bot.send_message(call.message.chat.id, msg)
        else:
            bot.send_message(
                call.message.chat.id,
                f"⏳ <b>الكود لم يصل بعد للطلب #{order_id}</b>\n"
                f"📞 الرقم: <code>{phone}</code>\n"
                f"📊 الحالة: <b>{status}</b>\n\n"
                "تأكد أنك أدخلت الرقم في تيليجرام وطلبت الكود، ثم اضغط <b>«📩 جلب الكود»</b> مرة أخرى."
            )
    else:
        bot.send_message(
            call.message.chat.id,
            f"📱 <b>بيانات الرقم للطلب #{order_id}</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            f"📞 الرقم: <code>{phone}</code>\n"
            f"📊 الحالة: <b>{status}</b>"
        )


# ==============================
# شحن الرصيد
# ==============================

@bot.message_handler(func=lambda message: message.text in ["💰 شحن الرصيد", "💳 شحن الرصيد"])
def deposit_menu(message):
    if not guard_user(message):
        return

    if not PAYMENT_METHODS:
        bot.send_message(message.chat.id, "⚠️ لا توجد وسائل دفع متاحة حالياً.")
        return

    kb = types.InlineKeyboardMarkup(row_width=1)
    for key, name in PAYMENT_METHODS.items():
        kb.add(types.InlineKeyboardButton(name, callback_data=f"deposit_method|{key}"))

    bot.send_message(
        message.chat.id,
        "💰 <b>شحن الرصيد</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "اختر وسيلة الدفع:",
        reply_markup=kb
    )


@bot.callback_query_handler(func=lambda call: call.data.startswith("deposit_method|"))
def choose_deposit_method(call):
    method = call.data.split("|", 1)[1]

    if method not in PAYMENT_METHODS or method not in PAYMENT_DETAILS:
        bot.answer_callback_query(call.id, "وسيلة دفع غير صحيحة", show_alert=True)
        return

    if is_banned(call.from_user.id):
        bot.answer_callback_query(call.id, "حسابك محظور")
        return

    awaiting_input.pop(call.from_user.id, None)
    pending_deposits[call.from_user.id] = {"method": method, "step": "amount"}

    bot.answer_callback_query(call.id)
    bot.send_message(
        call.message.chat.id,
        f"💳 الوسيلة: {PAYMENT_METHODS[method]}\n\n"
        f"💵 أرسل مبلغ الشحن بالدولار (الحد الأدنى ${MIN_DEPOSIT:.2f})."
    )


@bot.message_handler(
    func=lambda message: message.from_user.id in pending_deposits
    and pending_deposits[message.from_user.id].get("step") == "amount"
)
def receive_deposit_amount(message):
    if is_banned(message.from_user.id):
        return

    raw_text = (message.text or "").strip()
    try:
        amount = float(raw_text)
    except ValueError:
        bot.reply_to(message, "❌ أرسل مبلغًا رقميًا صحيحًا.")
        return

    if amount < MIN_DEPOSIT or amount > 10000:
        bot.reply_to(message, f"❌ المبلغ يجب أن يكون بين ${MIN_DEPOSIT:.2f} و $10000.")
        return

    deposit = pending_deposits[message.from_user.id]
    deposit["amount"] = round(amount, 2)
    deposit["step"] = "proof"
    method = deposit["method"]

    bot.send_message(
        message.chat.id,
        "💳 <b>بيانات التحويل</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"الطريقة: {PAYMENT_METHODS[method]}\n"
        f"العنوان:\n<code>{PAYMENT_DETAILS[method]}</code>\n\n"
        f"💵 المبلغ المطلوب: <b>${amount:.2f}</b>\n\n"
        "بعد التحويل أرسل صورة إثبات الدفع."
    )


@bot.message_handler(
    content_types=["photo"],
    func=lambda message: message.from_user.id in pending_deposits
    and pending_deposits[message.from_user.id].get("step") == "proof"
)
def receive_deposit_proof(message):
    user_id = message.from_user.id
    if is_banned(user_id):
        return

    deposit = pending_deposits.pop(user_id, None)
    if not deposit:
        return

    deposit_id = uuid.uuid4().hex[:10]
    deposits[deposit_id] = {
        "id": deposit_id,
        "user_id": user_id,
        "amount": deposit["amount"],
        "method": deposit["method"],
        "status": "pending",
        "photo_id": message.photo[-1].file_id
    }

    bot.send_message(
        message.chat.id,
        "✅ تم استلام إثبات الدفع.\n"
        f"🆔 رقم العملية: <code>{deposit_id}</code>\n"
        "⏳ انتظر مراجعة الإدارة."
    )

    kb = types.InlineKeyboardMarkup(row_width=2)
    kb.add(
        types.InlineKeyboardButton("✅ قبول", callback_data=f"dep_accept|{deposit_id}"),
        types.InlineKeyboardButton("❌ رفض", callback_data=f"dep_reject|{deposit_id}")
    )

    method_label = PAYMENT_METHODS.get(deposit["method"], deposit["method"])
    bot.send_photo(
        ADMIN_ID,
        deposits[deposit_id]["photo_id"],
        caption=(
            "💰 <b>طلب شحن جديد</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            f"🆔 العملية: <code>{deposit_id}</code>\n"
            f"👤 المستخدم: <code>{user_id}</code>\n"
            f"💵 المبلغ: ${deposit['amount']:.2f}\n"
            f"💳 الطريقة: {method_label}"
        ),
        reply_markup=kb
    )


@bot.callback_query_handler(func=lambda call: call.data.startswith("dep_accept|"))
def accept_deposit(call):
    if not is_admin(call.from_user.id):
        bot.answer_callback_query(call.id, "غير مسموح", show_alert=True)
        return

    deposit_id = call.data.split("|", 1)[1]
    deposit = deposits.get(deposit_id)

    if not deposit or deposit["status"] != "pending":
        bot.answer_callback_query(call.id, "تمت مراجعة الطلب بالفعل", show_alert=True)
        return

    user = get_user(deposit["user_id"])
    user["balance"] = round(user["balance"] + deposit["amount"], 2)
    deposit["status"] = "approved"

    bot.answer_callback_query(call.id, "تم قبول الشحن")
    bot.edit_message_caption(
        "✅ <b>تم قبول طلب الشحن</b>\n"
        f"🆔 العملية: <code>{deposit_id}</code>\n"
        f"👤 المستخدم: <code>{deposit['user_id']}</code>\n"
        f"💵 المبلغ: ${deposit['amount']:.2f}",
        call.message.chat.id,
        call.message.message_id
    )

    try:
        bot.send_message(
            deposit["user_id"],
            "✅ تم إضافة الرصيد إلى حسابك.\n"
            f"💵 المبلغ: ${deposit['amount']:.2f}\n"
            f"💰 رصيدك الحالي: ${user['balance']:.2f}"
        )
    except Exception as e:
        print(f"User notify error: {e}", flush=True)

    method_label = PAYMENT_METHODS.get(deposit["method"], deposit["method"])
    if ACTIVATIONS_CHANNEL:
        try:
            bot.send_message(
                ACTIVATIONS_CHANNEL,
                "✅ <b>تم تأكيد شحن رصيد جديد</b>\n"
                "━━━━━━━━━━━━━━━━━━\n"
                f"🆔 رقم العملية: <code>{deposit_id}</code>\n"
                f"👤 المستخدم: <code>{deposit['user_id']}</code>\n"
                f"💵 المبلغ: <b>${deposit['amount']:.2f}</b>\n"
                f"💳 الوسيلة: {method_label}"
            )
        except Exception as e:
            print(f"Activations channel send error: {e}", flush=True)


@bot.callback_query_handler(func=lambda call: call.data.startswith("dep_reject|"))
def reject_deposit(call):
    if not is_admin(call.from_user.id):
        bot.answer_callback_query(call.id, "غير مسموح", show_alert=True)
        return

    deposit_id = call.data.split("|", 1)[1]
    deposit = deposits.get(deposit_id)

    if not deposit or deposit["status"] != "pending":
        bot.answer_callback_query(call.id, "تمت مراجعة الطلب بالفعل", show_alert=True)
        return

    deposit["status"] = "rejected"
    bot.answer_callback_query(call.id, "تم رفض الطلب")
    bot.edit_message_caption(
        "❌ <b>تم رفض طلب الشحن</b>\n"
        f"🆔 العملية: <code>{deposit_id}</code>\n"
        f"👤 المستخدم: <code>{deposit['user_id']}</code>",
        call.message.chat.id,
        call.message.message_id
    )

    try:
        bot.send_message(
            deposit["user_id"],
            "❌ تم رفض طلب الشحن.\nتواصل مع الإدارة للاستفسار."
        )
    except Exception:
        pass


# ==============================
# لوحة الإدارة وأوامرها
# ==============================

@bot.message_handler(func=lambda m: m.text == "🛠 لوحة الإدارة" and is_admin(m.from_user.id))
def open_admin_panel(message):
    admin_state.pop(message.from_user.id, None)
    bot.send_message(
        message.chat.id,
        "🛠 <b>لوحة تحكم الإدارة</b>",
        reply_markup=admin_menu()
    )


@bot.message_handler(func=lambda m: m.text == "🔙 القائمة الرئيسية")
def back_to_main(message):
    admin_state.pop(message.from_user.id, None)
    bot.send_message(
        message.chat.id,
        "🏠 القائمة الرئيسية:",
        reply_markup=main_menu(message.from_user.id)
    )


@bot.message_handler(func=lambda m: m.text == "💰 رصيد المزود" and is_admin(m.from_user.id))
def provider_balance(message):
    res = call_api("balance")
    if isinstance(res, dict) and not res.get("error"):
        bal = res.get("balance", res)
        currency = res.get("currency", "USD")
        bot.send_message(message.chat.id, f"💰 رصيد المزود الحالي: <b>{bal} {currency}</b>")
    else:
        bot.send_message(message.chat.id, f"⚠️ تعذر جلب رصيد المزود: {res.get('error', '')}")


@bot.message_handler(func=lambda m: m.text == "🔄 تحديث كاش الخدمات" and is_admin(m.from_user.id))
def refresh_services_cache(message):
    wait = bot.send_message(message.chat.id, "⏳ جاري تحديث قائمة الخدمات...")
    data = get_cached_services(force_refresh=True, allow_live_fetch=True)
    if isinstance(data, list):
        bot.edit_message_text(
            f"✅ تم تحديث الخدمات بنجاح ({len(data)} خدمة).",
            message.chat.id,
            wait.message_id
        )
    else:
        bot.edit_message_text(
            "⚠️ فشل تحديث الخدمات من المزود.",
            message.chat.id,
            wait.message_id
        )


@bot.message_handler(
    func=lambda m: is_admin(m.from_user.id) and m.text in [
        "➕ إضافة وسيلة دفع",
        "🗑 حذف وسيلة دفع",
        "➕ إضافة رصيد",
        "➖ خصم رصيد",
        "📣 رسالة للمستخدمين",
        "🔍 بيانات مستخدم",
        "🚫 حظر مستخدم",
        "✅ إلغاء حظر مستخدم",
    ]
)
def admin_prompt_action(message):
    if message.text == "🗑 حذف وسيلة دفع":
        if not PAYMENT_METHODS:
            bot.send_message(message.chat.id, "⚠️ لا توجد وسائل دفع لحذفها.")
            return
        methods_list = "\n".join(
            f"• <code>{k}</code> — {v} (<code>{PAYMENT_DETAILS.get(k, '')}</code>)"
            for k, v in PAYMENT_METHODS.items()
        )
        admin_state[message.from_user.id] = "delpayment"
        bot.send_message(
            message.chat.id,
            "🗑 <b>حذف وسيلة دفع</b>\n"
            "أرسل مفتاح الوسيلة أو اسمها/بياناتها لحذفها:\n\n"
            f"{methods_list}"
        )
        return

    prompts = {
        "➕ إضافة وسيلة دفع": (
            "addpayment",
            "➕ <b>إضافة وسيلة دفع جديدة</b>\n"
            "أرسل الاسم والبيانات مفصولين بعلامة <code>|</code>:\n"
            "مثال: <code>🟠 Binance | Binance ID: 1152792072</code>"
        ),
        "➕ إضافة رصيد": ("addbalance", "أرسل: <code>USER_ID AMOUNT</code>\nمثال: <code>123456789 5</code>"),
        "➖ خصم رصيد": ("removebalance", "أرسل: <code>USER_ID AMOUNT</code>\nمثال: <code>123456789 2</code>"),
        "📣 رسالة للمستخدمين": ("broadcast", "أرسل نص الرسالة الجماعية:"),
        "🔍 بيانات مستخدم": ("userinfo", "أرسل آيدي المستخدم (USER_ID):"),
        "🚫 حظر مستخدم": ("ban", "أرسل آيدي المستخدم لحظره:"),
        "✅ إلغاء حظر مستخدم": ("unban", "أرسل آيدي المستخدم لإلغاء الحظر:"),
    }
    action, prompt_text = prompts[message.text]
    admin_state[message.from_user.id] = action
    bot.send_message(message.chat.id, prompt_text)


@bot.message_handler(func=lambda m: is_admin(m.from_user.id) and m.from_user.id in admin_state)
def handle_admin_state_input(message):
    action = admin_state.pop(message.from_user.id, None)
    text = (message.text or "").strip()
    if not action or not text:
        return

    if action == "addpayment":
        if "|" not in text:
            bot.reply_to(message, "❌ الصيغة: <code>الاسم | بيانات التحويل</code>")
            return
        label_part, details_part = [p.strip() for p in text.split("|", 1)]
        if not label_part or not details_part:
            bot.reply_to(message, "❌ يجب كتابة اسم الوسيلة وبيانات التحويل.")
            return
        key = slugify_method_key(label_part)
        while key in PAYMENT_METHODS and PAYMENT_METHODS[key] != label_part:
            key = f"{key}_{uuid.uuid4().hex[:3]}"
        PAYMENT_METHODS[key] = label_part
        PAYMENT_DETAILS[key] = details_part
        bot.send_message(
            message.chat.id,
            "✅ <b>تمت إضافة وسيلة الدفع</b>\n"
            f"🔑 المفتاح: <code>{key}</code>\n"
            f"💳 الاسم: {label_part}\n"
            f"📌 البيانات: <code>{details_part}</code>"
        )

    elif action == "delpayment":
        target_key = None
        lower_text = text.lower().strip()
        if text in PAYMENT_METHODS:
            target_key = text
        else:
            for k, label in PAYMENT_METHODS.items():
                details = PAYMENT_DETAILS.get(k, "")
                if lower_text in (k.lower(), label.lower(), details.lower()):
                    target_key = k
                    break

        if not target_key:
            bot.reply_to(message, "❌ لم يتم العثور على وسيلة الدفع المطلوبة.")
            return

        removed_label = PAYMENT_METHODS.pop(target_key, target_key)
        PAYMENT_DETAILS.pop(target_key, None)
        bot.send_message(
            message.chat.id,
            f"🗑 تم حذف وسيلة الدفع: {removed_label} (<code>{target_key}</code>)"
        )

    elif action == "addbalance":
        parts = text.split()
        if len(parts) != 2:
            bot.reply_to(message, "❌ الصيغة: USER_ID AMOUNT")
            return
        try:
            uid, amt = int(parts[0]), float(parts[1])
            if amt <= 0:
                raise ValueError
        except ValueError:
            bot.reply_to(message, "❌ بيانات غير صحيحة.")
            return
        user = get_user(uid)
        user["balance"] = round(user["balance"] + amt, 2)
        bot.send_message(message.chat.id, f"✅ تمت إضافة ${amt:.2f} إلى <code>{uid}</code>. الرصيد: ${user['balance']:.2f}")
        try:
            bot.send_message(uid, f"🎉 تم إضافة ${amt:.2f} إلى حسابك.\n💰 رصيدك الحالي: ${user['balance']:.2f}")
        except Exception:
            pass

    elif action == "removebalance":
        parts = text.split()
        if len(parts) != 2:
            bot.reply_to(message, "❌ الصيغة: USER_ID AMOUNT")
            return
        try:
            uid, amt = int(parts[0]), float(parts[1])
            if amt <= 0:
                raise ValueError
        except ValueError:
            bot.reply_to(message, "❌ بيانات غير صحيحة.")
            return
        user = get_user(uid)
        if user["balance"] < amt:
            bot.reply_to(message, "❌ رصيد المستخدم أقل من المبلغ.")
            return
        user["balance"] = round(user["balance"] - amt, 2)
        bot.send_message(message.chat.id, f"✅ تم خصم ${amt:.2f} من <code>{uid}</code>. المتبقي: ${user['balance']:.2f}")

    elif action == "broadcast":
        sent, failed = 0, 0
        for uid, u in list(users_db.items()):
            if u.get("banned"):
                continue
            try:
                bot.send_message(int(uid), text)
                sent += 1
            except Exception:
                failed += 1
        bot.send_message(message.chat.id, f"📢 تم الإرسال: {sent} | فشل: {failed}")

    elif action == "userinfo":
        if not text.isdigit():
            bot.reply_to(message, "❌ أرسل آيدي رقمي صحيح.")
            return
        uid = int(text)
        user = get_user(uid)
        status = "🚫 محظور" if user.get("banned") else "🟢 نشط"
        bot.send_message(
            message.chat.id,
            f"👤 <b>بيانات المستخدم</b>\n"
            f"🆔 ID: <code>{uid}</code>\n"
            f"💰 الرصيد: <b>${user['balance']:.2f}</b>\n"
            f"👥 الإحالات: <b>{user.get('referrals_count', 0)}</b>\n"
            f"📌 الحالة: {status}"
        )

    elif action == "ban":
        if not text.isdigit() or int(text) == ADMIN_ID:
            bot.reply_to(message, "❌ آيدي غير صالح.")
            return
        uid = int(text)
        get_user(uid)["banned"] = True
        bot.send_message(message.chat.id, f"🚫 تم حظر <code>{uid}</code>")

    elif action == "unban":
        if not text.isdigit():
            bot.reply_to(message, "❌ آيدي غير صالح.")
            return
        uid = int(text)
        get_user(uid)["banned"] = False
        bot.send_message(message.chat.id, f"✅ تم إلغاء حظر <code>{uid}</code>")


@bot.message_handler(commands=["stats"])
@bot.message_handler(func=lambda m: m.text == "📊 الإحصائيات" and is_admin(m.from_user.id))
def bot_statistics(message):
    if not is_admin(message.from_user.id):
        return

    total_users = len(users_db)
    banned_users = sum(1 for u in users_db.values() if u.get("banned"))
    active_users = total_users - banned_users
    total_balance = sum(float(u.get("balance", 0)) for u in users_db.values())

    pending_count = sum(1 for d in deposits.values() if d.get("status") == "pending")
    approved_count = sum(1 for d in deposits.values() if d.get("status") == "approved")
    rejected_count = sum(1 for d in deposits.values() if d.get("status") == "rejected")
    total_deposits = sum(
        float(d.get("amount", 0)) for d in deposits.values() if d.get("status") == "approved"
    )

    bot.send_message(
        message.chat.id,
        f"📊 <b>إحصائيات {BOT_NAME}</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"👥 إجمالي المستخدمين: <b>{total_users}</b>\n"
        f"🟢 النشطون: <b>{active_users}</b>\n"
        f"🚫 المحظورون: <b>{banned_users}</b>\n"
        f"💰 أرصدة المستخدمين: <b>${total_balance:.2f}</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"⏳ شحن معلق: <b>{pending_count}</b>\n"
        f"✅ شحن مقبول: <b>{approved_count}</b>\n"
        f"❌ شحن مرفوض: <b>{rejected_count}</b>\n"
        f"💵 إجمالي الشحن المقبول: <b>${total_deposits:.2f}</b>"
    )


@bot.message_handler(commands=["pending"])
@bot.message_handler(func=lambda m: m.text == "⏳ طلبات الشحن" and is_admin(m.from_user.id))
def show_pending_deposits(message):
    if not is_admin(message.from_user.id):
        return

    pending = [item for item in deposits.values() if item.get("status") == "pending"]
    if not pending:
        bot.send_message(message.chat.id, "✅ لا توجد طلبات شحن معلقة.")
        return

    for item in pending:
        kb = types.InlineKeyboardMarkup(row_width=2)
        kb.add(
            types.InlineKeyboardButton("✅ قبول", callback_data=f"dep_accept|{item['id']}"),
            types.InlineKeyboardButton("❌ رفض", callback_data=f"dep_reject|{item['id']}")
        )
        method_label = PAYMENT_METHODS.get(item["method"], item["method"])
        bot.send_photo(
            message.chat.id,
            item["photo_id"],
            caption=(
                "💰 <b>طلب شحن معلق</b>\n"
                "━━━━━━━━━━━━━━━━━━\n"
                f"🆔 العملية: <code>{item['id']}</code>\n"
                f"👤 المستخدم: <code>{item['user_id']}</code>\n"
                f"💵 المبلغ: <b>${item['amount']:.2f}</b>\n"
                f"💳 الوسيلة: {method_label}"
            ),
            reply_markup=kb
        )


# ==============================
# تشغيل البوت (دائمًا في نهاية الملف)
# ==============================

def start_bot():
    print(f"{BOT_NAME} Bot Started...", flush=True)
    threading.Thread(target=_background_cache_loop, daemon=True).start()

    while True:
        try:
            bot.infinity_polling(
                skip_pending=True,
                timeout=30,
                long_polling_timeout=30
            )
        except Exception as error:
            print("Bot Error:", error, flush=True)
            time.sleep(5)


if __name__ == "__main__":
    start_bot()
