import logging
import httpx
import re
import sqlite3
import json
import os
from datetime import datetime, timedelta
from collections import defaultdict
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    ApplicationBuilder, CommandHandler, CallbackQueryHandler,
    MessageHandler, ContextTypes, filters
)
import asyncio
import nest_asyncio

# ✅ Apply nest_asyncio patch for Termux
nest_asyncio.apply()

# ==============================
# CONFIG
# ==============================
BOT_TOKEN = "8293176738:AAHIq6IsAK12AWup7TWQgujpw497Ahjt0dc"
ADMINS = {2118857113}  # replace with your admin IDs
DB_FILE = "subscriptions.db"
ALL_USERS_FILE = "all_users.json"

# ==============================
# LOGGING
# ==============================
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO
)
logger = logging.getLogger(__name__)

# ==============================
# GLOBAL STATE
# ==============================
user_state = {}
free_mode = False  # toggle for freeall/lock mode

# API endpoints
API_BASES = {
    "deep_scan": "https://api.elitepredator.app/deep_search?mobile=",
    "aadhaar_search": "https://api.elitepredator.app/search_id?aadhaar=",
    "mobile_search": "https://api.elitepredator.app/search_mobile?mobile=",
    "vehicle_info": "https://rc-info-j4tnx.onrender.com/rc="   # ✅ New Vehicle Info API
}

# ==============================
# JSON FILE HANDLERS (all_users)
# ==============================
def load_all_users():
    if not os.path.exists(ALL_USERS_FILE):
        return set()
    try:
        with open(ALL_USERS_FILE, "r") as f:
            return set(json.load(f))
    except Exception:
        return set()

def save_all_users(users_set):
    with open(ALL_USERS_FILE, "w") as f:
        json.dump(list(users_set), f)

all_users = load_all_users()

# ==============================
# DB INIT
# ==============================
conn = sqlite3.connect(DB_FILE, check_same_thread=False)
cursor = conn.cursor()

cursor.execute("""CREATE TABLE IF NOT EXISTS users (
    user_id INTEGER PRIMARY KEY,
    expiry_date TEXT
)""")

cursor.execute("""CREATE TABLE IF NOT EXISTS all_users (
    user_id INTEGER PRIMARY KEY
)""")
conn.commit()

# ==============================
# DB FUNCTIONS
# ==============================
def add_subscription(user_id, days):
    expiry = datetime.now() + timedelta(days=days)
    cursor.execute(
        "INSERT OR REPLACE INTO users (user_id, expiry_date) VALUES (?, ?)",
        (user_id, expiry.strftime("%Y-%m-%d"))
    )
    conn.commit()
    return expiry

def get_subscription(user_id):
    cursor.execute("SELECT expiry_date FROM users WHERE user_id=?", (user_id,))
    row = cursor.fetchone()
    return datetime.strptime(row[0], "%Y-%m-%d") if row else None

def remove_subscription(user_id):
    cursor.execute("DELETE FROM users WHERE user_id=?", (user_id,))
    conn.commit()

def list_subscriptions():
    cursor.execute("SELECT user_id, expiry_date FROM users")
    rows = cursor.fetchall()
    return [(uid, datetime.strptime(exp, "%Y-%m-%d")) for uid, exp in rows]

def track_user(user_id):
    cursor.execute("INSERT OR IGNORE INTO all_users (user_id) VALUES (?)", (user_id,))
    conn.commit()
    all_users.add(user_id)
    save_all_users(all_users)

def is_authorized(user_id):
    if free_mode:
        return True
    expiry = get_subscription(user_id)
    return expiry and expiry >= datetime.now()

# ==============================
# HELPERS
# ==============================
def clean_address(raw_address: str) -> str:
    if not raw_address:
        return "Not Available"
    cleaned = re.sub(r"[!]+", ", ", raw_address)
    cleaned = re.sub(r",\s*,+", ",", cleaned)
    return cleaned.strip(" ,")

def format_multi_results(data: dict) -> str:
    if not data or "results" not in data:
        return "No data found or response invalid."
    
    results = data.get("results", [])
    aadhaar = data.get("aadhaar", "N/A")
    
    seen = {
        "Mobile Number": set(),
        "Address": set(),
        "Sim/State": set()
    }
    
    output = []
    valid_count = 0
    
    for result in results:
        if not isinstance(result, dict):
            continue
        valid_count += 1
        output.append(f"========[ DOXXED RECORD #{valid_count} ]========")
        
        fields = {
            "Mobile Number": result.get("Mobile Number", "Not Available"),
            "Name": result.get("Name", "Not Available"),
            "Father/Husband": result.get("Father/Husband", "Not Available"),
            "Address": clean_address(result.get("Address")),
            "Alt Number": result.get("Alt Number", "Not Available"),
            "Sim/State": result.get("Sim/State", "Not Available"),
            "Aadhaar Card": result.get("Aadhaar Card", "Not Available"),
            "Email Address": result.get("Email Address", "Not Available") or "Not Available"
        }
        
        for key, val in fields.items():
            output.append(f"{key:<20}: {val}")
        output.append("")
    
    summary = [
        "---------- SUMMARY ----------",
        f"Total Records         : {valid_count}",
        f"Unique Mobiles        : {len(seen['Mobile Number'])}",
        f"Unique Addresses      : {len(seen['Address'])}",
        f"Unique SIM/States     : {len(seen['Sim/State'])}",
        f"Aadhaar Linked        : {aadhaar}",
        "-----------------------------"
    ]
    
    # Wrap everything in triple backticks for Telegram white box
    return "```\n{}\n```".format('\n'.join(output + summary))

def format_vehicle_info(data: dict) -> str:
    if not data:
        return "No vehicle data found or invalid response."

    merged = {}  
    total_fields = 0  
    missing_fields = 0  

    # Merge result1, result2, result3  
    for key in ["result1", "result2", "result3"]:  
        block = data.get(key, {})  
        if isinstance(block, dict):  
            for field, val in block.items():  
                if val not in [None, "", "null", "NA", "NaN"]:  
                    merged[field] = val  
                elif field not in merged:  
                    merged[field] = "Not Available"  

    def get_field(name, *aliases):  
        for alias in (name,) + aliases:  
            if alias in merged:  
                val = merged[alias]  
                return val if val not in [None, "", "null", "NA", "NaN"] else "Not Available"  
        return "Not Available"  

    report = ["========[ VEHICLE REPORT ]========"]  

    # --- VEHICLE DETAILS ---  
    report.append("\n--- Vehicle Details ---")  
    report.append(f"Registration Number       : {get_field('rc_number', 'regNo', 'vehicleNumber')}")  
    report.append(f"Maker / Model             : {get_field('maker_model', 'model', 'vehicleManufacturerName')}")  
    report.append(f"Model Name                : {get_field('model_name', 'vehicleModel', 'vehicleManufacturerName')}")  
    report.append(f"Vehicle Class             : {get_field('vehicle_class', 'class', 'vehicleCategory')}")  
    report.append(f"Fuel Type                 : {get_field('fuel_type', 'type')}")  
    report.append(f"Fuel Norms                : {get_field('fuel_norms', 'normsType')}")  
    report.append(f"Manufacturing Date        : {get_field('vehicleManufacturingMonthYear')}")  

    # --- REGISTRATION INFO ---  
    report.append("\n--- Registration Info ---")  
    report.append(f"Registration Date         : {get_field('registration_date', 'regDate')}")  
    report.append(f"RTO Authority             : {get_field('rto', 'regAuthority')}")  
    report.append(f"RTO Code                  : {get_field('rtoCode')}")  
    report.append(f"Tax Upto                  : {get_field('tax_upto', 'vehicleTaxUpto')}")  

    # --- OWNER DETAILS ---  
    report.append("\n--- Owner Details ---")  
    report.append(f"Owner Name                : {get_field('owner_name', 'owner')}")  
    report.append(f"Father/Husband Name       : {get_field('father_name')}")  
    report.append(f"Owner Serial No           : {get_field('owner_serial_no', 'ownerCount')}")  
    report.append(f"Permanent Address         : {get_field('permanentAddress', 'address')}")  
    report.append(f"Present Address           : {get_field('presentAddress')}")  
    report.append(f"Phone                     : {get_field('phone')}")  

    # --- INSURANCE & FITNESS ---  
    report.append("\n--- Insurance & Fitness ---")  
    report.append(f"Insurance Company         : {get_field('insurance_company')}")  
    report.append(f"Insurance Policy No       : {get_field('insurance_no', 'vehicleInsurancePolicyNumber')}")  
    report.append(f"Insurance Upto            : {get_field('insurance_upto', 'vehicleInsuranceUpto')}")  
    report.append(f"Insurance Expiry          : {get_field('insurance_expiry')}")  
    report.append(f"Fitness Upto              : {get_field('fitness_upto')}")  
    report.append(f"PUC No                    : {get_field('puc_no')}")  
    report.append(f"PUC Upto                  : {get_field('puc_upto', 'puccUpto')}")  
    report.append(f"RC Expiry Date            : {get_field('rcExpiryDate')}")  

    # --- TECHNICAL SPECS ---  
    report.append("\n--- Technical Specs ---")  
    report.append(f"Chassis Number            : {get_field('chassis')}")  
    report.append(f"Engine Number             : {get_field('engine')}")  
    report.append(f"Body Type                 : {get_field('bodyType')}")  
    report.append(f"Color                     : {get_field('vehicleColour')}")  
    report.append(f"Seat Capacity             : {get_field('vehicleSeatCapacity')}")  
    report.append(f"Sleeper Capacity          : {get_field('vehicleSleeperCapacity')}")  
    report.append(f"Unladen Weight            : {get_field('unladenWeight')}")  
    report.append(f"Gross Vehicle Weight      : {get_field('grossVehicleWeight')}")  
    report.append(f"Cubic Capacity (CC)       : {get_field('vehicleCubicCapacity')}")  
    report.append(f"Cylinders                 : {get_field('vehicleCylindersNo')}")  
    report.append(f"Wheelbase                 : {get_field('wheelbase')}")  
    report.append(f"Status                    : {get_field('status')}")  
    report.append(f"Status As On              : {get_field('statusAsOn')}")  

    # --- SUMMARY ---  
    for val in merged.values():  
        total_fields += 1  
        if val in ["Not Available", None, "", "null", "NA", "NaN"]:  
            missing_fields += 1  

    report.append("\n---------- SUMMARY ----------")  
    report.append(f"Total Fields Found        : {total_fields}")  
    report.append(f"Missing Fields            : {missing_fields}")  
    report.append(f"Available Fields          : {total_fields - missing_fields}")  
    report.append("-----------------------------")  

    # ✅ Wrap in code block for Telegram white box
    return "```text\n" + "\n".join(report) + "\n```"

# ==============================
# COMMAND HANDLERS
# ==============================
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    track_user(user_id)
    if not is_authorized(user_id) and user_id not in ADMINS:
        await update.message.reply_text("❌ Access denied. Subscription required.")
        return
    expiry = get_subscription(user_id)
    if expiry:
        remaining_days = (expiry - datetime.now()).days
        await update.message.reply_text(f"✅ You are subscribed.\nRemaining days: {remaining_days}")
    else:
        await update.message.reply_text("⚠️ No active subscription.")

    keyboard = [  
        [InlineKeyboardButton("Deep Scan (Mobile)", callback_data='deep_scan'),  
         InlineKeyboardButton("Aadhaar Search", callback_data='aadhaar_search')],  
        [InlineKeyboardButton("Mobile Number Search", callback_data='mobile_search'),  
         InlineKeyboardButton("Vehicle Info", callback_data='vehicle_info')]   # ✅ Vehicle Info option  
    ]  
    await update.message.reply_text("Select search type:", reply_markup=InlineKeyboardMarkup(keyboard))  
    await update.message.reply_text("OSINT Bot by @ransomxrend3ro")

async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.callback_query.from_user.id
    track_user(user_id)
    if not is_authorized(user_id) and user_id not in ADMINS:
        await update.callback_query.message.reply_text("❌ Access denied.")
        return
    query = update.callback_query
    await query.answer()
    user_state[user_id] = query.data
    prompts = {
        "deep_scan": "Enter mobile number for deep scan:",
        "aadhaar_search": "Enter Aadhaar number:",
        "mobile_search": "Enter mobile number to search:",
        "vehicle_info": "Enter vehicle registration number:"   # ✅ Added
    }
    await query.message.reply_text(prompts.get(query.data, "Enter input:"))

async def handle_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.message.from_user.id
    track_user(user_id)
    if not is_authorized(user_id) and user_id not in ADMINS:
        await update.message.reply_text("❌ Access denied.")
        return

    user_input = update.message.text.strip()  
    search_type = user_state.get(user_id)  
    if not search_type:  
        await update.message.reply_text("Please use /start to begin.")  
        return  

    url = API_BASES[search_type] + user_input  
    await update.message.reply_text("Loading Info...")  

    try:  
        async with httpx.AsyncClient(timeout=20) as client:  
            response = await client.get(url)  
            status = response.status_code  
            if status == 400:  
                await update.message.reply_text("❌ Invalid input.")  
                return  
            elif status in (401, 403):  
                await update.message.reply_text("❌ Unauthorized.")  
                return  
            elif status == 404:  
                await update.message.reply_text("❌ No records found.")  
                return  
            elif status == 429:  
                await update.message.reply_text("⚠️ Too many requests.")  
                return  
            elif status >= 500:  
                await update.message.reply_text("❌ Server error.")  
                return  
            data = response.json()  
    except httpx.RequestError:  
        await update.message.reply_text("❌ Network error.")  
        return  
    except Exception:  
        await update.message.reply_text("❌ Unexpected error.")  
        return  

    if search_type == "vehicle_info":  
        result_text = format_vehicle_info(data)  
    else:  
        result_text = format_multi_results(data)  

    if len(result_text) <= 4000:  
        await update.message.reply_text(result_text, parse_mode="Markdown")  
    else:  
        for i in range(0, len(result_text), 4000):  
            await update.message.reply_text(result_text[i:i+4000], parse_mode="Markdown")

# ==============================
# ADMIN COMMANDS
# ==============================
async def add_user(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id not in ADMINS:
        return
    try:
        target_id = int(context.args[0])
        days = int(context.args[1])
    except:
        await update.message.reply_text("Usage: /add <userid> <days>")
        return
    expiry = add_subscription(target_id, days)
    await update.message.reply_text(f"✅ Added {target_id} for {days} days (expires {expiry}).")

async def remove_user(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id not in ADMINS:
        return
    try:
        target_id = int(context.args[0])
    except:
        await update.message.reply_text("Usage: /remove <userid>")
        return
    remove_subscription(target_id)
    await update.message.reply_text(f"❌ Removed subscription for {target_id}.")

async def list_users(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id not in ADMINS:
        return
    subs = list_subscriptions()
    if not subs:
        await update.message.reply_text("No users found.")
        return
    message = "🧾 Subscribed Users:\n\n"
    for uid, exp in subs:
        remaining = (exp - datetime.now()).days
        message += f"👤 UserID: {uid} | Days Left: {remaining}\n"
    await update.message.reply_text(message)

async def broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id not in ADMINS:
        return
    if not context.args:
        await update.message.reply_text("Usage: /broadcast <message>")
        return
    message = " ".join(context.args)
    sent_count, failed_count = 0, 0
    for uid in all_users:
        try:
            await context.bot.send_message(chat_id=uid, text=message)
            sent_count += 1
        except:
            failed_count += 1
    await update.message.reply_text(f"📢 Broadcast sent to {sent_count} users, failed: {failed_count}")

async def freeall(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global free_mode
    if update.message.from_user.id not in ADMINS:
        return
    free_mode = True
    await update.message.reply_text("✅ Free mode activated. Everyone can use the bot.")

async def lock(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global free_mode
    if update.message.from_user.id not in ADMINS:
        return
    free_mode = False
    await update.message.reply_text("🔒 Bot locked. Subscription checks active.")

# ==============================
# DAILY EXPIRY CHECK
# ==============================
async def check_expired(context: ContextTypes.DEFAULT_TYPE):
    now = datetime.now()
    subs = list_subscriptions()
    for uid, expiry in subs:
        if expiry <= now:
            remove_subscription(uid)
            try:
                await context.bot.send_message(uid, "❌ Your subscription has expired.")
            except:
                pass

# ==============================
# MAIN
# ==============================
async def main():
    app = ApplicationBuilder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("add", add_user))
    app.add_handler(CommandHandler("remove", remove_user))
    app.add_handler(CommandHandler("listuser", list_users))
    app.add_handler(CommandHandler("broadcast", broadcast))
    app.add_handler(CommandHandler("freeall", freeall))
    app.add_handler(CommandHandler("lock", lock))
    app.add_handler(CallbackQueryHandler(handle_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_input))
    app.job_queue.run_repeating(check_expired, interval=86400, first=10)
    print("Bot is live. Listening for commands...")
    await app.run_polling()

if __name__ == "__main__":
    asyncio.run(main())