import base64
import datetime
import hmac
import io
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from collections import OrderedDict
from datetime import timezone, timedelta

import emoji
from flask import request
from PIL import Image


class LimitedDict(OrderedDict):
    def __init__(self, max_size=1000, ttl_seconds=3600):
        super().__init__()
        self.max_size = max_size
        self.ttl_seconds = ttl_seconds

    def __setitem__(self, key, value):
        super().__setitem__(key, (value, time.time()))
        self.move_to_end(key)
        if len(self) > self.max_size:
            self.popitem(last=False)

    def __getitem__(self, key):
        value, timestamp = super().__getitem__(key)
        if time.time() - timestamp > self.ttl_seconds:
            del self[key]
            raise KeyError(key)
        return value

    def get(self, key, default=None):
        try:
            return self[key]
        except KeyError:
            return default

    def __contains__(self, key):
        try:
            self[key]
            return True
        except KeyError:
            return False


TZ_UTC8 = timezone(timedelta(hours=8))


DATA_DIR = os.environ.get("DATA_DIR", "/data")


os.makedirs(DATA_DIR, exist_ok=True)


DB_PATH = os.path.join(DATA_DIR, "wapchat.db")


db = sqlite3.connect(DB_PATH, check_same_thread=False, isolation_level=None)


db.row_factory = sqlite3.Row


db_lock = threading.Lock()


db.executescript(
    """
    PRAGMA journal_mode = WAL;
    CREATE TABLE IF NOT EXISTS users (
        account TEXT PRIMARY KEY, password TEXT, nickname TEXT, ip TEXT,
        status TEXT, reason TEXT, location TEXT, time REAL
    );
    CREATE TABLE IF NOT EXISTS chat_history (
        id INTEGER PRIMARY KEY, sender_title TEXT, text TEXT,
        pure_sender TEXT, pure_text TEXT, qq_msg_id INTEGER
    );
    CREATE INDEX IF NOT EXISTS chat_history_qq_msg_id ON chat_history (qq_msg_id);
    CREATE TABLE IF NOT EXISTS images (id TEXT PRIMARY KEY, data TEXT, time REAL);
    CREATE INDEX IF NOT EXISTS images_time ON images (time);
    CREATE TABLE IF NOT EXISTS files (
        id TEXT PRIMARY KEY, filename TEXT, data BLOB, size INTEGER, uploader TEXT, time REAL
    );
    CREATE INDEX IF NOT EXISTS files_time ON files (time);
    CREATE INDEX IF NOT EXISTS files_filename ON files (filename);
    CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
    """
)


def db_run(sql, params=()):
    with db_lock:
        return db.execute(sql, params).rowcount


def db_rows(sql, params=()):
    with db_lock:
        return [dict(row) for row in db.execute(sql, params)]


def db_row(sql, params=()):
    with db_lock:
        row = db.execute(sql, params).fetchone()
    return dict(row) if row else None


def db_value(sql, params=()):
    with db_lock:
        row = db.execute(sql, params).fetchone()
    return row[0] if row else None


def load_secret_key():
    db_run("INSERT OR IGNORE INTO settings (key, value) VALUES ('flask_secret_key', ?)", (secrets.token_hex(32),))
    return db_value("SELECT value FROM settings WHERE key = 'flask_secret_key'")


SECRET_KEY = load_secret_key()


def filter_emoji(text):
    text = emoji.demojize(text, language="zh")
    text = re.sub(r":([^:]+):", r"[\1]", text)

    text = re.sub(r"[\U00010000-\U0010ffff\u2600-\u27BF]", "", text)

    return text


BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def read_data_lines(filename):
    with open(os.path.join(BASE_DIR, filename), encoding="utf-8") as f:
        return [line.strip() for line in f if line.strip()]


def load_qq_faces():
    with open(os.path.join(BASE_DIR, "face_config.json"), encoding="utf-8") as f:
        faces = json.load(f)["sysface"]
    return {int(face["QSid"]): face["QDes"].lstrip("/") for face in faces}


QQ_FACES = load_qq_faces()


KAOMOJI_LIST = read_data_lines("all_output_result_kmj.txt")


BANNED_WORDS = read_data_lines("sensitive_words.txt")


print(f"✅ 已加载 {len(QQ_FACES)} 个 QQ 表情、{len(KAOMOJI_LIST)} 个颜文字、{len(BANNED_WORDS)} 个敏感词")


def load_chat_history():
    history = db_rows("SELECT * FROM chat_history ORDER BY id DESC LIMIT 50")[::-1]
    return history, (history[-1]["id"] if history else 0)


MAX_MESSAGES = 100000


def save_chat_message(msg):
    db_run(
        "INSERT INTO chat_history (id, sender_title, text, pure_sender, pure_text, qq_msg_id) "
        "VALUES (:id, :sender_title, :text, :pure_sender, :pure_text, :qq_msg_id)",
        {**msg, "qq_msg_id": msg.get("qq_msg_id")},
    )
    db_run("DELETE FROM chat_history WHERE id <= ?", (msg["id"] - MAX_MESSAGES,))


MAX_IMAGES = 5000


def cleanup_old_images():
    deleted = db_run(
        "DELETE FROM images WHERE id NOT IN (SELECT id FROM images ORDER BY time DESC LIMIT ?)", (MAX_IMAGES,)
    )
    if deleted:
        print(f"[自动清理] 图片超过{MAX_IMAGES}张，已清理最旧的{deleted}张。")


def to_jpeg_b64(data, max_width, max_height, quality):
    img = Image.open(io.BytesIO(data)).convert("RGB")
    img.thumbnail((max_width, max_height), Image.Resampling.LANCZOS)

    img_io = io.BytesIO()
    img.save(img_io, "JPEG", quality=quality)
    return base64.b64encode(img_io.getvalue()).decode("utf-8")


def save_image(img_id, b64_data):
    db_run("INSERT OR REPLACE INTO images (id, data, time) VALUES (?, ?, ?)", (img_id, b64_data, time.time()))
    cleanup_old_images()


chat_history, current_msg_id = load_chat_history()


TARGET_GROUP_ID = int(os.environ["TARGET_GROUP_ID"])


APP_START_TIME = int(time.time())


online_sessions = {}


ONLINE_TIMEOUT = 300


def get_online_count():
    current_time = time.time()
    expired_accounts = [
        acc
        for acc, last_active in list(online_sessions.items())
        if current_time - last_active > ONLINE_TIMEOUT
    ]
    for acc in expired_accounts:
        online_sessions.pop(acc, None)
    return len(online_sessions)


FILES_TOTAL_LIMIT = 2 * 1024 * 1024 * 1024


chat_lock = threading.Lock()


def paginate(total, per_page):
    total_pages = max(1, (total + per_page - 1) // per_page)
    page = min(max(request.args.get("page", 1, type=int), 1), total_pages)
    return page, total_pages, (page - 1) * per_page


def search_query(q, *fields):
    if not q:
        return "", ()
    pattern = "%" + re.sub(r"([\\%_])", r"\\\1", q) + "%"
    return "WHERE " + " OR ".join(f"{field} LIKE ? ESCAPE '\\'" for field in fields), (pattern,) * len(fields)


def format_size(size):
    if size < 1024 * 1024:
        return f"{max(1, round(size / 1024))}KB"
    return f"{size / 1024 / 1024:.1f}MB"


def has_banned_word(text):
    clean = re.sub(r"[^\w\u4e00-\u9fa5]", "", text).lower()
    return any(word.lower() in clean for word in BANNED_WORDS)


def add_chat_message(title, text, pure_sender, pure_text, **extra):
    global current_msg_id
    with chat_lock:
        current_msg_id += 1
        now = datetime.datetime.now(TZ_UTC8).strftime("%H:%M:%S")
        new_msg = {
            "id": current_msg_id,
            "sender_title": f"{title} {now}",
            "text": text,
            "pure_sender": pure_sender,
            "pure_text": pure_text,
            **extra,
        }
        chat_history.append(new_msg)
        if len(chat_history) > 50:
            chat_history.pop(0)
    save_chat_message(new_msg)
    return new_msg


def sign_url(url):
    return hmac.new(
        SECRET_KEY.encode("utf-8"), url.encode("utf-8"), "sha256"
    ).hexdigest()[:32]


def cleanup_old_files(max_total=FILES_TOTAL_LIMIT):
    total = 0
    old_ids = []
    for row in db_rows("SELECT id, size FROM files ORDER BY time DESC"):
        total += row["size"]
        if total > max_total:
            old_ids.append(row["id"])
    for file_id in old_ids:
        db_run("DELETE FROM files WHERE id = ?", (file_id,))
    if old_ids:
        print(f"[自动清理] 网盘超过容量上限，已清理 {len(old_ids)} 个最旧的文件。")
