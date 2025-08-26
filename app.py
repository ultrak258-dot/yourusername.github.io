# app.py
import os
import sqlite3
import threading
import time
from datetime import datetime
from flask import Flask, g, jsonify, request, send_from_directory, render_template
from flask_cors import CORS
import telebot
from werkzeug.utils import secure_filename

# ---------- CONFIG ----------
BOT_TOKEN = "8102381559:AAGGhz6oK8tRXmgokXqrwUn11ybg5yrSbJ8"   # <-- replace with your bot token (rotate if token was exposed)
UPLOAD_FOLDER = "media"
DB_PATH = "posts.db"
ALLOWED_IMAGE_EXT = {"png", "jpg", "jpeg", "gif", "webp"}
ALLOWED_VIDEO_EXT = {"mp4", "webm", "mov", "ogg"}

# Create folders if not exist
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

# ---------- FLASK APP ----------
app = Flask(__name__, template_folder="templates", static_folder="static")
app.config["UPLOAD_FOLDER"] = UPLOAD_FOLDER
CORS(app)

# DATABASE HELPERS
def get_db():
    db = getattr(g, "_database", None)
    if db is None:
        db = g._database = sqlite3.connect(DB_PATH)
        db.row_factory = sqlite3.Row
    return db

def init_db():
    db = get_db()
    db.executescript("""
    CREATE TABLE IF NOT EXISTS posts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        category TEXT,
        media_path TEXT,
        media_type TEXT,
        description TEXT,
        buy_link TEXT,
        created_at TEXT
    );
    """)
    db.commit()

@app.teardown_appcontext
def close_connection(exception):
    db = getattr(g, "_database", None)
    if db is not None:
        db.close()

# ---------- API ----------
@app.route("/api/posts", methods=["GET"])
def api_get_posts():
    """Returns all posts ordered newest first. Optional query param: category, q (search)."""
    category = request.args.get("category")
    q = request.args.get("q", "").strip().lower()
    db = get_db()
    sql = "SELECT * FROM posts"
    params = []
    if category:
        sql += " WHERE category = ?"
        params.append(category)
    sql += " ORDER BY id DESC"
    cur = db.execute(sql, params)
    rows = cur.fetchall()
    posts = []
    for r in rows:
        desc = r["description"] or ""
        if q and q not in (desc + (r["category"] or "")).lower():
            continue
        posts.append({
            "id": r["id"],
            "category": r["category"],
            "media_path": r["media_path"],
            "media_type": r["media_type"],
            "description": r["description"],
            "buy_link": r["buy_link"],
            "created_at": r["created_at"]
        })
    return jsonify(posts)

@app.route("/media/<path:filename>")
def media(filename):
    return send_from_directory(app.config["UPLOAD_FOLDER"], filename)

@app.route("/")
def index():
    return render_template("index.html")

# ---------- UTILS ----------
def allowed_ext(filename):
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    return ext

def save_file_from_telegram(file_info, bot_instance):
    """
    Download file via bot.get_file and save into media folder. Returns relative path and media_type ("image"/"video").
    """
    file_path = bot_instance.get_file(file_info.file_id).file_path
    file_name = os.path.basename(file_path)
    safe_name = f"{int(time.time())}_{secure_filename(file_name)}"
    full_path = os.path.join(UPLOAD_FOLDER, safe_name)
    # download_file returns bytes
    file_bytes = bot_instance.download_file(file_path)
    with open(full_path, "wb") as f:
        f.write(file_bytes)
    ext = allowed_ext(safe_name)
    if ext in ALLOWED_IMAGE_EXT:
        mtype = "image"
    elif ext in ALLOWED_VIDEO_EXT:
        mtype = "video"
    else:
        mtype = "file"
    return safe_name, mtype

def save_post_to_db(category, media_path, media_type, description, buy_link):
    db = get_db()
    created = datetime.utcnow().isoformat()
    db.execute(
        "INSERT INTO posts (category, media_path, media_type, description, buy_link, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (category, media_path, media_type, description, buy_link, created)
    )
    db.commit()

# ---------- TELEGRAM BOT ----------
bot = telebot.TeleBot(BOT_TOKEN)

# State machine per chat (simple)
user_state = {}

@bot.message_handler(commands=["start"])
def handle_start(msg):
    bot.send_message(msg.chat.id, "Welcome! Use /post to add a new post (category + media + description + buy link).")

@bot.message_handler(commands=["post"])
def handle_post_cmd(msg):
    chat_id = msg.chat.id
    user_state[chat_id] = {"step": 1}
    # Provide categories — you can customize these
    markup = telebot.types.ReplyKeyboardMarkup(one_time_keyboard=True, resize_keyboard=True)
    markup.add("BGMI Hack", "BGMI Config")
    markup.add("Contact", "Other")
    bot.send_message(chat_id, "Choose category:", reply_markup=markup)

@bot.message_handler(func=lambda m: m.chat.id in user_state)
def handle_flow(message):
    chat_id = message.chat.id
    state = user_state.get(chat_id, {})
    step = state.get("step", 1)

    # Step 1: category
    if step == 1:
        text = message.text.strip()
        if text not in ["BGMI Hack", "BGMI Config", "Contact", "Other"]:
            bot.send_message(chat_id, "Please choose a valid category from the keyboard.")
            return
        state["category"] = text
        state["step"] = 2
        bot.send_message(chat_id, "Send an image or video, or send 'skip' to continue without media.", reply_markup=telebot.types.ReplyKeyboardRemove())

    # Step 2: media
    elif step == 2:
        media_saved = None
        media_type = None
        # Photo
        if message.photo:
            file_info = bot.get_file(message.photo[-1].file_id)
            saved_name, mtype = save_file_from_telegram(file_info, bot)
            media_saved = saved_name
            media_type = mtype
        # Video
        elif message.video:
            file_info = bot.get_file(message.video.file_id)
            saved_name, mtype = save_file_from_telegram(file_info, bot)
            media_saved = saved_name
            media_type = mtype
        elif message.text and message.text.lower().strip() == "skip":
            media_saved = None
            media_type = None
        elif message.text and message.text.startswith("http"):
            # If user sent a URL, store it directly (external)
            media_saved = message.text.strip()
            ext = media_saved.rsplit(".", 1)[-1].lower() if "." in media_saved else ""
            media_type = "image" if ext in ALLOWED_IMAGE_EXT else ("video" if ext in ALLOWED_VIDEO_EXT else "file")
        else:
            bot.send_message(chat_id, "Send a photo/video, a public media URL, or 'skip'.")
            return

        state["media_path"] = media_saved
        state["media_type"] = media_type
        state["step"] = 3
        bot.send_message(chat_id, "Now send description text (or 'skip' for none).")

    # Step 3: description
    elif step == 3:
        if message.text and message.text.lower().strip() == "skip":
            desc = ""
        else:
            desc = message.text or ""
        state["description"] = desc
        state["step"] = 4
        bot.send_message(chat_id, "Send buy link (e.g. https://t.me/yourchannel) or send 'skip'.")

    # Step 4: buy link & finalize
    elif step == 4:
        buy = message.text.strip() if message.text else ""
        if buy.lower() == "skip":
            buy = ""
        # Save to DB
        category = state.get("category", "Other")
        media_path = state.get("media_path")
        media_type = state.get("media_type")
        description = state.get("description", "")
        # If media_path is a saved filename, store path relative to /media/
        if media_path and not media_path.startswith("http"):
            media_rel = f"/media/{media_path}"
        else:
            media_rel = media_path  # could be external URL or None

        # Persist
        try:
            save_post_to_db(category, media_rel, media_type, description, buy)
            bot.send_message(chat_id, f"✅ Post saved in category: {category}")
        except Exception as e:
            bot.send_message(chat_id, f"❌ Error saving post: {e}")

        # clear state
        user_state.pop(chat_id, None)

# Run bot in background thread (polling)
def run_bot():
    while True:
        try:
            bot.polling(non_stop=True)
        except Exception:
            time.sleep(5)

# ---------- MAIN ----------
if __name__ == "__main__":
    # initialize DB
    with app.app_context():
        init_db()

    # start bot thread
    t = threading.Thread(target=run_bot, daemon=True)
    t.start()

    # run flask app
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
